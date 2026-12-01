"""The lesson hook: before an agent reads or edits code, show the lessons anchored to that code and to its
call-graph neighbours, one `<relatehack-lesson>` tag each, with a legend once per session.

The core is agent-neutral: `pointers_for(event, cfg)` takes {tool, path, ranges | old_strings} and returns
lines. Adapters translate an agent's hook payload into that event and its output format. Only a Claude Code
adapter exists so far (`relatehack-hook claude-code`, for PreToolUse on Read|Edit|MultiEdit|Write and on
Bash|PowerShell, where it shows command lessons).

Rules the hook keeps, because it runs inside someone else's agent loop:
- It never blocks the tool call and never fails it. Any error, or a store busy with an index run, means
  no output and exit 0. The exception is a store Relate refuses to open (env.StoreBroken): that never heals,
  so the agent gets a <relatehack-error> tag and the user a systemMessage, once per session.
- It opens the store read-only for the one query and closes it (see env.py on Relate's lock).
- It never loads the embedding model: lesson retrieval is pure graph.
- It shows each lesson once per session. Repeats are logged, not shown, until the session is compacted.

Config (env vars, so any agent can pass them):
  RELATEHACK_STORE  path to the .rl store (required)
  RELATEHACK_REPO   repo id in the store (default: the repo root's folder name, as `relatehack index` uses)
  RELATEHACK_ROOT   repo root on disk (default: the git top level of the file, then the agent's cwd)
  RELATEHACK_HOOK_LOG  optional JSONL file; every call appends what it showed, for dogfooding review
  RELATEHACK_DEDUPE    0 shows every lesson on every call, as before once-per-session showing (for eval)
  RELATEHACK_CALLER_HOPS  how far an Edit walks up to callers (default 1; callees always go to 2)
  RELATEHACK_READ_HOPS    how far a Read walks (default 0)
  RELATEHACK_EDIT_HOPS    how far an Edit walks at most (default 2; 0 = only lessons on the code edited, eval 3 arm C)
"""

import hashlib
import json
import os
import re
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
# Once a session has seen a lesson, later calls don't show it again. In the first dogfood run on another repo,
# 10 of 13 showings were two lessons repeating on every Read and Edit of one change (measured, 2026-11-17), and
# each repeat drew its own feedback report. The agent already has the text in context; compaction resets it.
SEEN_DIR = "seen"
SEEN_KEEP_S = 7 * 86400  # session files older than this are pruned when a new session starts
# Each lesson is one tag, text first (docs/precision.md section 1). The legend (what the statuses mean, how to
# report) used to lead every showing, about 230 characters before the first lesson (measured). It now follows the
# lessons, once per session: the seen file records it under LEGEND_KEY (lesson ids start with L-, so they can't
# collide), and compaction clears it with everything else.
LEGEND_KEY = "legend"
LEGEND = ("relatehack: each relatehack-lesson above is anchored to the code or command you are about to touch. "
          "Status: fresh | drifted = a callee changed since | stale = this code changed since, unverified | "
          "orphaned = code gone. Full lesson: the lesson tool or `relatehack lesson <id>`. Report each one with "
          "feedback: helped | not_applicable | wrong.")


def render(ptrs: list, legend: bool) -> list[str]:
    """One tag per lesson, then the legend if this session hasn't had it."""
    if not ptrs:
        return []
    return [p.tag() for p in ptrs] + ([LEGEND] if legend else [])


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


def _env_hops(name: str, default: int) -> int:
    """A hop override from the environment, clamped to 0..MAX_HOPS. A bad value means the default, not an error."""
    from . import lessons
    try:
        v = int(os.environ.get(name, default))
    except ValueError:
        v = default
    return max(0, min(v, lessons.MAX_HOPS))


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
    if str(event.get("tool", "")).lower() == "read":
        hops = _env_hops("RELATEHACK_READ_HOPS", READ_HOPS)
    else:
        hops = _env_hops("RELATEHACK_EDIT_HOPS", lessons.MAX_HOPS)
    callers = lessons.default_caller_hops()  # RELATEHACK_CALLER_HOPS, else 1 (lessons.CALLER_HOPS)
    outcome, error, live, broken = "ok", None, None, []
    seen_at = _seen_path(cfg, event.get("session"))
    seen = _seen_load(seen_at)
    try:
        with env.store(cfg.store, wait=STORE_WAIT) as con:
            cur = con.cursor()
            live = lessons.Live(cur, repo, root)
            ptrs = lessons.for_location(cur, repo, rel, ranges, n=MAX_POINTERS + len(seen), live=live,
                                        max_hops=hops, caller_hops=callers)
    except env.StoreBusy:
        ptrs, outcome = [], "busy"
    except env.StoreBroken as e:
        ptrs, outcome, error, broken = [], "broken", _err(e), [e]
    except Exception as e:  # noqa: BLE001 - fail open, but leave a trace
        ptrs, outcome, error = [], "error", _err(e)
    ptrs, repeats = _drop_seen(ptrs, seen, seen_at)
    lines = broken_lines(broken, seen, seen_at) + render(ptrs, LEGEND_KEY not in seen)
    if cfg.log:
        rec = {"at": time.time(), "session": event.get("session"), "tool": event.get("tool"), "repo": repo,
               "path": rel, "ranges": ranges, "max_hops": hops, "caller_hops": callers, "outcome": outcome,
               "shown": [{"id": p.id, "status": p.status, "hops": p.hops, "dir": p.dir} for p in ptrs],
               "tiers": live.tiers if live else None, "ms": round((time.perf_counter() - t0) * 1000, 1)}
        if lines and lines[-1] == LEGEND:
            rec["legend"] = True
        if repeats:
            rec["repeats"] = repeats  # matched but not shown: this session has already seen them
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
    outcome, error, ptrs, names, repeats, shown_before, broken = "ok", None, [], [], [], set(), []
    seen_at = None
    try:
        invs = commands.invocations(event["command"], shell)
        names = sorted({i.name for i in invs})
        # No git subprocess here: this runs before every shell command (docs/precision.md section 3).
        here_dir = Path(cwd or os.getcwd())
        root = Path(cfg.root or commands.toplevel(here_dir) or here_dir).resolve()
        repo = cfg.repo or root.name
        ctx = commands.here(here_dir, repo)  # remote: the origin of the checkout the command runs in
        sources = []
        if cfg.store and Path(cfg.store).exists():
            sources.append((cfg.store, repo))
        machine = env.user_store_path()
        if machine and Path(machine).exists() and machine != cfg.store:
            sources.append((machine, env.MACHINE_REPO))
        seen_at = _seen_path(cfg, event.get("session"))
        shown_before = _seen_load(seen_at)
        seen = set()
        for path, repo in sources if invs else ():
            try:
                with env.store(path, wait=STORE_WAIT) as con:
                    for p in lessons.for_command(con.cursor(), repo, invs, ctx, n=MAX_POINTERS + len(shown_before)):
                        if p.id not in seen:
                            seen.add(p.id)
                            ptrs.append(p)
            except env.StoreBusy:
                outcome = "busy"
            except env.StoreBroken as e:  # the other store's lessons still show
                outcome, error = "broken", _err(e)
                broken.append(e)
        ptrs, repeats = _drop_seen(ptrs, shown_before, seen_at)
    except Exception as e:  # noqa: BLE001 - fail open, but leave a trace
        ptrs, outcome, error = [], "error", _err(e)
    lines = broken_lines(broken, shown_before, seen_at) + render(ptrs, LEGEND_KEY not in shown_before)
    if cfg.log:
        rec = {"at": time.time(), "session": event.get("session"), "tool": event.get("tool"), "shell": shell,
               "commands": names, "outcome": outcome,
               "shown": [{"id": p.id, "status": p.status, "hops": p.hops, "dir": p.dir} for p in ptrs],
               "ms": round((time.perf_counter() - t0) * 1000, 1)}
        if lines and lines[-1] == LEGEND:
            rec["legend"] = True
        if repeats:
            rec["repeats"] = repeats
        if error:
            rec["error"] = error
        _log(cfg.log, rec)
    return lines


# ---- once per session ---------------------------------------------------------------------

def _seen_path(cfg: Config, session: str | None) -> Path | None:
    """The file listing the lessons this session has been shown, next to the store (the machine store's when
    there's no project store). None, meaning no dedupe, without a session id or with RELATEHACK_DEDUPE=0."""
    if not session or os.environ.get("RELATEHACK_DEDUPE", "1").strip() == "0":
        return None
    from . import env
    base = cfg.store or env.user_store_path()
    if not base:
        return None
    name = session if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session) else \
        hashlib.sha256(session.encode()).hexdigest()[:32]
    return Path(base).parent / SEEN_DIR / f"{name}.json"


def _seen_load(path: Path | None) -> set[str]:
    try:
        return set(json.loads(path.read_text(encoding="utf-8"))) if path else set()
    except (OSError, ValueError, TypeError):
        return set()


def _drop_seen(ptrs: list, seen: set[str], path: Path | None) -> tuple[list, list[str]]:
    """-> (pointers to show, ids held back as repeats), and records what's shown. Best effort: two hook calls
    racing can both show a lesson, which is the old behaviour, not an error."""
    repeats = [p.id for p in ptrs if p.id in seen]
    ptrs = [p for p in ptrs if p.id not in seen][:MAX_POINTERS]
    if ptrs:
        _mark_seen(path, seen, {p.id for p in ptrs} | {LEGEND_KEY})
    return ptrs, repeats


def _mark_seen(path: Path | None, seen: set[str], keys: set[str]) -> None:
    """Add keys to the session's seen file (lesson ids, the legend, broken-store warnings). Leaves `seen` alone:
    callers still read it as what the session had seen before this call. Merges with the file as it is now, so
    two marks in one call (lessons, then a warning) both land."""
    if path is None:
        return
    try:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            _prune(path.parent)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(sorted(seen | _seen_load(path) | keys)), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


# ---- a store that won't open ----------------------------------------------------------------
# A busy store is transient and stays quiet. A broken one never heals: from 2026-11-19 one project's store failed
# every open for four days while the hook logged 2,191 errors and showed nothing, so nobody knew lessons were off
# (measured from that project's hook.jsonl). Now the agent gets an error tag and the user a systemMessage, once per
# session per store; seen-file keys start with "broken:" so they can't collide with lesson ids (L-...).
BROKEN_KEY = "broken:"
ERROR_TAG = "<relatehack-error"


def broken_lines(errs: list, seen: set[str], path: Path | None, key: str = BROKEN_KEY) -> list[str]:
    """One error tag per broken store this session hasn't been told about (all of them without a seen file)."""
    lines, keys = [], set()
    for e in errs:
        k = key + e.path
        if k in seen or k in keys:
            continue
        keys.add(k)
        lines.append(f'{ERROR_TAG} store="{e.path}">{e}. Lessons from this store are off until then: tell the user. '
                     f'Recovery steps: docs/upkeep.md in relatehack, "A store that won\'t open".</relatehack-error>')
    if keys:
        _mark_seen(path, seen, keys)
    return lines


def _system_message(path: str, cause: str | None = None) -> str:
    """The user's copy of the warning (Claude Code shows systemMessage to the user, not the model)."""
    why = f" ({cause})" if cause else ""
    return (f"relatehack: lessons are off for this repo. The store {path} can't be opened{why}. "
            f"Run `relatehack doctor --store {path}`.")


def _broken_stores(lines: list[str]) -> list[str]:
    return [m.group(1) for ln in lines if (m := re.match(ERROR_TAG + r' store="([^"]*)">', ln))]


def _prune(folder: Path) -> None:
    cutoff = time.time() - SEEN_KEEP_S
    for f in folder.glob("*.json"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def forget(payload: dict, cfg: Config | None) -> bool:
    """Clear a session's shown lessons, so they show again. Claude Code runs this on SessionStart after
    compaction, when the earlier showings have been summarised away."""
    path = _seen_path(cfg or Config(store=""), payload.get("session_id"))
    try:
        if path is not None and path.exists():
            path.unlink()
            return True
    except OSError:
        pass
    return False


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
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "\n".join(lines)}}
    stores = _broken_stores(lines)
    if stores:
        out["systemMessage"] = " ".join(_system_message(p) for p in stores)
    return json.dumps(out)


def reindex_hook(cfg: Config, payload: dict) -> str:
    """The Stop hook: re-index, and tell the user (once per session) when the store won't open. Every outcome
    goes to the hook log with its ms, so slow stops can be measured.
    -> stdout for Claude Code ('' for nothing to say)."""
    t0 = time.perf_counter()

    def log(outcome: str, **extra) -> None:
        if cfg.log:
            _log(cfg.log, {"at": time.time(), "session": payload.get("session_id"), "mode": "reindex",
                           "outcome": outcome, "shown": [], "ms": round((time.perf_counter() - t0) * 1000, 1),
                           **extra})

    try:
        result = reindex(cfg, cwd=payload.get("cwd"))
    except Exception as e:
        from . import env  # only now: importing it loads Relate, which the unchanged path never needs
        if isinstance(e, env.StoreBusy):
            log("busy")
            print(json.dumps({"skipped": str(e)}), file=sys.stderr)
            return ""
        if not isinstance(e, env.StoreBroken):
            log("error", error=_err(e))
            print(f"relatehack-hook: {type(e).__name__}: {e}", file=sys.stderr)  # never block the stop
            return ""
        log("broken", error=_err(e))
        seen_at = _seen_path(cfg, payload.get("session_id"))
        seen = _seen_load(seen_at)
        key = "broken-stop:" + e.path
        if key in seen:
            return ""
        _mark_seen(seen_at, seen, {key})
        return json.dumps({"systemMessage": _system_message(e.path, e.cause)})
    outcome = ("unchanged" if result.get("unchanged") else "refused" if "skipped" in result
               else "indexed" if result.get("invariants") == "ok" else "invariants")
    log(outcome, **{k: result[k] for k in ("seconds", "files") if k in result})
    print(json.dumps(result), file=sys.stderr)
    return ""


RACY_NS = 2_000_000_000  # a file whose mtime is this close to its stat may change again within the same tick


def _fingerprint_path(store: str, repo: str, root: Path) -> Path:
    key = hashlib.sha1(f"{repo}|{root}".encode()).hexdigest()[:12]
    return Path(store).parent / "reindex" / f"{Path(store).name}.{key}.json"


def _sources_digest(repo: str, root: Path, store: str, hashed: frozenset[str]) -> tuple[str | None, int, list[str]]:
    """(digest, file count, racy paths) over what a re-index reads: every source file's path, size and mtime,
    the content of the `hashed` paths, HEAD, the extractor version, and the store file's identity (so a deleted
    and recreated store isn't trusted). Racy paths changed within RACY_NS of now, so a later edit in the same
    mtime tick could keep size and mtime; the fingerprint lists them and the next check hashes their content,
    as git does for its index. The digest is None when the store doesn't exist."""
    from . import EXTRACTOR_VERSION
    from .hashing import HASH_FORMULA
    from .sources import head as git_head, list_files
    now = time.time_ns()
    try:
        st = os.stat(store)
    except OSError:
        st = None
    h = hashlib.sha256()
    head = git_head(root)
    store_id = [st.st_ino, getattr(st, "st_birthtime_ns", 0)] if st else None
    h.update(json.dumps([EXTRACTOR_VERSION, HASH_FORMULA, repo, str(root), head, store_id]).encode())
    paths, racy = list_files(root), []
    for p in paths:
        try:
            fs = (root / p).stat()
            entry = [p, fs.st_size, fs.st_mtime_ns]
            if fs.st_mtime_ns > now - RACY_NS:
                racy.append(p)
            if p in hashed:
                entry.append(hashlib.sha256((root / p).read_bytes()).hexdigest())
        except OSError:
            entry = [p, None]
        h.update(json.dumps(entry).encode())
    return (h.hexdigest() if st else None), len(paths), racy


def _fingerprint_read(path: Path) -> dict:
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
        return rec if isinstance(rec, dict) else {}
    except (OSError, ValueError):
        return {}


def _fingerprint_write(path: Path, rec: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(rec), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # no fingerprint only means the next stop re-indexes


def reindex(cfg: Config, cwd: str | None = None) -> dict:
    """Re-extract and load the repo without embeddings: new code becomes anchorable and drift becomes
    visible. Meant for an end-of-turn hook (Claude Code `Stop`); a held lock means skip, not wait.

    When no source file changed since the last successful re-index of this repo into this store (same paths,
    sizes and mtimes, same HEAD, same store file), it returns {"unchanged": True} without opening the store
    or loading the parsers. The fingerprint is written only after an ingest that passed its invariants."""
    root = Path(cfg.root or _git_root(Path(cwd or os.getcwd())) or cwd or os.getcwd()).resolve()  # str or Path
    repo = cfg.repo or root.name
    fp_at = _fingerprint_path(cfg.store, repo, root)
    last = _fingerprint_read(fp_at)
    hashed = frozenset(last.get("racy") or [])
    # Taken before the extract, so an edit made while it runs shows as a change next time.
    digest, nfiles, racy = _sources_digest(repo, root, cfg.store, hashed)
    if digest is not None and last.get("digest") == digest:
        return {"repo": repo, "unchanged": True, "files": nfiles}
    if digest is not None and set(racy) != hashed:  # the digest to save must hash the files racy now
        digest, nfiles, racy = _sources_digest(repo, root, cfg.store, frozenset(racy))

    from . import env
    from .extract import extract_repo
    from .store import invariants
    from .store.ingest import BrokenAnchoredFiles, ingest

    with env.store(cfg.store, write=True, wait=2.0) as con:
        ex = extract_repo(root, repo)
        try:
            stats = ingest(con, ex)
        except BrokenAnchoredFiles as e:  # store untouched; the next turn's re-index will try again
            return {"repo": repo, "skipped": str(e), "broken": e.paths}
        fails = invariants.check(con, ex)
    if not fails and digest is not None:  # None: this run's open created the store; next stop fingerprints it
        _fingerprint_write(fp_at, {"digest": digest, "racy": racy, "repo": repo, "root": str(root),
                                   "files": nfiles, "at": time.time()})
    return {"repo": repo, "seconds": stats["seconds"], "invariants": fails or "ok"}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    mode = argv[0] if argv else ""
    try:
        if mode == "claude-code":
            out = claude_code(sys.stdin.read())
            if out:
                sys.stdout.write(out)
        elif mode == "forget":
            payload = {}
            if not sys.stdin.isatty():
                try:
                    payload = json.loads(sys.stdin.read() or "{}")
                except ValueError:
                    pass
            forget(payload, Config.from_env())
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
                out = reindex_hook(cfg, payload)
                if out:
                    sys.stdout.write(out)
        else:
            print("usage: relatehack-hook claude-code|generic|reindex|forget|check  (config via RELATEHACK_STORE etc.)",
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
