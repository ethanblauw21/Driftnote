"""`relatehack setup-claude`: wire lessons into Claude Code for one repo on this machine.

It indexes the repo (no embeddings) into .relatehack/graph.rl and merges into .claude/settings.local.json:
  env    RELATEHACK_STORE / _REPO / _ROOT / _HOOK_LOG, with this machine's absolute paths
  hooks  PreToolUse on Read|Edit|MultiEdit|Write|Bash|PowerShell -> `relatehack-hook claude-code` (lesson pointers)
         Stop -> `relatehack-hook reindex` (new code becomes anchorable, drift becomes visible)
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
# Per-machine files that must never be committed to the repo being set up. They go in .git/info/exclude,
# git's local ignore list, so the repo's own .gitignore is left untouched.
LOCAL_ONLY = (".relatehack/", ".claude/settings.local.json")


def _exclude_locally(root: Path) -> str | None:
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
    missing = [p for p in LOCAL_ONLY if p not in have]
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


def _ensure_hook(hooks: dict, event: str, matcher: str | None, command: str) -> bool:
    groups = hooks.setdefault(event, [])
    # Drop relatehack hook entries written by an earlier setup that differ from this one (a moved venv, the
    # broken Windows quoting, or an older matcher), so re-running setup repairs settings instead of stacking
    # duplicates. The matcher counts: when it grew Bash|PowerShell, the old Read|Edit group kept the same
    # command and every Read showed its lessons twice (found dogfooding, 2026-11-13).
    kept = []
    for g in groups:
        hs = g.get("hooks", [])
        mine_stale = [h for h in hs if "relatehack-hook" in h.get("command", "")
                      and (h.get("command") != command or g.get("matcher") != matcher)]
        if mine_stale:
            g["hooks"] = [h for h in hs if h not in mine_stale]
            if not g["hooks"]:
                continue  # the group held only our stale entry; anything else stays as the user wrote it
        kept.append(g)
    groups[:] = kept
    for g in groups:
        if g.get("matcher") == matcher and any(h.get("command") == command for h in g.get("hooks", [])):
            return False
    group = {"hooks": [{"type": "command", "command": command, "timeout": 10}]}
    if matcher is not None:
        group = {"matcher": matcher, **group}
    groups.append(group)
    return True


def setup(root: Path, repo: str | None = None, store: str | None = None, index: bool = True) -> dict:
    root = root.resolve()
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
    changed = json.dumps(settings, sort_keys=True) != before
    if changed:
        settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")

    envs = f"-e RELATEHACK_STORE={store_path} -e RELATEHACK_REPO={repo} -e RELATEHACK_ROOT={root}"
    mcp = [f"claude mcp add --scope local relatehack-lessons {envs} -- {_exe('relatehack-lessons-mcp')}",
           # find_symbol's default vector arm needs embeddings (`relatehack index ... --embedder jina`);
           # callers, callees, blast_radius, symbol and source work on the plain index.
           f"claude mcp add --scope local relatehack-code -e RELATEHACK_STORE={store_path} -- {_exe('relatehack-mcp')}"]
    return {"repo": repo, "store": str(store_path), "indexed": indexed, "git_excluded_in": excluded,
            "settings": str(settings_path),
            "settings_changed": changed, "mcp_commands": mcp}
