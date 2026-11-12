"""Checks run after every load. Each returns a list of failure strings; empty means pass."""

from ..extract import Extraction
from . import schema


def _one(cur, query: str, params: dict | None = None):
    cur.execute(query, params or {})
    row = cur.fetchall()[0]
    return next(iter(row.values()))


def counts(cur, repo: str) -> dict[str, int]:
    c = {}
    for label in ("File", "Symbol", "Unresolved"):
        c[label] = _one(cur, f"MATCH (n:{label} {{repo: $repo}}) RETURN count(n) AS n", {"repo": repo})
    c["External"] = _one(cur, "MATCH (:Code {repo: $repo})-->(n:External) RETURN count(DISTINCT n) AS n", {"repo": repo})
    c["CONTAINS"] = _one(cur, "MATCH (:Repo {id: $repo})-[e:CONTAINS]->() RETURN count(e) AS n", {"repo": repo})
    for rel in schema.CODE_RELS:
        c[rel] = _one(cur, f"MATCH (:Code {{repo: $repo}})-[e:{rel}]->() RETURN count(e) AS n", {"repo": repo})
    return c


def check(con, ex: Extraction) -> list[str]:
    cur = con.cursor()
    repo = ex.repo["id"]
    fails = []
    got, want = counts(cur, repo), ex.counts()
    for k, v in want.items():
        if got.get(k) != v:
            fails.append(f"count {k}: store {got.get(k)} != extraction {v}")
    dup = _one(cur, "MATCH (n:Code) WITH n.id AS id, count(*) AS c WHERE c > 1 RETURN count(id) AS n")
    if dup:
        fails.append(f"{dup} duplicate Code ids")
    orphans = _one(cur, "MATCH (s:Symbol {repo: $repo}) WHERE count { (:File)-[:DEFINES]->(s) } <> 1 "
                        "RETURN count(s) AS n", {"repo": repo})
    if orphans:
        fails.append(f"{orphans} symbols without exactly one defining file")
    bad = _one(cur, "MATCH (:Code {repo: $repo})-[e:CALLS|EXTENDS|IMPLEMENTS]->(t) "
                    "WHERE (e.resolved AND t:Unresolved) OR (NOT e.resolved AND e.confidence = 0.0 AND NOT t:Unresolved) "
                    "RETURN count(e) AS n", {"repo": repo})
    if bad:
        fails.append(f"{bad} reference edges whose target label contradicts their resolved flag")
    missing_snap = _one(cur, "MATCH (s:Snapshot {id: $id})-[:OF]->(:Repo {id: $repo}) RETURN count(s) AS n",
                        {"id": ex.snapshot["id"], "repo": repo})
    if missing_snap != 1:
        fails.append("snapshot node missing or not linked to its repo")
    return fails
