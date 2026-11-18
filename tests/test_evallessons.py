"""Eval 2 joins hook showings to SAW reports correctly, and splits what the graph walk added from the 0-hop
baseline."""
import json

from relatehack import evallessons as E


def _call(at, session, path, shown, tool="Edit", **kw):
    return {"at": at, "session": session, "tool": tool, "path": path, "ms": 30.0, "outcome": "ok",
            "shown": [{"id": i, "status": "fresh", "hops": h, "dir": d} for i, h, d in shown], **kw}


def _rep(lesson, at, outcome, session="unattributed", path=None):
    return {"lesson": lesson, "session": session, "at": at, "outcome": outcome, "path": path, "note": ""}


def test_join_prefers_session_then_path_then_latest():
    calls = [_call(100, "s1", "a.py", [("L-1", 0, "here")]),
             _call(200, "s2", "b.py", [("L-1", 1, "callee")]),
             _call(300, "s2", "c.py", [("L-1", 2, "caller")])]
    shown, orphans = E.join(E.showings(calls), [_rep("L-1", 400, "helped", session="s1")])
    assert [s["outcome"] for s in shown] == ["helped", "unreported", "unreported"] and not orphans
    shown, _ = E.join(E.showings(calls), [_rep("L-1", 400, "helped", path="src/b.py")])
    assert [s["outcome"] for s in shown] == ["unreported", "helped", "unreported"]
    shown, _ = E.join(E.showings(calls), [_rep("L-1", 400, "not_applicable")])
    assert [s["outcome"] for s in shown] == ["unreported", "unreported", "not_applicable"]


def test_one_report_per_showing_and_window():
    calls = [_call(100, "s", "a.py", [("L-1", 0, "here")])]
    shown, orphans = E.join(E.showings(calls), [_rep("L-1", 150, "helped"), _rep("L-1", 160, "helped")])
    assert sum(s["outcome"] == "helped" for s in shown) == 1 and len(orphans) == 1
    _, orphans = E.join(E.showings(calls), [_rep("L-1", 100 + E.WINDOW_S + 5, "helped")])
    assert len(orphans) == 1  # too late to be about that showing
    _, orphans = E.join(E.showings(calls), [_rep("L-1", 50, "helped")])
    assert len(orphans) == 1  # a report can't precede its showing


def test_distinct_counts_each_session_lesson_pair_once():
    """Repeats within a session inflate shown and not_applicable (dogfood feedback, 2026-11-17)."""
    calls = [_call(100 + i, "s1", "a.py", [("L-1", 0, "here"), ("L-2", 0, "here")]) for i in range(3)]
    calls += [_call(200, "s2", "a.py", [("L-1", 0, "here")]), _call(210, None, "a.py", [("L-1", 0, "here")]),
              _call(220, None, "a.py", [("L-1", 0, "here")]), _call(230, "s1", "a.py", [], repeats=["L-1", "L-2"])]
    reps = [_rep("L-1", 150, "not_applicable", "s1"), _rep("L-1", 151, "helped", "s1"),
            _rep("L-2", 152, "not_applicable", "s1"), _rep("L-2", 153, "not_applicable", "s1")]
    res = E.run(calls, reps)
    assert (res["pointers"]["shown"], res["pointers"]["not_applicable"]) == (9, 3)
    d = res["distinct"]  # (s1, L-1) helped, (s1, L-2) n/a, (s2, L-1), and two showings with no session
    assert (d["shown"], d["helped"], d["not_applicable"], d["unreported"]) == (5, 1, 1, 3)
    assert res["calls"]["repeats_held_back"] == 2
    assert "| distinct (session, lesson) | 5 | 1 | 1 | 0 | 3 |" in E.render(res)


def test_run_splits_baseline_and_graph():
    calls = [_call(100, "s", "a.py", [("L-1", 0, "here"), ("L-2", 1, "callee"), ("L-3", 2, "caller")]),
             _call(110, "s", "a.py", [], tool="Read", outcome="busy"),
             {"at": 120, "session": "s", "tool": "Read", "path": "a.py", "shown": [], "ms": 20.0}]  # pre-#13 line
    reps = [_rep("L-1", 130, "helped", "s"), _rep("L-2", 131, "helped", "s"), _rep("L-3", 132, "not_applicable", "s")]
    res = E.run(calls, reps)
    assert res["baseline_0hop"]["helped"] == 1 and res["graph_added"]["helped"] == 1
    assert res["graph_added"]["not_applicable"] == 1
    assert res["graph_added"]["lessons_helped_only_via_graph"] == ["L-2"]
    assert set(res["by_hops"]) == {"here (0)", "callee (1)", "caller (2)"}
    assert res["calls"]["outcome"] == {"ok": 1, "busy": 1, "not logged (before PR #13)": 1}
    assert res["pointers"]["helped_rate"] == round(2 / 3, 3)
    lo, hi = res["pointers"]["helped_ci95"]
    assert 0 < lo < 2 / 3 < hi < 1
    assert "0-hop baseline" in E.render(res)
    cmd = E.run([_call(200, "s", None, [("L-9", 0, "command")], tool="Bash")], [_rep("L-9", 210, "helped", "s")])
    assert cmd["commands"]["helped"] == 1 and cmd["baseline_0hop"]["shown"] == 0 and "command" in cmd["by_hops"]


def test_by_lesson_counts_each_showing_once():
    calls = [_call(100, "s", "a.py", [("L-1", 0, "here"), ("L-2", 1, "callee")]),
             _call(200, "s", "b.py", [("L-1", 0, "here")]),
             _call(300, "s", "c.py", [("L-3", 2, "caller")])]
    reps = [_rep("L-1", 210, "helped", "s"), _rep("L-2", 220, "not_applicable", "s"), _rep("L-9", 230, "wrong", "s")]
    res = E.run(calls, reps)
    by = res["by_lesson"]
    one = by["L-1"]
    assert (one["shown"], one["helped"], one["unreported"], one["not_applicable"], one["wrong"]) == (2, 1, 1, 0, 0)
    assert by["L-2"]["shown"] == 1 and by["L-2"]["not_applicable"] == 1
    assert by["L-3"]["shown"] == 1 and by["L-3"]["unreported"] == 1
    assert "L-9" not in by  # reported but never shown: an orphan, not a lesson row
    assert list(by) == ["L-1", "L-2", "L-3"]  # most shown first, ties by id
    assert sum(b["shown"] for b in by.values()) == res["pointers"]["shown"]  # each showing counted once
    for o in E.OUTCOMES:
        assert sum(b[o] for b in by.values()) == res["pointers"][o]
    md = E.render(res)
    assert "| lesson | shown |" in md and any(ln.startswith("| L-1 | 2 | 1 |") for ln in md.splitlines())


def test_load_log_filters(tmp_path):
    log = tmp_path / "hook.jsonl"
    log.write_text("\n".join([json.dumps(_call(100, "keep", "a.py", [])), "not json",
                              json.dumps(_call(50, "keep", "a.py", [])), json.dumps(_call(200, "drop", "a.py", []))]))
    got = E.load_log(log, since=60, exclude_sessions={"drop"})
    assert [c["at"] for c in got] == [100]
    assert E.load_log(tmp_path / "missing.jsonl") == []


def test_reports_come_from_saw_edges(tmp_path):
    """End to end against a real store: feedback writes SAW, eval reads it back in seconds."""
    from relatehack import env, lessons as L
    from relatehack.extract import extract_repo
    from relatehack.store.ingest import ingest
    root = tmp_path / "r"
    root.mkdir()
    (root / "m.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    store = str(tmp_path / "s.rl")
    with env.store(store, write=True) as con:
        ingest(con, extract_repo(root, "r"))
        lid = L.remember(con, "r", "f returns one", ["m.py::f"])["id"]
        L.feedback(con, lid, "helped", session="s", path="m.py")
    with env.store(store) as con:
        reps = E.load_reports(con.cursor())
    assert len(reps) == 1 and reps[0]["lesson"] == lid and reps[0]["outcome"] == "helped"
    assert abs(reps[0]["at"] - __import__("time").time()) < 60


def test_save_writes_into_this_repo_only_for_this_repos_store_and_log(tmp_path):
    """docs/precision.md, Also queued: a work store's results must not land in this repo's benchmarks/results."""
    repo = tmp_path / "relateHackProj"
    (repo / ".relatehack").mkdir(parents=True)
    mine, log = repo / ".relatehack" / "graph.rl", repo / ".relatehack" / "hook.jsonl"
    work = tmp_path / "work-app" / ".relatehack" / "graph.rl"
    assert E.results_dir(mine, log, root=repo) == repo / "benchmarks" / "results"
    assert E.results_dir(work, log, root=repo) == work.parent / "eval"  # a work store
    assert E.results_dir(mine, tmp_path / "work-app" / "hook.jsonl", root=repo) == mine.parent / "eval"  # work log
    res = E.run([_call(100, "s", "a.py", [("L-1", 0, "here")])], [_rep("L-1", 150, "helped", session="s")])
    p = E.save(res, "before", work.parent / "eval")
    assert p == work.parent / "eval" / "before.json" and (work.parent / "eval" / "before.md").exists()
    for bad in ("../x", "a/b", "", ".."):
        try:
            E.save(res, bad, tmp_path)
        except ValueError:
            continue
        raise AssertionError(bad)
