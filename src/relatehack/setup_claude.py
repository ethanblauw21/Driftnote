"""`relatehack setup-claude`: wire lessons into Claude Code for one repo on this machine.

It indexes the repo (no embeddings) into .relatehack/graph.rl and merges into .claude/settings.local.json:
  env    RELATEHACK_STORE / _REPO / _ROOT / _HOOK_LOG, with this machine's absolute paths
  hooks  PreToolUse on Read|Edit|MultiEdit|Write|Bash|PowerShell -> `relatehack-hook claude-code` (lesson pointers)
         Stop -> `relatehack-hook reindex` (new code becomes anchorable, drift becomes visible)
         SessionStart on compact -> `relatehack-hook forget` (lessons shown before compaction can show again)
Both are added to the repo's .git/info/exclude (git's local, uncommitted ignore list), so they can't be
committed by accident in a repo whose .gitignore doesn't cover them.
settings.local.json is Claude Code's per-machine, uncommitted settings file. Existing keys and hooks are
kept; running setup twice changes nothing. MCP servers are registered with `claude mcp add`, which the
command prints rather than runs.
"""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path, PureWindowsPath

MATCHER = "Read|Edit|MultiEdit|Write|Bash|PowerShell"
BEGIN, END = "<!-- relatehack:lessons begin -->", "<!-- relatehack:lessons end -->"
# What the agent needs to be told for the lessons to work: without it the hook's pointers are shown but no
# feedback is sent and nothing new is learned, so eval 2 has nothing to count (found rolling out to a second
# project, 2026-11-13). Kept in step with this repo's own CLAUDE.md section.
LESSONS_BLOCK = """## Lessons (relatehack)

The relatehack hook shows lesson pointers before Read, Edit, Bash and PowerShell calls, and the
`relatehack-lessons` MCP tools write them.
- When you make a mistake, hit surprising behaviour, or the user corrects you about specific code, call
  `remember`: one line, anchored to the symbols it's about. Use `reindex` first if the code is new this turn.
- When the hook shows a lesson, send `feedback` for it with the file you were changing as `path`:
  - `helped` if it changed what you did (this also re-verifies it against the current code, so only send it when
    you actually checked the lesson still holds);
  - `not_applicable` if it couldn't inform this change, even if it's correct (this never counts against the
    lesson);
  - `wrong` if it's false (this retires it), or `supersede` it if you know the correct version.
- When a shell command fails or surprises you because of the environment (execution policy, a missing `.cmd`
  shim, Git Bash path mangling, a tool that behaves differently here), `remember` it with a command anchor:
  `cmd:<program>` plus any arguments it depends on (`cmd:git push --force`), and `where` (`os:windows`,
  `shell:powershell`) when it only holds there. If it holds for every project on this machine, tell the user they
  can share it with `relatehack promote <id>`; never promote it yourself.
- Don't write lessons about the task in hand, only about how the code behaves.
"""


class SetupError(RuntimeError):
    pass


def _check_exes() -> str:
    """The hook must exist and run: PreToolUse fails open, so a missing or broken exe just means lessons stop
    showing, silently (found dogfooding, 2026-11-13: a Windows reinstall deleted relatehack-hook.exe and lessons
    vanished for an hour). Returns the hook's own report."""
    missing = [str(_exe(n)) for n in ("relatehack-hook", "relatehack-lessons-mcp", "relatehack-mcp")
               if not _exe(n).exists()]
    if missing:
        raise SetupError("missing entry points: " + ", ".join(missing) + ". Reinstall: uv pip install --python "
                         f"{Path(sys.executable).parent.parent} -e . (on Windows, first stop every relatehack MCP "
                         "server using this venv, or the reinstall fails on the locked .exe)")
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        out = subprocess.run([str(_exe("relatehack-hook")), "check"], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=60, **kw)
    except (OSError, subprocess.SubprocessError) as e:
        raise SetupError(f"relatehack-hook did not run: {e}") from e
    if out.returncode != 0 or "ok" not in out.stdout:
        raise SetupError(f"relatehack-hook check failed (exit {out.returncode}): "
                         f"{(out.stderr or out.stdout).strip()[:400]}")
    return out.stdout.strip()


def _claude_md(root: Path, name: str | None) -> dict:
    """Write LESSONS_BLOCK into root/<name> between markers (replacing an older marked block), or with no name
    just report whether the agent instructions are there. A file that already has its own unmarked section is
    left alone."""
    files = [root / "CLAUDE.md", root / "CLAUDE.local.md"]
    present = [f.name for f in files if f.exists() and (BEGIN in (t := f.read_text(encoding="utf-8"))
                                                        or "relatehack-lessons" in t)]
    if name is None:
        return {"status": "present" if present else "missing", "in": present}
    path = root / name
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    block = f"{BEGIN}\n{LESSONS_BLOCK}{END}\n"
    if BEGIN in text and END in text:
        head, rest = text.split(BEGIN, 1)
        new = head + block + rest.split(END, 1)[1].lstrip("\n")
    elif "relatehack-lessons" in text:
        return {"status": "present", "in": [name], "note": "unmarked section left as it is"}
    else:
        new = text + ("\n" if text and not text.endswith("\n") else "") + ("\n" if text else "") + block
    if new == text:
        return {"status": "unchanged", "in": [name]}
    path.write_text(new, encoding="utf-8")
    return {"status": "written", "in": [name]}
# Per-machine files that must never be committed to the repo being set up. They go in .git/info/exclude,
# git's local ignore list, so the repo's own .gitignore is left untouched.
LOCAL_ONLY = (".relatehack/", ".claude/settings.local.json")


def _exclude_locally(root: Path, extra: tuple = ()) -> str | None:
    """Add LOCAL_ONLY to the repo's .git/info/exclude. Returns the exclude file's path, or None outside git."""
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "--git-path", "info/exclude"],
                             capture_output=True, text=True, stdin=subprocess.DEVNULL, check=True, timeout=10, **kw)
    except (OSError, subprocess.SubprocessError):
        return None
    path = Path(out.stdout.strip())
    if not path.is_absolute():
        path = root / path
    path.parent.mkdir(parents=True, exist_ok=True)
    have = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    missing = [p for p in (*LOCAL_ONLY, *extra) if p not in have]
    if missing:
        with open(path, "a", encoding="utf-8") as f:
            if have and have[-1].strip():
                f.write("\n")
            f.write("# relatehack setup-claude: per-machine lesson store, hook log, local settings\n")
            f.write("".join(m + "\n" for m in missing))
    return str(path)


def _exe(name: str) -> Path:
    bin_dir = Path(sys.executable).parent
    return bin_dir / (name + (".exe" if sys.platform == "win32" else ""))


def _cmd(exe: str, *args: str, platform: str | None = None) -> str:
    """A hook command string. On Windows, Claude Code runs hook commands through Git Bash, which treats `\\`
    as an escape: `C:\\Users\\x\\y.exe` arrives as `C:Usersxy.exe` (found dogfooding, 2026-11-13). So the
    executable is written with forward slashes and double quotes, which Git Bash, cmd and PowerShell all
    accept."""
    if (platform or sys.platform) == "win32":
        return " ".join([f'"{PureWindowsPath(exe).as_posix()}"', *args])
    return " ".join(shlex.quote(p) for p in (exe, *args))


# The Stop reindex re-extracts the changed files and writes the store, which can pass 10 s on a big repo; Claude Code
# kills a hook at its timeout, and then that turn's code never reaches the graph. The lesson hooks stay at 10 s.
TIMEOUTS = {"Stop": 60}
DEFAULT_TIMEOUT = 10


def _ensure_hook(hooks: dict, event: str, matcher: str | None, command: str) -> bool:
    timeout = TIMEOUTS.get(event, DEFAULT_TIMEOUT)
    groups = hooks.setdefault(event, [])
    # Drop relatehack hook entries written by an earlier setup that differ from this one (a moved venv, the
    # broken Windows quoting, or an older matcher), so re-running setup repairs settings instead of stacking
    # duplicates. The matcher counts: when it grew Bash|PowerShell, the old Read|Edit group kept the same
    # command and every Read showed its lessons twice (found dogfooding, 2026-11-13).
    kept = []
    for g in groups:
        hs = g.get("hooks", [])
        mine_stale = [h for h in hs if "relatehack-hook" in h.get("command", "")
                      and (h.get("command") != command or g.get("matcher") != matcher
                           or h.get("timeout") != timeout)]
        if mine_stale:
            g["hooks"] = [h for h in hs if h not in mine_stale]
            if not g["hooks"]:
                continue  # the group held only our stale entry; anything else stays as the user wrote it
        kept.append(g)
    groups[:] = kept
    for g in groups:
        if g.get("matcher") == matcher and any(h.get("command") == command and h.get("timeout") == timeout
                                               for h in g.get("hooks", [])):
            return False
    group = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
    if matcher is not None:
        group = {"matcher": matcher, **group}
    groups.append(group)
    return True


def setup(root: Path, repo: str | None = None, store: str | None = None, index: bool = True,
          claude_md: str | None = None) -> dict:
    root = root.resolve()
    hook_check = _check_exes()
    repo = repo or root.name
    store_path = Path(store).resolve() if store else root / ".relatehack" / "graph.rl"
    store_path.parent.mkdir(parents=True, exist_ok=True)
    log = store_path.parent / "hook.jsonl"
    excluded = _exclude_locally(root)

    indexed = None
    if index:
        from . import env
        from .extract import extract_repo
        from .store import invariants
        from .store.ingest import BrokenAnchoredFiles, ingest
        with env.store(str(store_path), write=True) as con:
            ex = extract_repo(root, repo)
            try:
                ingest(con, ex)
                fails = invariants.check(con, ex)
                indexed = {"symbols": len(ex.symbols), "invariants": fails or "ok"}
            except BrokenAnchoredFiles as e:
                indexed = {"skipped": str(e)}
        seed = root / "lessons" / "seed.jsonl"
        if seed.is_file():  # lessons committed to the repo; dedupe makes re-importing harmless
            from .lessons import import_
            recs = [json.loads(x) for x in seed.read_text(encoding="utf-8").splitlines() if x.strip()]
            with env.store(str(store_path), write=True) as con:
                indexed["seed_lessons"] = import_(con, repo, recs, root=root)

    settings_path = root / ".claude" / "settings.local.json"
    settings_path.parent.mkdir(exist_ok=True)
    settings = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.exists() else {}
    before = json.dumps(settings, sort_keys=True)
    settings.setdefault("env", {}).update({
        "RELATEHACK_STORE": str(store_path), "RELATEHACK_REPO": repo, "RELATEHACK_ROOT": str(root),
        "RELATEHACK_HOOK_LOG": str(log)})
    hooks = settings.setdefault("hooks", {})
    hook_exe = str(_exe("relatehack-hook"))
    _ensure_hook(hooks, "PreToolUse", MATCHER, _cmd(hook_exe, "claude-code"))
    _ensure_hook(hooks, "Stop", None, _cmd(hook_exe, "reindex"))
    _ensure_hook(hooks, "SessionStart", "compact", _cmd(hook_exe, "forget"))
    changed = json.dumps(settings, sort_keys=True) != before
    if changed:
        settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")

    envs = f"-e RELATEHACK_STORE={store_path} -e RELATEHACK_REPO={repo} -e RELATEHACK_ROOT={root}"
    mcp = [f"claude mcp add --scope local relatehack-lessons {envs} -- {_exe('relatehack-lessons-mcp')}",
           # find_symbol's default vector arm needs embeddings (`relatehack index ... --embedder jina`);
           # callers, callees, blast_radius, symbol and source work on the plain index.
           f"claude mcp add --scope local relatehack-code -e RELATEHACK_STORE={store_path} -- {_exe('relatehack-mcp')}"]
    instructions = _claude_md(root, claude_md)
    if claude_md == "CLAUDE.local.md":
        _exclude_locally(root, extra=("CLAUDE.local.md",))
    return {"repo": repo, "store": str(store_path), "indexed": indexed, "git_excluded_in": excluded,
            "hook": hook_check, "settings": str(settings_path), "settings_changed": changed,
            "agent_instructions": instructions, "mcp_commands": mcp}
