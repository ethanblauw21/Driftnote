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
