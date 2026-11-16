# Upkeep

What has to keep happening for the lessons to stay useful, and for eval 2 to have real numbers by the
submission date (2026-12-10). Setup itself is in `docs/dogfooding.md`.

## After pulling a new main

1. Reinstall if `pyproject.toml` changed: `uv pip install --python .venv -e ".[dev]"`.

   On Windows, first disable `relatehack-lessons` and `relatehack-code` in `/mcp` in every session using this
   venv. A running MCP server holds its `.exe` open. uv deletes the entry-point `.exe` files and then fails on the
   locked one (os error 32), which leaves `relatehack-hook.exe` missing. Every hook then fails. PreToolUse fails
   open, so lessons just stop showing; in the session where this was found, only the Stop hook's error gave it
   away. For a single new dependency, `uv pip install --python .venv <pkg>==<pin>` does not touch the `.exe`
   files. `setup-claude` checks that the hook exists and runs, and fails loudly if it does not, so running it after
   any reinstall is the quickest way to know.
2. Re-run `relatehack setup-claude` in every project that uses the hook, not only this one. In a new project add
   `--claude-md` (or `--claude-md CLAUDE.local.md` to keep it out of git) so the agent gets the lessons
   instructions; setup prints the block if neither file has it. It re-indexes
   (needed whenever `EXTRACTOR_VERSION` moves), and it rewrites the hook entries if the matcher or the exe path
   changed. Re-running it is safe. It should never leave two relatehack hook groups behind; if you see lessons
   listed twice, that is a bug.
3. Restart Claude Code in each of those projects so the hook and MCP config are picked up.

## Every working session

The agent does most of this if the project's `CLAUDE.md` (or `CLAUDE.local.md`) tells it to. This repo's does,
and `setup-claude --claude-md` writes the same block into any other project. Without it, the agent sees the
pointers but does not send feedback or write lessons, and eval 2 has nothing to count.

- Feedback on every lesson the hook shows: `helped`, `not_applicable` or `wrong`. Unreported showings count as
  `unreported`, which tells us nothing. This is the one habit the numbers depend on.
- A `remember` after any mistake or surprise about specific code, anchored to the symbols it is about.
- A `remember` with a `cmd:` anchor when a command fails because of the machine (execution policy, a `.cmd` shim,
  Git Bash paths), with `where` if it only holds on Windows or in PowerShell.

## Each week

The Thursday check-in is a good time for this. It should take about fifteen minutes.

1. Run eval 2 on each project, leaving out the scripted test runs from before 2026-11-14:

   ```
   relatehack eval-lessons --store .relatehack/graph.rl --since 2026-11-14 --save eval2-<project>-<date>
   ```

   The rows to watch are `0-hop baseline` against `added by graph walk`, and the 2-hop caller row. If the
   2-hop callers keep coming back `not_applicable`, that is the evidence to drop them to 1 hop.
2. Look at the `outcome` counts in the same report. A few `busy` are expected while an index runs. Any `error`
   has the exception and line in `hook.jsonl`, and is worth a fix. `needle_missing` means an Edit's old text
   was not found on disk, which should be rare.
3. Read through the project's command lessons (`relatehack lessons --store ...`) and promote the ones that hold
   on every project on this machine: `relatehack promote <id> --store ...`. Nothing gets promoted unless you run
   that. Agents are told to suggest it, not do it.
4. Retire or correct anything you know is wrong (`feedback ... wrong`, or `supersede`). A lesson that stays
   `stale` for weeks while its code keeps changing is either still true, in which case the next `helped` will
   re-verify it, or no longer worth having.

## Keeping work and the hackathon apart

- Work projects keep their store in their own `.relatehack/`, which setup excludes from git. Nothing there
  should ever be exported into this repo.
- `lessons/seed.jsonl` in this repo is for lessons about this repo's own code only. Re-export it from this repo's
  store before submitting. `export-lessons` already leaves out `host:` lessons, but read the file before
  committing it anyway.
- Numbers from work projects can go into the write-up as counts and rates, with no names, paths or lesson text.
  If that is not clear for a given number, leave it out.

## Before submitting

- Freeze features on 2026-12-06 or so. The last few days are for the demo, the write-up and a clean setup run on
  a fresh machine, since completeness is judged from setup.
- Final eval 2 numbers, each labelled measured, with the date range and session count.
- Make the repo public.

## When something looks wrong

- No lessons where you expected some: find the call in `hook.jsonl` (search it, do not tail it, since the hook
  logs the command that reads it) and check `outcome`. If there is no line at all, the hook did not run for
  that tool call.
- A lesson shows `orphaned` after switching branches: the next index run should reconnect it if the code is back
  under the same name.
- A lesson shows `stale` right after it was written: that should not happen any more. If it does, the code
  changed between the edit and the `remember`, and `reindex` first will fix it.

If any of this stops matching how the tool behaves, tell me and I will update this file.
