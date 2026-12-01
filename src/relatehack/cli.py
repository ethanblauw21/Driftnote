"""relatehack command line."""

import argparse
import json
import subprocess
import sys
import tomllib
from pathlib import Path

from . import embed, env, evalcode, lessons as L, search
from .extract import _no_window, extract_repo
from .store import invariants
from .store.ingest import BrokenAnchoredFiles, ingest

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
    try:
        stats = ingest(con, ex, force=args.force)
    except BrokenAnchoredFiles as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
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


def _ctx(args):
    root = Path(args.root).resolve()
    return root, args.repo or root.name


def _target(args, write=False):
    """(store, repo, root) for lesson commands: the project store, or with --machine the machine store."""
    root, repo = _ctx(args)
    if getattr(args, "machine", False):
        path = env.user_store_path()
        if not path:
            raise SystemExit("the machine store is off (RELATEHACK_USER_STORE=off)")
        if write:
            env.ensure_store(path)
        elif not Path(path).exists():
            raise SystemExit(f"no machine store yet at {path}")
        return path, env.MACHINE_REPO, root
    if not args.store:
        raise SystemExit("--store is required (or --machine)")
    return args.store, repo, root


def cmd_remember(args) -> int:
    store, repo, root = _target(args, write=True)
    with env.store(store, write=True) as con:
        out = L.remember(con, repo, args.text, args.anchor, args.kind, args.polarity, args.body or "",
                         root=None if args.machine else root, where=args.where)
    print(json.dumps(out))
    return 0


PROJECT_STORE = Path(".relatehack") / "graph.rl"  # where setup-claude puts a project's store


def cmd_promote(args) -> int:
    path = env.user_store_path()
    if not path:
        raise SystemExit("the machine store is off (RELATEHACK_USER_STORE=off)")
    if args.store is None:
        if not PROJECT_STORE.exists():
            raise SystemExit(f"no project store at {PROJECT_STORE} here: run this in the project's folder, or pass "
                             f"--store <project>/{PROJECT_STORE.as_posix()}")
        args.store = str(PROJECT_STORE)
    elif not Path(args.store).exists():
        raise SystemExit(f"no store at {args.store}: pass the project's store, usually "
                         f"--store {PROJECT_STORE.as_posix()} in the project's folder")
    env.ensure_store(path)
    with env.store(args.store, write=True) as con, env.store(path, write=True) as mcon:
        print(json.dumps(L.promote(con, mcon, args.id)))
    return 0


def cmd_lessons(args) -> int:
    if args.command is not None:
        from . import commands as C
        invs, here = C.invocations(args.command, args.shell), C.here(Path(args.root), _ctx(args)[1])
        sources = [] if args.machine else [(args.store, _ctx(args)[1])] if args.store else []
        mpath = env.user_store_path()
        if mpath and Path(mpath).exists():
            sources.append((mpath, env.MACHINE_REPO))
        print("programs: " + ", ".join(sorted({i.name for i in invs})))
        for store, repo in sources:
            with env.store(store) as con:
                for p in L.for_command(con.cursor(), repo, invs, here, n=args.n):
                    print(("machine  " if repo == env.MACHINE_REPO else "project  ") + p.line())
        return 0
    store, repo, root = _target(args)
    args.store = store
    ranges = None
    if args.lines:
        a, _, b = args.lines.partition("-")
        ranges = [[int(a), int(b or a)]]
    with env.store(args.store) as con:
        cur = con.cursor()
        if args.path:
            for p in L.for_location(cur, repo, args.path, ranges, n=args.n, live=L.Live(cur, repo, root)):
                print(p.line())
        else:
            for r in L.list_lessons(cur, repo, None if args.all else "active"):
                print(f"{r['id']}  {r['kind']}  {r['state']}  hits={r['hits']}  {r['text']}  "
                      f"<- {', '.join(L.short(a) for a in r['anchors'])}")
    return 0


def cmd_lesson(args) -> int:
    root, repo = _ctx(args)
    with env.store(args.store) as con:
        print(json.dumps(L.lesson(con.cursor(), args.id, L.Live(con.cursor(), repo, root)), indent=2))
    return 0


def cmd_feedback(args) -> int:
    root, _ = _ctx(args)
    with env.store(args.store, write=True) as con:
        print(json.dumps(L.feedback(con, args.id, args.outcome, note=args.note or "", path=args.path, root=root)))
    return 0


def cmd_eval_lessons(args) -> int:
    from . import evallessons as E
    since = E.parse_since(args.since)
    calls = E.load_log(args.log, since, set(args.exclude_session or ()))
    with env.store(args.store) as con:
        reports = E.load_reports(con.cursor(), since)
    res = E.run(calls, reports, window_s=args.window_min * 60)
    print(E.render(res))
    if args.save:
        out = E.results_dir(args.store, args.log)
        if out != E.RESULTS:
            print(f"\nthe store or log is not this repo's: saving next to the store, not in {E.RESULTS}")
        print(f"\nsaved {E.save(res, args.save, out)}")
    return 0


def cmd_eval3(args) -> int:
    from . import eval3 as E3
    if args.summary:
        recs = [json.loads(x) for x in Path(args.summary).read_text(encoding="utf-8").splitlines() if x.strip()]
        print(E3.summarize(recs))
        return 0
    try:
        tasks = E3.load_tasks(Path(args.tasks))
        if args.list:
            for t in tasks:
                print(f"{t.id:32} {t.status:10} {t.repo:10} lessons={len(t.lessons)}")
            return 0
        chosen = [t for t in tasks if t.id in args.task] if args.task else []
        missing = set(args.task or ()) - {t.id for t in chosen}
        if missing or not chosen:
            print(f"error: no such task: {sorted(missing) or 'pass --task'}", file=sys.stderr)
            return 2
        if args.validate:
            res = {t.id: E3.validate(t) for t in chosen}
            print(json.dumps(res, indent=2))
            return 0 if all(v.get("ok") for r in res.values() for v in r.values() if isinstance(v, dict)) \
                and not any(r["solution.patch"] == "missing" for r in res.values()) else 1
        if not args.arm:
            print("error: pass --arm (A, B, C or D; repeatable)", file=sys.stderr)
            return 2
        for t in chosen:
            for arm in args.arm:
                for n in range(1, args.runs + 1):
                    rec = E3.run_one(t, arm, n, tasks, args.model, dry_run=args.dry_run, keep=not args.discard)
                    line = {k: rec.get(k) for k in ("task", "arm", "run", "pilot", "mistake", "shown", "run_dir")}
                    print(json.dumps(line))
                    if args.dry_run:
                        print(json.dumps({"agent_cmd": rec["agent_cmd"], "check": rec["check"]}, indent=2))
                    else:
                        E3.append(rec)
    except E3.TaskError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_supersede(args) -> int:
    root, _ = _ctx(args)
    with env.store(args.store, write=True) as con:
        print(json.dumps(L.supersede(con, args.id, args.text, args.anchor or None, body=args.body or "", root=root,
                                     where=args.where)))
    return 0


def cmd_reanchor(args) -> int:
    root, repo = _ctx(args)
    if args.anchor_id:
        with env.store(args.store, write=True) as con:
            print(json.dumps(L.reanchor(con, args.anchor_id, args.target)))
        return 0
    with env.store(args.store) as con:
        props = L.reanchor_proposals(con.cursor(), repo)
    for pr in props:
        print(f"{pr['anchor']}  {pr['reason']}  {pr['was']} -> {pr['now']}")
    if props and args.apply:
        with env.store(args.store, write=True) as con:
            for pr in props:
                L.reanchor(con, pr["anchor"], pr["now"])
        print(f"applied {len(props)}")
    return 0


def cmd_export(args) -> int:
    root, repo = _ctx(args)
    with env.store(args.store) as con:
        recs = L.export(con.cursor(), repo, include_remote=args.include_remote)
    text = "".join(json.dumps(r) + "\n" for r in recs)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"exported {len(recs)} lessons to {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_import(args) -> int:
    root, repo = _ctx(args)
    recs = [json.loads(line) for line in Path(args.file).read_text(encoding="utf-8").splitlines() if line.strip()]
    with env.store(args.store, write=not args.dry_run) as con:
        print(json.dumps(L.import_(con, repo, recs, dry_run=args.dry_run, root=root), indent=2))
    return 0


def cmd_doctor(args) -> int:
    """Can this store be opened? Exit 0 when it opens (or is only busy), 1 when it is missing or broken."""
    import relate
    path = args.store
    print(f"store {path} (relate {getattr(relate, '__version__', '?')})")
    if not Path(path).exists():
        print("missing: no store here. `relatehack setup-claude` (or `relatehack index`) creates one.")
        return 1
    try:
        with env.store(path, wait=args.wait) as con:
            rows = con.execute("MATCH (l:Lesson) RETURN l.state AS state, count(*) AS n").fetchall()
            code = con.execute("MATCH (c:Code) RETURN count(*) AS n").fetchall()[0]["n"]
    except env.StoreBusy:
        print("busy: another process held the lock for the whole wait. It opens once that run finishes.")
        return 0
    except env.StoreBroken as e:
        print(f"broken: {e.cause}\n"
              "Relate refuses this file, and it won't heal on its own: the hook, both MCP "
              "servers and the Stop re-index all fail on it. Back the file up first, then follow docs/upkeep.md, "
              "\"A store that won't open\".")
        return 1
    states = ", ".join(f"{r['state']} {r['n']}" for r in sorted(rows, key=lambda r: str(r["state"]))) or "none"
    print(f"ok: lessons {states}; code nodes {code}")
    return 0


def cmd_setup_claude(args) -> int:
    from .setup_claude import LESSONS_BLOCK, SetupError, setup
    try:
        out = setup(Path(args.root), repo=args.repo, store=args.store, index=not args.no_index,
                    claude_md=args.claude_md)
    except SetupError as e:
        print(f"\nSETUP FAILED: {e}\nThe hook would fail silently, so nothing was changed.", file=sys.stderr)
        return 1
    print(json.dumps({k: v for k, v in out.items() if k != "mcp_commands"}, indent=2))
    print("\nRegister the MCP servers (once, from the repo root):")
    for c in out["mcp_commands"]:
        print("  " + c)
    if out["agent_instructions"]["status"] == "missing":
        print("\nThe agent has no lessons instructions in CLAUDE.md or CLAUDE.local.md, so it will see lessons but "
              "not send feedback or write new ones. Re-run with --claude-md (or --claude-md CLAUDE.local.md to "
              "keep it out of git), or paste this into CLAUDE.md:\n")
        print(LESSONS_BLOCK)
    print("\nThen restart Claude Code in this repo (or reconnect relatehack-lessons and relatehack-code in /mcp): "
          "running sessions keep the old hook settings and the old MCP server code until they do.")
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
    i.add_argument("--force", action="store_true", help="index even if a file with lessons in it has syntax errors "
                   "(its lost symbols, and those lessons' anchors, are dropped)")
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

    def lesson_args(sp, need_repo=True, store_required=True):
        sp.add_argument("--store", required=store_required)
        if need_repo:
            sp.add_argument("--root", default=".", help="repo root on disk (default: cwd)")
            sp.add_argument("--repo", help="repo id in the store (default: root folder name)")

    r = sub.add_parser("remember", help="record a lesson anchored to code")
    r.add_argument("text")
    r.add_argument("--anchor", "-a", action="append", required=True, help="symbol fqn (path::scope), unique name, "
                   "file path, or a command (cmd:npx, 'cmd:git push --force', 'cmd:git show *:*' where * globs one "
                   "argument); repeat for several")
    r.add_argument("--where", action="append", help="command lessons only: os:windows|linux|macos, "
                   "shell:bash|powershell, host:this, repo:<repo id> or remote:<glob on host/owner/name, e.g. "
                   "github.com/someone/*>; repeatable")
    r.add_argument("--machine", action="store_true", help="write to the machine store (command lessons shown in "
                   "every project on this machine) instead of --store")
    r.add_argument("--kind", choices=L.KINDS, default="pitfall")
    r.add_argument("--polarity", choices=L.POLARITIES, default="dont")
    r.add_argument("--body")
    lesson_args(r, store_required=False)
    r.set_defaults(fn=cmd_remember)
    ls = sub.add_parser("lessons", help="lessons for a file and lines (the hook's view), or list all")
    ls.add_argument("path", nargs="?", help="repo-relative file path")
    ls.add_argument("--lines", help="e.g. 40-52")
    ls.add_argument("-n", type=int, default=10)
    ls.add_argument("--all", action="store_true", help="when listing, include superseded and retired")
    ls.add_argument("--command", help="a shell command line: the command lessons the hook would show for it")
    ls.add_argument("--shell", choices=("bash", "powershell"), default="bash")
    ls.add_argument("--machine", action="store_true", help="the machine store instead of --store")
    lesson_args(ls, store_required=False)
    ls.set_defaults(fn=cmd_lessons)
    pr = sub.add_parser("promote", help="share a project's command lesson with every project on this machine")
    pr.add_argument("id")
    pr.add_argument("--store", help=f"the project's store (default: {PROJECT_STORE.as_posix()} in the current folder)")
    pr.set_defaults(fn=cmd_promote)
    one = sub.add_parser("lesson", help="one lesson in full, with anchor status")
    one.add_argument("id")
    lesson_args(one)
    one.set_defaults(fn=cmd_lesson)
    fb = sub.add_parser("feedback", help="helped | not_applicable | wrong (wrong retires the lesson; "
                        "not_applicable never counts against it)")
    fb.add_argument("id")
    fb.add_argument("outcome", choices=L.OUTCOMES + tuple(L.OUTCOME_ALIASES))
    fb.add_argument("--note")
    fb.add_argument("--path", help="the file being changed when the lesson was shown")
    lesson_args(fb)
    fb.set_defaults(fn=cmd_feedback)
    el = sub.add_parser("eval-lessons", help="eval 2: helped / not_applicable / wrong per pointer shown, by hops")
    el.add_argument("--store", required=True)
    el.add_argument("--log", default=".relatehack/hook.jsonl")
    el.add_argument("--since", help="YYYY-MM-DD or YYYY-MM-DDTHH:MM, local time (e.g. skip scripted test runs)")
    el.add_argument("--exclude-session", action="append", help="hook session id to leave out; repeatable")
    el.add_argument("--window-min", type=float, default=120, help="max minutes from showing to report (default 120)")
    el.add_argument("--save", help="write <name>.json and .md: to benchmarks/results/ for this repo's own store "
                    "and log, else to an eval/ folder next to the store (keeps work paths out of this repo)")
    el.set_defaults(fn=cmd_eval_lessons)
    e3 = sub.add_parser("eval3", help="eval 3: does a lesson stop an agent repeating a mistake (claude -p A/B)")
    e3.add_argument("--task", action="append", help="task id under --tasks; repeatable")
    e3.add_argument("--arm", action="append", choices=("A", "B", "C", "D"),
                    help="A none, B lessons in CLAUDE.md, C hook at 0 hops, D hook as shipped; repeatable")
    e3.add_argument("--runs", type=int, default=1)
    e3.add_argument("--model", default="claude-sonnet-5-5", help="pinned model, recorded with every run")
    e3.add_argument("--tasks", default=str(ROOT / "benchmarks" / "eval3" / "tasks"))
    e3.add_argument("--list", action="store_true", help="list tasks and their status")
    e3.add_argument("--validate", action="store_true",
                    help="check passes with solution.patch and fails with mistake.patch; no agent")
    e3.add_argument("--dry-run", action="store_true",
                    help="build the arm's tree and run the check on the untouched base; no agent, nothing saved")
    e3.add_argument("--discard", action="store_true", help="delete each run's tree afterwards")
    e3.add_argument("--summary", help="an eval3-<date>.jsonl: print mistake rates per task and arm")
    e3.set_defaults(fn=cmd_eval3, arm=None)
    su = sub.add_parser("supersede", help="replace a lesson with a corrected one")
    su.add_argument("id")
    su.add_argument("text")
    su.add_argument("--anchor", "-a", action="append")
    su.add_argument("--body")
    su.add_argument("--where", action="append", help="replace the old lesson's where (same keys as remember; "
                    "repeatable), or 'anywhere' to drop it; default: keep it")
    lesson_args(su)
    su.set_defaults(fn=cmd_supersede)
    ra = sub.add_parser("reanchor", help="list (or --apply) re-anchor proposals, or move one anchor")
    ra.add_argument("anchor_id", nargs="?")
    ra.add_argument("target", nargs="?")
    ra.add_argument("--apply", action="store_true", help="apply every proposal")
    lesson_args(ra)
    ra.set_defaults(fn=cmd_reanchor)
    xp = sub.add_parser("export-lessons", help="active lessons as JSONL (anchors as fqns)")
    xp.add_argument("--out")
    xp.add_argument("--include-remote", action="store_true", help="also export lessons scoped with repo: or "
                    "remote: (left out by default: they name a project, org or account)")
    lesson_args(xp)
    xp.set_defaults(fn=cmd_export)
    ip = sub.add_parser("import-lessons", help="remember each JSONL record (dedupes against existing lessons)")
    ip.add_argument("file")
    ip.add_argument("--dry-run", action="store_true", help="check every record's anchors; write nothing")
    lesson_args(ip)
    ip.set_defaults(fn=cmd_import)
    sc = sub.add_parser("setup-claude", help="index this repo and wire the lesson hook into Claude Code "
                        "(.claude/settings.local.json)")
    sc.add_argument("--root", default=".", help="repo root (default: cwd)")
    sc.add_argument("--repo", help="repo id (default: root folder name)")
    sc.add_argument("--store", help="default: <root>/.relatehack/graph.rl")
    sc.add_argument("--no-index", action="store_true")
    sc.add_argument("--claude-md", nargs="?", const="CLAUDE.md", choices=("CLAUDE.md", "CLAUDE.local.md"),
                    help="write the agent's lessons instructions into CLAUDE.md (default) or CLAUDE.local.md "
                         "(per-machine, kept out of git)")
    sc.set_defaults(fn=cmd_setup_claude)

    dr = sub.add_parser("doctor", help="check that a store opens; on a broken store, say how to recover it")
    dr.add_argument("--store", default=str(Path(".relatehack") / "graph.rl"))
    dr.add_argument("--wait", type=float, default=3.0, help="seconds to wait for a held lock")
    dr.set_defaults(fn=cmd_doctor)

    args = p.parse_args(argv)
    if args.cmd == "index" and not (args.path or args.pinned):
        p.error("index needs a path or --pinned")
    try:
        return args.fn(args)
    except (L.LessonError, env.StoreUnavailable) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
