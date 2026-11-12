"""The MCP template tools against the py_edges fixture. Expected rows come from the fixture's
hand-authored edges (tests/conformance/py_edges/expected.json), not from tool output."""

import asyncio
import json
import shutil
from pathlib import Path

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from relatehack import embed, env, mcp_server
from relatehack.extract import extract_repo
from relatehack.store.ingest import ingest

FIXTURE = Path(__file__).parent / "conformance" / "py_edges"


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("mcp")
    root = tmp / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    store = str(tmp / "g.rl")
    con = env.connect(store)
    ex = extract_repo(root, "fx")
    ingest(con, ex)
    embed.embed_repo(con, embed.HashEmbedder(32), "fx", ex.bodies)
    con.close()
    mcp = mcp_server.build(mcp_server.Server(store, "hash:32", {"fx": root}))

    def call(name, **args):
        out = asyncio.run(mcp.call_tool(name, args))
        if isinstance(out, tuple):
            return out[1]
        return json.loads(out[0].text)

    return mcp, call, root


def fqns(rows, key="target"):
    return {r[key] for r in rows}


def test_every_tool_is_read_only(tools):
    mcp, *_ = tools
    listed = asyncio.run(mcp.list_tools())
    assert {t.name for t in listed} == {"find_symbol", "symbol", "callers", "callees", "blast_radius", "source", "schema"}
    assert all(t.annotations.readOnlyHint for t in listed)


def test_callers_one_and_two_hops(tools):
    _, call, _ = tools
    one = call("callers", symbol="lib/shapes.py::Shape")["callers"]
    assert fqns(one) == {"lib/tools/geometry.py::total", "lib/tools/geometry.py::build"}
    two = call("callers", symbol="lib/shapes.py::Shape", depth=2)["callers"]
    assert {(r["target"], r["hops"]) for r in two} == {
        ("lib/tools/geometry.py::total", 1), ("lib/tools/geometry.py::build", 1), ("app.py::run", 2)}


def test_callees_include_externals_and_unresolved(tools):
    _, call, _ = tools
    rows = call("callees", symbol="lib/tools/geometry.py::total")["callees"]
    assert {(r["target"], r["label"]) for r in rows} >= {
        ("lib/shapes.py::Shape", "Symbol"), ("lib/tools/geometry.py::total.one", "Symbol"),
        ("builtins#sum", "External")}
    assert "Unresolved" in {r["label"] for r in rows}


def test_super_call_resolves(tools):
    _, call, _ = tools
    assert fqns(call("callers", symbol="lib/shapes.py::Shape.__init__")["callers"]) == {"lib/shapes.py::Square.__init__"}


def test_blast_radius_adds_importing_files(tools):
    _, call, _ = tools
    r = call("blast_radius", symbol="lib/shapes.py::Square.unit")
    assert fqns(r["callers"]) == {"lib/shapes.py::Square.describe", "lib/tools/geometry.py::build", "app.py::run"}
    assert set(r["importing_files"]) == {"lib/__init__.py", "lib/tools/geometry.py"}


def test_symbol_and_source(tools):
    _, call, root = tools
    s = call("symbol", symbol="Square.unit")
    assert s["fqn"] == "lib/shapes.py::Square.unit" and s["parent"] == "lib/shapes.py::Square"
    src = call("source", symbol="lib/shapes.py::Square.unit")
    assert src["text"].strip().startswith("@classmethod") and src["stale"] is False
    shapes = root / "lib" / "shapes.py"
    shapes.write_text(shapes.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    assert call("source", symbol="lib/shapes.py::Square.unit")["stale"] is True


def test_find_symbol_and_schema(tools):
    _, call, _ = tools
    assert call("find_symbol", query="area", arm="lexical")["hits"]
    assert call("schema")["repos"][0]["repo"] == "fx"


@pytest.mark.parametrize("name,args,msg", [
    ("callers", {"symbol": "nope"}, "no symbol"),
    ("callers", {"symbol": "size"}, "matches"),
    ("callers", {"symbol": "lib/shapes.py::Shape", "depth": 9}, "depth"),
    ("find_symbol", {"query": "  "}, "empty"),
    ("find_symbol", {"query": "x", "arm": "magic"}, "arm"),
])
def test_bad_arguments_are_tool_errors(tools, name, args, msg):
    _, call, _ = tools
    with pytest.raises(ToolError, match=msg):
        call(name, **args)
