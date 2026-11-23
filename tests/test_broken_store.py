"""A store Relate refuses to open must be loud, not silent (docs/decisions.md, 2026-11-23).

On 2026-11-19 one project store stopped opening (a WAL record at the checkpoint's own commit timestamp) and for
four days the hook, both MCP servers and the Stop re-index each logged the error and showed nothing. These tests
use a real unopenable file: a store whose bytes Relate rejects, not a mock of the error.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from relatehack import cli, env, hook, lessons_mcp, mcp_server
from relatehack.extract import extract_repo
from relatehack.store.ingest import ingest

FIXTURE = Path(__file__).parent / "conformance" / "py_basic"
HOOK = [sys.executable, "-m", "relatehack.hook"]


def _break(path: Path) -> None:
    """Overwrite a store with bytes Relate refuses ('not a Relate .rl bundle'), keeping the file in place."""
    path.write_bytes(b"\0" * 8192)


@pytest.fixture
def broken(tmp_path):
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    store = tmp_path / "g.rl"
    with env.store(str(store), write=True) as con:
        ingest(con, extract_repo(root, "fx"))
    _break(store)
    e = {**os.environ, "RELATEHACK_STORE": str(store), "RELATEHACK_REPO": "fx", "RELATEHACK_ROOT": str(root),
         "RELATEHACK_HOOK_LOG": str(tmp_path / "hook.jsonl"), "RELATEHACK_USER_STORE": "off"}
    return root, store, e, tmp_path


def _run(args, payload, e):
    return subprocess.run(HOOK + args, input=json.dumps(payload), capture_output=True, text=True, env=e, timeout=60)


def _log(tmp):
    return [json.loads(x) for x in (tmp / "hook.jsonl").read_text(encoding="utf-8").splitlines()]


# ---- env ----------------------------------------------------------------------------------

def test_unopenable_store_raises_store_broken(broken):
    _, store, _, _ = broken
    with pytest.raises(env.StoreBroken) as ei:
        env.connect_retry(str(store), read_only=True)
    msg = str(ei.value)
    assert str(store) in msg and "relatehack doctor" in msg and "not a Relate .rl bundle" in msg
    assert isinstance(ei.value, env.StoreUnavailable) and not isinstance(ei.value, env.StoreBusy)


def test_missing_store_is_not_broken(tmp_path):
    """A store that isn't there yet is a setup state, not damage: it keeps Relate's own error."""
    with pytest.raises(Exception) as ei:
        env.connect_retry(str(tmp_path / "nope.rl"), read_only=True)
    assert not isinstance(ei.value, env.StoreBroken)


def test_busy_is_still_busy(tmp_path):
    store = str(tmp_path / "b.rl")
    held = env.connect(store)
    try:
        code = ("import sys\nfrom relatehack import env\n"
                "try:\n    env.connect_retry(sys.argv[1], read_only=True, wait=0.2)\n"
                "except env.StoreBusy:\n    print('busy')\n"
                "except env.StoreBroken:\n    print('broken')\n")
        out = subprocess.run([sys.executable, "-c", code, store], capture_output=True, text=True, timeout=60,
                             stdin=subprocess.DEVNULL).stdout.strip()
    finally:
        held.close()
    assert out == "busy"


# ---- hook ---------------------------------------------------------------------------------

def test_hook_warns_once_per_session_on_a_broken_store(broken):
    root, store, e, tmp = broken
    edit = {"session_id": "s1", "tool_name": "Edit", "cwd": str(root),
            "tool_input": {"file_path": str(root / "pkg" / "core.py"), "old_string": "def step"}}
    first = _run(["claude-code"], edit, e)
    assert first.returncode == 0
    out = json.loads(first.stdout)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "<relatehack-error" in ctx and str(store) in ctx and "relatehack doctor" in ctx
    assert "lessons are off" in out["systemMessage"]  # the user sees it too, not just the agent
    assert _run(["claude-code"], edit, e).stdout == ""  # once per session
    other = _run(["claude-code"], {**edit, "session_id": "s2"}, e)
    assert "<relatehack-error" in other.stdout  # a new session is told again
    assert [r["outcome"] for r in _log(tmp)] == ["broken", "broken", "broken"]


def test_hook_warns_on_a_shell_command_too(broken):
    root, store, e, tmp = broken
    bash = {"session_id": "s1", "tool_name": "Bash", "cwd": str(root), "tool_input": {"command": "git status"}}
    r = _run(["claude-code"], bash, e)
    assert "<relatehack-error" in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert _log(tmp)[-1]["outcome"] == "broken"


def test_stop_reindex_reports_a_broken_store_to_the_user(broken):
    root, store, e, tmp = broken
    r = _run(["reindex"], {"session_id": "s1", "cwd": str(root)}, e)
    assert r.returncode == 0  # never block the stop
    assert "lessons are off" in json.loads(r.stdout)["systemMessage"]
    rec = _log(tmp)[-1]
    assert rec["mode"] == "reindex" and rec["outcome"] == "broken"


def test_hook_core_returns_the_warning(broken):
    root, store, _, tmp = broken
    cfg = hook.Config(store=str(store), repo="fx", root=root, log=str(tmp / "hook.jsonl"))
    lines = hook.pointers_for({"tool": "Read", "path": str(root / "pkg" / "core.py"), "ranges": None,
                               "session": "core"}, cfg)
    assert len(lines) == 1 and lines[0].startswith("<relatehack-error")


# ---- MCP servers --------------------------------------------------------------------------

def _call(mcp, name, **args):
    out = asyncio.run(mcp.call_tool(name, args))
    return out[1] if isinstance(out, tuple) else json.loads(out[0].text)


def test_lessons_mcp_tools_fail_with_the_remedy(broken):
    root, store, _, _ = broken
    mcp = lessons_mcp.build(lessons_mcp.Ctx(str(store), "fx", root))
    for name, args in [("list_lessons", {}), ("lessons_for", {"path": "pkg/core.py"}),
                       ("remember", {"text": "x", "anchors": ["pkg/core.py"]}), ("lesson", {"id": "L-0"})]:
        with pytest.raises(ToolError, match="relatehack doctor"):
            _call(mcp, name, **args)


def test_code_mcp_tools_fail_with_the_remedy(broken):
    root, store, _, _ = broken
    mcp = mcp_server.build(mcp_server.Server(str(store), "hash:32", {"fx": root}))
    with pytest.raises(ToolError, match="relatehack doctor"):
        _call(mcp, "callers", symbol="step")


# ---- doctor -------------------------------------------------------------------------------

def test_doctor(broken, tmp_path, capsys):
    _, store, _, _ = broken
    assert cli.main(["doctor", "--store", str(store)]) == 1
    out = capsys.readouterr().out
    assert "broken" in out and "not a Relate .rl bundle" in out and "docs/upkeep.md" in out

    good = tmp_path / "ok.rl"
    env.ensure_store(str(good))
    assert cli.main(["doctor", "--store", str(good)]) == 0
    assert "ok" in capsys.readouterr().out

    assert cli.main(["doctor", "--store", str(tmp_path / "absent.rl")]) == 1
    assert "missing" in capsys.readouterr().out


# ---- the cause: Relate's background checkpoint racing our next commit -----------------------

def test_a_writer_checkpoints_before_its_first_statement(tmp_path, monkeypatch):
    """Inherited WAL (a killed re-index never checkpoints) is folded in at open, before any of our commits, so
    our own statements can't push the WAL across Relate's 64 MB background checkpoint (see env.store)."""
    store = str(tmp_path / "w.rl")
    env.ensure_store(store)
    calls = []
    real = env.connect

    class Spy:
        def __init__(self, con):
            self.con = con
        def flush(self):
            calls.append("flush")
            self.con.flush()
        def execute(self, *a, **k):
            calls.append("execute")
            return self.con.execute(*a, **k)
        def __getattr__(self, name):
            return getattr(self.con, name)

    monkeypatch.setattr(env, "connect", lambda *a, **k: Spy(real(*a, **k)))
    with env.store(store, write=True) as con:
        con.execute("CREATE (:T {x: 1})")
    assert calls == ["flush", "execute"]
    calls.clear()
    with env.store(store) as con:  # a reader can't checkpoint (Relate refuses on read-only) and needn't
        con.execute("MATCH (t:T) RETURN t.x")
    assert calls == ["execute"]
