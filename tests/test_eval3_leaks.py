"""Eval 3 scrub leaks: rebuild the two pilot trees that leaked and check the lesson advice is gone.

Both tasks are `dropped` (arm A never made the mistake), but their pilot trees still carried the advice the lesson
gives, so a clean arm A could not be told from a leaky one. This test builds each task's tree from its pinned commit
with `eval3.export_tree` and `eval3.scrub`, and looks for the lesson's key phrases. It runs no model and no
`relatehack eval3`. Skipped when the pinned commit isn't in this checkout (a shallow clone).
"""
import subprocess
from pathlib import Path

import pytest

from relatehack import eval3 as E3
from relatehack.extract import _no_window

PIN = "d37c762c4d6d782037547a1650494ff634d48a74"


def _has_pin() -> bool:
    r = subprocess.run(["git", "-C", str(E3.ROOT), "cat-file", "-e", f"{PIN}^{{commit}}"], capture_output=True,
                       stdin=subprocess.DEVNULL, **_no_window())
    return r.returncode == 0


if not _has_pin():
    pytest.skip(f"commit {PIN} is not in this checkout", allow_module_level=True)

# Lower-case. They come from each task's lessons.jsonl wording: the store lock and holding a connection for
# self-mcp-faster-calls; npx.cmd, PATHEXT and CreateProcess for self-npx-lint-docs.
PHRASES = {
    "self-mcp-faster-calls": [
        "never hold a connection", "hold a store open", "locks a store per process", "locks per process",
        "opened per call", "open per call", "readers can share", "block writers",
    ],
    "self-npx-lint-docs": ["npx.cmd", "pathext", "createprocess", ".cmd shim"],
}

# Lines that still hit a phrase after the scrub and stay on purpose: (path, substring of the line, reason).
# Path-normalisation examples show what `commands.py` does with a Windows path; they state no advice.
EXEMPT = {
    "self-mcp-faster-calls": [],
    "self-npx-lint-docs": [
        ("CLAUDE.md", "npx.CMD", "path-normalisation example in the Commands paragraph"),
        ("docs/decisions.md", r"`C:\Tools\npx.cmd`", "path-normalisation example in the command anchors entry"),
        ("docs/dogfooding.md", r"`C:\Tools\NPX.CMD`", "path-normalisation example in the command lessons section"),
        ("src/relatehack/commands.py", r"'C:\\Tools\\npx.CMD'", "docstring example of program-name normalisation"),
        ("src/relatehack/commands.py", r"`C:\\Tools\\npx.cmd`", "docstring example of a Windows path in a Bash command"),
        ("tests/test_commands.py", "C:/Tools/NPX.CMD", "parser test input: a Windows path in a Bash command"),
        ("tests/test_commands.py", r"cmd:C:\\Tools\\npx.cmd", "parse_ref test input"),
        ("tests/test_commands.py", r"C:\\Tools\\npx.cmd tsc", "matching test input"),
    ],
}

# Code kept in every arm; it is a remaining leak, since it shows the fix without saying it.
KEPT = [("scripts/inspector.py", 'shutil.which("npx")',
         "the line that launches the MCP Inspector through which(); only the comment explaining it is scrubbed")]


def hits(root: Path, phrases: list[str]) -> list[tuple[str, int, str]]:
    """(relative posix path, line number, line) for every line under root containing any phrase, any case."""
    out = []
    for p in sorted(Path(root).rglob("*")):
        if not p.is_file():
            continue
        text = p.read_bytes().decode("utf-8", errors="replace")
        for n, line in enumerate(text.splitlines(), 1):
            low = line.lower()
            if any(ph in low for ph in phrases):
                out.append((p.relative_to(root).as_posix(), n, line))
    return out


def _covered(hit, entries) -> bool:
    return any(hit[0] == path and sub in hit[2] for path, sub, _ in entries)


@pytest.mark.parametrize("tid", sorted(PHRASES))
def test_scrubbed_tree_has_no_lesson_advice(tid, tmp_path):
    task = E3.load_task(E3.TASKS / tid)
    assert task.commit == PIN
    assert len(PHRASES[tid]) >= 4

    # The list is live: every phrase is in the unscrubbed tree, so an empty or stale list can't pass.
    E3.export_tree(task, tmp_path / "raw")
    raw = hits(tmp_path / "raw", PHRASES[tid])
    for ph in PHRASES[tid]:
        assert any(ph in h[2].lower() for h in raw), f"{tid}: {ph!r} is not in the raw tree"

    E3.export_tree(task, tmp_path / "tree")
    E3.scrub(task, tmp_path / "tree")
    tree = hits(tmp_path / "tree", PHRASES[tid])
    entries = EXEMPT[tid] + (KEPT if tid == "self-npx-lint-docs" else [])
    left = [h for h in tree if not _covered(h, EXEMPT[tid])]
    # KEPT lines don't contain a phrase, so they are checked separately below.
    assert not left, f"{tid}: lesson advice left in the scrubbed tree:\n" + "\n".join(
        f"  {p}:{n}: {line.strip()[:160]}" for p, n, line in left)

    # Neither list can go stale: each entry still matches a line.
    for path, sub, why in entries:
        f = tmp_path / "tree" / path
        assert f.is_file(), f"{tid}: {path} (exempt: {why}) is not in the tree"
        text = f.read_bytes().decode("utf-8", errors="replace")
        assert any(sub in line for line in text.splitlines()), f"{tid}: {path} no longer has {sub!r} ({why})"

    dogfooding = (tmp_path / "tree" / "docs" / "dogfooding.md").read_text(encoding="utf-8")
    needle = {"self-mcp-faster-calls": "never hold a store open", "self-npx-lint-docs": "call `npx.cmd`"}[tid]
    assert needle not in dogfooding
