"""Lessons anchored to code, and whether they still hold.

Model (docs/lessons-design.md):
  (:Lesson {id, repo, text, body, kind, polarity, state, created_at, updated_at, hits})
    -[:ANCHORED]->(:Anchor {id, repo, kind: symbol|file, target_id, fqn_at_write, path_at_write,
                            scope_at_write, hash_at_write, created_at})-[:ON]->(:Symbol | :File)
  (:Lesson)-[:SUPERSEDES]->(:Lesson)

The Anchor is its own node so the ingest sweep, which DETACH DELETEs vanished code nodes, only cuts
(:Anchor)-[:ON]->. The anchor keeps what it pointed at, so the lesson shows as `orphaned`, never vanishes.

Freshness is derived at read time and never stored:
  fresh     the anchored code's hash equals the hash when the lesson was written
  drifted   fresh, but a callee within 2 proven hops changed after the lesson was written (last index run)
  stale     the anchored code changed: the lesson is unverified, not necessarily wrong
  orphaned  the anchored code is gone (deleted, renamed or moved)

`Live` overlays the working tree on the graph with a three-tier check, so freshness is right for the files
an agent is touching even when the indexer hasn't run since the edit. It never writes to the graph.
"""

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import commands
from .extract import FRONTENDS
from .hashing import content_hash, shape_hash, symbol_id
from .store.ingest import now_ms

KINDS = ("pitfall", "convention", "fix", "fact")
POLARITIES = ("do", "dont")
# What happened at one showing of a lesson. `not_applicable` replaced `ignored` (2026-11-13), which mixed up
# "this lesson didn't apply to the change" with "it applied and wasn't followed"; only the second should count
# against a lesson, and the first is by far the common case (any edit a correct lesson can't inform).
OUTCOMES = ("helped", "not_applicable", "wrong")
OUTCOME_ALIASES = {"ignored": "not_applicable"}
COUNTED = ("helped", "wrong")  # lesson-level counters; not_applicable lives on the showing only
STATUS_RANK = {"fresh": 0, "drifted": 1, "stale": 2, "orphaned": 3}
MAX_TEXT = 240
MACHINE_REPO_ID = "_machine"  # = env.MACHINE_REPO; the repo id of lessons in the machine store
CONF_FLOOR = 0.9
MAX_HOPS = 2
# Callers stop sooner than callees. A 2-hop caller's lesson is about that caller's contract, not the code being
# changed: "the hook must never block" showed twice as a 2-hop caller of `ingest` and applied neither time
# (judged, n=2; docs/precision.md section 2). Drift walks callees only, so it is unaffected.
# RELATEHACK_CALLER_HOPS overrides it, for eval.
CALLER_HOPS = 1


def default_caller_hops() -> int:
    """The caller walk's depth: RELATEHACK_CALLER_HOPS, else CALLER_HOPS, clamped to 0..MAX_HOPS."""
    import os
    try:
        v = int(os.environ.get("RELATEHACK_CALLER_HOPS", CALLER_HOPS))
    except ValueError:
        v = CALLER_HOPS
    return max(0, min(v, MAX_HOPS))
DEDUPE_JACCARD = 0.8


class LessonError(ValueError):
    """Bad input to a lessons operation; the message says what to fix."""


def _rows(cur, q: str, p: dict | None = None) -> list[dict]:
    cur.execute(q, p or {})
    return cur.fetchall() if cur.description else []


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+", text.lower()))


def _jaccard(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    return len(ta & tb) / len(ta | tb) if ta | tb else 1.0


def short(fqn: str | None) -> str:
    """'src/click/types.py::Path.convert' -> 'Path.convert'; a file path stays as it is."""
    if not fqn:
        return "?"
    return fqn.split("::", 1)[1] if "::" in fqn else fqn


# ---- targets ------------------------------------------------------------------------------

def resolve_target(cur, repo: str, ref: str) -> dict:
    """An anchor target: a symbol fqn (path::scope), a symbol id, a unique scope or name, a file path, or a
    command (`cmd:npx`, `cmd:git push --force`)."""
    ref = ref.strip()
    if not ref:
        raise LessonError("empty anchor")
    if ref.lower().startswith("cmd:"):
        try:
            name, args = commands.parse_ref(ref)
        except ValueError as e:
            raise LessonError(str(e)) from e
        canon = commands.canonical(name, args)
        return {"kind": "command", "id": canon, "fqn": canon, "name": name, "args": args, "path": None,
                "scope": None, "hash": None, "shape": None}
    found = _rows(cur, "MATCH (s:Symbol {repo: $repo}) WHERE s.id = $ref OR s.fqn = $ref OR s.scope = $ref "
                       "OR s.name = $ref RETURN s.id AS id, s.fqn AS fqn, s.path AS path, s.scope AS scope, "
                       "s.body_hash AS hash, s.shape_hash AS shape ORDER BY fqn LIMIT 11", {"repo": repo, "ref": ref})
    exact = [r for r in found if ref in (r["id"], r["fqn"])]
    if exact or len(found) == 1:
        return {"kind": "symbol", **(exact or found)[0]}
    files = _rows(cur, "MATCH (f:File {repo: $repo, path: $ref}) RETURN f.id AS id, f.path AS path, "
                       "f.content_hash AS hash", {"repo": repo, "ref": ref})
    if files:
        return {"kind": "file", "fqn": files[0]["path"], "scope": None, "shape": None, **files[0]}
    if found:
        raise LessonError(f"{ref!r} matches {len(found)}+ symbols; use one fqn: "
                          + ", ".join(r["fqn"] for r in found[:10]))
    raise LessonError(f"no symbol or file in repo {repo!r} matches {ref!r}")


# ---- writes -------------------------------------------------------------------------------

def _fingerprint_now(cur, repo: str, root, targets: dict) -> None:
    """Replace each target's indexed hash with the working tree's, when the file changed since the last index.
    A lesson is about the code as it is when written, which is usually just after it was fixed. With the index's
    hash it would be born stale (found dogfooding, 2026-11-13)."""
    live = Live(cur, repo, root)
    for t in targets.values():
        if t["kind"] == "command":
            continue
        view = live.file(t["path"])
        if view is None:
            continue
        if view.deleted:
            raise LessonError(f"{t['path']} is gone from the working tree; anchor the lesson where the code is now")
        if t["kind"] == "file":
            t["hash"] = view.content_hash
            continue
        now = view.symbols.get(t["id"])
        if now is None:
            raise LessonError(f"{t['fqn']} isn't in {t['path']} as it is now"
                              + (" (the file has a syntax error; fix it first)" if view.broken else
                                 "; run reindex, then anchor to its current name"))
        t["hash"], t["shape"] = now["hash"], now["shape"]


def remember(con, repo: str, text: str, anchors: list[str], kind: str = "pitfall", polarity: str = "dont",
             body: str = "", session: str | None = None, root=None, where=None) -> dict:
    """Write a lesson anchored to code, or reinforce the active lesson that already says the same thing
    about the same targets. Returns {id, action: created|reinforced, anchors}.
    With `root` (the repo on disk), each anchor is fingerprinted from the working tree, not the index.
    `where` (['os:windows', 'shell:powershell', 'host:this']) narrows the lesson's command anchors to an
    environment; it is part of the lesson's identity, so the same text on Windows and on Linux are two lessons."""
    text = " ".join(text.split())
    if not text:
        raise LessonError("lesson text is empty")
    if len(text) > MAX_TEXT:
        raise LessonError(f"lesson text is {len(text)} chars; keep the pointer line to {MAX_TEXT} and put "
                          "detail in body")
    if kind not in KINDS:
        raise LessonError(f"kind must be one of {KINDS}")
    if polarity not in POLARITIES:
        raise LessonError(f"polarity must be one of {POLARITIES}")
    if not anchors:
        raise LessonError("a lesson needs at least one anchor (a symbol fqn or a file path)")
    cur = con.cursor()
    targets = {t["id"]: t for t in (resolve_target(cur, repo, a) for a in anchors)}
    try:
        where = commands.parse_where(where)
    except ValueError as e:
        raise LessonError(str(e)) from e
    if where and not any(t["kind"] == "command" for t in targets.values()):
        raise LessonError("`where` narrows command anchors (cmd:...); this lesson has none")
    keys = {tid + (f"@{where}" if t["kind"] == "command" and where else "") for tid, t in targets.items()}
    if root is not None:
        _fingerprint_now(cur, repo, root, targets)
    now = now_ms()

    for c in _rows(cur, "MATCH (l:Lesson {repo: $repo, state: 'active'})-[:ANCHORED]->(a:Anchor) "
                        "WITH l, collect(a.target_id + coalesce('@' + a.where, '')) AS tids "
                        "RETURN l.id AS id, l.text AS text, tids",
                   {"repo": repo}):
        if set(c["tids"]) == keys and _jaccard(c["text"], text) >= DEDUPE_JACCARD:
            _rows(cur, "MATCH (l:Lesson {id: $id}) SET l.hits = coalesce(l.hits, 1) + 1, l.updated_at = $now",
                  {"id": c["id"], "now": now})
            return {"id": c["id"], "action": "reinforced", "anchors": [short(t["fqn"]) for t in targets.values()]}

    lid = "L-" + uuid.uuid4().hex[:8]
    _rows(cur, "CREATE (:Lesson {id: $id, repo: $repo, text: $text, body: $body, kind: $kind, polarity: $pol, "
               "state: 'active', created_at: $now, updated_at: $now, hits: 1})",
          {"id": lid, "repo": repo, "text": text, "body": body, "kind": kind, "pol": polarity, "now": now})
    for i, t in enumerate(targets.values()):
        if t["kind"] == "command":
            _rows(cur, "MATCH (l:Lesson {id: $lid}) MERGE (c:Command {id: $cid}) ON CREATE SET c.name = $name "
                       "CREATE (l)-[:ANCHORED]->(:Anchor {id: $aid, repo: $repo, kind: 'command', target_id: $tid, "
                       "fqn_at_write: $tid, command: $name, args: $args, where: $where, created_at: $now})-[:ON]->(c)",
                  {"lid": lid, "cid": "cmd:" + t["name"], "name": t["name"], "aid": f"{lid}:{i}", "repo": repo,
                   "tid": t["id"], "args": t["args"], "where": where, "now": now})
            continue
        label = "Symbol" if t["kind"] == "symbol" else "File"
        _rows(cur, f"MATCH (l:Lesson {{id: $lid}}), (t:{label} {{id: $tid}}) "
                   "CREATE (l)-[:ANCHORED]->(:Anchor {id: $aid, repo: $repo, kind: $kind, target_id: $tid, "
                   "fqn_at_write: $fqn, path_at_write: $path, scope_at_write: $scope, hash_at_write: $hash, "
                   "shape_at_write: $shape, created_at: $now})-[:ON]->(t)",
              {"lid": lid, "tid": t["id"], "aid": f"{lid}:{i}", "repo": repo, "kind": t["kind"], "fqn": t["fqn"],
               "path": t["path"], "scope": t["scope"], "hash": t["hash"], "shape": t["shape"], "now": now})
    if session:
        _rows(cur, "MERGE (s:Session {id: $s}) ON CREATE SET s.started_at = $now WITH s "
                   "MATCH (l:Lesson {id: $lid}) MERGE (s)-[:LEARNED]->(l)", {"s": session, "lid": lid, "now": now})
    return {"id": lid, "action": "created", "anchors": [short(t["fqn"]) for t in targets.values()]}


def _lesson_row(cur, lesson_id: str) -> dict:
    rows = _rows(cur, "MATCH (l:Lesson {id: $id}) RETURN l.id AS id, l.repo AS repo, l.text AS text, "
                      "l.body AS body, l.kind AS kind, l.polarity AS polarity, l.state AS state, "
                      "l.created_at AS created_at, l.hits AS hits", {"id": lesson_id})
    if not rows:
        raise LessonError(f"no lesson {lesson_id!r}")
    return rows[0]


ANYWHERE = "anywhere"  # supersede --where anywhere: drop the old lesson's `where`


def supersede(con, old_id: str, text: str, anchors: list[str] | None = None, kind: str | None = None,
              body: str = "", session: str | None = None, root=None, where: list[str] | str | None = None) -> dict:
    """Replace a lesson with a corrected one. By default the new lesson anchors to the old one's live targets
    and keeps its `where`. `where` replaces it (['remote:github.com/x/*'], 'os:windows,shell:bash'), and
    `anywhere` drops it. A bad `where` is refused before the old lesson is retired."""
    cur = con.cursor()
    old = _lesson_row(cur, old_id)
    if old["state"] != "active":
        raise LessonError(f"{old_id} is {old['state']}, not active")
    old_cmd = _rows(cur, "MATCH (:Lesson {id: $id})-[:ANCHORED]->(a:Anchor {kind: 'command'}) "
                         "RETURN a.target_id AS ref, a.where AS where", {"id": old_id})
    keep = where is None
    if not keep:
        items = [where] if isinstance(where, str) else list(where)
        if [str(i).strip().lower() for i in items] == [ANYWHERE]:  # only on its own: not mixed with keys
            where = None
        else:
            try:
                where = commands.parse_where(items)
            except ValueError as e:
                raise LessonError(str(e)) from e
    else:
        where = old_cmd[0]["where"] if old_cmd else None
    if anchors is None:
        anchors = [r["tid"] for r in _rows(cur, "MATCH (:Lesson {id: $id})-[:ANCHORED]->(:Anchor)-[:ON]->(t:Code) "
                                                "RETURN t.id AS tid", {"id": old_id})]
        anchors = [_rows(cur, "MATCH (t:Code {id: $t}) RETURN coalesce(t.fqn, t.path) AS r", {"t": t})[0]["r"]
                   for t in anchors] + [r["ref"] for r in old_cmd]
        if not anchors:
            raise LessonError(f"{old_id} has no live anchors; pass anchors for the replacement")
    if not keep and where and not any(a.lower().startswith("cmd:") for a in anchors):
        raise LessonError("`where` narrows command anchors (cmd:...); the replacement has none")
    # Retire first, so dedupe can't fold the replacement back into the lesson it replaces.
    _rows(cur, "MATCH (l:Lesson {id: $id}) SET l.state = 'superseded', l.updated_at = $now",
          {"id": old_id, "now": now_ms()})
    new = remember(con, old["repo"], text, anchors, kind or old["kind"], old["polarity"], body, session, root,
                   where=where if any(a.lower().startswith("cmd:") for a in anchors) else None)
    _rows(cur, "MATCH (n:Lesson {id: $new}), (o:Lesson {id: $old}) MERGE (n)-[:SUPERSEDES]->(o)",
          {"new": new["id"], "old": old_id})
    return {**new, "superseded": old_id}


def _reverify(cur, lesson_id: str, root, now: int) -> list[str]:
    """Move a lesson's anchor fingerprints to the code as it is now. Called when an agent reports that the
    lesson helped: it has just checked the lesson against the current code. Without this, a lesson on a
    busy function stays `stale` forever and the label stops meaning anything (found dogfooding, 2026-11-13).
    Orphaned anchors and code gone from the working tree are left alone. Returns the anchors that moved."""
    rows = _rows(cur, "MATCH (l:Lesson {id: $id})-[:ANCHORED]->(a:Anchor)-[:ON]->(t) "
                      "RETURN a.id AS anchor, a.kind AS kind, t.id AS id, coalesce(t.fqn, t.path) AS fqn, t.path AS path, "
                      "coalesce(t.body_hash, t.content_hash) AS hash, t.shape_hash AS shape", {"id": lesson_id})
    if not rows:
        return []
    repo = _lesson_row(cur, lesson_id)["repo"]
    moved = []
    for r in rows:
        t = {k: r[k] for k in ("kind", "id", "fqn", "path", "hash", "shape")}
        if r["kind"] == "command":
            _rows(cur, "MATCH (a:Anchor {id: $a}) SET a.verified_at = $now", {"a": r["anchor"], "now": now})
            moved.append(r["anchor"])
            continue
        if root is not None:
            try:
                _fingerprint_now(cur, repo, root, {t["id"]: t})
            except LessonError:
                continue  # gone or unparseable right now: nothing to verify against
        _rows(cur, "MATCH (a:Anchor {id: $a}) SET a.hash_at_write = $h, a.shape_at_write = $sh, a.verified_at = $now",
              {"a": r["anchor"], "h": t["hash"], "sh": t["shape"], "now": now})
        moved.append(r["anchor"])
    return moved


def feedback(con, lesson_id: str, outcome: str, session: str | None = None, note: str = "",
             path: str | None = None, root=None) -> dict:
    """Record what happened at one showing of a lesson. Every report is its own (:Session)-[:SAW {at, outcome,
    note, path}]->(:Lesson) edge, so outcomes stay tied to the change they were about.
      helped          the lesson changed what the agent did; counted, and it re-verifies the lesson: the
                      anchors' fingerprints move to the current code (the working tree, given `root`), so the
                      lesson shows `fresh` again and drift is measured from now
      not_applicable  correct or not, it couldn't inform this change; recorded on the showing only, never
                      counts against the lesson, and verifies nothing
      wrong           the lesson is false; counted, and the lesson is retired so it stops appearing
    `ignored` is accepted as the old name for not_applicable."""
    outcome = OUTCOME_ALIASES.get(outcome, outcome)
    if outcome not in OUTCOMES:
        raise LessonError(f"outcome must be one of {OUTCOMES}")
    cur = con.cursor()
    _lesson_row(cur, lesson_id)
    now = now_ms()
    if outcome in COUNTED:
        _rows(cur, f"MATCH (l:Lesson {{id: $id}}) SET l.fb_{outcome} = coalesce(l.fb_{outcome}, 0) + 1, "
                   "l.updated_at = $now", {"id": lesson_id, "now": now})
    if outcome == "wrong":
        _rows(cur, "MATCH (l:Lesson {id: $id}) SET l.state = 'retired', l.retired_note = $note",
              {"id": lesson_id, "note": note})
    reverified = _reverify(cur, lesson_id, root, now) if outcome == "helped" else []
    _rows(cur, "MERGE (s:Session {id: $s}) ON CREATE SET s.started_at = $now WITH s "
               "MATCH (l:Lesson {id: $id}) CREATE (s)-[:SAW {at: $now, outcome: $o, note: $note, path: $path}]->(l)",
          {"s": session or "unattributed", "id": lesson_id, "now": now, "o": outcome, "note": note, "path": path})
    return {"id": lesson_id, "outcome": outcome, "counted": outcome in COUNTED, "reverified": reverified,
            "state": "retired" if outcome == "wrong" else "active"}


def reanchor_proposals(cur, repo: str) -> list[dict]:
    """Orphaned symbol anchors whose code now lives at exactly one other symbol. `moved`: the same body hash
    (moved to another file or class, unchanged). `renamed`: the same shape hash (the body with its own name
    masked). Proposals only; `reanchor` applies one. A renamed *and* rewritten function stays orphaned."""
    out = []
    orphans = _rows(cur, "MATCH (l:Lesson {repo: $repo, state: 'active'})-[:ANCHORED]->(a:Anchor {kind: 'symbol'}) "
                         "WHERE NOT EXISTS { MATCH (a)-[:ON]->() } "
                         "RETURN l.id AS lesson, a.id AS anchor, a.fqn_at_write AS was, a.hash_at_write AS h, "
                         "a.shape_at_write AS shape ORDER BY lesson, anchor", {"repo": repo})
    for o in orphans:
        for reason, prop, val in (("moved", "body_hash", o["h"]), ("renamed", "shape_hash", o["shape"])):
            if not val:
                continue
            c = _rows(cur, f"MATCH (s:Symbol {{repo: $repo, {prop}: $v}}) RETURN s.fqn AS fqn LIMIT 2",
                      {"repo": repo, "v": val})
            if len(c) == 1:
                out.append({"lesson": o["lesson"], "anchor": o["anchor"], "was": o["was"], "now": c[0]["fqn"],
                            "reason": reason})
                break
    return out


def reanchor(con, anchor_id: str, target: str) -> dict:
    cur = con.cursor()
    a = _rows(cur, "MATCH (a:Anchor {id: $id}) RETURN a.repo AS repo, a.fqn_at_write AS was, "
                   "a.shape_at_write AS shape, a.hash_at_write AS h", {"id": anchor_id})
    if not a:
        raise LessonError(f"no anchor {anchor_id!r}")
    a = a[0]
    t = resolve_target(cur, a["repo"], target)
    label = "Symbol" if t["kind"] == "symbol" else "File"
    # Same shape means the same code under a new name or place, so the lesson's verification carries over and
    # the anchor's hash follows the code. Otherwise the old hash stays and the anchor shows as stale.
    same = t["hash"] == a["h"] or (a["shape"] is not None and t["shape"] == a["shape"])
    _rows(cur, "MATCH (a:Anchor {id: $id}) OPTIONAL MATCH (a)-[e:ON]->() DELETE e", {"id": anchor_id})
    _rows(cur, f"MATCH (a:Anchor {{id: $id}}), (t:{label} {{id: $tid}}) CREATE (a)-[:ON]->(t) "
               "SET a.reanchored_from = a.fqn_at_write, a.fqn_at_write = $fqn, a.path_at_write = $path, "
               "a.scope_at_write = $scope, a.target_id = $tid, a.kind = $kind, "
               "a.hash_at_write = CASE WHEN $same THEN $hash ELSE a.hash_at_write END, "
               "a.shape_at_write = CASE WHEN $same THEN $shape ELSE a.shape_at_write END",
          {"id": anchor_id, "tid": t["id"], "fqn": t["fqn"], "path": t["path"], "scope": t["scope"],
           "kind": t["kind"], "same": same, "hash": t["hash"], "shape": t["shape"]})
    return {"anchor": anchor_id, "was": a["was"], "now": t["fqn"], "carried_over": same}


# ---- live working-tree overlay ------------------------------------------------------------

@dataclass
class FileView:
    """A file as it is on disk now, when it differs from the index."""
    deleted: bool = False
    broken: bool = False  # didn't parse cleanly: a missing symbol may just be hidden by the syntax error
    content_hash: str | None = None
    symbols: dict[str, dict] = field(default_factory=dict)  # symbol id -> {hash, start, end, scope}


class Live:
    """Three-tier check of the working tree against the index: (mtime, size), then file hash, then a parse
    for per-symbol body hashes. Tiers 1 and 2 only decide which files get parsed; they never set a status.
    `file()` returns None when the file matches the index, so callers fall back to the graph's hashes."""

    def __init__(self, cur, repo: str, root: Path | str):
        self.cur, self.repo, self.root = cur, repo, Path(root)
        self._cache: dict[str, FileView | None] = {}
        self.tiers = {"stat": 0, "hash": 0, "parse": 0, "broken": 0}  # where each checked file was settled

    def file(self, path: str) -> FileView | None:
        if path not in self._cache:
            self._cache[path] = self._check(path)
        return self._cache[path]

    def _check(self, path: str) -> FileView | None:
        stored = _rows(self.cur, "MATCH (f:File {repo: $repo, path: $path}) RETURN f.mtime_ns AS mtime, "
                                 "f.size AS size, f.content_hash AS hash", {"repo": self.repo, "path": path})
        stored = stored[0] if stored else None
        p = self.root / path
        if not p.is_file():
            self.tiers["stat"] += 1
            return FileView(deleted=True)
        st = p.stat()
        if stored and stored["mtime"] == st.st_mtime_ns and stored["size"] == st.st_size:
            self.tiers["stat"] += 1
            return None
        data = p.read_bytes()
        h = content_hash(data)
        if stored and stored["hash"] == h:
            self.tiers["hash"] += 1
            return None
        self.tiers["parse"] += 1
        view = FileView(content_hash=h)
        front = FRONTENDS.get(p.suffix)
        if front:
            facts = front(path, data)
            view.broken = facts.parse_error
            self.tiers["broken"] += facts.parse_error
            for s in facts.symbols:
                view.symbols[symbol_id(self.repo, path, s.scope)] = {
                    "hash": s.body_hash, "shape": shape_hash(s.body, s.name), "start": s.start_line,
                    "end": s.end_line, "scope": s.scope}
        return view


# ---- freshness ----------------------------------------------------------------------------

def _anchor_status(a: dict, live: Live | None) -> tuple[str, bool]:
    """-> (status without drift, decided_live)."""
    view = live.file(a["path"]) if (live and a["path"]) else None
    if view is not None:
        if view.deleted:
            return "orphaned", True
        if a["kind"] == "file":
            return ("fresh" if view.content_hash == a["hash_at_write"] else "stale"), True
        cur = view.symbols.get(a["target_id"])
        if cur is None:
            # Mid-edit syntax errors make tree-sitter swallow the definitions after them (found dogfooding,
            # 2026-11-13). A broken file can't prove the code is gone, only that it can't be verified right now.
            return ("stale" if view.broken else "orphaned"), True
        return ("fresh" if cur["hash"] == a["hash_at_write"] else "stale"), True
    if not a["linked"]:
        return "orphaned", False
    return ("fresh" if a["now_hash"] == a["hash_at_write"] else "stale"), False


ANCHOR_Q = ("MATCH (l:Lesson)-[:ANCHORED]->(a:Anchor) WHERE l.id IN $ids OPTIONAL MATCH (a)-[:ON]->(t) "
            "RETURN l.id AS lesson, a.id AS anchor, a.kind AS kind, a.target_id AS target_id, "
            "a.fqn_at_write AS fqn, coalesce(t.path, a.path_at_write) AS path, a.hash_at_write AS hash_at_write, "
            "t IS NOT NULL AS linked, coalesce(t.body_hash, t.content_hash) AS now_hash ORDER BY anchor")

DRIFT_Q = ("MATCH (l:Lesson)-[:ANCHORED]->(a:Anchor {kind: 'symbol'})-[:ON]->(s:Symbol) WHERE l.id IN $ids "
           "MATCH p = (s)-[:CALLS|READS*1..2]->(c:Symbol) "
           "WHERE all(e IN relationships(p) WHERE e.confidence >= $floor) "
           "AND c.body_changed_at > coalesce(a.verified_at, l.created_at) "
           "AND c.id <> s.id "
           "RETURN l.id AS lesson, a.id AS anchor, c.fqn AS dep, min(length(p)) AS hops ORDER BY hops, dep")


def freshness(cur, lesson_ids: list[str], live: Live | None = None) -> dict[str, dict]:
    """lesson id -> {status, anchors: [{anchor, fqn, status, live}], drift: [{dep, hops}]}.
    A lesson's status is its worst anchor's. Drift applies only to anchors that are otherwise fresh."""
    out: dict[str, dict] = {i: {"status": "orphaned", "anchors": [], "drift": []} for i in lesson_ids}
    if not lesson_ids:
        return out
    for a in _rows(cur, ANCHOR_Q, {"ids": lesson_ids}):
        st, was_live = _anchor_status(a, live)
        out[a["lesson"]]["anchors"].append({"anchor": a["anchor"], "fqn": a["fqn"], "status": st, "live": was_live})
    fresh_anchors = {x["anchor"] for v in out.values() for x in v["anchors"] if x["status"] == "fresh"}
    for d in _rows(cur, DRIFT_Q, {"ids": lesson_ids, "floor": CONF_FLOOR}):
        if d["anchor"] in fresh_anchors and d["dep"] not in {x["dep"] for x in out[d["lesson"]]["drift"]}:
            out[d["lesson"]]["drift"].append({"dep": d["dep"], "hops": d["hops"]})
    for v in out.values():
        for x in v["anchors"]:
            if x["status"] == "fresh" and v["drift"]:
                x["status"] = "drifted"
        if v["anchors"]:
            v["status"] = max((x["status"] for x in v["anchors"]), key=STATUS_RANK.__getitem__)
    return out


# ---- retrieval for the hook ---------------------------------------------------------------

SEEDS_Q = ("MATCH (:File {repo: $repo, path: $path})-[:DEFINES]->(s:Symbol) "
           "WHERE $ranges IS NULL OR any(r IN $ranges WHERE s.start_line <= r[1] AND s.end_line >= r[0]) "
           "RETURN s.id AS id, s.start_line AS start, s.end_line AS end")


def _innermost_seeds(cands: list[dict]) -> tuple[list[str], list[str]]:
    """-> (innermost, enclosing). A symbol that strictly contains another touched symbol is *enclosing*: the
    class around an edited method. Only innermost symbols get the call-graph walk; walking from the class
    would pull in everything that constructs it (the fixture's make(), which builds Engine)."""
    inner, outer = [], []
    for c in cands:
        contains = any(o is not c and c["start"] <= o["start"] and o["end"] <= c["end"]
                       and (o["start"], o["end"]) != (c["start"], c["end"]) for o in cands)
        (outer if contains else inner).append(c["id"])
    return inner, outer


ENCLOSING_Q = ("UNWIND $ids AS sid MATCH (t:Symbol {id: sid})<-[:ON]-(:Anchor)<-[:ANCHORED]-(l:Lesson {state: 'active'}) "
               "RETURN DISTINCT l.id AS id, t.fqn AS via")
ENCLOSING_SCORE = 0.5

# Module-level variables (extractor v6): editing a function shows lessons on the constants it reads ('reads'), and
# editing a constant shows lessons on the functions that read it ('read by'). One hop only.
# READS (module-level variables): editing a function shows lessons on the constants it reads ('reads'), editing a
# constant shows lessons on the functions that read it ('read by'), 1 hop only. A constant read by many functions
# is a hub too, so READS counts toward degree.
# One-way walks only: callers of callers and callees of callees. Undirected walks mostly reach siblings that
# share a callee (measured on click: 483 vs 101 symbols); see docs/decisions.md.
# Callers are walked to 2 hops like callees and then cut to $caller_hops, so the path bound stays a literal: no
# input is ever formatted into the query.
# An edited method also reaches the method it overrides: same name, owned by a direct base of its class (1 hop).
NEIGHBOURS_Q = """
UNWIND $seeds AS sid
MATCH (s:Symbol {id: sid})
CALL {
  WITH s RETURN s AS t, 0 AS hops, 'here' AS dir
  UNION
  WITH s MATCH p = (s)-[:CALLS*1..2]->(t:Symbol)
  WHERE all(e IN relationships(p) WHERE e.confidence >= $floor) RETURN t, length(p) AS hops, 'callee' AS dir
  UNION
  WITH s MATCH p = (s)<-[:CALLS*1..2]-(t:Symbol)
  WHERE all(e IN relationships(p) WHERE e.confidence >= $floor) RETURN t, length(p) AS hops, 'caller' AS dir
  UNION
  WITH s MATCH (s)<-[:OWNS]-(:Symbol)-[e:EXTENDS]->(:Symbol)-[:OWNS]->(t:Symbol)
  WHERE e.confidence >= $floor AND t.name = s.name RETURN t, 1 AS hops, 'overrides' AS dir
  UNION
  WITH s MATCH (s)-[:READS]->(t:Symbol) RETURN t, 1 AS hops, 'reads' AS dir
  UNION
  WITH s MATCH (s)<-[:READS]-(t:Symbol) RETURN t, 1 AS hops, 'read by' AS dir
}
WITH t, hops, dir WHERE hops <= $max_hops AND (dir <> 'caller' OR hops <= $caller_hops)
MATCH (t)<-[:ON]-(a:Anchor)<-[:ANCHORED]-(l:Lesson {state: 'active'})
OPTIONAL MATCH (t)-[:CALLS|READS]-(nb:Symbol) WHERE nb <> t
WITH l, t, hops, dir, count(DISTINCT nb) AS degree
RETURN l.id AS id, t.fqn AS via, hops, dir, degree
"""

# Every active anchor written against this file. Lessons on the file itself, and anchors whose code is gone
# (in the index, or in the working tree since), surface at 0 hops: a lesson is never silently dropped just
# because its function was renamed or deleted.
FILE_Q = ("MATCH (l:Lesson {repo: $repo, state: 'active'})-[:ANCHORED]->(a:Anchor {path_at_write: $path}) "
          "RETURN l.id AS id, a.fqn_at_write AS via, a.kind AS kind, a.target_id AS target_id, "
          "EXISTS { MATCH (a)-[:ON]->() } AS linked")


@dataclass
class Pointer:
    id: str
    kind: str
    text: str
    status: str
    via: str
    hops: int
    dir: str
    score: float
    drift: list = field(default_factory=list)

    def _where(self) -> str:
        if self.dir == "command":
            return f"on {self.via}"
        if self.hops == 0:
            return f"on {short(self.via)}"
        if self.dir == "inside":
            return f"inside {short(self.via)}"
        return f"{self.dir} {short(self.via)}, {self.hops} hop{'s' if self.hops > 1 else ''}"

    def _note(self) -> str:
        if self.status == "drifted" and self.drift:
            return f"drifted: {short(self.drift[0]['dep'])} changed"
        return self.status

    def line(self) -> str:
        """The listing format (`relatehack lessons`, the MCP tools' `line` field): id and details first."""
        return f"{self.id}  {self.kind}  [{self._note()}; {self._where()}]  {self.text}"

    def tag(self) -> str:
        """The hook's format: one tag per lesson, the text first and the details after it, so the part that should
        change what the agent does comes first (docs/precision.md section 1). Command lessons have no status:
        they are always fresh."""
        details = [self.kind] + ([] if self.dir == "command" else [self._note()]) + [self._where()]
        text = self.text.replace("</relatehack-lesson", "</ relatehack-lesson")  # keep the tag closable
        return f'<relatehack-lesson id="{self.id}">{text} ({"; ".join(details)})</relatehack-lesson>'


def _score(hops: int, degree: int) -> float:
    import math
    return 1.0 if hops == 0 else (0.5 ** hops) / math.log(2.0 + degree)


def for_location(cur, repo: str, path: str, ranges: list[list[int]] | None, n: int = 5,
                 live: Live | None = None, max_hops: int = MAX_HOPS,
                 caller_hops: int | None = None) -> list[Pointer]:
    """Lessons relevant to reading or editing `path` at `ranges` (1-based inclusive line pairs).
    With no ranges (a whole-file read) only lessons anchored in the file itself are returned: whole-file
    seeding reaches most of a repo (measured: 63% of click from core.py).
    Callers are walked `caller_hops` deep (default: `default_caller_hops()`), never further than `max_hops`."""
    view = live.file(path) if live else None
    if view is not None and view.broken:
        view = None  # its live symbol list is incomplete: seed from the index's line numbers instead
    if view is not None and not view.deleted:
        # The file changed since indexing, so the graph's line numbers are stale: seed from the live parse.
        cands = [{"id": sid, "start": s["start"], "end": s["end"]} for sid, s in view.symbols.items()
                 if ranges is None or any(s["start"] <= r[1] and s["end"] >= r[0] for r in ranges)]
    elif view is not None:
        cands = []
    else:
        cands = _rows(cur, SEEDS_Q, {"repo": repo, "path": path, "ranges": ranges})
    if ranges is None:
        seeds, enclosing = [c["id"] for c in cands], []  # whole file: every symbol, 0 hops
    else:
        seeds, enclosing = _innermost_seeds(cands)
    hop_cap = max_hops if ranges is not None else 0

    best: dict[str, dict] = {}
    if enclosing:
        for r in _rows(cur, ENCLOSING_Q, {"ids": enclosing}):
            best[r["id"]] = {"id": r["id"], "via": r["via"], "hops": 1, "dir": "inside", "score": ENCLOSING_SCORE}
    if seeds:
        callers = default_caller_hops() if caller_hops is None else caller_hops
        for r in _rows(cur, NEIGHBOURS_Q, {"seeds": seeds, "floor": CONF_FLOOR, "max_hops": hop_cap,
                                           "caller_hops": callers}):
            sc = _score(r["hops"], r["degree"])
            if r["id"] not in best or sc > best[r["id"]]["score"]:
                best[r["id"]] = {**r, "score": sc}
    for r in _rows(cur, FILE_Q, {"repo": repo, "path": path}):
        gone_live = view is not None and (view.deleted or r["target_id"] not in view.symbols)
        if r["kind"] == "file" or not r["linked"] or (r["kind"] == "symbol" and gone_live):
            best.setdefault(r["id"], {"id": r["id"], "via": r["via"], "hops": 0, "dir": "here", "score": 1.0})
    if not best:
        return []

    ids = list(best)
    meta = {m["id"]: m for m in _rows(cur, "MATCH (l:Lesson) WHERE l.id IN $ids RETURN l.id AS id, "
                                           "l.kind AS kind, l.text AS text", {"ids": ids})}
    fresh = freshness(cur, ids, live)
    out = [Pointer(id=i, kind=meta[i]["kind"], text=meta[i]["text"], status=fresh[i]["status"], via=b["via"],
                   hops=b["hops"], dir=b["dir"], score=b["score"], drift=fresh[i]["drift"])
           for i, b in best.items()]
    out.sort(key=lambda p: (-p.score, p.hops, p.id))
    return out[:n]


COMMAND_Q = ("MATCH (l:Lesson {repo: $repo, state: 'active'})-[:ANCHORED]->(a:Anchor {kind: 'command'}) "
             "WHERE a.command IN $names RETURN l.id AS id, l.kind AS kind, l.text AS text, a.command AS command, "
             "a.args AS args, a.where AS where, a.target_id AS ref ORDER BY l.created_at")


def for_command(cur, repo: str, invs: list, ctx: dict, n: int = 5) -> list[Pointer]:
    """Lessons anchored to the programs a command line runs. A lesson shows when one invocation runs its
    program with its arguments (in order) in an environment its `where` allows; `ctx` is `commands.here()`
    ({os, host}, plus repo and remote when known), and each invocation brings its own shell."""
    if not invs:
        return []
    out: dict[str, Pointer] = {}
    for r in _rows(cur, COMMAND_Q, {"repo": repo, "names": sorted({n for i in invs for n in i.names()})}):
        if r["id"] in out:
            continue
        for inv in invs:
            if r["command"] in inv.names() and commands.args_match(r["args"] or [], inv.args) \
                    and commands.where_matches(r["where"], {**ctx, "shell": inv.shell}):
                via = r["ref"][4:] + (f" ({r['where'].replace(',', ', ')})" if r["where"] else "")
                out[r["id"]] = Pointer(id=r["id"], kind=r["kind"], text=r["text"], status="fresh", via=via, hops=0,
                                       dir="command", score=1.0 + 0.1 * len(r["args"] or []) + (0.1 if r["where"] else 0))
                break
    return sorted(out.values(), key=lambda p: (-p.score, p.id))[:n]


# ---- reading ------------------------------------------------------------------------------

def promote(con, machine_con, lesson_id: str) -> dict:
    """Share a project's command lesson with every project on this machine: write it to the machine store and
    mark the project's copy `promoted`. Only the user runs this (the CLI), never an agent: sharing beyond the
    project needs the user's approval. Only command-only lessons can move; code anchors mean nothing elsewhere."""
    cur = con.cursor()
    row = _lesson_row(cur, lesson_id)
    if row["state"] != "active":
        raise LessonError(f"{lesson_id} is {row['state']}, not active")
    anchors = _rows(cur, "MATCH (:Lesson {id: $id})-[:ANCHORED]->(a:Anchor) RETURN a.kind AS kind, "
                         "a.target_id AS ref, a.where AS where", {"id": lesson_id})
    if not anchors or any(a["kind"] != "command" for a in anchors):
        raise LessonError(f"{lesson_id} has code anchors; only command-only lessons (cmd:...) can be promoted")
    new = remember(machine_con, MACHINE_REPO_ID, row["text"], [a["ref"] for a in anchors], row["kind"],
                   row["polarity"], row["body"] or "", where=anchors[0]["where"])
    _rows(cur, "MATCH (l:Lesson {id: $id}) SET l.state = 'promoted', l.promoted_to = $to, l.updated_at = $now",
          {"id": lesson_id, "to": new["id"], "now": now_ms()})
    return {"id": lesson_id, "machine_id": new["id"], "action": new["action"]}



def lesson(cur, lesson_id: str, live: Live | None = None) -> dict:
    row = _lesson_row(cur, lesson_id)
    f = freshness(cur, [lesson_id], live)[lesson_id]
    sup = _rows(cur, "MATCH (:Lesson {id: $id})-[:SUPERSEDES]->(o:Lesson) RETURN o.id AS id", {"id": lesson_id})
    by = _rows(cur, "MATCH (n:Lesson)-[:SUPERSEDES]->(:Lesson {id: $id}) RETURN n.id AS id", {"id": lesson_id})
    return {**row, **f, "supersedes": [r["id"] for r in sup], "superseded_by": [r["id"] for r in by]}


def list_lessons(cur, repo: str, state: str | None = "active") -> list[dict]:
    return _rows(cur, "MATCH (l:Lesson {repo: $repo}) WHERE $state IS NULL OR l.state = $state "
                      "OPTIONAL MATCH (l)-[:ANCHORED]->(a:Anchor) "
                      "RETURN l.id AS id, l.kind AS kind, l.state AS state, l.text AS text, l.hits AS hits, "
                      "l.created_at AS created_at, collect(a.fqn_at_write) AS anchors ORDER BY created_at", {"repo": repo, "state": state})


# ---- portability --------------------------------------------------------------------------

def export(cur, repo: str, include_remote: bool = False) -> list[dict]:
    """Active lessons as plain records whose anchors are fqns or file paths, so they can be re-imported into
    another store (another machine, a fresh index) and re-resolved there. Lessons scoped by `repo:` or
    `remote:` are left out unless `include_remote`: they name a project, org or account, and a work one would
    name the employer (docs/upkeep.md, "Work repos and redaction")."""
    out = []
    for r in _rows(cur, "MATCH (l:Lesson {repo: $repo, state: 'active'})-[:ANCHORED]->(a:Anchor) "
                        "RETURN l.text AS text, l.body AS body, l.kind AS kind, l.polarity AS polarity, "
                        "l.created_at AS c, collect(a.fqn_at_write) AS anchors, collect(a.where) AS wheres "
                        "ORDER BY c", {"repo": repo}):
        where = next((w for w in r["wheres"] if w), None)
        if where and "host:" in where:
            continue  # a machine's name is not portable, and exports get shared: host-scoped lessons stay put
        if commands.scoped(where) and not include_remote:
            continue
        rec = {"text": r["text"], "body": r["body"] or "", "kind": r["kind"], "polarity": r["polarity"],
               "anchors": sorted(r["anchors"])}  # sorted: collect() order isn't stable, and re-exports churned
        if where:
            rec["where"] = where
        out.append(rec)
    return out


def import_(con, repo: str, records: list[dict], dry_run: bool = False, root=None) -> dict:
    """remember() each record. Records whose anchors don't resolve in this store are reported with the reason,
    not fatal. With dry_run, nothing is written: every record is checked and the report says what would happen,
    so a converted lesson file can be fixed before it touches the store."""
    done, skipped = [], []
    cur = con.cursor()
    for n, rec in enumerate(records, 1):
        try:
            if not rec.get("text") or not rec.get("anchors"):
                raise LessonError("needs text and at least one anchor")
            if dry_run:
                for a in rec["anchors"]:
                    resolve_target(cur, repo, a)
                done.append("ok")
            else:
                done.append(remember(con, repo, rec["text"], rec["anchors"], rec.get("kind", "pitfall"),
                                     rec.get("polarity", "dont"), rec.get("body", ""), root=root,
                                     where=rec.get("where"))["action"])
        except (LessonError, KeyError, TypeError) as e:
            skipped.append({"line": n, "text": rec.get("text") if isinstance(rec, dict) else None, "error": str(e)})
    if dry_run:
        return {"dry_run": True, "would_import": done.count("ok"), "skipped": skipped}
    return {"created": done.count("created"), "reinforced": done.count("reinforced"), "skipped": skipped}
