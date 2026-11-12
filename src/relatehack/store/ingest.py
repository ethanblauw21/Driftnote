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


def _rows(cur, query: str, params: dict | None = None) -> list[dict]:
    cur.execute(query, params or {})
    return cur.fetchall() if cur.description else []


def _batched(cur, query: str, rows: list[dict], snap: str) -> None:
    for i in range(0, len(rows), BATCH):
        cur.execute(query, {"rows": rows[i:i + BATCH], "snap": snap})


def _props(row: dict, drop: tuple[str, ...]) -> dict:
    return {k: v for k, v in row.items() if k not in drop}


def ingest(con, ex: Extraction) -> dict:
    t0 = time.perf_counter()
    cur = con.cursor()
    schema.apply(cur)
    con.commit()
    snap, repo = uuid.uuid4().hex, ex.repo["id"]

    cur.execute("MERGE (r:Repo {id: $repo.id}) SET r += $repo", {"repo": ex.repo})
    cur.execute(
        "MERGE (s:Snapshot {id: $s.id}) SET s += $s, s.indexed_at = datetime(), s.run = $run "
        "WITH s MATCH (r:Repo {id: $s.repo}) MERGE (s)-[:OF]->(r)",
        {"s": ex.snapshot, "run": snap},
    )

    for label, rows in (("File", ex.files), ("Symbol", ex.symbols),
                        ("External", list(ex.externals.values())), ("Unresolved", list(ex.unresolved.values()))):
        _batched(cur, f"UNWIND $rows AS r MERGE (n:Code {{id: r.id}}) SET n:{label}, n += r, n.seen = $snap",
                 rows, snap)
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
    con.commit()
    return {"seconds": round(time.perf_counter() - t0, 2), "swept": swept}
