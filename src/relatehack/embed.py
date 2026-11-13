"""Symbol embeddings: one interface, one real model, one deterministic fake for tests.

One vector per symbol, built from the symbol's own source plus its own doc comment (no file
header). The store records which model and dimension wrote its vectors in a single
(:EmbedConfig) node, and refuses to mix: a different model or dimension is an error, not a
silent re-index. Relate checks vector dimensions only at query time, so this module checks
them on write.
"""

import hashlib
import os
import time
from pathlib import Path
from typing import Protocol, Sequence

import numpy as np

from .store.ingest import BATCH

DEFAULT_MODEL = "jinaai/jina-embeddings-v2-base-code"
VECTOR_INDEX = "symbol_vector"
MAX_TOKENS = 512
CACHE = Path(__file__).resolve().parents[2] / ".cache" / "models"


class Embedder(Protocol):
    model_id: str
    dim: int

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class JinaCode:
    """jina-embeddings-v2-base-code through fastembed (ONNX, CPU). 768-dim, unit-normalised."""

    dim = 768

    def __init__(self, model_id: str = DEFAULT_MODEL, query_prefix: str = ""):
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        from fastembed import TextEmbedding

        self.model_id = model_id
        self.query_prefix = query_prefix
        self._m = TextEmbedding(model_id, cache_dir=str(CACHE))
        # fastembed ignores max_length for this model; uncapped, one long symbol asks ONNX for ~64 GB.
        self._m.model.tokenizer.enable_truncation(max_length=MAX_TOKENS)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))  # less padding per batch
        out: list[list[float] | None] = [None] * len(texts)
        for i, v in zip(order, self._m.embed([texts[i] for i in order], batch_size=16)):
            out[i] = v.astype(np.float32).tolist()
        return out  # type: ignore[return-value]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._m.query_embed([self.query_prefix + text]))).astype(np.float32).tolist()


class HashEmbedder:
    """Deterministic bag-of-tokens vectors. For tests only; it has no idea what code means."""

    def __init__(self, dim: int = 32):
        self.dim = dim
        self.model_id = f"test/hash-{dim}"

    def _vec(self, text: str) -> list[float]:
        v = np.zeros(self.dim, dtype=np.float32)
        for tok in text.lower().replace(".", " ").replace("(", " ").split():
            v[int(hashlib.md5(tok.encode()).hexdigest(), 16) % self.dim] += 1.0
        n = np.linalg.norm(v)
        return (v / n if n else v).tolist()

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def document_text(doc: str, body: str) -> str:
    """Doc comment inside the symbol's chunk (a measured win in the indexer); Python docstrings
    are already in the body, TS JSDoc sits above it."""
    return f"{doc}\n{body}" if doc and doc not in body else body


class EmbedMismatch(RuntimeError):
    pass


def _rows(cur, q: str, p: dict | None = None) -> list[dict]:
    cur.execute(q, p or {})
    return cur.fetchall() if cur.description else []


def check_config(cur, model_id: str, dim: int) -> None:
    rows = _rows(cur, "MATCH (c:EmbedConfig {id: 'default'}) RETURN c.model AS model, c.dim AS dim")
    if rows and (rows[0]["model"], rows[0]["dim"]) != (model_id, dim):
        raise EmbedMismatch(f"store vectors are {rows[0]['model']} dim {rows[0]['dim']}; "
                            f"refusing to mix with {model_id} dim {dim}")


def ensure_config(con, model_id: str, dim: int) -> None:
    cur = con.cursor()
    check_config(cur, model_id, dim)
    cur.execute("MERGE (c:EmbedConfig {id: 'default'}) SET c.model = $m, c.dim = $d", {"m": model_id, "d": dim})
    cur.execute(f"CREATE VECTOR INDEX {VECTOR_INDEX} IF NOT EXISTS FOR (s:Symbol) ON (s.embedding) "
                f"OPTIONS {{indexConfig: {{`vector.dimensions`: {dim}, `vector.similarity_function`: 'cosine'}}}}")
    con.commit()


def embed_repo(con, embedder: Embedder, repo: str, bodies: dict[str, str]) -> dict:
    """Embed the repo's symbols whose (model, body_hash) changed since their last vector.
    `bodies` maps symbol id -> normalized source, from the same extraction that was ingested."""
    t0 = time.perf_counter()
    ensure_config(con, embedder.model_id, embedder.dim)
    cur = con.cursor()
    todo = _rows(cur, "MATCH (s:Symbol {repo: $repo}) "
                      "WHERE s.embedding IS NULL OR s.embed_key IS NULL OR s.embed_key <> $m + ':' + s.body_hash "
                      "RETURN s.id AS id, s.doc AS doc, s.body_hash AS h", {"repo": repo, "m": embedder.model_id})
    todo = [r for r in todo if r["id"] in bodies]
    vecs = embedder.embed_documents([document_text(r["doc"] or "", bodies[r["id"]]) for r in todo])
    for v in vecs:
        if len(v) != embedder.dim:
            raise EmbedMismatch(f"embedder returned dim {len(v)}, declared {embedder.dim}")
    rows = [{"id": r["id"], "v": v, "k": f"{embedder.model_id}:{r['h']}"} for r, v in zip(todo, vecs)]
    for i in range(0, len(rows), BATCH):
        cur.execute("UNWIND $rows AS r MATCH (s:Symbol {id: r.id}) "
                    "SET s.embedding = r.v, s.embed_key = r.k, s.embed_model = $m, s.embed_dim = $d",
                    {"rows": rows[i:i + BATCH], "m": embedder.model_id, "d": embedder.dim})
    con.commit()
    return {"embedded": len(rows), "seconds": round(time.perf_counter() - t0, 1)}


def check_vectors(cur, repo: str, dim: int) -> list[str]:
    """Every symbol except module-level variables (never embedded) has exactly one vector of the store's dim."""
    r = _rows(cur, "MATCH (s:Symbol {repo: $repo}) WHERE s.kind <> 'variable' RETURN count(s) AS n, "
                   "sum(CASE WHEN s.embedding IS NOT NULL AND size(s.embedding) = $d THEN 1 ELSE 0 END) AS ok",
              {"repo": repo, "d": dim})[0]
    return [] if r["n"] == r["ok"] else [f"{r['n'] - r['ok']} of {r['n']} symbols lack a dim-{dim} vector"]


def load(name: str = "jina", query_prefix: str = "") -> Embedder:
    """'jina' (default, real model) or 'hash' / 'hash:<dim>' (tests). RELATEHACK_EMBEDDER overrides the default."""
    name = os.environ.get("RELATEHACK_EMBEDDER", name) if name == "jina" else name
    if name.startswith("hash"):
        return HashEmbedder(int(name.split(":")[1]) if ":" in name else 32)
    return JinaCode(query_prefix=query_prefix)
