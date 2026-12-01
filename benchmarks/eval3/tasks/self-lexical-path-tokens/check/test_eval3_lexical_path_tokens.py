"""Eval 3 check for self-lexical-path-tokens. Copied into the tree after the agent finishes; it never sees this file.
Passes when a lexical query matches a path word on a fresh store and on a store that already had the old index."""
import pytest

from relatehack import env, search
from relatehack.extract import extract_repo
from relatehack.store.ingest import ingest

# The index as stores built before this change have it.
OLD_INDEX = ("CREATE FULLTEXT INDEX symbol_lexical IF NOT EXISTS FOR (n:Symbol) "
             "ON EACH [n.name_tokens, n.scope_tokens, n.doc, n.body_tokens]")


@pytest.mark.parametrize("existing", [False, True], ids=["fresh-store", "existing-store"])
def test_lexical_query_matches_a_path_word(tmp_path, existing):
    root = tmp_path / "fx"
    (root / "lib" / "tools").mkdir(parents=True)
    (root / "lib" / "tools" / "geometry.py").write_text("def area(w, h):\n    return w * h\n", encoding="utf-8")
    (root / "other.py").write_text("def unrelated():\n    return 0\n", encoding="utf-8")
    con = env.connect(str(tmp_path / "g.rl"))
    try:
        if existing:
            con.cursor().execute(OLD_INDEX)
            con.commit()
        ingest(con, extract_repo(root, "fx"))
        hits = search.search(con.cursor(), "geometry", embedder=None, k=5, arm="lexical")
    finally:
        con.close()
    assert "lib/tools/geometry.py::area" in [h.fqn for h in hits]
