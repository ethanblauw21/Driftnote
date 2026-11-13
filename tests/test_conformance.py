"""Extractor output against hand-authored fixtures: precision and recall per edge type must be 1.0."""

import json
from pathlib import Path

import pytest

from relatehack.extract import extract_repo

HERE = Path(__file__).parent / "conformance"


def _as_rows(ex):
    names = {s["id"]: s["fqn"] for s in ex.symbols} | {f["id"]: f["path"] for f in ex.files}
    names |= {e: e for e in ex.externals}
    names |= {u: "unresolved" for u in ex.unresolved}
    symbols = {(s["fqn"], s["kind"]) for s in ex.symbols}
    edges = set()
    for kind in ("CALLS", "IMPORTS", "EXTENDS", "IMPLEMENTS", "READS"):
        for e in ex.edges[kind]:
            edges.add((kind, names[e["src"]], e["target"], names[e["dst"]]))
    return symbols, edges


@pytest.mark.parametrize("fixture", ["py_basic", "ts_basic", "py_edges", "ts_edges", "py_typed", "ts_typed", "py_vars", "ts_vars", "js_esm", "js_cjs"])
def test_conformance(fixture):
    root = HERE / fixture
    want = json.loads((root / "expected.json").read_text(encoding="utf-8"))
    ex = extract_repo(root, fixture)
    symbols, edges = _as_rows(ex)
    assert symbols == {tuple(s) for s in want["symbols"]}
    expected = {tuple(e) for e in want["edges"]}
    for kind in ("CALLS", "IMPORTS", "EXTENDS", "IMPLEMENTS", "READS"):
        got_k = {e for e in edges if e[0] == kind}
        want_k = {e for e in expected if e[0] == kind}
        assert got_k == want_k, f"{kind}\n missing: {sorted(want_k - got_k)}\n extra: {sorted(got_k - want_k)}"
