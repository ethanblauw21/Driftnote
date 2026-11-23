"""MCP server over one store: fixed-Cypher template tools that return rows and citations only.

No tool takes Cypher, writes to the store, or summarises. Every row carries `path:start-end` so
an agent can open the code itself. stdout belongs to the protocol; nothing here prints.

The store is opened per call and closed again, never held: Relate locks a store per process, and a
long-lived reader would block every lesson write and re-index while the agent runs (see env.py).
"""

import argparse
import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import embed, env, search
from .hashing import content_hash

CACHE = Path(__file__).resolve().parents[2] / ".cache" / "repos"
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
MAX_DEPTH = 3
MAX_ROWS = 200

SCHEMA_CARD = """Nodes (all code nodes also carry :Code {id, repo}):
  Repo {id, url, head_sha}  Snapshot {id, commit, extractor_version}
  File {path, lang, content_hash}
  Symbol {fqn = path::scope, scope, name, kind: function|method|class|interface|type|enum|variable, start_line, end_line, doc, body_hash}
    (kind variable = a module-level constant or variable; never returned by find_symbol)
  External {specifier, name}  (a library or builtin)   Unresolved {name}  (a call whose target is not provable)
Relationships:
  (File)-[:DEFINES]->(Symbol)   (Symbol)-[:OWNS]->(Symbol)   (Repo)-[:CONTAINS]->(File)
  (Symbol|File)-[:CALLS {resolved, confidence, via, file, line}]->(Symbol|External|Unresolved)
  (File)-[:IMPORTS {file, line}]->(File|External)   (Symbol)-[:EXTENDS|IMPLEMENTS]->(Symbol|External|Unresolved)
  (Symbol)-[:READS {file, line}]->(Symbol {kind: variable})   a function reading a module-level variable
Calls are resolved only when one target is provable (confidence 0.9-1.0); a bare-name guess is 0.5 and resolved=false.
x.foo() resolves through an annotated x, or one bound once to a constructor (via typed | ctor); an untyped
receiver stays Unresolved by design."""


class Server:
    def __init__(self, store: str, embedder: str = "jina", roots: dict[str, Path] | None = None):
        self.store = store
        self.embedder_name = embedder
        self._embedder = None
        self.roots = roots or {}

    @property
    def embedder(self):
        if self._embedder is None:
            self._embedder = embed.load(self.embedder_name)
        return self._embedder

    def rows(self, q: str, p: dict | None = None) -> list[dict]:
        try:
            with env.store(self.store) as con:
                cur = con.cursor()
                cur.execute(q, p or {})
                return cur.fetchall()
        except env.StoreUnavailable as e:
            raise ToolError(str(e)) from e

    def resolve(self, ref: str, repo: str | None) -> dict:
        """A symbol id, an fqn (path::scope), or a scope/name that matches exactly one symbol."""
        ref = ref.strip()
        if not ref:
            raise ToolError("symbol is empty")
        found = self.rows(
            "MATCH (s:Symbol) WHERE ($repo IS NULL OR s.repo = $repo) "
            "AND (s.id = $ref OR s.fqn = $ref OR s.scope = $ref OR s.name = $ref) "
            "RETURN s.id AS id, s.fqn AS fqn, s.repo AS repo, s.kind AS kind, s.path AS path, "
            "s.start_line AS start_line, s.end_line AS end_line, s.doc AS doc ORDER BY fqn LIMIT 11",
            {"ref": ref, "repo": repo})
        exact = [r for r in found if ref in (r["id"], r["fqn"])]
        if exact:
            return exact[0]
        if len(found) == 1:
            return found[0]
        if not found:
            raise ToolError(f"no symbol matches {ref!r}; try find_symbol")
        raise ToolError(f"{ref!r} matches {len(found)}+ symbols; pass one fqn: " + ", ".join(r["fqn"] for r in found[:10]))

    def walk(self, start: dict, direction: str, depth: int, min_confidence: float) -> list[dict]:
        if not 1 <= depth <= MAX_DEPTH:
            raise ToolError(f"depth must be 1..{MAX_DEPTH}")
        if not 0.0 <= min_confidence <= 1.0:
            raise ToolError("min_confidence must be 0..1")
        pattern = "(n:Code)-[es:CALLS*1..{d}]->(s)" if direction == "in" else "(s)-[es:CALLS*1..{d}]->(n:Code)"
        return self.rows(
            f"MATCH (s:Symbol {{id: $id}}) MATCH p = {pattern.format(d=depth)} "
            "WHERE all(e IN es WHERE e.confidence >= $floor) AND n.id <> s.id "
            "WITH n, min(length(p)) AS hops, head(collect(last(es))) AS e "
            "RETURN n.id AS id, coalesce(n.fqn, n.path, n.specifier + '#' + n.name, n.name) AS target, "
            "labels(n) AS labels, n.path AS path, n.start_line AS start_line, n.end_line AS end_line, hops, "
            "e.confidence AS confidence, e.via AS via, e.file AS call_file, e.line AS call_line "
            f"ORDER BY hops, target LIMIT {MAX_ROWS}",
            {"id": start["id"], "floor": min_confidence})


def _cite(r: dict) -> str | None:
    return f"{r['path']}:{r['start_line']}-{r['end_line']}" if r.get("start_line") else r.get("path")


def _shape(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        kind = next((lb for lb in r.pop("labels", []) if lb != "Code"), None)
        out.append({k: v for k, v in {**r, "label": kind, "cite": _cite(r)}.items()
                    if v is not None and k not in ("path", "start_line", "end_line")})
    return out


def build(srv: Server) -> FastMCP:
    mcp = FastMCP("relatehack")

    @mcp.tool(annotations=READ, description="Rank symbols for a natural-language or identifier query. "
              "Returns fqn, kind and path:lines; arm is vector (default, best measured)|lexical|fused|graph.")
    def find_symbol(query: str, repo: str | None = None, k: int = 10, arm: str = "vector") -> dict:
        if not query.strip():
            raise ToolError("query is empty")
        if not 1 <= k <= 50:
            raise ToolError("k must be 1..50")
        if arm not in search.ARMS:
            raise ToolError(f"arm must be one of {search.ARMS}")
        emb = None if arm == "lexical" else srv.embedder
        try:
            with env.store(srv.store) as con:
                hits = search.search(con.cursor(), query, embedder=emb, repo=repo, k=k, arm=arm)
        except env.StoreUnavailable as e:
            raise ToolError(str(e)) from e
        return {"hits": [{"fqn": h.fqn, "kind": h.kind, "cite": h.cite(), "via": h.via} for h in hits]}

    @mcp.tool(annotations=READ, description="One symbol's fqn, kind, location, doc and edge counts. "
              "symbol is an fqn (path::scope), a symbol id, or a name that is unique.")
    def symbol(symbol: str, repo: str | None = None) -> dict:
        s = srv.resolve(symbol, repo)
        c = srv.rows("MATCH (s:Symbol {id: $id}) "
                     "OPTIONAL MATCH (s)-[o:CALLS]->() WITH s, count(o) AS calls_out "
                     "OPTIONAL MATCH ()-[i:CALLS]->(s) WITH s, calls_out, count(i) AS calls_in "
                     "OPTIONAL MATCH (p:Symbol)-[:OWNS]->(s) "
                     "RETURN calls_out, calls_in, p.fqn AS parent", {"id": s["id"]})[0]
        return {**{k: s[k] for k in ("fqn", "repo", "kind", "doc", "id")}, "cite": _cite(s), **c}

    @mcp.tool(annotations=READ, description="Who calls this symbol, up to depth hops (1-3) back, "
              "over CALLS edges with confidence >= min_confidence.")
    def callers(symbol: str, repo: str | None = None, depth: int = 1, min_confidence: float = 0.5) -> dict:
        s = srv.resolve(symbol, repo)
        return {"symbol": s["fqn"], "callers": _shape(srv.walk(s, "in", depth, min_confidence))}

    @mcp.tool(annotations=READ, description="What this symbol calls, up to depth hops (1-3): in-repo "
              "symbols, Externals (libraries/builtins) and Unresolved names (depth 1, min_confidence 0).")
    def callees(symbol: str, repo: str | None = None, depth: int = 1, min_confidence: float = 0.0) -> dict:
        s = srv.resolve(symbol, repo)
        return {"symbol": s["fqn"], "callees": _shape(srv.walk(s, "out", depth, min_confidence))}

    @mcp.tool(annotations=READ, description="What a change could break: transitive callers of the "
              "symbol (depth 1-3, confidence >= 0.5) plus files that import its file.")
    def blast_radius(symbol: str, repo: str | None = None, depth: int = 2) -> dict:
        s = srv.resolve(symbol, repo)
        callers_ = _shape(srv.walk(s, "in", depth, 0.5))
        importers = srv.rows("MATCH (f:File {path: $path, repo: $repo})<-[:IMPORTS]-(g:File) "
                             f"RETURN DISTINCT g.path AS path ORDER BY path LIMIT {MAX_ROWS}",
                             {"path": s["path"], "repo": s["repo"]})
        files = sorted({c["cite"].split(":")[0] for c in callers_ if c.get("cite")} | {r["path"] for r in importers})
        return {"symbol": s["fqn"], "callers": callers_, "importing_files": [r["path"] for r in importers],
                "files": files}

    @mcp.tool(annotations=READ, description="The symbol's source lines from the indexed checkout. "
              "stale=true means the file changed since indexing.")
    def source(symbol: str, repo: str | None = None) -> dict:
        s = srv.resolve(symbol, repo)
        root = srv.roots.get(s["repo"], CACHE / s["repo"])
        f = root / s["path"]
        if not f.is_file():
            raise ToolError(f"no checkout for {s['repo']} at {root}; start the server with --root {s['repo']}=PATH")
        data = f.read_bytes()
        want = srv.rows("MATCH (f:File {path: $p, repo: $r}) RETURN f.content_hash AS h", {"p": s["path"], "r": s["repo"]})
        lines = data.decode("utf-8", "replace").splitlines()[s["start_line"] - 1:s["end_line"]]
        return {"fqn": s["fqn"], "cite": _cite(s), "stale": bool(want) and want[0]["h"] != content_hash(data),
                "text": "\n".join(lines)}

    @mcp.tool(annotations=READ, description="The store's node and relationship schema, and counts per repo.")
    def schema() -> dict:
        repos = srv.rows("MATCH (r:Repo) OPTIONAL MATCH (s:Symbol {repo: r.id}) "
                         "RETURN r.id AS repo, r.head_sha AS commit, count(s) AS symbols ORDER BY repo")
        return {"schema": SCHEMA_CARD, "repos": repos}

    return mcp


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="relatehack-mcp", description="Read-only MCP server over a relatehack store (stdio).")
    # Each flag also reads an env var, for MCP clients (and MCP Inspector, which takes --flags as its own).
    ap.add_argument("--store", default=os.environ.get("RELATEHACK_STORE"), help="env RELATEHACK_STORE")
    ap.add_argument("--embedder", default=os.environ.get("RELATEHACK_EMBEDDER", "jina"),
                    help="must match the store's vectors: jina, or hash[:dim] for tests (env RELATEHACK_EMBEDDER)")
    ap.add_argument("--root", action="append", metavar="REPO=PATH",
                    help="checkout to read source from, default .cache/repos/REPO "
                         "(env RELATEHACK_ROOTS, REPO=PATH entries separated by ';')")
    args = ap.parse_args(argv)
    if not args.store:
        ap.error("--store or RELATEHACK_STORE is required")
    roots = {}
    for spec in args.root or [s for s in os.environ.get("RELATEHACK_ROOTS", "").split(";") if s]:
        name, sep, path = spec.partition("=")
        if not sep:
            ap.error(f"--root wants REPO=PATH, got {spec!r}")
        roots[name] = Path(path)
    build(Server(args.store, args.embedder, roots)).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
