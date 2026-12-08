"""The whole idea in one run, on public code (click). Needs `relatehack fetch click` first; no model, no API key.

    python scripts/demo.py            # run straight through
    python scripts/demo.py --pause    # wait for Enter before each step (for recording)
    python scripts/demo.py --short    # stop after step 3, the stale lesson (works with --pause)

Works on throwaway copies of store/demo.rl and of click's source, so it can be run again and again."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLICK = ROOT / ".cache" / "repos" / "click"
PAUSE = "--pause" in sys.argv[1:]
SHORT = "--short" in sys.argv[1:]
EDITED = "src/click/termui.py"
OLD = "return echo(message, file=file, nl=nl, err=err, color=color)"


def step(title: str) -> None:
    if PAUSE:
        input()
    print(f"\n\033[1m=== {title}\033[0m", flush=True)


def run(module: str, *args: str, show: bool = True, **kw) -> str:
    out = subprocess.run([sys.executable, "-m", module, *args], text=True, encoding="utf-8", capture_output=True,
                         **({} if "input" in kw else {"stdin": subprocess.DEVNULL}), **kw)
    if out.returncode:
        sys.exit(out.stdout + out.stderr)
    if show:
        print(out.stdout.strip(), flush=True)
    return out.stdout


def rewrite(path: Path, pattern: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    changed, n = re.subn(pattern, new, text)
    if n:
        path.write_text(changed, encoding="utf-8")


def main() -> None:
    if not CLICK.exists():
        sys.exit("run `relatehack fetch click` first")
    tmp = Path(tempfile.mkdtemp(prefix="relatehack-demo-"))
    try:
        demo(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def demo(tmp: Path) -> None:
    store, src = tmp / "demo.rl", tmp / "click"
    shutil.copy(ROOT / "store" / "demo.rl", store)
    shutil.copytree(CLICK / "src", src / "src")
    where = ["--store", str(store), "--repo", "click", "--root", str(src)]
    termui = src / EDITED
    line = next(i for i, t in enumerate(termui.read_text(encoding="utf-8").splitlines(), 1) if OLD in t)
    at_edit = ["lessons", EDITED, "--lines", str(line), *where]
    env = {**os.environ, "RELATEHACK_STORE": str(store), "RELATEHACK_REPO": "click", "RELATEHACK_ROOT": str(src),
           "RELATEHACK_USER_STORE": "off"}
    env.pop("RELATEHACK_HOOK_LOG", None)

    step("1. Lessons anchored to functions in click's _compat.py")
    run("relatehack.cli", "lessons", "src/click/_compat.py", *where)

    step("2. An agent is about to edit secho(), two calls away. What the hook tells it:")
    call = {"tool_name": "Edit", "session_id": "demo", "tool_input": {"file_path": str(termui), "old_string": OLD}}
    out = run("relatehack.hook", "claude-code", show=False, input=json.dumps(call), env=env)
    print(json.loads(out)["hookSpecificOutput"]["additionalContext"].splitlines()[0], flush=True)

    step("3. Someone changes should_strip_ansi(). No re-index:")
    compat = src / "src/click/_compat.py"
    before = compat.read_text(encoding="utf-8")
    rewrite(compat, r"return not isatty\(stream\) and", "return not isatty(stream) or")
    run("relatehack.cli", *at_edit)
    if SHORT:
        return

    step("4. Undo that, and rename it to must_strip_ansi() instead:")
    compat.write_text(before, encoding="utf-8")
    for f in (src / "src/click").glob("*.py"):
        rewrite(f, r"\bshould_strip_ansi\b", "must_strip_ansi")
    run("relatehack.cli", *at_edit)

    step("5. Re-index. The graph finds the renamed function and re-attaches the lesson:")
    run("relatehack.cli", "index", str(src), "--repo", "click", "--include", "src/", "--embedder", "none",
        "--store", str(store), show=False)
    run("relatehack.cli", "reanchor", "--apply", *where)
    run("relatehack.cli", *at_edit)


if __name__ == "__main__":
    main()
