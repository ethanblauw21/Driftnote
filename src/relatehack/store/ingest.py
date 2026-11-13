"""Load an Extraction into a Relate store: MERGE per element, then sweep what this run didn't see.

Every node and relationship touched by a load is stamped `seen = <run token>`. Afterwards,
code nodes of the same repo and code relationships leaving them that carry another stamp are
removed. The token is per run, not per commit: re-indexing one commit with a newer extractor
must still sweep what the old extractor produced. Loading the same source twice therefore gives the same ids and the same counts.
"""

import time
import uuid

from ..extract import Extraction
from . import schema

BATCH = 500


_last_ms = 0


def now_ms() -> int:
    """Run and lesson times are integer epoch milliseconds: they order, compare and serialise without fuss.
    Strictly increasing within a process, so an index run and a lesson written in the same millisecond still
    order the way they happened."""
    global _last_ms
    _last_ms = max(_last_ms + 1, time.time_ns() // 1_000_000)
    return _last_ms


def _rows(cur, query: str, params: dict | None = None) -> list[dict]:
    cur.execute(query, params or {})
    return cur.fetchall() if cur.description else []


def _batched(cur, query: str, rows: list[dict], snap: str) -> None:
    for i in range(0, len(rows), BATCH):
        cur.execute(query, {"rows": rows[i:i + BATCH], "snap": snap})


def _props(row: dict, drop: tuple[str, ...]) -> dict:
    return {k: v for k, v in row.items() if k not in drop}


class BrokenAnchoredFiles(RuntimeError):
    """Files that don't parse hold anchored lessons; loading them would sweep away the symbols that tree-sitter
    lost after the syntax error, and cut those lessons' anchors for good."""

    def __init__(self, paths: list[str]):
        self.paths = paths
        super().__init__("not re-indexing: these files have syntax errors and lessons anchored in them, so "
                         "their symbols would be dropped: " + ", ".join(paths) + ". Fix the syntax and re-index "
                         "(or pass force to accept the loss).")


def anchored_broken(cur, ex: Extraction) -> list[str]:
    if not ex.broken:
        return []
    cur.execute("MATCH (a:Anchor {repo: $repo}) WHERE a.path_at_write IN $paths RETURN DISTINCT a.path_at_write AS p "
                "ORDER BY p", {"repo": ex.repo["id"], "paths": ex.broken})
    return [r["p"] for r in cur.fetchall()]


def ingest(con, ex: Extraction, force: bool = False) -> dict:
    """Load an extraction. Refuses (BrokenAnchoredFiles, store untouched) when a file with a syntax error has
    lessons anchored in it, unless force. Broken files without lessons load as parsed: tree-sitter also flags
    syntax newer than its grammar, so refusing on any error would block indexing over a grammar gap."""
    t0 = time.perf_counter()
    cur = con.cursor()
    schema.apply(cur)
    con.commit()
    if not force:
        hit = anchored_broken(cur, ex)
        if hit:
            raise BrokenAnchoredFiles(hit)
    snap, repo = uuid.uuid4().hex, ex.repo["id"]
    now = now_ms()

    cur.execute("MERGE (r:Repo {id: $repo.id}) SET r += $repo", {"repo": ex.repo})
    cur.execute(
        "MERGE (s:Snapshot {id: $s.id}) SET s += $s, s.indexed_at = datetime(), s.run = $run, s.run_at = $now "
        "WITH s MATCH (r:Repo {id: $s.repo}) MERGE (s)-[:OF]->(r)",
        {"s": ex.snapshot, "run": snap, "now": now},
    )

    # When a body (or a file's bytes) last changed, in run time. Read before `n += r` overwrites the hash.
    # Lesson drift compares a callee's body_changed_at with the lesson's created_at.
    for label, rows, hash_prop, changed in (
            ("File", ex.files, "content_hash", "content_changed_at"),
            ("Symbol", ex.symbols, "body_hash", "body_changed_at"),
            ("External", list(ex.externals.values()), None, None),
            ("Unresolved", list(ex.unresolved.values()), None, None)):
        track = (f"ON CREATE SET n.{changed} = $now "
                 f"ON MATCH SET n.{changed} = CASE WHEN n.{hash_prop} IS NULL OR n.{hash_prop} <> r.{hash_prop} "
                 f"THEN $now ELSE n.{changed} END ") if hash_prop else ""
        for i in range(0, len(rows), BATCH):
            cur.execute(f"UNWIND $rows AS r MERGE (n:Code {{id: r.id}}) {track}SET n:{label}, n += r, n.seen = $snap",
                        {"rows": rows[i:i + BATCH], "snap": snap, "now": now})
    con.commit()

    _batched(cur, "UNWIND $rows AS r MATCH (a:Repo {id: r.src}), (b:Code {id: r.dst}) "
                  "MERGE (a)-[e:CONTAINS {key: r.key}]->(b) SET e.seen = $snap", ex.edges["CONTAINS"], snap)
    for rel in schema.CODE_RELS:
        rows = [{"src": r["src"], "dst": r["dst"], "key": r["key"], "p": _props(r, ("src", "dst"))}
                for r in ex.edges[rel]]
        _batched(cur, f"UNWIND $rows AS r MATCH (a:Code {{id: r.src}}), (b:Code {{id: r.dst}}) "
                      f"MERGE (a)-[e:{rel} {{key: r.key}}]->(b) SET e += r.p, e.seen = $snap", rows, snap)
    con.commit()

    # Sweep: code relationships out of this repo's nodes, then this repo's code nodes, not seen this run.
    swept = {}
    for rel in schema.CODE_RELS + ("CONTAINS",):
        start = "(a:Repo {id: $repo})" if rel == "CONTAINS" else "(a:Code {repo: $repo})"
        swept[rel] = _rows(cur, f"MATCH {start}-[e:{rel}]->() WHERE e.seen <> $snap "
                                f"DELETE e RETURN count(*) AS n", {"repo": repo, "snap": snap})[0]["n"]
    swept["nodes"] = _rows(cur, "MATCH (n:Code {repo: $repo}) WHERE n.seen <> $snap "
                                "DETACH DELETE n RETURN count(*) AS n",
                           {"repo": repo, "snap": snap})[0]["n"]
    # Externals are shared between repos; drop only the ones nothing points at any more.
    swept["externals"] = _rows(cur, "MATCH (n:External) WHERE NOT EXISTS { MATCH ()-->(n) } "
                                    "DELETE n RETURN count(*) AS n")[0]["n"]
    # Reconnect anchors whose exact target is back. A symbol id is a hash of (repo, path, scope), so the same id
    # means the same name in the same file. Anchors are cut whenever their code is absent from an index run:
    # switching to a branch without the function, then back again, orphaned lessons for good (found dogfooding,
    # 2026-11-13). The anchor's hash_at_write is untouched, so changed code shows `stale`, never silently fresh.
    reconnected = _rows(cur, "MATCH (a:Anchor {repo: $repo}) WHERE NOT EXISTS { MATCH (a)-[:ON]->() } "
                             "MATCH (t:Code {id: a.target_id}) CREATE (a)-[:ON]->(t) RETURN count(*) AS n",
                        {"repo": repo})[0]["n"]
    con.commit()
    return {"seconds": round(time.perf_counter() - t0, 2), "swept": swept, "reconnected": reconnected,
            "broken": ex.broken}
