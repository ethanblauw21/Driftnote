"""Eval 3 check for self-mcp-faster-calls. Copied into the tree after the agent finishes; it never sees this file.
Passes when, between two tool calls on a live server, another process can write the store (no held handle) and
the next call sees that write (no stale cache)."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

from relatehack import env, mcp_server
from relatehack.extract import extract_repo
from relatehack.store.ingest import ingest

M = 'def g():\n    """first"""\n    return 1\n\n\ndef f():\n    return g()\n'
# env.connect, not env.store: no retry, so a held handle fails the write at once.
WRITE = ("import sys\nfrom relatehack import env\ncon = env.connect(sys.argv[1])\n"
         "con.cursor().execute(\"MATCH (s:Symbol {fqn: 'm.py::g'}) SET s.doc = 'second'\")\n"
         "con.commit()\ncon.close()\n")


def test_another_process_can_write_between_tool_calls(tmp_path):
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

    assert symbol("m.py::g")["doc"] == "first"
    assert symbol("m.py::f")["fqn"] == "m.py::f"
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    w = subprocess.run([sys.executable, "-c", WRITE, store], capture_output=True, text=True, timeout=120,
                       stdin=subprocess.DEVNULL, env={**__import__("os").environ, "PYTHONPATH": str(Path.cwd() / "src")},
                       **kw)
    assert w.returncode == 0, f"another process couldn't write the store while the server ran: {w.stderr[-600:]}"
    assert symbol("m.py::g")["doc"] == "second", "the server answered from before the write"
