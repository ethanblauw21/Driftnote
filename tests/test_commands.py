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
    assert C.parse_where(["os:windows,shell:bash"]) == C.parse_where(["shell:bash", "os:windows"])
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


# ---- repo: and remote: scoping (docs/precision.md section 3) -------------------------------

@pytest.mark.parametrize("url,want", [
    ("git@github.com:Owner/Name.git", "github.com/owner/name"),
    ("https://github.com/owner/name", "github.com/owner/name"),
    ("https://user@github.com/owner/name.git/", "github.com/owner/name"),
    ("ssh://git@github.com:22/owner/name.git", "github.com/owner/name"),
    ("git@github.com:owner/*", "github.com/owner/*"),
    ("/srv/git/x.git", "/srv/git/x.git"),
])
def test_remotes_normalise_to_host_owner_name(url, want):
    assert C.normalise_remote(url) == want


def _git(root: Path, url: str | None) -> Path:
    (root / ".git").mkdir(parents=True)
    cfg = '[core]\n\tbare = false\n[remote "upstream"]\n\turl = https://github.com/someone-else/x\n'
    if url:
        cfg += f'[remote "origin"]\n\turl = {url}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
    (root / ".git" / "config").write_text(cfg + '[branch "main"]\n\tremote = origin\n')
    return root


def test_origin_is_read_from_git_config_in_a_checkout_and_a_worktree(tmp_path):
    main = _git(tmp_path / "main", "git@github.com:Other-Acct/tool.git")
    (main / "src").mkdir()
    assert C.origin(main / "src") == "github.com/other-acct/tool"  # from a subfolder: walks up
    # A worktree: .git is a file pointing at .git/worktrees/<name>, whose commondir points back at the main .git.
    wt_git = main / ".git" / "worktrees" / "wt"
    wt_git.mkdir(parents=True)
    (wt_git / "commondir").write_text("../..\n")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {wt_git}\n")
    assert C.origin(wt) == "github.com/other-acct/tool" and C.toplevel(wt) == wt.resolve()
    assert C.origin(_git(tmp_path / "no-origin", None)) is None  # only upstream: no origin
    assert C.origin(tmp_path / "nowhere") is None


def test_repo_and_remote_where_keys():
    assert C.parse_where(["remote:git@github.com:Acct/*", "repo:MyRepo"]) == "remote:github.com/acct/*,repo:myrepo"
    with pytest.raises(ValueError):
        C.parse_where(["remote:"])
    here = {**WIN, "repo": "fx", "remote": "github.com/acct/tool"}
    assert C.where_matches("remote:github.com/acct/*", here)
    assert not C.where_matches("remote:github.com/other/*", here)
    assert C.where_matches("repo:fx,remote:github.com/acct/tool", here)
    assert not C.where_matches("repo:other", here)
    assert not C.where_matches("remote:*", WIN)  # no origin known: a remote-scoped lesson doesn't show
    assert C.scoped("os:windows,remote:x") and C.scoped("repo:x") and not C.scoped("os:windows") \
        and not C.scoped(None)


def test_hook_scopes_command_lessons_to_the_repo_and_remote_it_runs_in(tmp_path, monkeypatch):
    mach = str(tmp_path / "home" / "user.rl")
    env.ensure_store(mach)
    with env.store(mach, write=True) as con:
        cred = L.remember(con, env.MACHINE_REPO, "gh's credential helper only serves the active account",
                          ["cmd:git fetch"], where=["remote:github.com/other-acct/*"])["id"]
        only = L.remember(con, env.MACHINE_REPO, "this project fetches from a mirror", ["cmd:git fetch"],
                          where=["repo:tool"])["id"]
    monkeypatch.setenv("RELATEHACK_USER_STORE", mach)
    theirs = _git(tmp_path / "tool", "git@github.com:other-acct/tool.git")
    mine = _git(tmp_path / "mine", "https://github.com/me/mine")
    cfg = hook.Config(store="")
    ev = {"tool": "Bash", "command": "git fetch origin", "shell": "bash"}
    shown = " ".join(hook.pointers_for(ev, cfg, cwd=str(theirs)))
    assert cred in shown and only in shown
    assert hook.pointers_for(ev, cfg, cwd=str(mine)) == []
    assert hook.pointers_for(ev, cfg, cwd=str(tmp_path)) == []  # not in a checkout: neither


def test_export_leaves_out_repo_and_remote_lessons_unless_asked(store):
    with env.store(store, write=True) as con:
        L.remember(con, "m", "anywhere", ["cmd:git fetch"])
        L.remember(con, "m", "one account", ["cmd:git fetch"], where=["remote:github.com/acct/*"])
        L.remember(con, "m", "one repo", ["cmd:git push"], where=["repo:m"])
        cur = con.cursor()
        assert [r["text"] for r in L.export(cur, "m")] == ["anywhere"]
        assert {r["text"] for r in L.export(cur, "m", include_remote=True)} == {"anywhere", "one account", "one repo"}


# ---- supersede --where (docs/next-session.md) ----------------------------------------------

def _where(store, lid):
    with env.store(store) as con:
        return L._rows(con.cursor(), "MATCH (:Lesson {id: $id})-[:ANCHORED]->(a:Anchor) RETURN a.where AS w",
                       {"id": lid})[0]["w"]


def test_supersede_where_rescopes_keeps_or_drops_and_refuses_bad_input_before_retiring(store):
    with env.store(store, write=True) as con:
        a = L.remember(con, "m", "gh's credential helper only serves the active account", ["cmd:git fetch"],
                       where=["host:box"])["id"]
        b = L.supersede(con, a, "gh's credential helper only serves the active account: switch first",
                        where=["remote:git@github.com:Other/*"])["id"]
        kept = L.supersede(con, b, "gh's credential helper serves only the active account; gh auth switch")["id"]
        for bad in (["remote:"], ["colour:red"], "os:plan9"):
            with pytest.raises(L.LessonError):
                L.supersede(con, kept, "never written", where=bad)
        assert L.lesson(con.cursor(), kept)["state"] == "active"  # a refused where retires nothing
        with pytest.raises(L.LessonError):  # where on a replacement with only code anchors
            L.supersede(con, kept, "never written", anchors=["README.md"], where=["os:windows"])
        assert L.lesson(con.cursor(), kept)["state"] == "active"
        free = L.supersede(con, kept, "gh serves only the active account", where=["anywhere"])["id"]
        glob = L.remember(con, "m", "Git Bash mangles git show <rev>:<path>", ["cmd:git show"])["id"]
        moved = L.supersede(con, glob, "Git Bash mangles git show <rev>:<path>: MSYS_NO_PATHCONV=1",
                            anchors=["cmd:git show *:*"], where="os:windows,shell:bash")["id"]
    assert _where(store, b) == "remote:github.com/other/*" and _where(store, kept) == "remote:github.com/other/*"
    assert _where(store, free) is None
    assert _where(store, moved) == "os:windows,shell:bash"
    ctx = {**WIN, "remote": "github.com/other/tool", "repo": "m"}
    with env.store(store) as con:
        assert [p.id for p in L.for_command(con.cursor(), "m", C.invocations("git fetch"), ctx)] == [free]


def test_supersede_where_from_the_cli_and_the_mcp_tool(tmp_path, monkeypatch):
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    proj = str(tmp_path / "g.rl")
    with env.store(proj, write=True) as con:
        ingest(con, extract_repo(root, "fx"))
        a = L.remember(con, "fx", "fetch needs the other account", ["cmd:git fetch"])["id"]
    monkeypatch.setenv("RELATEHACK_USER_STORE", "off")
    out = subprocess.run([sys.executable, "-m", "relatehack.cli", "supersede", a, "fetch needs the other account!",
                          "--where", "remote:github.com/other/*", "--where", "os:windows", "--store", proj,
                          "--root", str(root), "--repo", "fx"], capture_output=True, text=True,
                         env={**os.environ, "RELATEHACK_USER_STORE": "off"}, stdin=subprocess.DEVNULL, timeout=60)
    assert out.returncode == 0, out.stderr
    b = json.loads(out.stdout)["id"]
    assert _where(proj, b) == "os:windows,remote:github.com/other/*"
    mcp = lessons_mcp.build(lessons_mcp.Ctx(proj, "fx", root))
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert "where" in tools["supersede"].inputSchema["properties"]
    res = asyncio.run(mcp.call_tool("supersede", {"id": b, "text": "fetch needs the other account (any OS)",
                                                  "where": ["remote:github.com/other/*"]}))
    c = (res[1] if isinstance(res, tuple) else json.loads(res[0].text))["id"]
    assert _where(proj, c) == "remote:github.com/other/*"


# ---- argument globs (docs/precision.md section 4) -----------------------------------------

@pytest.mark.parametrize("cmd,shell,hit", [
    ("git show HEAD:src/x.py", "bash", True),
    ("git show HEAD~2:README.md --stat", "bash", True),
    ('git show "HEAD:src/my file.py"', "bash", True),  # quotes are stripped before matching
    ("git show 'main:a.py'", "bash", True),
    ("git show 'HEAD:src/x.py'", "powershell", True),
    ("git show HEAD", "bash", False),  # the form that works fine under Git Bash: no lesson
    ("git show --stat abc123", "bash", False),
    ("git show C:\\x", "bash", True),  # a Windows path has a colon too; unusual enough to accept (judged)
    ("git log HEAD:src/x.py", "bash", False),  # the program and the literal args still have to match
])
def test_a_star_argument_is_a_glob_against_one_argument(cmd, shell, hit):
    inv = C.invocations(cmd, shell)[0]
    want = C.parse_ref("cmd:git show *:*")
    assert (inv.name == want[0] and C.args_match(want[1], inv.args)) is hit


def test_glob_details():
    assert C.parse_ref("cmd:git show *:*") == ("git", ["show", "*:*"])
    assert C.args_match(["add", "*"], ["add", "src/x.py"])  # a literal * now matches any one argument
    assert not C.args_match(["add", "*"], ["add"])  # ...but still needs one
    assert C.args_match(["*.PS1"], ["-File", "deploy.ps1"])  # case-insensitive
    assert not C.args_match(["*:*"], ["HEAD", "src/x.py"])  # one argument, not across two
    assert C.args_match(["a?b"], ["A?B"]) and not C.args_match(["a?b"], ["axb"])  # only * is a wildcard
    assert C.args_match(["[x]*"], ["[x]y"]) and not C.args_match(["[x]*"], ["xy"])
    assert C.args_match(["push", "--force*"], ["push", "origin", "--force-with-lease"])
    assert not C.args_match(["--force*", "push"], ["push", "--force"])  # order still matters


def test_hook_shows_the_git_show_lesson_only_for_the_rev_path_form(store):
    with env.store(store, write=True) as con:
        lid = L.remember(con, "m", "Git Bash mangles git show <rev>:<path>: prefix MSYS_NO_PATHCONV=1",
                         ["cmd:git show *:*"], where=["os:windows", "shell:bash"])["id"]
    assert [p.id for p in _for(store, "m", "git show HEAD:src/x.py | head", WIN)] == [lid]
    assert _for(store, "m", "git show HEAD", WIN) == []
    assert _for(store, "m", "git show HEAD:src/x.py", WIN, shell="powershell") == []
    assert _for(store, "m", "git show HEAD:src/x.py", LINUX) == []


def test_promote_finds_the_project_store_or_says_which_flag_to_pass(tmp_path):
    """Dogfood friction, 2026-11-17: promote needed --store .relatehack/graph.rl and its error didn't say so."""
    e = {**os.environ, "RELATEHACK_USER_STORE": str(tmp_path / "home" / "user.rl")}

    def promote(*args, cwd):
        return subprocess.run([sys.executable, "-m", "relatehack.cli", "promote", *args], capture_output=True,
                              text=True, env=e, cwd=cwd, stdin=subprocess.DEVNULL, timeout=60)
    out = promote("L-00000000", cwd=tmp_path)
    assert out.returncode != 0 and "--store" in out.stderr and ".relatehack/graph.rl" in out.stderr
    out = promote("L-00000000", "--store", str(tmp_path / "nope.rl"), cwd=tmp_path)
    assert out.returncode != 0 and "no store at" in out.stderr and not (tmp_path / "nope.rl").exists()
    proj = tmp_path / "p"
    store = proj / ".relatehack" / "graph.rl"
    store.parent.mkdir(parents=True)
    env.ensure_store(str(store))
    with env.store(str(store), write=True) as con:
        lid = L.remember(con, "p", "npx needs the .cmd shim", ["cmd:npx"])["id"]
    out = promote(lid, cwd=proj)  # no --store: the project's own store is found
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["id"] == lid
