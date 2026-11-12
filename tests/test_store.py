"""Ingest is idempotent, sweeps what disappeared, and keeps ids stable across edits."""

import shutil
from pathlib import Path

import pytest

from relatehack import env
from relatehack.extract import extract_repo
from relatehack.store import invariants
from relatehack.store.ingest import ingest

FIXTURE = Path(__file__).parent / "conformance" / "py_basic"


@pytest.fixture
def repo(tmp_path):
    dst = tmp_path / "py_basic"
    shutil.copytree(FIXTURE, dst, ignore=shutil.ignore_patterns("expected.json"))
    return dst


def _load(con, root):
    ex = extract_repo(root, "fx")
    stats = ingest(con, ex)
    assert invariants.check(con, ex) == []
    return ex, stats


def _symbol(con, fqn):
    cur = con.cursor()
    cur.execute("MATCH (s:Symbol {fqn: $f}) RETURN s.id AS id, s.body_hash AS h, s.start_line AS line", {"f": fqn})
    rows = cur.fetchall()
    return rows[0] if rows else None


def test_reingest_is_idempotent(repo, tmp_path):
    con = env.connect(str(tmp_path / "g.rl"))
    ex1, _ = _load(con, repo)
    before = invariants.counts(con.cursor(), "fx")
    ex2, stats = _load(con, repo)
    assert invariants.counts(con.cursor(), "fx") == before
    assert all(v == 0 for v in stats["swept"].values())
    assert [s["id"] for s in ex1.symbols] == [s["id"] for s in ex2.symbols]


def test_store_survives_reopen(repo, tmp_path):
    path = str(tmp_path / "g.rl")
    con = env.connect(path)
    _load(con, repo)
    want = invariants.counts(con.cursor(), "fx")
    con.close()
    assert invariants.counts(env.connect(path, read_only=True).cursor(), "fx") == want


def test_deleted_symbol_and_its_edges_are_swept(repo, tmp_path):
    con = env.connect(str(tmp_path / "g.rl"))
    _load(con, repo)
    util = repo / "pkg" / "util.py"
    util.write_text(util.read_text().replace("def unknown_caller(x):\n    x.anything()\n", ""))
    _, stats = _load(con, repo)
    assert _symbol(con, "pkg/util.py::unknown_caller") is None
    assert stats["swept"]["nodes"] >= 1


def test_edit_keeps_id_changes_hash_and_move_keeps_hash(repo, tmp_path):
    con = env.connect(str(tmp_path / "g.rl"))
    _load(con, repo)
    before = _symbol(con, "pkg/util.py::helper")
    util = repo / "pkg" / "util.py"
    util.write_text("# a new first line\n\n" + util.read_text())  # move only
    _load(con, repo)
    moved = _symbol(con, "pkg/util.py::helper")
    assert (moved["id"], moved["h"]) == (before["id"], before["h"]) and moved["line"] == before["line"] + 2
    util.write_text(util.read_text().replace("return n", "return n * 2"))  # real edit
    _load(con, repo)
    edited = _symbol(con, "pkg/util.py::helper")
    assert edited["id"] == before["id"] and edited["h"] != before["h"]
