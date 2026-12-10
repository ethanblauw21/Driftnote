# Setup run from a clean clone

Run on 2026-12-07 on one laptop. Every run used a fresh clone, a new virtual environment, an empty package cache and
an empty model cache. All times are measured, in seconds. **Every command exited 0.**

## The README as it was on main (`8710229`), Windows

| Command | Exit | Time |
|---|---|---|
| `uv venv --python 3.12 .venv` | 0 | 1.2 |
| `uv pip install --python .venv -e ".[dev]"` | 0 | 9.0 |
| `.venv/Scripts/relatehack fetch click` | 0 | 3.6 |
| `.venv/Scripts/relatehack index --pinned click --store scratch.rl` (includes the model download) | 0 | 139.9 |
| `.venv/Scripts/relatehack search "pick the best text encoding" --store scratch.rl --repo click` | 0 | 3.3 |
| `.venv/Scripts/relatehack setup-claude` | 0 | 3.1 |

Nothing failed, but three things would have stopped or slowed a judge:

- **Linux and macOS:** the commands used `.venv/Scripts/`, which only exists on Windows. Fixed: the README now has you
  activate the environment.
- **No store to inspect.** The contest asks for one. Fixed: `store/demo.rl`.
- **Nothing showed a lesson.** The quick start only ran a search. Fixed: `scripts/demo.py` and `scripts/cypher.py`.

## The new README (`ebc7ec2`), Windows and Linux

Windows 11 in Git Bash, and Debian in WSL.

| Command | Exit (both) | Windows | Linux |
|---|---|---|---|
| `uv venv --python 3.12 .venv` | 0 | 1.0 | 1.3 |
| `uv pip install --python .venv -e ".[dev]"` | 0 | 8.1 | 2.1 |
| `relatehack fetch click` | 0 | 2.6 | 1.4 |
| `python scripts/demo.py` | 0 | 6.0 | 4.8 |
| `python scripts/cypher.py store/demo.rl` | 0 | 0.5 | 0.2 |
| `python scripts/cypher.py store/demo.rl "MATCH ..."` (the README's query) | 0 | 0.6 | 0.2 |
| `relatehack search "pick the best text encoding" --store store/demo.rl --repo click` (includes the model download) | 0 | 10.5 | 10.1 |
| `relatehack index --pinned click --store scratch.rl` | 0 | 126.9 | 209.0 |
| `relatehack setup-claude` | 0 | 3.4 | 4.2 |
| `python -m pytest -q` (208 passed) | 0 | 111.3 | 28.9 |

The committed store was byte-identical after each run, and `git status` was clean.

After that commit, the README's estimate for `index` went from "about 2" to "2 to 4" minutes, and the eval 3 click
tasks were merged in. On the merged code the full suite was rerun on Windows only: 249 passed (measured). The other
commands were not rerun from a clean clone.

## Not tested

- **macOS.** Relate 1.0.1 publishes macOS packages, but none of this has been run there.
- **The `claude mcp add` commands** that `setup-claude` prints, and the hook inside a live Claude Code session. The
  demo calls the hook directly.
- **A GPU.** The install includes only the CPU build of ONNX Runtime, so embedding ran on the CPU.
- **A second machine.** Both runs were on the same laptop, with uv and git already installed on Windows.

## Re-run, 2026-12-10, on 7e8e29d (after the rename and history clean-up)

A fresh clone of `entry/final` in a new temp folder, a new `.venv`, and empty model caches (`HF_HOME` and
`FASTEMBED_CACHE_PATH` pointed into the temp folder), on Windows in Git Bash. Every README command in "Setup and run"
exited 0 (measured): `uv venv`, `uv pip install -e ".[dev]"`, `relatehack fetch click`, `python scripts/demo.py` (all
five steps, ending with the rename re-attached and the lesson `fresh` again), both `scripts/cypher.py` calls,
`relatehack search` (downloaded the model, then `get_best_encoding` ranked first), `relatehack index --pinned click`
(invariants ok), and `relatehack setup-claude` in a second clone standing in for a judge's repo (printed both
`claude mcp add` commands; they were not run). `pytest -q`: 249 passed in 112 s (measured). `store/demo.rl` had the same
SHA-256 (399a25b1...) before and after, and the clone had no uncommitted changes at the end. Per-step times were not
recorded this time; see the tables above for the 2026-12-07 times.
