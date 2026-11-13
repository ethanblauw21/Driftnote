"""Symbol search: a vector arm, a lexical arm, RRF fusion, and an optional graph arm.

Arms never blend scores. Each produces a ranked list and RRF combines ranks only, so a
graph neighbour can't be sunk by a hop-decay factor next to a cosine score (the indexer's
graph expansion was a silent no-op for exactly that reason).
"""

import re
from dataclasses import dataclass, field

from .embed import VECTOR_INDEX, Embedder, check_config
from .hashing import name_tokens

RRF_K = 60
ARMS = ("vector", "lexical", "fused", "graph")
_LUCENE = re.compile(r'[+\-&|!(){}\[\]^"~*?:\\/]')
# Relate's analyzer keeps stopwords (measured: "what does" matches docs), and gold queries are questions.
STOPWORDS = frozenset("""a about after all also an and any are as at be been before being but by can could did do does
doing during each for from had has have how if in into is it its itself just may might more most must no not of on once
only or other our out over own same should so some such than that the their them then there these they this those
through to too under until up very was way we were what when where which while who whom why will with would you your
get gets got happen happens happened actually given""".split())


@dataclass
class Hit:
    id: str
    fqn: str
    kind: str
    path: str
    start_line: int
    end_line: int
    score: float = 0.0
    via: dict = field(default_factory=dict)  # arm -> 1-based rank in that arm

    def cite(self) -> str:
        return f"{self.path}:{self.start_line}-{self.end_line}"


_RETURN = ("node.id AS id, node.fqn AS fqn, node.kind AS kind, node.path AS path, "
           "node.start_line AS start_line, node.end_line AS end_line")


def _rows(cur, q: str, p: dict) -> list[dict]:
    cur.execute(q, p)
    return cur.fetchall()


def vector(cur, embedder: Embedder, query: str, repo: str | None, k: int) -> list[Hit]:
    check_config(cur, embedder.model_id, embedder.dim)
    # WHERE after YIELD filters after the top-k cut, so over-fetch when a repo filter applies.
    fetch = k if repo is None else k * 20
    rows = _rows(cur, f"CALL db.index.vector.queryNodes('{VECTOR_INDEX}', $n, $v) YIELD node, score "
                      # module-level variables are symbols for lessons, not search results (retrieval is frozen)
                      f"WHERE ($repo IS NULL OR node.repo = $repo) AND node.kind <> 'variable' "
                      f"RETURN {_RETURN}, score LIMIT $k",
                 {"n": fetch, "v": embedder.embed_query(query), "repo": repo, "k": k})
    return [Hit(**r) for r in rows]


def lexical_query(text: str) -> str:
    """Split identifiers the same way the index's name_tokens were split; escape the rest."""
    words = []
    for w in _LUCENE.sub(" ", text).split():
        if w.lower().strip("`'.,;") not in STOPWORDS:  # whole words only: keep the "by" of sizeBy
            words.extend(name_tokens(w).split() or [w.lower()])
    return " ".join(dict.fromkeys(w for w in words if len(w) > 1))


def lexical(cur, query: str, repo: str | None, k: int) -> list[Hit]:
    q = lexical_query(query)
    if not q:
        return []
    rows = _rows(cur, "CALL db.index.fulltext.queryNodes('symbol_lexical', $q) YIELD node, score "
                      # module-level variables are symbols for lessons, not search results (retrieval is frozen)
                      f"WHERE ($repo IS NULL OR node.repo = $repo) AND node.kind <> 'variable' "
                      f"RETURN {_RETURN}, score LIMIT $k",
                 {"q": q, "repo": repo, "k": k})
    return [Hit(**r) for r in rows]


def rrf(lists: dict[str, list[Hit]], k: int) -> list[Hit]:
    merged: dict[str, Hit] = {}
    for arm, hits in lists.items():
        for rank, h in enumerate(hits, 1):
            m = merged.setdefault(h.id, Hit(h.id, h.fqn, h.kind, h.path, h.start_line, h.end_line))
            m.score += 1.0 / (RRF_K + rank)
            m.via[arm] = rank
    return sorted(merged.values(), key=lambda h: (-h.score, h.fqn))[:k]


def neighbours(cur, seeds: list[str], floor: float = 0.5, limit: int = 50) -> list[Hit]:
    """One typed, directed hop out of each seed (what it calls), then into it (who calls it),
    over resolved in-repo CALLS at or above the confidence floor. Seed order is kept."""
    rows = _rows(cur, f"""
        UNWIND range(0, size($seeds) - 1) AS i
        MATCH (s:Symbol {{id: $seeds[i]}})
        CALL (s) {{
            MATCH (s)-[e:CALLS]->(node:Symbol) WHERE e.confidence >= $floor RETURN node, 0 AS dir
            UNION
            MATCH (node:Symbol)-[e:CALLS]->(s) WHERE e.confidence >= $floor RETURN node, 1 AS dir
        }}
        WITH i, dir, node WHERE NOT node.id IN $seeds
        RETURN DISTINCT {_RETURN}, i, dir ORDER BY i, dir, fqn LIMIT $limit""",
                 {"seeds": seeds, "floor": floor, "limit": limit})
    seen, out = set(), []
    for r in rows:
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append(Hit(**{k: r[k] for k in ("id", "fqn", "kind", "path", "start_line", "end_line")}))
    return out


def search(cur, query: str, *, embedder: Embedder | None, repo: str | None = None, k: int = 10,
           arm: str = "vector", pool: int = 50, seeds: int = 5) -> list[Hit]:
    if arm not in ARMS:
        raise ValueError(f"arm must be one of {ARMS}")
    if arm == "lexical" or embedder is None:
        return _ranked(lexical(cur, query, repo, k), "lexical")
    if arm == "vector":
        return _ranked(vector(cur, embedder, query, repo, k), "vector")
    lists = {"vector": vector(cur, embedder, query, repo, pool), "lexical": lexical(cur, query, repo, pool)}
    fused = rrf(lists, pool)
    if arm == "fused":
        return fused[:k]
    # Measured on dev (2026-11-12): this arm loses to vector alone (MRR 0.361 vs 0.596), and limiting
    # neighbours to the fused pool changed nothing (0.360). Kept as an eval arm, not the default.
    lists["graph"] = neighbours(cur, [h.id for h in fused[:seeds]])
    return rrf(lists, k)


def _ranked(hits: list[Hit], arm: str) -> list[Hit]:
    for i, h in enumerate(hits, 1):
        h.via = {arm: i}
    return hits
