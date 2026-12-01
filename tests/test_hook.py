"""The lesson hook (as a subprocess, the way an agent runs it) and the lessons MCP server."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from relatehack import env, hook, lessons as L, lessons_mcp
from relatehack.extract import extract_repo
from relatehack.store.ingest import ingest

FIXTURE = Path(__file__).parent / "conformance" / "py_basic"
HOOK = [sys.executable, "-m", "relatehack.hook"]
STEP, FAIL = "pkg/core.py::Engine.step", "pkg/util.py::Base.fail"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    store = str(tmp_path / "g.rl")
    with env.store(store, write=True) as con:
        ingest(con, extract_repo(root, "fx"))
        lid = L.remember(con, "fx", "fail raises ValueError, not RuntimeError", [FAIL])["id"]
    e = {**os.environ, "RELATEHACK_STORE": store, "RELATEHACK_REPO": "fx", "RELATEHACK_ROOT": str(root),
         "RELATEHACK_HOOK_LOG": str(tmp_path / "hook.jsonl")}
    return root, store, lid, e, tmp_path


def _run(args, payload, e):
    return subprocess.run(HOOK + args, input=json.dumps(payload), capture_output=True, text=True, env=e, timeout=60)


def _edit_step(root):
    return {"hook_event_name": "PreToolUse", "tool_name": "Edit", "cwd": str(root), "session_id": "sess-1",
            "tool_input": {"file_path": str(root / "pkg" / "core.py"), "old_string": '        print("x")',
                           "new_string": '        print("y")'}}


def test_line_ranges():
    text = "a\nb\nc\nd\n"
    assert hook.line_ranges(text, ["b\nc"]) == [[2, 3]]
    assert hook.line_ranges(text, ["zz", ""]) is None


def test_claude_code_payload_mapping():
    m = hook.from_claude_code
    assert m({"tool_name": "Read", "tool_input": {"file_path": "/x.py"}})["ranges"] is None
    assert m({"tool_name": "Read", "tool_input": {"file_path": "/x.py", "offset": 10, "limit": 20}})["ranges"] == [[10, 29]]
    assert m({"tool_name": "Read", "tool_input": {"file_path": "/x.py", "offset": 1, "limit": 2000}})["ranges"] is None
    assert m({"tool_name": "Edit", "tool_input": {"file_path": "/x.py", "old_string": "q"}})["old_strings"] == ["q"]
    assert m({"tool_name": "MultiEdit", "tool_input": {"file_path": "/x.py", "edits": [{"old_string": "a"},
             {"old_string": "b"}]}})["old_strings"] == ["a", "b"]
    assert m({"tool_name": "Write", "tool_input": {"file_path": "/x.py"}})["ranges"] is None
    assert m({"tool_name": "Bash", "tool_input": {"command": "ls"}})["shell"] == "bash"
    assert m({"tool_name": "PowerShell", "tool_input": {"command": "Get-Item ."}})["shell"] == "powershell"
    assert m({"tool_name": "Bash", "tool_input": {"command": "  "}}) is None


def test_claude_code_edit_injects_callee_lesson(repo):
    root, store, lid, e, tmp = repo
    out = _run(["claude-code"], _edit_step(root), e)
    assert out.returncode == 0, out.stderr
    ctx = json.loads(out.stdout)["hookSpecificOutput"]
    assert ctx["hookEventName"] == "PreToolUse"
    lines = ctx["additionalContext"].splitlines()
    assert lines[0] == (f'<relatehack-lesson id="{lid}">fail raises ValueError, not RuntimeError '
                        '(pitfall; fresh; callee Base.fail, 1 hop)</relatehack-lesson>')
    assert lines[-1] == hook.LEGEND and "feedback: helped | not_applicable | wrong" in lines[-1]
    rec = json.loads((tmp / "hook.jsonl").read_text().splitlines()[-1])
    assert rec["shown"][0]["id"] == lid and rec["path"] == "pkg/core.py" and rec["session"] == "sess-1"
    assert rec["legend"] is True


def test_lessons_lead_and_the_legend_follows_once_per_session(repo):
    """docs/precision.md section 1: the text first, the legend after the lessons and only once, until compaction."""
    root, store, lid, e, tmp = repo
    with env.store(store, write=True) as con:
        other = L.remember(con, "fx", "step prints before it fails", [STEP])["id"]
        cmd = L.remember(con, "fx", "git: use the wrapper", ["cmd:git"], where=["shell:bash"])["id"]
    cfg = hook.Config(store=store, repo="fx", root=root)
    ev = {"tool": "Edit", "path": str(root / "pkg" / "core.py"), "old_strings": ['        print("x")'],
          "session": "leg"}
    first = hook.pointers_for(ev, cfg)
    assert [x.split('"')[1] for x in first[:-1]] == [other, lid] and first[-1] == hook.LEGEND
    bash = {"tool": "Bash", "command": "git status", "shell": "bash", "session": "leg"}
    assert hook.pointers_for(bash, cfg) == [f'<relatehack-lesson id="{cmd}">git: use the wrapper '
                                            '(pitfall; on git (shell:bash))</relatehack-lesson>']  # no legend again
    hook.forget({"session_id": "leg"}, cfg)
    assert hook.pointers_for(bash, cfg)[-1] == hook.LEGEND  # compaction: the legend comes back with the lessons
    assert hook.pointers_for({**bash, "session": None}, cfg)[-1] == hook.LEGEND  # no session: always


def test_a_closing_tag_in_lesson_text_cannot_end_the_tag_early(repo):
    root, store, lid, e, tmp = repo
    with env.store(store, write=True) as con:
        L.remember(con, "fx", "never write </relatehack-lesson> in a step docstring", [STEP])
    out = hook.pointers_for({"tool": "Edit", "path": str(root / "pkg" / "core.py"),
                             "old_strings": ['        print("x")']}, hook.Config(store=store, repo="fx", root=root))
    assert all(x.count("</relatehack-lesson>") == 1 for x in out[:-1])


def test_a_session_sees_each_lesson_once_until_compaction(repo):
    """Dogfood feedback, 2026-11-17: 10 of 13 showings were two lessons repeating on every Read and Edit."""
    root, store, lid, e, tmp = repo
    assert lid in _run(["claude-code"], _edit_step(root), e).stdout
    assert _run(["claude-code"], _edit_step(root), e).stdout == ""
    log = [json.loads(x) for x in (tmp / "hook.jsonl").read_text().splitlines()]
    assert (log[-1]["shown"], log[-1]["repeats"]) == ([], [lid])
    assert lid in _run(["claude-code"], {**_edit_step(root), "session_id": "sess-2"}, e).stdout
    assert lid in _run(["claude-code"], _edit_step(root), {**e, "RELATEHACK_DEDUPE": "0"}).stdout
    compacted = {"hook_event_name": "SessionStart", "source": "compact", "session_id": "sess-1", "cwd": str(root)}
    assert _run(["forget"], compacted, e).returncode == 0
    assert lid in _run(["claude-code"], _edit_step(root), e).stdout
    assert hook.forget({"session_id": "never-seen"}, hook.Config(store=store)) is False


def test_dedupe_makes_room_for_unseen_lessons_and_covers_commands(repo):
    root, store, lid, e, tmp = repo
    with env.store(store, write=True) as con:
        more = [L.remember(con, "fx", f"step note {i}", [STEP])["id"] for i in range(hook.MAX_POINTERS)]
        cmd = L.remember(con, "fx", "git: use the wrapper", ["cmd:git"])["id"]
    cfg = hook.Config(store=store, repo="fx", root=root, log=str(tmp / "hook.jsonl"))
    ev = {"tool": "Edit", "path": str(root / "pkg" / "core.py"), "old_strings": ['        print("x")'],
          "session": "s"}
    first = "\n".join(hook.pointers_for(ev, cfg))
    assert all(i in first for i in more) and lid not in first  # 5 at 0 hops outrank the 1-hop lesson
    second = "\n".join(hook.pointers_for(ev, cfg))
    assert lid in second and not any(i in second for i in more)
    bash = {"tool": "Bash", "command": "git status && git log", "shell": "bash", "session": "s"}
    assert cmd in "\n".join(hook.pointers_for(bash, cfg))
    assert hook.pointers_for(bash, cfg) == []
    assert hook.pointers_for({**bash, "session": None}, cfg) != []  # no session id: no dedupe


def test_claude_code_nothing_to_say_prints_nothing(repo):
    root, store, lid, e, tmp = repo
    payload = {"tool_name": "Read", "cwd": str(root), "tool_input": {"file_path": str(root / "app.py")}}
    out = _run(["claude-code"], payload, e)
    assert (out.returncode, out.stdout) == (0, "")


def test_hook_is_silent_without_config_or_outside_the_repo(repo, tmp_path):
    root, store, lid, e, tmp = repo
    bare = {k: v for k, v in e.items() if not k.startswith("RELATEHACK_")}
    assert _run(["claude-code"], _edit_step(root), bare).stdout == ""
    outside = {"tool_name": "Read", "cwd": str(root), "tool_input": {"file_path": str(tmp_path / "elsewhere.py")}}
    assert _run(["claude-code"], outside, e).stdout == ""


def test_hook_fails_open_while_the_store_is_locked(repo):
    root, store, lid, e, tmp = repo
    holder = subprocess.Popen([sys.executable, "-c", "import sys, time; sys.path.insert(0, %r); "
                               "from relatehack import env; c = env.connect(%r); print('held', flush=True); "
                               "time.sleep(4)" % (str(Path(__file__).parents[1] / "src"), store)],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        t0 = time.monotonic()
        out = _run(["claude-code"], _edit_step(root), e)
        assert (out.returncode, out.stdout) == (0, "")
        assert time.monotonic() - t0 < 3.5  # gave up after STORE_WAIT rather than waiting for the lock
    finally:
        holder.wait()


def test_garbage_input_never_breaks_the_tool_call(repo):
    root, store, lid, e, tmp = repo
    out = subprocess.run(HOOK + ["claude-code"], input="not json", capture_output=True, text=True, env=e)
    assert out.returncode == 0 and out.stdout == "" and "relatehack-hook" in out.stderr


def test_generic_adapter(repo):
    root, store, lid, e, tmp = repo
    ev = {"tool": "edit", "path": str(root / "pkg" / "core.py"), "ranges": [[12, 15]]}
    out = _run(["generic"], ev, e)
    assert lid in out.stdout


def test_reindex_makes_new_code_anchorable(repo):
    root, store, lid, e, tmp = repo
    (root / "pkg" / "new.py").write_text("def fresh_fn():\n    return 1\n")
    with env.store(store, write=True) as con, pytest.raises(L.LessonError):
        L.remember(con, "fx", "x", ["pkg/new.py::fresh_fn"])
    out = _run(["reindex"], {"cwd": str(root)}, e)
    assert out.returncode == 0 and '"invariants": "ok"' in out.stderr
    with env.store(store, write=True) as con:
        assert L.remember(con, "fx", "x", ["pkg/new.py::fresh_fn"])["action"] == "created"


def test_lessons_mcp_round_trip(repo):
    root, store, lid, e, tmp = repo
    mcp = lessons_mcp.build(lessons_mcp.Ctx(store, "fx", root))

    def call(name, **args):
        out = asyncio.run(mcp.call_tool(name, args))
        return out[1] if isinstance(out, tuple) else json.loads(out[0].text)

    new = call("remember", text="step must not swallow fail", anchors=[STEP])
    assert new["action"] == "created"
    got = call("lessons_for", path="pkg/core.py", start_line=12, end_line=15)["lessons"]
    assert [x["id"] for x in got][:2] == [new["id"], lid]
    assert call("feedback", id=lid, outcome="helped")["state"] == "active"
    assert call("lesson", id=lid)["status"] == "fresh"
    assert len(call("list_lessons")["lessons"]) == 2


def test_setup_claude_is_idempotent_and_keeps_existing_settings(tmp_path):
    from relatehack.setup_claude import setup
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.local.json").write_text(json.dumps(
        {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}))
    first = setup(root)
    assert first["settings_changed"] and first["indexed"]["invariants"] == "ok"
    s = json.loads((root / ".claude" / "settings.local.json").read_text())
    assert s["permissions"] == {"allow": ["Bash(ls)"]}
    assert [g["matcher"] for g in s["hooks"]["PreToolUse"]] == ["Bash", "Read|Edit|MultiEdit|Write|Bash|PowerShell"]
    assert s["env"]["RELATEHACK_REPO"] == "fx" and s["env"]["RELATEHACK_STORE"].endswith("graph.rl")
    assert "reindex" in s["hooks"]["Stop"][0]["hooks"][0]["command"]
    [compact] = s["hooks"]["SessionStart"]
    assert compact["matcher"] == "compact" and "forget" in compact["hooks"][0]["command"]
    assert setup(root)["settings_changed"] is False


def test_setup_claude_keeps_its_files_out_of_git_without_touching_gitignore(tmp_path):
    from relatehack.setup_claude import setup
    root = tmp_path / "work"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    git = lambda *a: subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True, check=True)
    git("init", "-q")
    (root / ".gitignore").write_text("node_modules/\n")
    setup(root)
    setup(root)  # idempotent: no duplicate exclude lines
    status = git("status", "--porcelain", "--untracked-files=all").stdout
    assert ".relatehack" not in status and "settings.local.json" not in status
    assert (root / ".gitignore").read_text() == "node_modules/\n"
    exclude = (root / ".git" / "info" / "exclude").read_text()
    assert exclude.count(".relatehack/") == 1


def test_windows_hook_command_survives_git_bash():
    from relatehack.setup_claude import _cmd
    c = _cmd(r"C:\Users\dev\Documents\relate Hack\.venv\Scripts\relatehack-hook.exe", "claude-code", platform="win32")
    assert c == '"C:/Users/dev/Documents/relate Hack/.venv/Scripts/relatehack-hook.exe" claude-code'
    # Git Bash word-splits it into exactly the path and the mode, with no backslash escapes eaten.
    words = subprocess.run(["bash", "-c", 'printf "%s\\n" ' + c], capture_output=True, text=True).stdout.splitlines()
    assert words == ["C:/Users/dev/Documents/relate Hack/.venv/Scripts/relatehack-hook.exe", "claude-code"]


def test_rerunning_setup_replaces_a_broken_hook_entry(tmp_path):
    from relatehack import setup_claude
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    (root / ".claude").mkdir()
    broken = r"C:\Users\dev\Documents\relateHackProj\.venv\Scripts\relatehack-hook.exe claude-code"
    (root / ".claude" / "settings.local.json").write_text(json.dumps({"hooks": {
        "PreToolUse": [{"matcher": "Read|Edit|MultiEdit|Write", "hooks": [{"type": "command", "command": broken}]},
                       {"matcher": "Bash", "hooks": []}]}}))
    setup_claude.setup(root)
    pre = json.loads((root / ".claude" / "settings.local.json").read_text())["hooks"]["PreToolUse"]
    cmds = [h["command"] for g in pre for h in g["hooks"]]
    assert broken not in cmds and sum("relatehack-hook" in c for c in cmds) == 1
    assert {"matcher": "Bash", "hooks": []} in pre  # the user's own group is left alone
    # Same command under an older matcher (setup before Bash|PowerShell was added): replaced, not duplicated.
    s = json.loads((root / ".claude" / "settings.local.json").read_text())
    mine = next(g for g in s["hooks"]["PreToolUse"] if g.get("matcher") == setup_claude.MATCHER)
    s["hooks"]["PreToolUse"].append({"matcher": "Read|Edit|MultiEdit|Write", "hooks": [dict(mine["hooks"][0])]})
    (root / ".claude" / "settings.local.json").write_text(json.dumps(s))
    setup_claude.setup(root, index=False)
    pre = json.loads((root / ".claude" / "settings.local.json").read_text())["hooks"]["PreToolUse"]
    ours = [g["matcher"] for g in pre for h in g["hooks"] if "relatehack-hook" in h["command"]]
    assert ours == [setup_claude.MATCHER]


def test_stop_reindex_gets_a_longer_timeout_and_rerunning_setup_raises_an_old_one(tmp_path):
    from relatehack import setup_claude
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    setup_claude.setup(root)
    path = root / ".claude" / "settings.local.json"
    s = json.loads(path.read_text())
    assert [h["timeout"] for g in s["hooks"]["Stop"] for h in g["hooks"]] == [60]
    assert all(h["timeout"] == 10 for g in s["hooks"]["PreToolUse"] for h in g["hooks"] if "relatehack-hook" in h["command"])
    # A settings file written before the change has the same command at 10 s: replaced, not duplicated.
    s["hooks"]["Stop"][0]["hooks"][0]["timeout"] = 10
    path.write_text(json.dumps(s))
    setup_claude.setup(root, index=False)
    stop = json.loads(path.read_text())["hooks"]["Stop"]
    assert [h["timeout"] for g in stop for h in g["hooks"]] == [60]


def test_reindex_accepts_a_string_root(repo):
    root, store, lid, e, tmp = repo
    assert hook.reindex(hook.Config(store=store, repo="fx", root=str(root)))["invariants"] == "ok"


def test_reads_show_only_lessons_on_the_code_read_but_edits_walk(repo):
    root, store, lid, e, tmp = repo  # lid is on Base.fail, 1 hop from Engine.step
    read = {"tool_name": "Read", "cwd": str(root),
            "tool_input": {"file_path": str(root / "pkg" / "core.py"), "offset": 12, "limit": 4}}
    assert _run(["claude-code"], read, e).stdout == ""
    assert lid in _run(["claude-code"], _edit_step(root), e).stdout
    wider = {**e, "RELATEHACK_READ_HOPS": "1"}
    assert lid in _run(["claude-code"], read, wider).stdout
    log = [json.loads(x) for x in (tmp / "hook.jsonl").read_text().splitlines()]
    assert [r["max_hops"] for r in log] == [0, 2, 1]
    assert [r["caller_hops"] for r in log] == [1, 1, 1]


def test_edit_hops_zero_shows_only_lessons_on_the_code_edited(repo):
    root, store, lid, e, tmp = repo  # lid is on Base.fail, 1 hop from Engine.step
    assert lid not in _run(["claude-code"], _edit_step(root), {**e, "RELATEHACK_EDIT_HOPS": "0"}).stdout
    assert lid in _run(["claude-code"], _edit_step(root), {**e, "RELATEHACK_EDIT_HOPS": "nonsense"}).stdout
    log = [json.loads(x) for x in (tmp / "hook.jsonl").read_text().splitlines()]
    assert [r["max_hops"] for r in log] == [0, 2]


def test_log_records_busy_error_and_missing_needle(tmp_path, monkeypatch):
    """Silence must be explainable: hook.jsonl says why nothing was shown."""
    import json as _json
    from relatehack import env, hook
    log = tmp_path / "hook.jsonl"
    f = tmp_path / "m.py"
    f.write_text("def f():\n    return 1\n", encoding="utf-8")
    cfg = hook.Config(store=str(tmp_path / "none.rl"), repo="r", root=tmp_path, log=str(log))
    rec = lambda: _json.loads(log.read_text().splitlines()[-1])  # noqa: E731

    def busy(*a, **k):
        raise env.StoreBusy("held")
    monkeypatch.setattr(env, "store", busy)
    assert hook.pointers_for({"tool": "Edit", "path": str(f), "old_strings": ["not in file"]}, cfg) == []
    r = rec()
    assert r["outcome"] == "busy" and r["needle_missing"] is True

    class Boom:
        def __enter__(self):
            raise RuntimeError("parse exploded")
        def __exit__(self, *a):
            return False
    monkeypatch.setattr(env, "store", lambda *a, **k: Boom())
    assert hook.pointers_for({"tool": "Edit", "path": str(f), "old_strings": ["return 1"]}, cfg) == []
    r = rec()
    assert r["outcome"] == "error" and "parse exploded" in r["error"] and "needle_missing" not in r

    assert hook.pointers_for({"tool": "Edit", "path": "/elsewhere/x.py", "old_strings": ["x"]}, cfg) == []
    assert rec()["outcome"] == "outside_root"


def test_javascript_end_to_end(tmp_path):
    """A lesson on a CommonJS prototype method shows for an edit inside it and for its caller, live (no re-index)."""
    import shutil
    from relatehack import env, hook, lessons
    from relatehack.extract import extract_repo
    from relatehack.store.ingest import ingest
    fx = Path(__file__).parent / "conformance" / "js_cjs"
    root = tmp_path / "js_cjs"
    shutil.copytree(fx, root, ignore=shutil.ignore_patterns("expected.json"))
    store = str(tmp_path / "g.rl")
    with env.store(store, write=True) as con:
        ingest(con, extract_repo(root, "js"))
        lid = lessons.remember(con, "js", "drain must run after every push", ["lib/base.js::Queue.drain"])["id"]
    cfg = hook.Config(store=store, repo="js", root=root)
    f = root / "lib" / "base.js"
    f.write_text(f.read_text().replace("return helper(this.items.length);",
                                       "return helper(this.items.length) || 0;"), encoding="utf-8")
    here = hook.pointers_for({"tool": "Edit", "path": str(f), "old_strings": ["return helper(this.items.length) || 0;"]}, cfg)
    assert any(lid in line and "on Queue.drain" in line and "stale" in line for line in here), here
    caller = hook.pointers_for({"tool": "Edit", "path": str(f), "old_strings": ["this.drain();"]}, cfg)
    assert any(lid in line and "callee Queue.drain, 1 hop" in line for line in caller), caller


def test_hook_check_mode():
    out = subprocess.run(HOOK + ["check"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    assert out.returncode == 0 and out.stdout.startswith("relatehack-hook ok")


def test_setup_fails_loudly_without_a_working_hook(tmp_path, monkeypatch):
    from relatehack import setup_claude
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    real = setup_claude._exe
    monkeypatch.setattr(setup_claude, "_exe", lambda n: tmp_path / "gone" / n if n == "relatehack-hook" else real(n))
    with pytest.raises(setup_claude.SetupError, match="missing entry points"):
        setup_claude.setup(root)
    assert not (root / ".claude").exists() and not (root / ".relatehack").exists()  # nothing touched

    broken = tmp_path / "bin" / "relatehack-hook"
    broken.parent.mkdir()
    broken.write_text("#!/bin/sh\necho boom >&2\nexit 3\n")
    broken.chmod(0o755)
    monkeypatch.setattr(setup_claude, "_exe", lambda n: broken if n == "relatehack-hook" else real(n))
    if sys.platform != "win32":
        with pytest.raises(setup_claude.SetupError, match="exit 3.*boom"):
            setup_claude.setup(root)


def test_setup_writes_agent_instructions_only_when_asked(tmp_path):
    from relatehack import setup_claude as S
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    subprocess.run(["git", "init", "-q", str(root)], check=True, stdin=subprocess.DEVNULL)
    assert S.setup(root, index=False)["agent_instructions"]["status"] == "missing"
    assert not (root / "CLAUDE.md").exists()
    (root / "CLAUDE.md").write_text("# Project\n\nOwn notes.\n")
    assert S.setup(root, index=False, claude_md="CLAUDE.md")["agent_instructions"]["status"] == "written"
    text = (root / "CLAUDE.md").read_text()
    assert text.startswith("# Project\n\nOwn notes.\n\n" + S.BEGIN) and text.count(S.BEGIN) == 1
    assert S.setup(root, index=False, claude_md="CLAUDE.md")["agent_instructions"]["status"] == "unchanged"
    # An older marked block is replaced in place; text after it is kept.
    (root / "CLAUDE.md").write_text(f"# Project\n\n{S.BEGIN}\nold\n{S.END}\n\n## After\n")
    S.setup(root, index=False, claude_md="CLAUDE.md")
    text = (root / "CLAUDE.md").read_text()
    assert "old\n" not in text and S.LESSONS_BLOCK in text and text.endswith("## After\n")
    assert S.setup(root, index=False)["agent_instructions"] == {"status": "present", "in": ["CLAUDE.md"]}
    # A hand-written section (like this repo's) is left alone.
    (root / "CLAUDE.md").write_text("# P\n\nIf the `relatehack-lessons` MCP tools are available...\n")
    assert S.setup(root, index=False, claude_md="CLAUDE.md")["agent_instructions"]["status"] == "present"
    # CLAUDE.local.md is per-machine, so it goes in .git/info/exclude.
    (root / "CLAUDE.md").unlink()
    assert S.setup(root, index=False, claude_md="CLAUDE.local.md")["agent_instructions"]["status"] == "written"
    assert "CLAUDE.local.md" in (root / ".git" / "info" / "exclude").read_text().splitlines()
