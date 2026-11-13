"""The lesson hook: before an agent reads or edits code, show the lessons anchored to that code and to its
call-graph neighbours, as one-line pointers.

The core is agent-neutral: `pointers_for(event, cfg)` takes {tool, path, ranges | old_strings} and returns
lines. Adapters translate an agent's hook payload into that event and its output format. Only a Claude Code
adapter exists so far (`relatehack-hook claude-code`, for PreToolUse on Read|Edit|MultiEdit|Write and on
Bash|PowerShell, where it shows command lessons).

Rules the hook keeps, because it runs inside someone else's agent loop:
- It never blocks the tool call and never fails it. Any error, or a store busy with an index run, means
  no output and exit 0.
- It opens the store read-only for the one query and closes it (see env.py on Relate's lock).
- It never loads the embedding model: lesson retrieval is pure graph.

Config (env vars, so any agent can pass them):
  RELATEHACK_STORE  path to the .rl store (required)
  RELATEHACK_REPO   repo id in the store (default: the repo root's folder name, as `relatehack index` uses)
  RELATEHACK_ROOT   repo root on disk (default: the git top level of the file, then the agent's cwd)
  RELATEHACK_HOOK_LOG  optional JSONL file; every call appends what it showed, for dogfooding review
"""

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

MAX_POINTERS = 5
STORE_WAIT = 0.5  # seconds; the hook gives up rather than slow the agent down
# A read wider than this is treated as a whole-file read (0 hops). Seeding the call-graph walk from many
# symbols at once floods the output; measured on click: all of core.py reaches 63% of the repo.
WIDE_READ = 200
# How far a Read walks the call graph; Edits always get lessons.MAX_HOPS. In the first dogfood log most noise
# came from Reads: reading lines 1-80 of a test file showed 5 lessons, all 1-2 hops away through the code under
# test (judged, n=1 session). Reading is navigation and the edit is the moment that matters, so Reads show only
# lessons on the code being read. RELATEHACK_READ_HOPS overrides it, for eval.
READ_HOPS = 0


@dataclass
class Config:
    store: str
    repo: str | None = None
    root: Path | None = None
    log: str | None = None

    @classmethod
    def from_env(cls) -> "Config | None":
        store = os.environ.get("RELATEHACK_STORE")
        if not store:
            return None
        root = os.environ.get("RELATEHACK_ROOT")
        return cls(store=store, repo=os.environ.get("RELATEHACK_REPO") or None,
                   root=Path(root) if root else None, log=os.environ.get("RELATEHACK_HOOK_LOG") or None)


def _git_root(path: Path) -> Path | None:
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        out = subprocess.run(["git", "-C", str(path if path.is_dir() else path.parent), "rev-parse",
                              "--show-toplevel"], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                             timeout=2, check=True, **kw)
        return Path(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None


def line_ranges(text: str, needles: list[str]) -> list[list[int]] | None:
    """1-based inclusive line ranges where each needle (an Edit's old_string) first occurs in `text`."""
    out = []
    for n in needles:
        if not n:
            continue
        i = text.find(n)
        if i < 0:
            continue
        start = text.count("\n", 0, i) + 1
        out.append([start, start + n.count("\n")])
    return out or None


def resolve(event: dict, cfg: Config, cwd: str | None = None) -> tuple[Path, str, str, list | None] | None:
    """event -> (root, repo, posix path relative to root, ranges or None for whole file)."""
    raw = event.get("path")
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = Path(cwd or os.getcwd()) / p
    p = p.resolve()
    root = Path(cfg.root or _git_root(p) or cwd or os.getcwd()).resolve()
    try:
        rel = p.relative_to(root).as_posix()
    except ValueError:
        return None
    repo = cfg.repo or root.name
    ranges = event.get("ranges")
    if ranges is None and event.get("old_strings") and p.is_file():
        ranges = line_ranges(p.read_text(encoding="utf-8", errors="replace"), event["old_strings"])
    return root, repo, rel, ranges


def pointers_for(event: dict, cfg: Config, cwd: str | None = None) -> list[str]:
    """The agent-neutral core. Returns [] whenever there is nothing useful, or anything goes wrong.
    Events are file events {tool, path, ranges | old_strings} or command events {tool, command, shell}."""
    from . import env, lessons  # imported late: a misconfigured hook should cost as little as possible

    t0 = time.perf_counter()
    if event.get("command") is not None:
        return command_pointers(event, cfg, cwd, t0)
    try:
        where = resolve(event, cfg, cwd)
    except Exception as e:  # noqa: BLE001 - the hook must fail open, but say why in the log
        _log_outcome(cfg, event, "error", t0, error=_err(e))
        return []
    if where is None:
        _log_outcome(cfg, event, "outside_root", t0, root=str(cfg.root), cwd=cwd)
        return []
    root, repo, rel, ranges = where
    needle_missing = ranges is None and bool(event.get("old_strings")) and event.get("ranges") is None
    hops = lessons.MAX_HOPS
    if str(event.get("tool", "")).lower() == "read":
        hops = int(os.environ.get("RELATEHACK_READ_HOPS", READ_HOPS))
    outcome, error, live = "ok", None, None
    try:
        with env.store(cfg.store, wait=STORE_WAIT) as con:
            cur = con.cursor()
            live = lessons.Live(cur, repo, root)
            ptrs = lessons.for_location(cur, repo, rel, ranges, n=MAX_POINTERS, live=live, max_hops=hops)
    except env.StoreBusy:
        ptrs, outcome = [], "busy"
    except Exception as e:  # noqa: BLE001 - fail open, but leave a trace
        ptrs, outcome, error = [], "error", _err(e)
    lines = []
    if ptrs:
        span = "" if ranges is None else " " + ", ".join(f"{a}-{b}" if a != b else f"{a}" for a, b in ranges)
        lines.append(f"relatehack lessons for {rel}{span} (status: fresh | drifted | stale = code changed since "
                     "the lesson | orphaned = code gone; detail: lesson tool or `relatehack lesson <id>`; "
                     "report: feedback helped|not_applicable|wrong):")
        lines += ["  " + p.line() for p in ptrs]
    if cfg.log:
        rec = {"at": time.time(), "session": event.get("session"), "tool": event.get("tool"), "repo": repo,
               "path": rel, "ranges": ranges, "max_hops": hops, "outcome": outcome,
               "shown": [{"id": p.id, "status": p.status, "hops": p.hops, "dir": p.dir} for p in ptrs],
               "tiers": live.tiers if live else None, "ms": round((time.perf_counter() - t0) * 1000, 1)}
        if needle_missing:
            rec["needle_missing"] = True  # old_string not found in the file on disk: fell back to whole file
        if error:
            rec["error"] = error
        _log(cfg.log, rec)
    return lines


def command_pointers(event: dict, cfg: Config, cwd: str | None = None, t0: float | None = None) -> list[str]:
    """Lessons for a shell command: the project store's command lessons, then the machine store's."""
    from . import commands, env, lessons

    t0 = time.perf_counter() if t0 is None else t0
    shell = "powershell" if str(event.get("shell", "")).lower() in ("powershell", "pwsh") else "bash"
    outcome, error, ptrs, names = "ok", None, [], []
    try:
        invs = commands.invocations(event["command"], shell)
        names = sorted({i.name for i in invs})
        ctx = commands.here()
        sources = []
        if cfg.store and Path(cfg.store).exists():
            root = Path(cfg.root or _git_root(Path(cwd or os.getcwd())) or cwd or os.getcwd()).resolve()
            sources.append((cfg.store, cfg.repo or root.name))
        machine = env.user_store_path()
        if machine and Path(machine).exists() and machine != cfg.store:
            sources.append((machine, env.MACHINE_REPO))
        seen = set()
        for path, repo in sources if invs else ():
            try:
                with env.store(path, wait=STORE_WAIT) as con:
                    for p in lessons.for_command(con.cursor(), repo, invs, ctx, n=MAX_POINTERS):
                        if p.id not in seen:
                            seen.add(p.id)
                            ptrs.append(p)
            except env.StoreBusy:
                outcome = "busy"
        ptrs = ptrs[:MAX_POINTERS]
    except Exception as e:  # noqa: BLE001 - fail open, but leave a trace
        ptrs, outcome, error = [], "error", _err(e)
    lines = []
    if ptrs:
        lines.append(f"relatehack lessons for this {shell} command (report: feedback helped|not_applicable|wrong; "
                     "detail: lesson tool or `relatehack lesson <id>`):")
        lines += ["  " + p.line() for p in ptrs]
    if cfg.log:
        rec = {"at": time.time(), "session": event.get("session"), "tool": event.get("tool"), "shell": shell,
               "commands": names, "outcome": outcome,
               "shown": [{"id": p.id, "status": p.status, "hops": p.hops, "dir": p.dir} for p in ptrs],
               "ms": round((time.perf_counter() - t0) * 1000, 1)}
        if error:
            rec["error"] = error
        _log(cfg.log, rec)
    return lines


def _err(e: BaseException) -> str:
    """Exception type, message and innermost frame, for hook.jsonl."""
    import traceback
    tb = traceback.extract_tb(e.__traceback__)
    where = f" at {Path(tb[-1].filename).name}:{tb[-1].lineno} {tb[-1].name}" if tb else ""
    return f"{type(e).__name__}: {e}"[:300] + where


def _log_outcome(cfg: "Config", event: dict, outcome: str, t0: float, **extra) -> None:
    if cfg.log:
        _log(cfg.log, {"at": time.time(), "session": event.get("session"), "tool": event.get("tool"),
                       "path": event.get("path"), "outcome": outcome, "shown": [],
                       "ms": round((time.perf_counter() - t0) * 1000, 1), **extra})


def _log(path: str, rec: dict) -> None:
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


# ---- adapters -----------------------------------------------------------------------------

def from_claude_code(payload: dict) -> dict | None:
    """Claude Code PreToolUse payload -> core event."""
    ev = _from_claude_code(payload)
    if ev is not None:
        ev["session"] = payload.get("session_id")  # joins hook.jsonl showings with SAW feedback in eval
    return ev


def _from_claude_code(payload: dict) -> dict | None:
    tool, ti = payload.get("tool_name"), payload.get("tool_input") or {}
    if tool in ("Bash", "PowerShell"):
        cmd = ti.get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            return None
        return {"tool": tool, "command": cmd, "shell": "powershell" if tool == "PowerShell" else "bash"}
    path = ti.get("file_path")
    if not path:
        return None
    if tool == "Read":
        off, lim = ti.get("offset"), ti.get("limit")
        ranges = None
        if lim and int(lim) <= WIDE_READ:
            start = int(off or 1)
            ranges = [[start, start + int(lim) - 1]]
        return {"tool": tool, "path": path, "ranges": ranges}
    if tool == "Edit":
        return {"tool": tool, "path": path, "old_strings": [ti.get("old_string", "")]}
    if tool == "MultiEdit":
        return {"tool": tool, "path": path, "old_strings": [e.get("old_string", "") for e in ti.get("edits", [])]}
    if tool == "Write":
        return {"tool": tool, "path": path, "ranges": None}
    return None


def claude_code(stdin: str) -> str:
    """-> stdout for a Claude Code PreToolUse hook ('' for nothing to add)."""
    cfg = Config.from_env()
    payload = json.loads(stdin)
    event = from_claude_code(payload)
    if event is None:
        return ""
    if cfg is None:  # no project store configured: machine command lessons still apply
        if event.get("command") is None:
            return ""
        cfg = Config(store="", log=os.environ.get("RELATEHACK_HOOK_LOG") or None)
    lines = pointers_for(event, cfg, cwd=payload.get("cwd"))
    if not lines:
        return ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                              "additionalContext": "\n".join(lines)}})


def reindex(cfg: Config, cwd: str | None = None) -> dict:
    """Re-extract and load the repo without embeddings: new code becomes anchorable and drift becomes
    visible. Meant for an end-of-turn hook (Claude Code `Stop`); a held lock means skip, not wait."""
    from . import env
    from .extract import extract_repo
    from .store import invariants
    from .store.ingest import BrokenAnchoredFiles, ingest

    root = Path(cfg.root or _git_root(Path(cwd or os.getcwd())) or cwd or os.getcwd()).resolve()  # str or Path
    repo = cfg.repo or root.name
    with env.store(cfg.store, write=True, wait=2.0) as con:
        ex = extract_repo(root, repo)
        try:
            stats = ingest(con, ex)
        except BrokenAnchoredFiles as e:  # store untouched; the next turn's re-index will try again
            return {"repo": repo, "skipped": str(e), "broken": e.paths}
        fails = invariants.check(con, ex)
    return {"repo": repo, "seconds": stats["seconds"], "invariants": fails or "ok"}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    mode = argv[0] if argv else ""
    try:
        if mode == "claude-code":
            out = claude_code(sys.stdin.read())
            if out:
                sys.stdout.write(out)
        elif mode == "check":  # setup-claude runs this: the exe exists, starts, and can import Relate
            from . import EXTRACTOR_VERSION, env  # noqa: F401  (env imports relate)
            print(f"relatehack-hook ok (extractor {EXTRACTOR_VERSION})")
        elif mode == "generic":
            cfg = Config.from_env()
            if cfg:
                for line in pointers_for(json.loads(sys.stdin.read()), cfg):
                    print(line)
        elif mode == "reindex":
            cfg = Config.from_env()
            if cfg:
                payload = {}
                if not sys.stdin.isatty():
                    try:
                        payload = json.loads(sys.stdin.read() or "{}")
                    except ValueError:
                        pass
                print(json.dumps(reindex(cfg, cwd=payload.get("cwd"))), file=sys.stderr)
        else:
            print("usage: relatehack-hook claude-code|generic|reindex|check  (config via RELATEHACK_STORE etc.)",
                  file=sys.stderr)
            return 2
    except Exception as e:  # never break the agent's tool call
        print(f"relatehack-hook: {type(e).__name__}: {e}", file=sys.stderr)
        log = os.environ.get("RELATEHACK_HOOK_LOG")
        if log:
            _log(log, {"at": time.time(), "mode": mode, "outcome": "error", "shown": [], "error": _err(e)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
