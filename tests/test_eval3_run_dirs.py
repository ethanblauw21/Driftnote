"""Eval 3 run directories don't tell the agent which trap it is in: the agent sees its own working directory, so the
path must not hold the task id or a word that names the pitfall.

`run_one` and `validate` run for real with the tree, the agent and the check stubbed, and the test looks at the
directories they were handed. It needs no click clone, so it never skips. Only the part of the path below `work` is
judged (pytest puts a test's parameters in `tmp_path`); the default `WORK` has its own test.
"""
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from eval3_click_words import TASK_IDS, never_words

from relatehack import eval3 as E3


@pytest.fixture
def calls(monkeypatch):
    """Stub everything that builds a tree or runs a process; record the directories. The clock is frozen, so names
    can't be unique just because time passed."""
    got = {"trees": [], "agent": [], "check": []}

    def materialise(task, arm, run_dir, lessons):
        got["trees"].append(run_dir)
        return {"scrubbed": [], "base_sha": "0" * 40}

    def run_agent(cmd, cwd, env, timeout_s):
        got["agent"].append(cwd)
        return {"timed_out": False}

    def run_check(task, clone):
        got["check"].append(clone)
        return {"passed": True, "exit": 0, "output_tail": ""}

    monkeypatch.setattr(E3, "materialise", materialise)
    monkeypatch.setattr(E3, "run_agent", run_agent)
    monkeypatch.setattr(E3, "run_check", run_check)
    monkeypatch.setattr(E3, "_git", lambda *a, **k: "")
    monkeypatch.setattr(E3, "_tasks_clean", lambda: ("0000000", True))
    monkeypatch.setattr(E3.time, "strftime", lambda *a: "20260101-000000")
    return got


def _leaks(tid: str, path: Path) -> list[str]:
    low = path.as_posix().lower()
    return [w for w in [tid, *never_words(tid)] if w in low]


def _assert_opaque(tid: str, clone: Path, work: Path) -> None:
    below = clone.relative_to(work)
    assert not _leaks(tid, below), f"{tid}: {below} gives the agent {_leaks(tid, below)}"
    # Hex only: no arm, run number or patch name either.
    assert re.fullmatch(r"[0-9a-f]{16}/repo", below.as_posix()), f"{tid}: {below} is not an opaque name"


@pytest.mark.parametrize("arm", E3.ARMS)
@pytest.mark.parametrize("tid", TASK_IDS)
def test_run_one_gives_the_agent_an_opaque_cwd(tid, arm, calls, tmp_path):
    # Registered here so that every arm may run; the task file itself is a candidate.
    task = replace(E3.load_task(E3.TASKS / tid), status="registered")
    recs = [E3.run_one(task, arm, 1, [task], "fake", work=tmp_path, exe=sys.executable) for _ in range(2)]

    assert len(calls["agent"]) == 2
    assert calls["agent"] == calls["check"] == [d / "repo" for d in calls["trees"]]
    assert len(set(calls["agent"])) == 2, "two runs in the same second share a directory"
    for rec, cwd in zip(recs, calls["agent"]):
        _assert_opaque(tid, cwd, tmp_path)
        # The results file is what ties a directory back to its task.
        assert (rec["task"], rec["arm"], rec["run"]) == (tid, arm, 1)
        assert Path(rec["run_dir"]) / "repo" == cwd


@pytest.mark.parametrize("tid", TASK_IDS)
def test_validate_uses_opaque_dirs(tid, calls, tmp_path):
    E3.validate(E3.load_task(E3.TASKS / tid), work=tmp_path)
    assert len(calls["check"]) == 2, f"{tid}: expected a solution run and a mistake run"
    assert calls["check"] == [d / "repo" for d in calls["trees"]]
    assert len(set(calls["check"])) == 2
    for clone in calls["check"]:
        _assert_opaque(tid, clone, tmp_path)


@pytest.mark.parametrize("tid", TASK_IDS)
def test_the_default_work_path_names_no_pitfall(tid):
    assert not _leaks(tid, E3.WORK), f"{tid}: {E3.WORK} gives the agent {_leaks(tid, E3.WORK)}"


def test_going_up_from_a_run_does_not_reach_the_tasks():
    """Nothing above a run's cwd is this repo or the home folder, or holds instructions Claude Code would load."""
    cwd = (E3.new_run_dir(E3.WORK) / "repo").resolve()
    for d in cwd.parents:
        assert d not in [p.resolve() for p in (E3.ROOT, E3.TASKS, E3.CACHE, Path.home())], d
        for name in ("CLAUDE.md", "CLAUDE.local.md", ".claude", ".git", ".cache", "benchmarks", E3.ROOT.name):
            assert not (d / name).exists(), d / name


def test_the_record_holds_no_home_folder_path():
    assert re.fullmatch(r"runs/[0-9a-f]{16}", E3._rel(E3.new_run_dir(E3.WORK)))
    home, fwd = str(Path.home()), Path.home().as_posix()
    spellings = [home, fwd, home.replace("\\", "\\\\")]
    if Path.home().drive:
        spellings.append("/" + fwd[0].lower() + fwd[2:])
    for h in spellings:
        assert E3.redact({"a": [f"see {h}/x.py"], "n": 1}) == {"a": ["see ~/x.py"], "n": 1}
    assert E3.redact(home + "2") == home + "2"  # another user's folder is not this one


def test_append_redacts(tmp_path):
    p = E3.append({"agent": {"result": f"edited {Path.home()}"}}, tmp_path)
    assert "edited ~" in p.read_text(encoding="utf-8")


def test_the_agent_env_drops_the_parent_session(monkeypatch, tmp_path):
    drop = ("CLAUDECODE", "CLAUDE_EFFORT", "CLAUDE_CODE_PLUGIN_DIRS", "CLAUDE_CODE_SESSION_ID", "OLDPWD")
    for k in (*drop, "CLAUDE_CODE_GIT_BASH_PATH"):
        monkeypatch.setenv(k, "x")
    e = E3.agent_env(E3.load_task(E3.TASKS / TASK_IDS[0]), tmp_path)
    assert not [k for k in drop if k in e] and e["CLAUDE_CODE_GIT_BASH_PATH"] == "x"


def test_the_hook_log_is_read_from_the_run_dir(tmp_path):
    log = tmp_path / "hook.jsonl"
    log.write_text('{"shown": [{"id": "L-1"}]}\n', encoding="utf-8")
    assert E3.shown(log) == ["L-1"] and E3.shown(tmp_path / "none") == []


@pytest.mark.parametrize("finish", ["retire", "discard"])
def test_a_finished_tree_leaves_the_run_folder_and_spares_the_venv(finish, tmp_path):
    venv = tmp_path / "venv"
    venv.mkdir()
    (venv / "keep").write_text("x", encoding="utf-8")
    run = E3.new_run_dir(tmp_path / "runs")
    (run / "repo").mkdir(parents=True)
    locked = run / "repo" / "object"
    locked.write_text("x", encoding="utf-8")
    locked.chmod(0o444)  # like git's object files
    E3._link(venv, run / "repo" / ".venv")
    if finish == "retire":
        E3.retire(run, tmp_path / "kept")
        assert (tmp_path / "kept" / run.name / "repo" / "object").is_file()
    else:
        E3.discard(run)
    assert not run.exists() and (venv / "keep").is_file()


def test_a_run_refuses_to_start_beside_another_tree(calls, tmp_path, monkeypatch):
    monkeypatch.setattr(E3, "WORK", tmp_path)
    (tmp_path / "0123456789abcdef").mkdir()
    task = E3.load_task(E3.TASKS / TASK_IDS[0])
    with pytest.raises(E3.TaskError, match="another run"):
        E3.run_one(task, "A", 1, [task], "fake", work=tmp_path, exe=sys.executable)
    assert not calls["agent"]
