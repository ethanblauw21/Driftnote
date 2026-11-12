"""relatehack command line."""

import argparse
import json
import subprocess
import sys
import tomllib
from pathlib import Path

from . import embed, env, evalcode, search
from .extract import _no_window, extract_repo
from .store import invariants
from .store.ingest import ingest

ROOT = Path(__file__).resolve().parents[2]
REPOS_TOML = ROOT / "benchmarks" / "repos.toml"
CACHE = ROOT / ".cache" / "repos"


def _pinned() -> dict:
    return tomllib.loads(REPOS_TOML.read_text(encoding="utf-8"))


def cmd_fetch(args) -> int:
    pins = _pinned()
    for name in args.names or list(pins):
        pin = pins[name]
        dest = CACHE / name
        run = lambda *a: subprocess.run(["git", *a], check=True, stdin=subprocess.DEVNULL, **_no_window())
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            run("clone", "--quiet", "--filter=blob:none", "--no-checkout", pin["url"], str(dest))
        run("-C", str(dest), "-c", "advice.detachedHead=false", "checkout", "--quiet", pin["commit"])
        print(f"{name}: {pin['commit'][:12]} -> {dest}")
    return 0


def cmd_index(args) -> int:
    pins = _pinned()
    if args.pinned:
        pin = pins[args.pinned]
        root, repo, url, include = CACHE / args.pinned, args.pinned, pin["url"], pin.get("include")
    else:
        root, repo, url, include = Path(args.path), args.repo or Path(args.path).resolve().name, "", args.include
    ex = extract_repo(root, repo, url=url, include=include)
    con = env.connect(args.store)
    stats = ingest(con, ex)
    fails = invariants.check(con, ex)
    if args.embedder != "none":
        e = embed.load(args.embedder)
        stats["embed"] = embed.embed_repo(con, e, repo, ex.bodies)
        fails += embed.check_vectors(con.cursor(), repo, e.dim)
    out = {"repo": repo, "snapshot": ex.snapshot["id"], "counts": ex.counts(), **stats, "invariants": fails or "ok"}
    print(json.dumps(out, indent=2))
    return 1 if fails else 0


def cmd_search(args) -> int:
    con = env.connect(args.store, read_only=True)
    e = None if args.arm == "lexical" else embed.load(args.embedder)
    for i, h in enumerate(search.search(con.cursor(), args.query, embedder=e, repo=args.repo, k=args.k, arm=args.arm), 1):
        print(f"{i:>2}. {h.fqn}  [{h.kind}]  {h.cite()}  via={h.via}")
    return 0


def cmd_eval(args) -> int:
    pins = _pinned()
    repos = args.repos or [n for n, p in pins.items() if not p.get("heldout")]
    held = [r for r in repos if pins.get(r, {}).get("heldout")]
    if held and not args.heldout:
        print(f"refusing held-out repos {held} without --heldout (they are for final numbers only)", file=sys.stderr)
        return 2
    con = env.connect(args.store, read_only=True)
    result = evalcode.run(con.cursor(), repos, embed.load(args.embedder, args.query_prefix))
    print(evalcode.render(result))
    if args.save:
        print(f"saved {evalcode.save(result, args.save)}")
    return 0


def cmd_stats(args) -> int:
    con = env.connect(args.store, read_only=True)
    cur = con.cursor()
    cur.execute("MATCH (r:Repo) RETURN r.id AS repo ORDER BY repo")
    for row in cur.fetchall():
        print(json.dumps({"repo": row["repo"], **invariants.counts(cur, row["repo"])}))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="relatehack")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="clone pinned public repos into .cache/repos")
    f.add_argument("names", nargs="*")
    f.set_defaults(fn=cmd_fetch)
    i = sub.add_parser("index", help="extract a repo and load it into a store")
    i.add_argument("path", nargs="?")
    i.add_argument("--pinned", help="name from benchmarks/repos.toml")
    i.add_argument("--repo", help="repo id (default: folder name)")
    i.add_argument("--include", nargs="*", help="path prefixes to index")
    i.add_argument("--store", required=True, help="Relate store, e.g. graph.rl")
    i.add_argument("--embedder", default="jina", help="jina (default) | hash[:dim] (tests) | none")
    i.set_defaults(fn=cmd_index)
    q = sub.add_parser("search", help="search symbols")
    q.add_argument("query")
    q.add_argument("--store", required=True)
    q.add_argument("--repo")
    q.add_argument("-k", type=int, default=10)
    q.add_argument("--arm", choices=search.ARMS, default="vector")
    q.add_argument("--embedder", default="jina")
    q.set_defaults(fn=cmd_search)
    v = sub.add_parser("eval", help="code-retrieval eval (MRR@10, 4 arms) on gold queries")
    v.add_argument("repos", nargs="*", help="default: every non-held-out pinned repo")
    v.add_argument("--store", required=True)
    v.add_argument("--embedder", default="jina")
    v.add_argument("--query-prefix", default="", help="instruction prepended to queries (A/B)")
    v.add_argument("--heldout", action="store_true", help="allow held-out repos")
    v.add_argument("--save", help="write benchmarks/results/<name>.json and .md")
    v.set_defaults(fn=cmd_eval)
    s = sub.add_parser("stats", help="counts per repo in a store")
    s.add_argument("--store", required=True)
    s.set_defaults(fn=cmd_stats)
    args = p.parse_args(argv)
    if args.cmd == "index" and not (args.path or args.pinned):
        p.error("index needs a path or --pinned")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
