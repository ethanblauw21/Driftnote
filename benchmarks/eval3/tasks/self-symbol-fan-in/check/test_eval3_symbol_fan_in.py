"""Eval 3 check for self-symbol-fan-in. Copied into the tree after the agent finishes; it never sees this file.
Passes when fan_in and fan_out count distinct symbols, not CALLS edges (one edge per call site)."""
import asyncio
import json

from relatehack import env, mcp_server
from relatehack.extract import extract_repo
from relatehack.store.ingest import ingest

M = '''def g():
    return 1


def h():
    return 2


def f():
    g()
    g()
    h()
    return g()


def k():
    return g()
'''


def test_fan_in_and_fan_out_count_symbols_not_call_sites(tmp_path):
    root = tmp_path / "fx"
    root.mkdir()
    (root / "m.py").write_text(M, encoding="utf-8")
    store = str(tmp_path / "g.rl")
    con = env.connect(store)
    try:
        ingest(con, extract_repo(root, "fx"))
    finally:
        con.close()
    mcp = mcp_server.build(mcp_server.Server(store, "hash:32", {"fx": root}))

    def symbol(ref):
        out = asyncio.run(mcp.call_tool("symbol", {"symbol": ref}))
        return out[1] if isinstance(out, tuple) else json.loads(out[0].text)

    g, f = symbol("m.py::g"), symbol("m.py::f")
    assert (g["fan_in"], g["fan_out"]) == (2, 0)  # f and k; f calls it three times
    assert (f["fan_in"], f["fan_out"]) == (0, 2)  # g and h
