"""Command anchors: parsing command lines, lessons on programs, the machine store, the hook on Bash/PowerShell."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from relatehack import commands as C, env, hook, lessons as L, lessons_mcp
from relatehack.extract import extract_repo
from relatehack.store.ingest import ingest

FIXTURE = Path(__file__).parent / "conformance" / "py_basic"
HOOK = [sys.executable, "-m", "relatehack.hook"]
WIN, LINUX = {"os": "windows", "host": "box"}, {"os": "linux", "host": "box"}


def _names(cmd, shell="bash"):
    return [(i.name, i.shell) for i in C.invocations(cmd, shell)]


@pytest.mark.parametrize("cmd,shell,want", [
    ("cd /x && FOO=1 npx tsc --noEmit | tee out.txt; git push", "bash",
     [("cd", "bash"), ("npx", "bash"), ("tee", "bash"), ("git", "bash")]),
    ('powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-ChildItem C:\\x | Select-Object Name"', "bash",
     [("powershell", "bash"), ("get-childitem", "powershell"), ("select-object", "powershell")]),
    ("pwsh -File .\\scripts\\deploy.ps1 -Env prod", "bash", [("pwsh", "bash"), ("deploy.ps1", "powershell")]),
    ("sudo -u bob python -m pytest -q 2>&1 | tail -3", "bash", [("python", "bash"), ("tail", "bash")]),
    ('echo "a;b && c" && C:/Tools/NPX.CMD run', "bash", [("echo", "bash"), ("npx", "bash")]),
    ('& "C:\\Program Files\\Git\\bin\\git.exe" status; Set-ExecutionPolicy -Scope Process Bypass', "powershell",
     [("git", "powershell"), ("set-executionpolicy", "powershell")]),
    ('cmd /c "npm.cmd install"', "bash", [("cmd", "bash"), ("npm", "bash")]),
    ('for f in *.py; do black "$f"; done', "bash", [("black", "bash")]),
    ("if git diff --quiet; then make build; fi", "bash", [("git", "bash"), ("make", "bash")]),
    ("x=$(git rev-parse HEAD) && echo $x", "bash", [("git", "bash"), ("echo", "bash")]),
    ("bash -c 'npm test && npx eslint .'", "bash", [("bash", "bash"), ("npm", "bash"), ("npx", "bash")]),
    ('git commit -m "fix: a; b | c"', "bash", [("git", "bash")]),
    ("Write-Host `$notavar; Get-Date", "powershell", [("write-host", "powershell"), ("get-date", "powershell")]),
    ('echo "unbalanced', "bash", [("echo", "bash")]),
    ("", "bash", []),
])
def test_invocations(cmd, shell, want):
    assert _names(cmd, shell) == want


def test_refs_where_and_args():
    assert C.parse_ref("cmd:Git push --force") == ("git", ["push", "--force"])
    assert C.parse_ref("cmd:C:\\Tools\\npx.cmd") == ("npx", [])
    with pytest.raises(ValueError):
        C.parse_ref("cmd:")
    assert C.parse_where(["shell:PowerShell", "os:windows"]) == "os:windows,shell:powershell"
    assert C.parse_where("host:this").startswith("host:")
    assert C.parse_where(None) is None and C.parse_where([]) is None
    for bad in (["os:beos"], ["shell:fish"], ["colour:red"], ["os"]):
        with pytest.raises(ValueError):
            C.parse_where(bad)
    assert C.args_match(["push", "--force"], ["push", "origin", "--force"])
    assert not C.args_match(["--force", "push"], ["push", "--force"])  # order matters
    assert C.args_match(["-ExecutionPolicy"], ["-executionpolicy", "Bypass"])  # case-insensitive
    assert C.where_matches("os:windows,shell:powershell", {**WIN, "shell": "powershell"})
    assert not C.where_matches("os:windows,shell:powershell", {**WIN, "shell": "bash"})


@pytest.fixture
def store(tmp_path):
    path = str(tmp_path / "s.rl")
    env.ensure_store(path)
    return path


def _for(path, repo, cmd, ctx, shell="bash"):
    with env.store(path) as con:
        return L.for_command(con.cursor(), repo, C.invocations(cmd, shell), ctx)


def test_command_lessons_match_program_args_and_where(store):
    with env.store(store, write=True) as con:
        npx = L.remember(con, "m", "from Git Bash call npx.cmd, not npx", ["cmd:npx"], where=["os:windows"])["id"]
        force = L.remember(con, "m", "never force-push main", ["cmd:git push --force"])["id"]
        pol = L.remember(con, "m", "execution policy blocks unsigned scripts: use -ExecutionPolicy Bypass -File",
                         ["cmd:powershell", "cmd:pwsh"], where=["os:windows"])["id"]
    assert [p.id for p in _for(store, "m", "npx tsc", WIN)] == [npx]
    assert _for(store, "m", "npx tsc", LINUX) == []
    assert [p.id for p in _for(store, "m", "git push origin main --force", LINUX)] == [force]
    assert _for(store, "m", "git push origin main", LINUX) == []
    assert [p.id for p in _for(store, "m", "pwsh -File x.ps1", WIN)] == [pol]
    assert _for(store, "m", "npx tsc", WIN, shell="powershell")[0].id == npx  # where has no shell: any shell
    p = _for(store, "m", "C:\\Tools\\npx.cmd tsc", WIN)[0]
    assert p.status == "fresh" and p.dir == "command" and "on npx (os:windows)" in p.line()
    assert _for(store, "other-repo", "npx tsc", WIN) == []


def test_where_is_part_of_identity_and_supersede_keeps_it(store):
    with env.store(store, write=True) as con:
        a = L.remember(con, "m", "use the .cmd shim for npx", ["cmd:npx"], where=["os:windows"])
        b = L.remember(con, "m", "use the .cmd shim for npx", ["cmd:npx"], where=["os:windows"])
        c = L.remember(con, "m", "use the .cmd shim for npx", ["cmd:npx"])
        assert (a["action"], b["action"], c["action"]) == ("created", "reinforced", "created")
        new = L.supersede(con, a["id"], "use the npx.cmd shim from Git Bash")
        with pytest.raises(L.LessonError):
            L.remember(con, "m", "where needs a command anchor", ["cmd:npx"], where=["os:plan9"])
    assert [p.id for p in _for(store, "m", "npx x", WIN)] == sorted([new["id"], c["id"]], key=lambda i: i != new["id"])
    assert [p.id for p in _for(store, "m", "npx x", LINUX)] == [c["id"]]


def test_feedback_export_and_import(store, tmp_path):
    with env.store(store, write=True) as con:
        lid = L.remember(con, "m", "npm ci needs the lockfile committed", ["cmd:npm ci"], kind="fact")["id"]
        L.remember(con, "m", "this box's proxy breaks pip", ["cmd:pip"], where=["host:this"])
        L.remember(con, "m", "pwsh 5.1 has no && operator", ["cmd:powershell"], where=["os:windows"])
        fb = L.feedback(con, lid, "helped")
        assert fb["reverified"] == [f"{lid}:0"]
        out = L.export(con.cursor(), "m")
    assert [r["anchors"] for r in out] == [["cmd:npm ci"], ["cmd:powershell"]]  # host-scoped stays on the machine
    assert out[1]["where"] == "os:windows"
    other = str(tmp_path / "o.rl")
    env.ensure_store(other)
    with env.store(other, write=True) as con:
        assert L.import_(con, "m", out, dry_run=True)["would_import"] == 2
        assert L.import_(con, "m", out)["created"] == 2
    assert [p.text for p in _for(other, "m", "powershell -c x", WIN)] == ["pwsh 5.1 has no && operator"]


def test_reindex_keeps_command_anchors(tmp_path):
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    s = str(tmp_path / "g.rl")
    with env.store(s, write=True) as con:
        ingest(con, extract_repo(root, "fx"))
        lid = L.remember(con, "fx", "run tests with python -m pytest", ["cmd:pytest"], polarity="do")["id"]
        ingest(con, extract_repo(root, "fx"))  # the sweep only touches :Code
        assert L.lesson(con.cursor(), lid)["status"] == "fresh"
    assert [p.id for p in _for(s, "fx", "pytest -q", LINUX)] == [lid]


def test_hook_reads_project_and_machine_stores(tmp_path, monkeypatch):
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    proj, mach = str(tmp_path / "g.rl"), str(tmp_path / "home" / "user.rl")
    with env.store(proj, write=True) as con:
        ingest(con, extract_repo(root, "fx"))
        pl = L.remember(con, "fx", "this repo's tests need -p no:cacheprovider", ["cmd:pytest"])["id"]
    env.ensure_store(mach)
    with env.store(mach, write=True) as con:
        ml = L.remember(con, env.MACHINE_REPO, "pytest here needs the venv's python", ["cmd:pytest"])["id"]
        L.remember(con, env.MACHINE_REPO, "never on this machine", ["cmd:pytest"], where=["host:not-this-one"])
    monkeypatch.setenv("RELATEHACK_USER_STORE", mach)
    log = tmp_path / "hook.jsonl"
    cfg = hook.Config(store=proj, repo="fx", root=root, log=str(log))
    lines = hook.pointers_for({"tool": "Bash", "command": "cd x && pytest -q", "shell": "bash"}, cfg)
    assert pl in lines[0] and ml in lines[1] and lines[2] == hook.LEGEND and len(lines) == 3  # project first
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["commands"] == ["cd", "pytest"] and rec["outcome"] == "ok" and len(rec["shown"]) == 2
    assert hook.pointers_for({"tool": "Bash", "command": "ls -la", "shell": "bash"}, cfg) == []

    # Claude Code, outside any configured project: the machine store still answers, as a subprocess.
    e = {k: v for k, v in os.environ.items() if not k.startswith("RELATEHACK_")}
    e["RELATEHACK_USER_STORE"] = mach
    payload = {"hook_event_name": "PreToolUse", "tool_name": "PowerShell", "cwd": str(tmp_path),
               "tool_input": {"command": "pytest -q"}}
    out = subprocess.run(HOOK + ["claude-code"], input=json.dumps(payload), capture_output=True, text=True,
                         env=e, timeout=60, stdin=None)
    ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
    assert ctx.startswith(f'<relatehack-lesson id="{ml}">') and pl not in ctx


def test_agents_write_to_the_project_and_only_the_user_promotes(tmp_path, monkeypatch):
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    proj, mach = str(tmp_path / "g.rl"), str(tmp_path / "home" / "user.rl")
    with env.store(proj, write=True) as con:
        ingest(con, extract_repo(root, "fx"))
    monkeypatch.setenv("RELATEHACK_USER_STORE", mach)
    mcp = lessons_mcp.build(lessons_mcp.Ctx(proj, "fx", root))

    def call(name, **args):
        out = asyncio.run(mcp.call_tool(name, args))
        return out[1] if isinstance(out, tuple) else json.loads(out[0].text)

    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert "scope" not in tools["remember"].inputSchema["properties"]  # no agent path into the machine store
    m = call("remember", text="Set-ExecutionPolicy needs -Scope Process here", anchors=["cmd:set-executionpolicy"],
             where=["shell:powershell"])
    assert m["store"] == "project" and not Path(mach).exists()
    got = call("lessons_for", command="Set-ExecutionPolicy Bypass", shell="powershell")
    assert got["programs"] == ["set-executionpolicy"] and [x["id"] for x in got["lessons"]] == [m["id"]]
    assert call("lessons_for", command="Set-ExecutionPolicy Bypass", shell="bash")["lessons"] == []

    # The user promotes it (CLI); then the machine copy is what every project sees, and tools reach it by id.
    code = call("remember", text="step must not swallow fail", anchors=["pkg/core.py::Engine.step"])
    out = subprocess.run([sys.executable, "-m", "relatehack.cli", "promote", m["id"], "--store", proj],
                         capture_output=True, text=True, env={**os.environ, "RELATEHACK_USER_STORE": mach},
                         stdin=subprocess.DEVNULL, timeout=60)
    mid = json.loads(out.stdout)["machine_id"]
    with env.store(proj) as con:
        assert L.lesson(con.cursor(), m["id"])["state"] == "promoted"
        with pytest.raises(L.LessonError):
            with env.store(mach, write=True) as mcon:
                L.promote(con, mcon, code["id"])  # code anchors can't leave the project
    got = call("lessons_for", command="Set-ExecutionPolicy Bypass", shell="powershell")["lessons"]
    assert [(x["id"], x["store"]) for x in got] == [(mid, "machine")]
    assert call("lesson", id=mid)["status"] == "fresh"
    assert call("feedback", id=mid, outcome="helped")["reverified"]
    assert [x["id"] for x in call("list_lessons", scope="machine")["lessons"]] == [mid]
    new = call("supersede", id=mid, text="Set-ExecutionPolicy: use -Scope Process, never LocalMachine")
    assert call("lesson", id=new["id"])["supersedes"] == [mid]


def test_powershell_aliases_count_as_their_cmdlets(store):
    invs = C.invocations('powershell -Command "Get-CimInstance Win32_Process | ? Name -eq x | ft"', "bash")
    assert [(i.name, i.also) for i in invs] == [("powershell", []), ("get-ciminstance", []),
                                                ("?", ["where-object"]), ("ft", ["format-table"])]
    assert C.invocations("ls -la", "bash")[0].also == []  # bash ls is just ls
    with env.store(store, write=True) as con:
        wo = L.remember(con, "m", "Where-Object on 5.1 can't take -Not without a property", ["cmd:where-object"])["id"]
        curl = L.remember(con, "m", "in Windows PowerShell 5.1, curl is Invoke-WebRequest: use curl.exe",
                          ["cmd:curl"], where=["shell:powershell"])["id"]
    assert [p.id for p in _for(store, "m", "gps | ? CPU", WIN, shell="powershell")] == [wo]
    assert [p.id for p in _for(store, "m", "curl https://x", WIN, shell="powershell")] == [curl]
    assert _for(store, "m", "curl https://x", WIN) == []  # in bash, curl is curl
