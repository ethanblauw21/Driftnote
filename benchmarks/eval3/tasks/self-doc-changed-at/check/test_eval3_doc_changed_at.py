"""Eval 3 check for self-doc-changed-at. Copied into the tree after the agent finishes; it never sees this file.
Passes when a re-index moves doc_changed_at for a symbol whose docstring changed, and only for that one."""
from relatehack import env
from relatehack.extract import extract_repo
from relatehack.store import ingest as ing

ONE = 'def f():\n    """one"""\n    return 1\n\n\ndef g():\n    """same"""\n    return 1\n'
TWO = 'def f():\n    """two"""\n    return 1\n\n\ndef g():\n    """same"""\n    return 2\n'


def _stamps(con) -> dict:
    cur = con.cursor()
    cur.execute("MATCH (s:Symbol) WHERE s.fqn IN ['m.py::f', 'm.py::g'] RETURN s.fqn AS fqn, s.doc_changed_at AS t")
    return {r["fqn"]: r["t"] for r in cur.fetchall()}


def test_doc_changed_at_moves_only_when_the_docstring_changes(tmp_path, monkeypatch):
    root = tmp_path / "r"
    root.mkdir()
    (root / "m.py").write_text(ONE, encoding="utf-8")
    clock = iter(range(1_000, 1_000_000, 1_000))
    monkeypatch.setattr(ing, "now_ms", lambda: next(clock))
    con = env.connect(str(tmp_path / "g.rl"))
    try:
        ing.ingest(con, extract_repo(root, "fx"))
        first = _stamps(con)
        assert first["m.py::f"] is not None and first["m.py::g"] is not None
        (root / "m.py").write_text(TWO, encoding="utf-8")
        ing.ingest(con, extract_repo(root, "fx"))
        second = _stamps(con)
    finally:
        con.close()
    assert second["m.py::f"] > first["m.py::f"]  # f's docstring changed
    assert second["m.py::g"] == first["m.py::g"]  # g's body changed, its docstring didn't
