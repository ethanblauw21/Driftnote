"""`relatehack setup-claude`: wire lessons into Claude Code for one repo on this machine.

It indexes the repo (no embeddings) into .relatehack/graph.rl and merges into .claude/settings.local.json:
  env    RELATEHACK_STORE / _REPO / _ROOT / _HOOK_LOG, with this machine's absolute paths
  hooks  PreToolUse on Read|Edit|MultiEdit|Write -> `relatehack-hook claude-code` (lesson pointers)
         Stop -> `relatehack-hook reindex` (new code becomes anchorable, drift becomes visible)
settings.local.json is Claude Code's per-machine, uncommitted settings file. Existing keys and hooks are
kept; running setup twice changes nothing. MCP servers are registered with `claude mcp add`, which the
command prints rather than runs.
"""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

MATCHER = "Read|Edit|MultiEdit|Write"


def _exe(name: str) -> Path:
    bin_dir = Path(sys.executable).parent
    return bin_dir / (name + (".exe" if sys.platform == "win32" else ""))


def _cmd(*parts: str) -> str:
    """A hook command string for the current OS shell."""
    if sys.platform == "win32":
        return " ".join(f'"{p}"' if " " in p else p for p in parts)
    return " ".join(shlex.quote(p) for p in parts)


def _ensure_hook(hooks: dict, event: str, matcher: str | None, command: str) -> bool:
    groups = hooks.setdefault(event, [])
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

    indexed = None
    if index:
        from . import env
        from .extract import extract_repo
        from .store import invariants
        from .store.ingest import ingest
        with env.store(str(store_path), write=True) as con:
            ex = extract_repo(root, repo)
            ingest(con, ex)
            fails = invariants.check(con, ex)
        indexed = {"symbols": len(ex.symbols), "invariants": fails or "ok"}
        seed = root / "lessons" / "seed.jsonl"
        if seed.is_file():  # lessons committed to the repo; dedupe makes re-importing harmless
            from .lessons import import_
            recs = [json.loads(x) for x in seed.read_text(encoding="utf-8").splitlines() if x.strip()]
            with env.store(str(store_path), write=True) as con:
                indexed["seed_lessons"] = import_(con, repo, recs)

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
    return {"repo": repo, "store": str(store_path), "indexed": indexed, "settings": str(settings_path),
            "settings_changed": changed, "mcp_commands": mcp}
