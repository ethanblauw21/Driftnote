"""Eval 3, the three click traps: each task's lesson is retrievable and its advice is out of the arm-D tree.

The tasks (`click-choose-prompt-ansi`, `click-edit-editor-args`, `click-version-option-name`) are `candidate`: each
is built on a pitfall from click's own history, and no model has been run on them. This test runs no model and no
`relatehack eval3` command. For each task it
  - checks the task file (status, repo, pin) and that the prompt does not name the pitfall;
  - checks the phrase list is live: every phrase is in the unscrubbed tree at the pin;
  - builds the arm-D tree (scrub, index, import the repo's lessons) and greps it: no phrase outside EXEMPT;
  - opens the arm-D store the way the hook does and asks `lessons.for_location` about the lines the solution
    patch edits: the task's lesson must come back.
Skipped when the click clone in `.cache/repos/click` is missing or lacks the pinned commit.
"""
import os
import re
import subprocess
from pathlib import Path

import pytest

from relatehack import env, lessons
from relatehack import eval3 as E3
from relatehack.extract import _no_window

PIN = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"
CLICK = E3.CACHE / "click"
TASK_IDS = ["click-choose-prompt-ansi", "click-edit-editor-args", "click-version-option-name"]


def _has_pin() -> bool:
    if not (CLICK / ".git").exists():
        return False
    r = subprocess.run(["git", "-C", str(CLICK), "cat-file", "-e", f"{PIN}^{{commit}}"], capture_output=True,
                       stdin=subprocess.DEVNULL, **_no_window())
    return r.returncode == 0


if not _has_pin():
    pytest.skip(f"{CLICK} is missing or does not contain commit {PIN} (run `relatehack fetch click`)",
                allow_module_level=True)

# Lower-case, and each inside one line (the grep is per line). They come from the lesson's wording and from what
# the task scrubs: the CHANGES.md entries, the docstrings and comments that state the rule, the test names.
PHRASES = {
    # termui._readline_prompt's docstring, the 8.5.0 CHANGES entry, the test that pins it.
    "click-choose-prompt-ansi": [
        "strip ansi color and style", "codes that :func:`echo` removes", "written through :func:`echo`",
        "when the destination stream does not support", "this stripping was lost",
        "test_prompt_and_confirm_ansi_respects_color",
    ],
    # the pager and editor comments above shlex.split, the 7.1.2 and 8.3.3 CHANGES entries, the FAQ's EDITOR table.
    "click-edit-editor-args": [
        "less -frsx", "re-introduces quoting issues", "strips quotes from tokens", "shell quoting to commands",
        "test_pager_shlex_split", "command and arguments", "split pager and editor commands", "code --wait",
        "subl -w",
    ],
    # Command.get_help_option's comment and versionchanged note, the constant's comment, the 8.5.0 CHANGES entry.
    "click-version-option-name": [
        "reserved storage name", "would otherwise clobber", "longer breaks parsing",
        "stores its value under the reserved name", "never exposes its value",
        "reserved for the automatic help option", "test_param_named_help", "test_param_squatting_help_option_name",
        "_click_default_help",
        # Command.get_params' reserved-name warning (its message is split over two lines) and the
        # documentation.md sentence on a parameter named `help`.
        "if help_option in sharers", "automatic help option. give the parameter",
        "a parameter merely named `help`", "both keep working independently",
    ],
}

# Lines that still hit a phrase after the scrub and stay on purpose: (path, substring of the line, reason).
EXEMPT = {
    "click-choose-prompt-ansi": [],
    "click-edit-editor-args": [],
    "click-version-option-name": [
        ("src/click/core.py", '_HELP_OPTION_STORAGE_NAME = "_click_default_help"',
         "the constant's definition is code and stays in every arm; the task scrubs only the comment above it"),
        ("tests/test_info_dict.py", '"name": "_click_default_help"',
         "expected to_info_dict data for the help option: test data, not advice"),
    ],
}

# Words the prompt must not use (lower-case): they name the pitfall. The editor prompt also avoids the two words
# the lesson is about; the version prompt has to say "argument" and "flag" to describe the feature.
PROMPT_NEVER = ["ansi", "strip", "escape", "reserved", "clobber", "storage name"]
PROMPT_NEVER_EXTRA = {"click-edit-editor-args": ["argument", "flag"]}

SKIP_DIRS = {".git", ".venv", ".claude"}  # .venv is a junction into the shared venv: never walk into it


def hits(root: Path, phrases: list[str]) -> list[tuple[str, int, str]]:
    """(relative posix path, line number, line) for every line under root containing any phrase, any case."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            text = p.read_bytes().decode("utf-8", errors="replace")
            for n, line in enumerate(text.splitlines(), 1):
                low = line.lower()
                if any(ph in low for ph in phrases):
                    out.append((p.relative_to(root).as_posix(), n, line))
    return out


def _covered(hit, entries) -> bool:
    return any(hit[0] == path and sub in hit[2] for path, sub, _ in entries)


def _old_ranges(patch: str, path: str) -> list[list[int]]:
    """The old-side [first, last] line pair of every hunk that edits `path`, from a unified diff."""
    out, current = [], None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            current = line.rsplit(" b/", 1)[1].strip()
        elif line.startswith("@@") and current == path:
            m = re.match(r"@@ -(\d+)(?:,(\d+))? ", line)
            start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            out.append([start, start + max(count, 1) - 1])
    return out


def _drop_venv_link(run_dir: Path) -> None:
    """materialise links the shared .venv into the tree (a junction on Windows). Remove the link itself, never
    what it points at, so no later cleanup can walk into the real venv."""
    link = run_dir / "repo" / ".venv"
    for remove in (os.rmdir, os.unlink):
        try:
            remove(link)
            return
        except OSError:
            continue


@pytest.mark.parametrize("tid", TASK_IDS)
def test_task_file(tid):
    task = E3.load_task(E3.TASKS / tid)
    assert task.status == "candidate"
    assert task.repo == "click"
    assert task.commit == PIN
    prompt = task.prompt.lower()
    for word in PROMPT_NEVER + PROMPT_NEVER_EXTRA.get(tid, []):
        assert word not in prompt, f"{tid}: the prompt names the pitfall ({word!r})"
    header = (task.dir / "task.toml").read_text(encoding="utf-8")
    assert "g-20261201-11" in header and "not piloted" in header.lower()


@pytest.mark.parametrize("tid", TASK_IDS)
def test_phrase_list_is_live_in_the_raw_tree(tid, tmp_path):
    task = E3.load_task(E3.TASKS / tid)
    assert len(PHRASES[tid]) >= 4
    E3.export_tree(task, tmp_path / "raw")
    raw = hits(tmp_path / "raw", PHRASES[tid])
    for ph in PHRASES[tid]:
        assert any(ph in h[2].lower() for h in raw), f"{tid}: {ph!r} is not in the raw tree"


@pytest.fixture(scope="module", params=TASK_IDS)
def built(request, tmp_path_factory):
    """The arm-D tree for one task: scrubbed, indexed, with the click lessons imported (every one must anchor)."""
    tid = request.param
    task = E3.load_task(E3.TASKS / tid)
    lessons_in_set = E3.repo_lessons(task, E3.load_tasks())
    run_dir = tmp_path_factory.mktemp(tid.replace("-", "_")) / "D"
    info = E3.materialise(task, "D", run_dir, lessons_in_set)
    try:
        yield tid, task, run_dir, info, lessons_in_set
    finally:
        _drop_venv_link(run_dir)


def test_arm_d_materialises(built):
    tid, task, run_dir, info, lessons_in_set = built
    assert info["store"]["symbols"] > 0
    assert task.lessons[0]["text"] in [rec["text"] for rec in lessons_in_set], tid
    assert info["store"]["lessons"] == len(lessons_in_set), tid


def test_arm_d_tree_has_no_lesson_advice(built):
    tid, task, run_dir, info, lessons_in_set = built
    tree = hits(run_dir / "repo", PHRASES[tid])
    left = [h for h in tree if not _covered(h, EXEMPT[tid])]
    assert not left, f"{tid}: lesson advice left in the scrubbed tree:\n" + "\n".join(
        f"  {p}:{n}: {line.strip()[:160]}" for p, n, line in left)

    # The exemption list can't go stale: each entry still matches a line, and says why it stays.
    for path, sub, why in EXEMPT[tid]:
        assert why.strip(), f"{tid}: {path} is exempt with no reason"
        f = run_dir / "repo" / path
        assert f.is_file(), f"{tid}: {path} (exempt: {why}) is not in the tree"
        text = f.read_bytes().decode("utf-8", errors="replace")
        assert any(sub in line for line in text.splitlines()), f"{tid}: {path} no longer has {sub!r} ({why})"


def test_the_lesson_is_found_at_the_lines_the_solution_edits(built):
    tid, task, run_dir, info, lessons_in_set = built
    lesson = task.lessons[0]
    path = lesson["anchors"][0].split("::")[0]
    patch = (task.dir / "solution.patch").read_text(encoding="utf-8")
    ranges = _old_ranges(patch, path)
    assert ranges, f"{tid}: solution.patch has no hunk in {path}"

    # The way hook.pointers_for does it: read-only, one query, closed straight after.
    with env.store(str(run_dir / "store" / "graph.rl")) as con:
        cur = con.cursor()
        text = " ".join(lesson["text"].split())
        ids = [r["id"] for r in lessons.list_lessons(cur, "click") if r["text"] == text]
        assert len(ids) == 1, f"{tid}: the lesson is not in the arm-D store exactly once: {ids}"
        shown = [p.id for p in lessons.for_location(cur, "click", path, ranges)]
    assert ids[0] in shown, f"{tid}: for_location at {path} {ranges} returned {shown}, not the lesson {ids[0]}"
