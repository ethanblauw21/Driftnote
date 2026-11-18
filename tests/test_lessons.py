"""Lessons: the freshness mutation suite, hook retrieval, and the write operations.

Expected statuses are written from the definitions in docs/lessons-design.md, never from the output.
Every edit is checked twice: by the lazy working-tree check with no re-index, and after a re-index.

py_basic call graph (proven edges, confidence >= 0.9):
  Engine.start -> Engine.step (self, 0.9) -> Base.fail (inherited self, 0.9)
  Engine.start -> helper (import, 1.0)
"""

import os
import shutil
from pathlib import Path

import pytest

from relatehack import env, lessons as L
from relatehack.extract import extract_repo
from relatehack.store import invariants
from relatehack.store.ingest import ingest

FIXTURE = Path(__file__).parent / "conformance" / "py_basic"
START, STEP, FAIL, HELPER, MAKE = ("pkg/core.py::Engine.start", "pkg/core.py::Engine.step",
                                   "pkg/util.py::Base.fail", "pkg/util.py::helper", "pkg/core.py::make")


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "py_basic"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    w = World(root, str(tmp_path / "g.rl"))
    w.index()
    return w


class World:
    def __init__(self, root: Path, store: str):
        self.root, self.store = root, store

    def index(self):
        with env.store(self.store, write=True) as con:
            ex = extract_repo(self.root, "fx")
            ingest(con, ex)
            assert invariants.check(con, ex) == []

    def remember(self, text, anchors, **kw):
        with env.store(self.store, write=True) as con:
            return L.remember(con, "fx", text, anchors, **kw)

    def status(self, lid, live=True):
        with env.store(self.store) as con:
            cur = con.cursor()
            lv = L.Live(cur, "fx", self.root) if live else None
            return L.freshness(cur, [lid], lv)[lid]["status"]

    def both(self, lid):
        """(status from the lazy check before re-indexing, status after re-indexing with no overlay)."""
        live = self.status(lid, live=True)
        self.index()
        return live, self.status(lid, live=False)

    def edit(self, rel, old, new):
        p = self.root / rel
        text = p.read_text()
        assert old in text, f"{old!r} not in {rel}"
        p.write_text(text.replace(old, new, 1))

    def pointers(self, path, ranges, live=True, n=10):
        with env.store(self.store) as con:
            cur = con.cursor()
            lv = L.Live(cur, "fx", self.root) if live else None
            return L.for_location(cur, "fx", path, ranges, n=n, live=lv)


# ---- freshness mutation suite ------------------------------------------------------------

def test_untouched_is_fresh_and_settled_by_stat(world):
    lid = world.remember("start must call step before helper", [START])["id"]
    with env.store(world.store) as con:
        live = L.Live(con.cursor(), "fx", world.root)
        assert L.freshness(con.cursor(), [lid], live)[lid]["status"] == "fresh"
        assert live.tiers == {"stat": 1, "hash": 0, "parse": 0, "broken": 0}


def test_touch_without_content_change_is_fresh_and_settled_by_hash(world):
    lid = world.remember("start must call step before helper", [START])["id"]
    p = world.root / "pkg" / "core.py"
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    with env.store(world.store) as con:
        live = L.Live(con.cursor(), "fx", world.root)
        assert L.freshness(con.cursor(), [lid], live)[lid]["status"] == "fresh"
        assert live.tiers == {"stat": 0, "hash": 1, "parse": 0, "broken": 0}


def test_whitespace_and_move_keep_symbol_fresh(world):
    lid = world.remember("start must call step before helper", [START])["id"]
    world.edit("pkg/core.py", "class Engine(B):", "\n\n# moved down\nclass Engine(B):")
    world.edit("pkg/core.py", "        return helper(1)", "        return helper(1)   ")
    assert world.both(lid) == ("fresh", "fresh")


def test_body_edit_is_stale(world):
    lid = world.remember("start must call step before helper", [START])["id"]
    world.edit("pkg/core.py", "return helper(1)", "return helper(2)")
    assert world.both(lid) == ("stale", "stale")


def test_edit_to_another_function_in_the_same_file_keeps_lesson_fresh(world):
    lid = world.remember("start must call step before helper", [START])["id"]
    world.edit("pkg/core.py", "    return Engine()", "    return Engine()  # changed\n    pass")
    assert world.both(lid) == ("fresh", "fresh")


def test_file_anchor_goes_stale_on_any_edit_to_the_file(world):
    lid = world.remember("core.py must not import util at module level twice", ["pkg/core.py"])["id"]
    world.edit("pkg/core.py", "    return Engine()", "    return Engine()  # changed")
    assert world.both(lid) == ("stale", "stale")


def test_callee_edit_one_hop_drifts_after_index(world):
    lid = world.remember("start relies on helper returning its input", [START])["id"]
    world.edit("pkg/util.py", "    return n\n", "    return n + 1\n")
    # Drift needs the indexer's body_changed_at, so the lazy check can't see it yet (documented).
    assert world.both(lid) == ("fresh", "drifted")


def test_callee_edit_two_hops_drifts_and_names_the_dependency(world):
    lid = world.remember("start ends in fail on bad input", [START])["id"]
    fail_lid = world.remember("fail raises ValueError, not RuntimeError", [FAIL])["id"]
    world.edit("pkg/util.py", 'raise ValueError("no")', 'raise RuntimeError("no")')
    assert world.both(lid) == ("fresh", "drifted")
    assert world.status(fail_lid, live=False) == "stale"
    with env.store(world.store) as con:
        drift = L.freshness(con.cursor(), [lid])[lid]["drift"]
    assert drift == [{"dep": FAIL, "hops": 2}]


def test_callee_edit_before_the_lesson_was_written_is_not_drift(world):
    world.edit("pkg/util.py", "    return n\n", "    return n + 1\n")
    world.index()
    lid = world.remember("start relies on helper returning its input plus one", [START])["id"]
    world.index()
    assert world.status(lid, live=False) == "fresh"


def test_delete_is_orphaned_and_still_surfaces_in_its_file(world):
    lid = world.remember("helper must stay pure", [HELPER])["id"]
    world.edit("pkg/util.py", "def helper(n):\n    return n\n", "")
    assert world.status(lid, live=True) == "orphaned"
    got = world.pointers("pkg/util.py", [[1, 3]])
    assert [p.id for p in got] == [lid] and got[0].status == "orphaned"
    world.index()
    assert world.status(lid, live=False) == "orphaned"
    assert [p.id for p in world.pointers("pkg/util.py", [[1, 3]], live=False)] == [lid]


def test_move_to_another_file_is_orphaned_then_proposed_as_moved(world):
    lid = world.remember("helper must stay pure", [HELPER])["id"]
    world.edit("pkg/util.py", "def helper(n):\n    return n\n", "")
    (world.root / "pkg" / "extra.py").write_text("def helper(n):\n    return n\n")
    assert world.both(lid) == ("orphaned", "orphaned")
    with env.store(world.store) as con:
        props = L.reanchor_proposals(con.cursor(), "fx")
    assert [(p["was"], p["now"], p["reason"]) for p in props] == [(HELPER, "pkg/extra.py::helper", "moved")]
    with env.store(world.store, write=True) as con:
        assert L.reanchor(con, props[0]["anchor"], props[0]["now"])["carried_over"] is True
    assert world.status(lid, live=False) == "fresh"


def test_rename_is_proposed_by_shape_and_reanchors_fresh(world):
    lid = world.remember("helper must stay pure", [HELPER])["id"]
    world.edit("pkg/util.py", "def helper(n):", "def ident(n):")
    world.edit("pkg/core.py", "helper", "ident")
    world.edit("pkg/core.py", "helper(1)", "ident(1)")
    world.index()
    assert world.status(lid, live=False) == "orphaned"
    with env.store(world.store) as con:
        props = L.reanchor_proposals(con.cursor(), "fx")
    assert [(p["now"], p["reason"]) for p in props] == [("pkg/util.py::ident", "renamed")]
    with env.store(world.store, write=True) as con:
        L.reanchor(con, props[0]["anchor"], props[0]["now"])
    assert world.status(lid, live=False) == "fresh"


def test_rename_and_rewrite_stays_orphaned_with_no_proposal(world):
    lid = world.remember("helper must stay pure", [HELPER])["id"]
    world.edit("pkg/util.py", "def helper(n):\n    return n\n", "def ident(n):\n    return n * 2\n")
    world.edit("pkg/core.py", "helper", "ident")
    world.edit("pkg/core.py", "helper(1)", "ident(1)")
    world.index()
    assert world.status(lid, live=False) == "orphaned"
    with env.store(world.store) as con:
        assert L.reanchor_proposals(con.cursor(), "fx") == []


def test_deleted_file_orphans_its_lessons(world):
    lid = world.remember("helper must stay pure", [HELPER])["id"]
    (world.root / "pkg" / "util.py").unlink()
    assert world.status(lid, live=True) == "orphaned"


def test_worst_anchor_wins(world):
    lid = world.remember("start and make both build an Engine", [START, MAKE])["id"]
    world.edit("pkg/core.py", "    return Engine()", "    return Engine()  # changed\n    x = 1")
    assert world.both(lid) == ("stale", "stale")


# ---- hook retrieval ------------------------------------------------------------------------

def _lines(world, fqn):
    with env.store(world.store) as con:
        cur = con.cursor()
        cur.execute("MATCH (s:Symbol {fqn: $f}) RETURN s.start_line AS a, s.end_line AS b", {"f": fqn})
        r = cur.fetchall()[0]
    return [[r["a"], r["b"]]]


def test_edit_surfaces_caller_and_callee_lessons_one_way(world):
    on_start = world.remember("start must call step before helper", [START])["id"]
    on_fail = world.remember("fail raises ValueError, not RuntimeError", [FAIL])["id"]
    on_make = world.remember("make returns a fresh Engine every call", [MAKE])["id"]
    got = {p.id: p for p in world.pointers("pkg/core.py", _lines(world, STEP))}
    assert set(got) == {on_start, on_fail}  # make is in the same file but not a caller or callee of step
    assert (got[on_start].dir, got[on_start].hops) == ("caller", 1)
    assert (got[on_fail].dir, got[on_fail].hops) == ("callee", 1)
    assert on_make not in got


def test_enclosing_class_contributes_its_own_lessons_but_no_walk(world):
    on_class = world.remember("Engine subclasses must call super().__init__", ["pkg/core.py::Engine"])["id"]
    world.remember("make returns a fresh Engine every call", [MAKE])  # a caller of the class, not of step
    got = {p.id: p for p in world.pointers("pkg/core.py", _lines(world, STEP))}
    assert set(got) == {on_class} and got[on_class].dir == "inside" and got[on_class].score == 0.5
    assert got[on_class].line().startswith(f"{on_class}  pitfall  [fresh; inside Engine]")


def test_lesson_on_the_edited_symbol_ranks_first(world):
    on_step = world.remember("step must not swallow fail", [STEP])["id"]
    world.remember("fail raises ValueError, not RuntimeError", [FAIL])
    got = world.pointers("pkg/core.py", _lines(world, STEP))
    assert got[0].id == on_step and got[0].hops == 0 and got[0].score == 1.0


def test_two_hop_callee_is_reached_from_start(world):
    on_fail = world.remember("fail raises ValueError, not RuntimeError", [FAIL])["id"]
    got = {p.id: p for p in world.pointers("pkg/core.py", _lines(world, START))}
    assert (got[on_fail].dir, got[on_fail].hops) == ("callee", 2)


def test_callers_stop_at_one_hop_but_callees_go_to_two(world, monkeypatch):
    """docs/precision.md section 2: a 2-hop caller's lesson is about the caller's contract, not the edit."""
    on_start = world.remember("start must call step before helper", [START])["id"]
    on_step = world.remember("step must not swallow fail", [STEP])["id"]
    got = {p.id: p for p in world.pointers("pkg/util.py", _lines(world, FAIL))}
    assert set(got) == {on_step}  # start is 2 hops up (start -> step -> fail): cut
    assert (got[on_step].dir, got[on_step].hops) == ("caller", 1)
    with env.store(world.store) as con:  # the override puts the 2-hop walk back
        cur = con.cursor()
        wide = {p.id: p for p in L.for_location(cur, "fx", "pkg/util.py", _lines(world, FAIL), caller_hops=2)}
    assert (wide[on_start].dir, wide[on_start].hops) == ("caller", 2)
    monkeypatch.setenv("RELATEHACK_CALLER_HOPS", "2")
    assert on_start in {p.id for p in world.pointers("pkg/util.py", _lines(world, FAIL))}
    monkeypatch.setenv("RELATEHACK_CALLER_HOPS", "0")
    assert world.pointers("pkg/util.py", _lines(world, FAIL)) == []


def test_caller_hops_env_is_clamped_and_ignores_garbage(monkeypatch):
    for raw, want in (("9", L.MAX_HOPS), ("-3", 0), ("x", L.CALLER_HOPS), ("2", 2)):
        monkeypatch.setenv("RELATEHACK_CALLER_HOPS", raw)
        assert L.default_caller_hops() == want
    monkeypatch.delenv("RELATEHACK_CALLER_HOPS")
    assert L.default_caller_hops() == L.CALLER_HOPS == 1


def test_overriding_method_surfaces_the_base_method_lesson_at_one_hop(world):
    world.edit("pkg/core.py", "    def step(self):", "    def fail(self):\n        return None\n\n    def step(self):")
    world.index()
    on_fail = world.remember("fail raises ValueError, not RuntimeError", [FAIL])["id"]
    override = "pkg/core.py::Engine.fail"
    got = {p.id: p for p in world.pointers("pkg/core.py", _lines(world, override))}
    assert (got[on_fail].dir, got[on_fail].hops) == ("overrides", 1)
    assert got[on_fail].line().startswith(f"{on_fail}  pitfall  [fresh; overrides Base.fail, 1 hop]")


def test_whole_file_read_returns_only_lessons_anchored_in_the_file(world):
    on_start = world.remember("start must call step before helper", [START])["id"]
    world.remember("fail raises ValueError, not RuntimeError", [FAIL])
    on_file = world.remember("core.py is the only place Engine is built", ["pkg/core.py"])["id"]
    assert {p.id for p in world.pointers("pkg/core.py", None)} == {on_start, on_file}


def test_live_seeding_uses_current_line_numbers(world):
    on_step = world.remember("step must not swallow fail", [STEP])["id"]
    old = _lines(world, STEP)
    world.edit("pkg/core.py", "class Engine(B):", "\n\n\n\n\n\n\n\n\n\nclass Engine(B):")
    shifted = [[old[0][0] + 10, old[0][1] + 10]]
    assert on_step in {p.id for p in world.pointers("pkg/core.py", shifted)}
    assert on_step not in {p.id for p in world.pointers("pkg/core.py", old)}


def test_pointer_line_format(world):
    lid = world.remember("fail raises ValueError, not RuntimeError", [FAIL], kind="fact", polarity="do")["id"]
    p = {p.id: p for p in world.pointers("pkg/core.py", _lines(world, STEP))}[lid]
    assert p.line() == f"{lid}  fact  [fresh; callee Base.fail, 1 hop]  fail raises ValueError, not RuntimeError"
    assert p.tag() == (f'<relatehack-lesson id="{lid}">fail raises ValueError, not RuntimeError '
                       '(fact; fresh; callee Base.fail, 1 hop)</relatehack-lesson>')


# ---- writes --------------------------------------------------------------------------------

def test_remember_dedupes_same_text_same_targets(world):
    a = world.remember("start must call step before helper", [START])
    b = world.remember("Start must call step before helper!", [START])
    assert b == {"id": a["id"], "action": "reinforced", "anchors": ["Engine.start"]}
    c = world.remember("start must call step before helper", [START, MAKE])
    assert c["action"] == "created"


def test_remember_rejects_bad_input(world):
    with pytest.raises(L.LessonError, match="no symbol or file"):
        world.remember("x", ["pkg/nope.py::gone"])
    with pytest.raises(L.LessonError, match="at least one anchor"):
        world.remember("x", [])
    with pytest.raises(L.LessonError, match="chars"):
        world.remember("x" * 300, [START])
    with pytest.raises(L.LessonError, match="kind"):
        world.remember("x", [START], kind="vibe")


def test_remember_accepts_a_unique_scope(world):
    assert world.remember("step calls fail", ["Engine.step"])["anchors"] == ["Engine.step"]


def test_supersede_replaces_and_hides_the_old_lesson(world):
    old = world.remember("fail raises RuntimeError", [FAIL])["id"]
    with env.store(world.store, write=True) as con:
        new = L.supersede(con, old, "fail raises ValueError, not RuntimeError")
    got = {p.id for p in world.pointers("pkg/core.py", _lines(world, STEP))}
    assert new["id"] in got and old not in got
    with env.store(world.store) as con:
        assert L.lesson(con.cursor(), new["id"])["supersedes"] == [old]


def test_feedback_wrong_retires(world):
    lid = world.remember("fail raises RuntimeError", [FAIL])["id"]
    with env.store(world.store, write=True) as con:
        assert L.feedback(con, lid, "wrong", session="s1", note="it raises ValueError")["state"] == "retired"
    assert lid not in {p.id for p in world.pointers("pkg/core.py", _lines(world, STEP))}


def test_lessons_survive_reindex_and_sweep(world):
    lid = world.remember("start must call step before helper", [START])["id"]
    world.index()
    world.index()
    assert world.status(lid, live=False) == "fresh"


def test_import_dry_run_writes_nothing_and_reports_each_bad_line(world):
    recs = [{"text": "start must call step first", "anchors": [START]},
            {"text": "a lesson about code that isn't there", "anchors": ["pkg/gone.py::nope"]},
            {"text": "no anchor at all", "anchors": []}]
    with env.store(world.store) as con:
        rep = L.import_(con, "fx", recs, dry_run=True)
    assert rep["would_import"] == 1 and [s["line"] for s in rep["skipped"]] == [2, 3]
    with env.store(world.store) as con:
        assert L.list_lessons(con.cursor(), "fx") == []
    with env.store(world.store, write=True) as con:
        assert L.import_(con, "fx", recs)["created"] == 1


def test_not_applicable_is_recorded_per_showing_but_never_counts_against_the_lesson(world):
    lid = world.remember("fail raises ValueError, not RuntimeError", [FAIL])["id"]
    with env.store(world.store, write=True) as con:
        a = L.feedback(con, lid, "not_applicable", session="s1", path="pkg/core.py", note="comment-only edit")
        b = L.feedback(con, lid, "ignored", session="s1")  # the old name maps to not_applicable
        c = L.feedback(con, lid, "helped", session="s2", path="pkg/util.py")
    assert (a["counted"], b["outcome"], c["counted"]) == (False, "not_applicable", True)
    with env.store(world.store) as con:
        cur = con.cursor()
        cur.execute("MATCH (l:Lesson {id: $id}) RETURN l.fb_helped AS h, l.fb_not_applicable AS na, l.state AS st",
                    {"id": lid})
        assert cur.fetchall() == [{"h": 1, "na": None, "st": "active"}]
        cur.execute("MATCH (s:Session)-[r:SAW]->(:Lesson {id: $id}) RETURN s.id AS s, r.outcome AS o, r.path AS p "
                    "ORDER BY r.at", {"id": lid})
        assert cur.fetchall() == [{"s": "s1", "o": "not_applicable", "p": "pkg/core.py"},
                                  {"s": "s1", "o": "not_applicable", "p": None},
                                  {"s": "s2", "o": "helped", "p": "pkg/util.py"}]
    with pytest.raises(L.LessonError, match="outcome"):
        with env.store(world.store, write=True) as con:
            L.feedback(con, lid, "meh")


def test_feedback_without_a_session_is_still_kept(world):
    lid = world.remember("fail raises ValueError, not RuntimeError", [FAIL])["id"]
    with env.store(world.store, write=True) as con:
        L.feedback(con, lid, "helped")
    with env.store(world.store) as con:
        cur = con.cursor()
        cur.execute("MATCH (s:Session)-[:SAW]->(:Lesson {id: $id}) RETURN s.id AS s", {"id": lid})
        assert cur.fetchall() == [{"s": "unattributed"}]


# ---- syntax errors mid-edit (found dogfooding, 2026-11-13) --------------------------------

def _break_before_helper(world):
    # An unclosed bracket before `def helper` makes tree-sitter swallow the definition into the broken list.
    world.edit("pkg/util.py", "def helper(n):", "BROKEN = [1, 2,\n\ndef helper(n):")


def test_mid_edit_syntax_error_is_unverified_not_orphaned(world):
    lid = world.remember("helper must stay pure", [HELPER])["id"]
    _break_before_helper(world)
    with env.store(world.store) as con:
        cur = con.cursor()
        live = L.Live(cur, "fx", world.root)
        assert L.freshness(cur, [lid], live)[lid]["status"] == "stale"
        assert live.tiers["broken"] == 1
    got = world.pointers("pkg/util.py", [[1, 2]])
    assert all(p.status != "orphaned" for p in got)


def test_reindex_refuses_while_a_file_with_lessons_does_not_parse(world):
    lid = world.remember("helper must stay pure", [HELPER])["id"]
    _break_before_helper(world)
    from relatehack.store.ingest import BrokenAnchoredFiles
    with pytest.raises(BrokenAnchoredFiles, match="pkg/util.py"):
        world.index()
    assert world.status(lid, live=False) == "fresh"  # the store is untouched: the anchor is still linked
    world.edit("pkg/util.py", "BROKEN = [1, 2,\n\n", "")
    world.index()
    assert world.status(lid, live=False) == "fresh"


def test_a_broken_file_without_lessons_still_indexes(world):
    world.remember("step must not swallow fail", [STEP])  # a lesson in core.py only
    _break_before_helper(world)  # util.py has no lessons
    world.index()  # no refusal


# ---- writing a lesson right after changing the code (found dogfooding, 2026-11-13) --------

def test_lesson_written_after_an_unindexed_edit_is_born_fresh(world):
    world.edit("pkg/util.py", "    return n\n", "    return n + 0\n")  # the fix, not yet re-indexed
    with env.store(world.store, write=True) as con:
        stale_way = L.remember(con, "fx", "helper may return its input unchanged", [HELPER])["id"]
        live_way = L.remember(con, "fx", "helper must return a new int, never the same object", [HELPER],
                              root=world.root)["id"]
    assert world.status(stale_way) == "stale"  # the old behaviour: the index's pre-edit hash
    assert world.status(live_way) == "fresh"
    world.index()
    assert world.status(live_way, live=False) == "fresh"


def test_remember_refuses_code_that_is_gone_from_the_working_tree(world):
    world.edit("pkg/util.py", "def helper(n):\n    return n\n", "")
    with env.store(world.store, write=True) as con, pytest.raises(L.LessonError, match="as it is now"):
        L.remember(con, "fx", "helper must stay pure", [HELPER], root=world.root)


def test_export_sorts_anchors_so_reexports_do_not_churn(world):
    world.remember("start and make both build an Engine", [START, MAKE])
    with env.store(world.store) as con:
        assert L.export(con.cursor(), "fx")[0]["anchors"] == sorted([START, MAKE])


# ---- helped re-verifies (found dogfooding, 2026-11-13) -------------------------------------

def test_helped_reverifies_a_stale_lesson_against_the_current_code(world):
    lid = world.remember("start must call step before helper", [START])["id"]
    world.edit("pkg/core.py", "return helper(1)", "return helper(2)")
    assert world.status(lid) == "stale"
    with env.store(world.store, write=True) as con:
        out = L.feedback(con, lid, "helped", path="pkg/core.py", root=world.root)
    assert out["reverified"] == [f"{lid}:0"]
    assert world.status(lid) == "fresh"           # live: verified against the edited working tree
    world.index()
    assert world.status(lid, live=False) == "fresh"


def test_not_applicable_verifies_nothing(world):
    lid = world.remember("start must call step before helper", [START])["id"]
    world.edit("pkg/core.py", "return helper(1)", "return helper(2)")
    with env.store(world.store, write=True) as con:
        assert L.feedback(con, lid, "not_applicable", root=world.root)["reverified"] == []
    assert world.status(lid) == "stale"


def test_helped_moves_the_drift_baseline(world):
    lid = world.remember("start relies on helper returning its input", [START])["id"]
    world.edit("pkg/util.py", "    return n\n", "    return n + 1\n")
    world.index()
    assert world.status(lid, live=False) == "drifted"
    with env.store(world.store, write=True) as con:
        L.feedback(con, lid, "helped", root=world.root)
    assert world.status(lid, live=False) == "fresh"  # helper's change predates the verification


# ---- module-level variables (extractor v6) -------------------------------------------------

VARS = Path(__file__).parent / "conformance" / "py_vars"


@pytest.fixture
def vworld(tmp_path):
    root = tmp_path / "vars"
    shutil.copytree(VARS, root, ignore=shutil.ignore_patterns("expected.json"))
    w = World(root, str(tmp_path / "v.rl"))
    w.index()
    return w


def test_editing_a_function_shows_lessons_on_the_constants_it_reads(vworld):
    lid = vworld.remember("LIMIT is a page size, not a retry count", ["config.py::LIMIT"])["id"]
    got = {p.id: p for p in vworld.pointers("config.py", _lines(vworld, "config.py::helper"))}
    assert (got[lid].dir, got[lid].hops) == ("reads", 1)
    assert got[lid].line().endswith("[fresh; reads LIMIT, 1 hop]  LIMIT is a page size, not a retry count")


def test_editing_a_constant_shows_lessons_on_its_readers(vworld):
    lid = vworld.remember("helper must stay side-effect free", ["config.py::helper"])["id"]
    got = {p.id: p for p in vworld.pointers("config.py", _lines(vworld, "config.py::LIMIT"))}
    assert (got[lid].dir, got[lid].hops) == ("read by", 1)


def test_a_lesson_on_a_constant_survives_an_edit_elsewhere_and_goes_stale_when_it_changes(vworld):
    lid = vworld.remember("LIMIT is a page size, not a retry count", ["config.py::LIMIT"])["id"]
    vworld.edit("config.py", "    return LIMIT  # reads", "    return LIMIT + 0  # reads")
    assert vworld.both(lid) == ("fresh", "fresh")
    vworld.edit("config.py", "LIMIT = 10", "LIMIT = 20")
    assert vworld.both(lid) == ("stale", "stale")


def test_changing_a_constant_drifts_lessons_on_its_readers(vworld):
    lid = vworld.remember("helper returns the page size", ["config.py::helper"])["id"]
    vworld.edit("config.py", "LIMIT = 10", "LIMIT = 20")
    assert vworld.both(lid) == ("fresh", "drifted")
    with env.store(vworld.store) as con:
        assert L.freshness(con.cursor(), [lid])[lid]["drift"] == [{"dep": "config.py::LIMIT", "hops": 1}]


# ---- branch switching (found dogfooding, 2026-11-13) ----------------------------------------

def test_anchor_reconnects_when_its_code_comes_back(world):
    """Index on a branch without the function (anchor cut), then back on one with it: same id, so reconnect."""
    lid = world.remember("helper must stay pure", [HELPER])["id"]
    original = (world.root / "pkg" / "util.py").read_text()
    world.edit("pkg/util.py", "def helper(n):\n    return n\n", "")
    world.index()
    assert world.status(lid, live=False) == "orphaned"
    (world.root / "pkg" / "util.py").write_text(original)  # `git switch` back
    world.index()
    assert world.status(lid, live=False) == "fresh"


def test_reconnected_anchor_on_changed_code_is_stale_not_fresh(world):
    lid = world.remember("helper must stay pure", [HELPER])["id"]
    world.edit("pkg/util.py", "def helper(n):\n    return n\n", "")
    world.index()
    (world.root / "pkg" / "util.py").write_text((world.root / "pkg" / "util.py").read_text()
                                                + "\n\ndef helper(n):\n    return n * 2\n")
    world.index()
    assert world.status(lid, live=False) == "stale"
