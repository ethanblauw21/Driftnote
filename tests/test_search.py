"""Embedding bookkeeping and the search arms, with a deterministic test embedder."""

import shutil
from pathlib import Path

import pytest

from relatehack import embed, env, search
from relatehack.extract import extract_repo
from relatehack.store.ingest import ingest

FIXTURE = Path(__file__).parent / "conformance" / "py_edges"


@pytest.fixture
def loaded(tmp_path):
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    con = env.connect(str(tmp_path / "g.rl"))
    ex = extract_repo(root, "fx")
    ingest(con, ex)
    e = embed.HashEmbedder(32)
    first = embed.embed_repo(con, e, "fx", ex.bodies)
    return con, e, root, ex, first


def test_every_symbol_gets_one_vector_and_reembed_is_incremental(loaded):
    con, e, root, ex, first = loaded
    assert first["embedded"] == len(ex.symbols)
    assert embed.check_vectors(con.cursor(), "fx", e.dim) == []
    assert embed.embed_repo(con, e, "fx", ex.bodies)["embedded"] == 0
    shapes = root / "lib" / "shapes.py"
    shapes.write_text(shapes.read_text().replace("return 0", "return -1"))
    ex2 = extract_repo(root, "fx")
    ingest(con, ex2)
    # Shape.area changed, and so did Shape, whose body contains it
    assert embed.embed_repo(con, e, "fx", ex2.bodies)["embedded"] == 2


def test_store_refuses_a_second_model(loaded):
    con, *_ = loaded
    with pytest.raises(embed.EmbedMismatch):
        embed.ensure_config(con, "other/model", 32)
    with pytest.raises(embed.EmbedMismatch):
        search.vector(con.cursor(), embed.HashEmbedder(16), "area", None, 5)


def test_lexical_splits_identifiers_in_the_query():
    assert search.lexical_query("where is sizeBy(options)?") == "size by options"


def test_arms(loaded):
    con, e, *_ = loaded
    cur = con.cursor()
    lex = search.search(cur, "describe", embedder=None, arm="lexical")
    assert lex[0].fqn == "lib/shapes.py::Square.describe" and lex[0].via == {"lexical": 1}
    vec = search.search(cur, "def describe", embedder=e, arm="vector", k=3)
    assert len(vec) == 3 and all(h.via.keys() == {"vector"} for h in vec)
    fused = search.search(cur, "describe", embedder=e, arm="fused")
    assert fused[0].fqn == "lib/shapes.py::Square.describe"
    graph = search.search(cur, "describe", embedder=e, arm="graph", k=20, seeds=1)
    # describe calls Square.unit; the graph arm must surface it even if neither text arm ranks it.
    unit = next(h for h in graph if h.fqn == "lib/shapes.py::Square.unit")
    assert "graph" in unit.via


def test_neighbours_are_directed_and_typed(loaded):
    con, *_ = loaded
    cur = con.cursor()
    cur.execute("MATCH (s:Symbol {fqn: 'lib/tools/geometry.py::total'}) RETURN s.id AS id")
    total = cur.fetchall()[0]["id"]
    got = {h.fqn for h in search.neighbours(cur, [total])}
    # callees (total.one; Shape, called in a default argument) and callers (build);
    # not siblings reached through a shared file or import
    assert got == {"lib/tools/geometry.py::total.one", "lib/shapes.py::Shape", "lib/tools/geometry.py::build"}


def test_eval_metrics():
    from relatehack import evalcode
    hits = [search.Hit(str(i), f"f{i}", "function", "p", 1, 2) for i in range(12)]
    assert evalcode.rank_of(hits, ["f3", "f7"]) == 4
    assert evalcode.rank_of(hits, ["nope"]) == 0
    assert evalcode.rr(11) == 0.0 and evalcode.rr(2) == 0.5
    delta, lo, hi = evalcode.paired_ci([0.0] * 20, [1.0] * 20)
    assert (delta, lo, hi) == (1.0, 1.0, 1.0)


def test_module_level_variables_are_never_embedded_or_returned_by_search(tmp_path):
    root = tmp_path / "vars"
    shutil.copytree(Path(__file__).parent / "conformance" / "py_vars", root, ignore=shutil.ignore_patterns("expected.json"))
    con = env.connect(str(tmp_path / "v.rl"))
    ex = extract_repo(root, "vars")
    ingest(con, ex)
    e = embed.HashEmbedder(32)
    embed.embed_repo(con, e, "vars", ex.bodies)
    assert embed.check_vectors(con.cursor(), "vars", e.dim) == []
    variables = {s["fqn"] for s in ex.symbols if s["kind"] == "variable"}
    assert "config.py::LIMIT" in variables and not any(s["id"] in ex.bodies for s in ex.symbols if s["kind"] == "variable")
    for arm in search.ARMS:
        hits = search.search(con.cursor(), "LIMIT QUERY cache", embedder=None if arm == "lexical" else e,
                             repo="vars", k=20, arm=arm)
        assert not ({h.fqn for h in hits} & variables), arm
