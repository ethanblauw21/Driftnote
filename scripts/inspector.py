"""Run the MCP Inspector 2.8.0 CLI pass over both MCP servers and write tests/inspector/*.json.

  python scripts/inspector.py           # regenerate, and report which outputs changed
  python scripts/inspector.py --check   # compare only; exit 1 if anything differs

Each case calls one tool against a fresh store built from a conformance fixture (py_edges for the code-graph
server, py_basic with seeded lessons for the lessons server). Output is stored as {"result": <inspector JSON>}.
Lesson ids and times are random per run, so lessons-server outputs are normalised before comparing.
Config goes in -e after the server command: Inspector takes --flags as its own (see HANDOFF landmines).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from relatehack.extract import _no_window

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "inspector"
BIN = Path(sys.executable).parent
# which() finds npx.cmd on Windows; CreateProcess won't resolve a bare "npx"
INSPECTOR = [shutil.which("npx") or "npx", "-y", "@modelcontextprotocol/inspector@2.8.0", "--cli"]
ENV = {**os.environ, "RELATE_TELEMETRY": "0", "DO_NOT_TRACK": "1", "RELATEHACK_USER_STORE": "off"}

READ_CASES = [  # (file stem, tool, args)
    ("find_symbol-ok", "find_symbol", {"query": "unit square"}),
    ("find_symbol-bad", "find_symbol", {"query": "unit", "arm": "nope"}),
    ("symbol-ok", "symbol", {"symbol": "lib/shapes.py::Square.unit"}),
    ("symbol-bad", "symbol", {"symbol": "nope"}),
    ("callers-ok", "callers", {"symbol": "lib/shapes.py::Shape", "depth": "2"}),
    ("callers-bad", "callers", {"symbol": "size"}),
    ("callees-ok", "callees", {"symbol": "lib/tools/geometry.py::total"}),
    ("callees-bad", "callees", {"symbol": "lib/tools/geometry.py::total", "depth": "9"}),
    ("blast_radius-ok", "blast_radius", {"symbol": "lib/shapes.py::Square.unit"}),
    ("blast_radius-missing", "blast_radius", {}),
    ("source-ok", "source", {"symbol": "lib/shapes.py::Square.unit"}),
    ("source-bad", "source", {"symbol": "  "}),  # Inspector refuses an empty `symbol=`; blank is the same case
    ("schema-ok", "schema", {}),
    ("schema-bad", "schema", {"extra": "1"}),
]
LESSON_CASES = [
    ("lessons-lessons_for-ok", "lessons_for", {"path": "pkg/core.py", "start_line": "12", "end_line": "15"}),
    ("lessons-lessons_for-whole-file", "lessons_for", {"path": "pkg/core.py"}),
    ("lessons-remember-ok", "remember", {"text": "make must return a new Engine", "anchors": '["pkg/core.py::make"]'}),
    ("lessons-remember-bad", "remember", {"text": "x", "anchors": '["pkg/nope.py::gone"]'}),
    ("lessons-feedback-bad", "feedback", {"id": "L-missing", "outcome": "helped"}),
    ("lessons-list_lessons-ok", "list_lessons", {}),
    ("lessons-reanchor_proposals-ok", "reanchor_proposals", {}),
]


def inspector(server: list[str], env: dict, method: str, tool: str | None = None, args: dict | None = None):
    cmd = INSPECTOR + server
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += ["--method", method]
    if tool:
        cmd += ["--tool-name", tool]
        for k, v in (args or {}).items():
            cmd += ["--tool-arg", f"{k}={v}"]
    p = subprocess.run(cmd, capture_output=True, text=True, env=ENV, stdin=subprocess.DEVNULL, timeout=300,
                       **_no_window())
    try:
        return json.loads(p.stdout), p.returncode
    except json.JSONDecodeError:
        return {"stdout": p.stdout[-2000:], "stderr": p.stderr[-2000:]}, p.returncode


def normalise(text: str) -> str:
    text = re.sub(r"L-[0-9a-f]{8}", "L-<id>", text)
    return re.sub(r'(created_at|updated_at)\\?": ?\d+', r"\1: <ms>", text)


def _load(text: str):
    """Parsed and normalised, so formatting and random lesson ids don't count as changes."""
    obj = json.loads(text)
    return json.loads(normalise(json.dumps(obj, sort_keys=True)))


def build_stores(tmp: Path) -> tuple[dict, dict]:
    sys.path.insert(0, str(ROOT / "src"))
    from relatehack import embed, env, lessons
    from relatehack.extract import extract_repo
    from relatehack.store.ingest import ingest

    stores = {}
    for name in ("py_edges", "py_basic"):
        root = tmp / name / "fx"
        shutil.copytree(ROOT / "tests" / "conformance" / name, root, ignore=shutil.ignore_patterns("expected.json"))
        store = str(tmp / name / "g.rl")
        with env.store(store, write=True) as con:
            ex = extract_repo(root, "fx")
            ingest(con, ex)
            if name == "py_edges":
                embed.embed_repo(con, embed.HashEmbedder(32), "fx", ex.bodies)
            else:
                lessons.remember(con, "fx", "fail raises ValueError, not RuntimeError", ["pkg/util.py::Base.fail"])
                lessons.remember(con, "fx", "step must not swallow fail", ["pkg/core.py::Engine.step"])
        stores[name] = (store, root)
    ro = {"RELATEHACK_STORE": stores["py_edges"][0], "RELATEHACK_EMBEDDER": "hash:32",
          "RELATEHACK_ROOTS": f"fx={stores['py_edges'][1]}"}
    lm = {"RELATEHACK_STORE": stores["py_basic"][0], "RELATEHACK_REPO": "fx", "RELATEHACK_ROOT": str(stores["py_basic"][1])}
    return ro, lm


def main() -> int:
    check = "--check" in sys.argv
    changed = []
    with tempfile.TemporaryDirectory() as t:
        ro, lm = build_stores(Path(t))
        runs = [("tools-list", [str(BIN / "relatehack-mcp")], ro, "tools/list", None, None),
                ("lessons-tools-list", [str(BIN / "relatehack-lessons-mcp")], lm, "tools/list", None, None)]
        runs += [(stem, [str(BIN / "relatehack-mcp")], ro, "tools/call", tool, args) for stem, tool, args in READ_CASES]
        runs += [(stem, [str(BIN / "relatehack-lessons-mcp")], lm, "tools/call", tool, args)
                 for stem, tool, args in LESSON_CASES]
        for stem, server, env, method, tool, args in runs:
            out, code = inspector(server, env, method, tool, args)
            text = json.dumps({"result": out}, ensure_ascii=False)
            text = text.replace(t, "<tmp>")
            path = OUT / f"{stem}.json"
            old = path.read_text(encoding="utf-8") if path.exists() else None
            same = old is not None and _load(old) == _load(text)
            err = out.get("isError") if isinstance(out, dict) else None
            print(f"{'same   ' if same else 'CHANGED'}  exit={code}  isError={err}  {stem}")
            if not same:
                changed.append(stem)
                if not check:
                    path.write_text(text + "\n", encoding="utf-8")
    print(f"{len(changed)} changed" + (" (not written: --check)" if check else ""))
    return 1 if (check and changed) else 0


if __name__ == "__main__":
    sys.exit(main())
