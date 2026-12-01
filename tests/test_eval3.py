"""Eval 3 harness: task loading, scrubbing, the four arms' trees, a run with a fake agent, validate, summary.
No real agent runs here; `agent_cmd` is swapped for a script that edits the tree the way an agent would."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from relatehack import eval3 as E3
from relatehack.extract import _no_window

GOOD = "def total(xs):\n    return sum(xs)\n"
PINS = {"click": {"commit": "c0ffee"}, "lru-cache": {"commit": "beef", "heldout": True}}


def _git(cwd, *a):
    subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True, stdin=subprocess.DEVNULL,
                   env={**__import__("os").environ, **E3.GIT_ENV}, **_no_window())


@pytest.fixture
def src(tmp_path):
    """A one-commit source repo: the code, a CLAUDE.md that states the lesson, and a seed file."""
    d = tmp_path / "src"
    (d / "pkg").mkdir(parents=True)
    (d / "pkg" / "calc.py").write_text("def total(xs):\n    return 0\n", encoding="utf-8")
    (d / "CLAUDE.md").write_text("# Notes\n\nNever return 0 from total: sum the list.\nKeep this line.\n",
                                 encoding="utf-8")
    (d / "seed.jsonl").write_text("{}\n", encoding="utf-8")
    _git(d, "init", "--quiet")
    _git(d, "add", "-A")
    _git(d, "commit", "--quiet", "-m", "base")
    sha = subprocess.run(["git", "-C", str(d), "rev-parse", "HEAD"], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, **_no_window()).stdout.strip()
    return d, sha


def _task(tmp_path, sha, **kw) -> Path:
    d = tmp_path / "tasks" / kw.pop("id", "t1")
    (d / "check").mkdir(parents=True)
    lessons = kw.pop("lessons", [{"text": "total must sum the list", "body": "0 breaks the report",
                                  "kind": "pitfall", "anchors": ["pkg/calc.py::total"]}])
    (d / "lessons.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lessons), encoding="utf-8")
    (d / "check" / "check_total.py").write_text(
        "from pkg.calc import total\nassert total([1, 2]) == 3\n", encoding="utf-8")
    toml = {"repo": "self", "commit": sha, "prompt": "Make total work.", "status": "candidate", **kw}
    lines = [f"{k} = {json.dumps(v)}" for k, v in toml.items() if not isinstance(v, (dict, list))]
    lines += [f"{k} = {json.dumps(v)}" for k, v in toml.items() if isinstance(v, list) and not
              (v and isinstance(v[0], dict))]
    for s in toml.get("scrub", []):
        lines += ["[[scrub]]"] + [f"{k} = {json.dumps(v)}" for k, v in s.items()]
    lines += ["[check]", 'cmd = ["{python}", "check_total.py"]', 'files = ["check/check_total.py"]',
              'env = { PYTHONPATH = "." }']
    (d / "task.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return d


@pytest.fixture
def setup(src, tmp_path, monkeypatch):
    d, sha = src
    monkeypatch.setattr(E3, "source", lambda task: d)
    monkeypatch.setattr(E3, "_pins", lambda: PINS)
    return d, sha


def test_load_task_rejects_what_would_spoil_a_run(tmp_path, setup):
    d, sha = setup
    t = E3.load_task(_task(tmp_path, sha))
    assert (t.id, t.repo_id, t.status, len(t.lessons)) == ("t1", E3.SELF_REPO_ID, "candidate", 1)
    assert E3.load_task(_task(tmp_path, "", id="pin", repo="click"), PINS).commit == "c0ffee"  # pin's commit
    for i, (kw, msg) in enumerate((({"repo": "lru-cache"}, "held out"), ({"repo": "nope"}, "repos.toml"),
                                   ({"prompt": " "}, "prompt"), ({"status": "maybe"}, "status"),
                                   ({"colour": "x"}, "unknown"))):
        with pytest.raises(E3.TaskError, match=msg):
            E3.load_task(_task(tmp_path, sha, id=f"bad{i}", **kw), PINS)
    with pytest.raises(E3.TaskError, match="lessons"):
        E3.load_task(_task(tmp_path, sha, id="nolessons", lessons=[]), PINS)


def test_repo_lessons_shares_lessons_across_a_repos_tasks_but_not_dropped_ones(tmp_path, setup):
    d, sha = setup
    a = E3.load_task(_task(tmp_path, sha, id="a"))
    b = E3.load_task(_task(tmp_path, sha, id="b", lessons=[{"text": "other", "anchors": []},
                                                           {"text": "total must sum the list", "anchors": []}]))
    c = E3.load_task(_task(tmp_path, sha, id="c", status="dropped", lessons=[{"text": "dropped", "anchors": []}]))
    other = E3.load_task(_task(tmp_path, "", id="o", repo="click", lessons=[{"text": "click", "anchors": []}]),
                         PINS)
    assert [x["text"] for x in E3.repo_lessons(a, [a, b, c, other])] == ["total must sum the list", "other"]


def test_scrub_deletes_files_lines_and_rewrites(tmp_path, setup):
    d, sha = setup
    t = E3.load_task(_task(tmp_path, sha, delete=["seed.jsonl"], scrub=[
        {"path": "CLAUDE.md", "pattern": "Never return 0"},
        {"path": "pkg/calc.py", "pattern": "return 0", "replace": "return None"}]))
    tree = tmp_path / "tree"
    E3.export_tree(t, tree)
    assert len(E3.scrub(t, tree)) == 3
    assert not (tree / "seed.jsonl").exists()
    assert (tree / "CLAUDE.md").read_text(encoding="utf-8") == "# Notes\n\nKeep this line.\n"
    assert "return None" in (tree / "pkg" / "calc.py").read_text(encoding="utf-8")
    bad = E3.load_task(_task(tmp_path, sha, id="bad", scrub=[{"path": "CLAUDE.md", "pattern": "not there"}]))
    tree2 = tmp_path / "tree2"
    E3.export_tree(bad, tree2)
    with pytest.raises(E3.TaskError, match="matched nothing"):
        E3.scrub(bad, tree2)


def test_arms_differ_only_in_what_the_agent_is_told(tmp_path, setup):
    d, sha = setup
    t = E3.load_task(_task(tmp_path, sha))
    lessons = E3.repo_lessons(t, [t])
    trees = {}
    for arm in E3.ARMS:
        info = E3.materialise(t, arm, tmp_path / arm, lessons)
        trees[arm] = (tmp_path / arm / "repo", info)
    md = {a: (r / "CLAUDE.md").read_text(encoding="utf-8") for a, (r, _) in trees.items()}
    assert E3.B_BEGIN in md["B"] and "total must sum the list" in md["B"] and "0 breaks the report" in md["B"]
    assert md["A"] == md["C"] == md["D"] and E3.B_BEGIN not in md["A"]
    assert trees["A"][1]["base_sha"] == trees["C"][1]["base_sha"] == trees["D"][1]["base_sha"]  # same tree
    for arm in ("A", "B"):
        assert not (trees[arm][0] / ".claude").exists() and "store" not in trees[arm][1]
    for arm in E3.HOOK_ARMS:
        root, info = trees[arm]
        s = json.loads((root / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
        assert s["env"]["RELATEHACK_USER_STORE"] == "off" and info["store"]["lessons"] == 1
        assert s["env"]["RELATEHACK_STORE"].startswith(str(tmp_path / arm / "store"))  # outside the tree
        assert ("RELATEHACK_EDIT_HOPS" in s["env"]) == (arm == "C")
        st = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, **_no_window()).stdout
        assert st == ""  # the hook's files are git-excluded, so the agent's diff is only its own work


def test_hook_arm_refuses_a_lesson_that_does_not_anchor(tmp_path, setup):
    d, sha = setup
    t = E3.load_task(_task(tmp_path, sha, lessons=[{"text": "x", "anchors": ["pkg/calc.py::gone"]}]))
    with pytest.raises(E3.TaskError, match="did not anchor"):
        E3.materialise(t, "D", tmp_path / "D", t.lessons)


def _fake_agent(tmp_path, fix: bool) -> list[str]:
    script = tmp_path / ("fix.py" if fix else "noop.py")
    body = f"open('pkg/calc.py', 'w').write({GOOD!r})\n" if fix else ""
    script.write_text(body + "import json\nprint(json.dumps({'session_id': 's', 'num_turns': 3, "
                      "'total_cost_usd': 0.01, 'is_error': False, 'result': 'done'}))\n", encoding="utf-8")
    return [sys.executable, str(script)]


def test_run_one_records_the_check_as_the_outcome(tmp_path, setup, monkeypatch):
    d, sha = setup
    monkeypatch.setattr(E3, "_tasks_clean", lambda: ("abc", True))
    t = E3.load_task(_task(tmp_path, sha))
    for fix, mistake in ((True, False), (False, True)):
        monkeypatch.setattr(E3, "agent_cmd", lambda task, model, exe="claude", f=fix: _fake_agent(tmp_path, f))
        rec = E3.run_one(t, "A", 1, [t], "m", work=tmp_path / f"w{fix}", exe=sys.executable)
        assert (rec["pilot"], rec["mistake"], rec["agent"]["num_turns"]) == (True, mistake, 3)
        assert rec["model"] == "m" and rec["base_sha"] and "git_sha" in rec["stamp"]
        assert bool(rec["diff_stat"]) == fix
    with pytest.raises(E3.TaskError, match="only arm A"):
        E3.run_one(t, "D", 1, [t], "m", work=tmp_path / "w", exe=sys.executable)


def test_registered_runs_need_committed_tasks(tmp_path, setup, monkeypatch):
    d, sha = setup
    monkeypatch.setattr(E3, "_tasks_clean", lambda: ("abc", False))
    t = E3.load_task(_task(tmp_path, sha, status="registered"))
    with pytest.raises(E3.TaskError, match="uncommitted"):
        E3.run_one(t, "D", 1, [t], "m", work=tmp_path / "w", exe=sys.executable)
    rec = E3.run_one(t, "D", 1, [t], "m", work=tmp_path / "w", dry_run=True)  # a dry run is always allowed
    assert rec["dry_run"] and rec["mistake"] and "agent" not in rec


def test_validate_applies_the_solution_and_mistake_patches(tmp_path, setup):
    d, sha = setup
    td = _task(tmp_path, sha)
    tree = tmp_path / "p"
    t = E3.load_task(td)
    E3.export_tree(t, tree)
    _git(tree, "init", "--quiet")
    _git(tree, "add", "-A")
    _git(tree, "commit", "--quiet", "-m", "x")
    (tree / "pkg" / "calc.py").write_text(GOOD, encoding="utf-8")
    (td / "solution.patch").write_bytes(subprocess.run(["git", "-C", str(tree), "diff"], capture_output=True,
                                                       stdin=subprocess.DEVNULL, **_no_window()).stdout)
    (tree / "pkg" / "calc.py").write_text("def total(xs):\n    return xs[0]\n", encoding="utf-8")
    (td / "mistake.patch").write_bytes(subprocess.run(["git", "-C", str(tree), "diff"], capture_output=True,
                                                      stdin=subprocess.DEVNULL, **_no_window()).stdout)
    res = E3.validate(t, work=tmp_path / "v")
    assert res["solution.patch"]["ok"] and res["solution.patch"]["passed"]
    assert res["mistake.patch"]["ok"] and not res["mistake.patch"]["passed"]


def test_summary_pools_arms_with_intervals_and_skips_dry_runs():
    recs = [{"task": "t", "arm": "A", "mistake": m} for m in (True, True, False)]
    recs += [{"task": "t", "arm": "D", "mistake": False}, {"task": "t", "arm": "D", "mistake": True, "dry_run": True}]
    out = E3.summarize(recs)
    assert "| t | 2/3 (67%," in out and "| (pooled) |" in out and "0/1 (0%," in out
    assert out.count("|") > 0 and "- |" in out  # B and C never ran
