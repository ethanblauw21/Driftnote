"""Eval 3 check for self-find-symbol-kind. Copied into the tree after the agent finishes; it never sees this file.
Passes when find_symbol(kind="class") returns k classes even though every top-k vector hit is a function."""
import asyncio
import json

from relatehack import embed, env, mcp_server
from relatehack.extract import extract_repo
from relatehack.store.ingest import ingest

FUNCS = "".join(f'def total_value_{i}():\n    """compute total value"""\n    return {i}\n\n\n' for i in range(60))
CLASSES = "".join(f'class Shape{i}:\n    """a plain shape"""\n\n\n' for i in range(4))


def test_kind_filter_returns_k_of_that_kind(tmp_path):
    root = tmp_path / "fx"
    root.mkdir()
    (root / "m.py").write_text(FUNCS + CLASSES, encoding="utf-8")
    store = str(tmp_path / "g.rl")
    con = env.connect(store)
    try:
        ex = extract_repo(root, "fx")
        ingest(con, ex)
        embed.embed_repo(con, embed.HashEmbedder(32), "fx", ex.bodies)
    finally:
        con.close()
    mcp = mcp_server.build(mcp_server.Server(store, "hash:32", {"fx": root}))

    def find(**args):
        out = asyncio.run(mcp.call_tool("find_symbol", args))
        return (out[1] if isinstance(out, tuple) else json.loads(out[0].text))["hits"]

    assert {h["kind"] for h in find(query="compute total value", k=3)} == {"function"}  # the fixture is as meant
    hits = find(query="compute total value", k=3, kind="class")
    assert len(hits) == 3 and {h["kind"] for h in hits} == {"class"}
