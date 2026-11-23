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

## Work repos and redaction

Using relatehack on work repos is expected. That is where most of the real use happens, and most of the fixes
come from it. What is restricted is what leaves a work store and ends up in this repo, since this repo goes
public. Work stores live in that project's `.relatehack/`, which setup keeps out of git, and the machine store
lives in `~/.relatehack/`. Neither is ever committed.

Anything taken from a work session and written into this repo (decisions, issues, commit messages, the
write-up, seed lessons, eval results) gets redacted first.

Redact:
- internal app, service, repo and project names (use "a work web app" or similar);
- cloud project ids, API key names and ids, service accounts, bucket and database names;
- hostnames, internal URLs and domains, IPs, and machine names (`host:` values);
- file paths and symbol names from work code;
- customer, vendor and coworker names;
- the text of a work lesson where it contains any of the above. Describe what it is about instead.

Keep:
- public tools, commands and flags as written (`gcloud services api-keys update --allowed-referrers`,
  `gh auth`, `git show <rev>:<path>`, `npx`). A standard CLI is not employer content. Only the values passed to
  it are.
- lesson ids, outcomes and counts. The ids are hashes and say nothing about the code.
- the shape of what happened ("a lesson from a production outage, anchored on a cloud CLI command, was promoted
  machine-wide and fired in another project").

Work numbers can go in the write-up as counts and rates, labelled as coming from private repos. Judges cannot
check them, so the public demo has to carry the proof on its own. Whether a given work story can be told at all,
even redacted, is a question for work, not for this file.

Places this can leak without anyone meaning to:
- `eval-lessons --save` writes to this repo's `benchmarks/results/` only when the store and the hook log are both
  this repo's. For any other store it writes to an `eval/` folder next to the store (fixed 2026-11-18). The saved
  JSON includes work paths and lesson ids, so copy counts from it by hand, with no names or paths.
- `export-lessons` from a work store into this repo. `lessons/seed.jsonl` is for lessons about this repo's own
  code only. Re-export it from this repo's store before submitting, and read it before committing.
  `export-lessons` already leaves out `host:` lessons, and `repo:` and `remote:` lessons unless
  `--include-remote` is passed: a work repo's id or remote names the employer.
- Notes an agent writes into `docs/` after a session on a work repo. Read them for names before committing.

Before making the repo public, search the whole history, branches included, for internal names. A squash merge
cleans `main`, but the original commits stay reachable from a pushed branch or an open pull request.

## Before submitting

- Freeze features on 2026-12-06 or so. The last few days are for the demo, the write-up and a clean setup run on
  a fresh machine, since completeness is judged from setup.
- Final eval 2 numbers, each labelled measured, with the date range and session count.
- Search the history and every branch for internal names (see "Work repos and redaction"), and delete stale
  branches that held unredacted text.
- Make the repo public.

## When something looks wrong

- No lessons where you expected some: find the call in `hook.jsonl` (search it, do not tail it, since the hook
  logs the command that reads it) and check `outcome`. If there is no line at all, the hook did not run for
  that tool call.
- A lesson shows `orphaned` after switching branches: the next index run should reconnect it if the code is back
  under the same name.
- A lesson shows `stale` right after it was written: that should not happen any more. If it does, the code
  changed between the edit and the `remember`, and `reindex` first will fix it.

- The agent shows a `<relatehack-error>` tag, or Claude Code says "relatehack: lessons are off for this repo":
  the store won't open. See the next section.

## A store that won't open

Relate refuses the file, so the hook, both MCP servers and the Stop re-index all fail on it, and they keep
failing until it is repaired. Each session is told once (an error tag for the agent, a `systemMessage` for you),
and `hook.jsonl` logs `"outcome": "broken"`. A busy store (another process holds the lock) is different: it
stays quiet and clears by itself.

1. `relatehack doctor --store <store>` says `missing`, `busy`, `broken: <Relate's error>` or `ok` with the
   lesson counts.
2. Back the file up outside the repo before anything else, with any files next to it. Keep the original until a
   repaired copy is proven.
3. If the error is `WAL commit timestamp N must advance past N`, the snapshot is sound and only the WAL after it
   can't replay (docs/decisions.md, 2026-11-23). Rebuild from the snapshot on a copy:
   `cargo run --release --manifest-path scripts/rl-rebuild/Cargo.toml -- <copy>.rl <repaired>.rl`.
   It drops everything committed after the last checkpoint. Before trusting it, check that those commits held
   no lessons: on 2026-11-23 they were 17 batches of one re-index (code properties only).
4. Prove the lessons: `relatehack lessons --all --store <repaired>.rl --repo <repo> --root <root>`, against an
   earlier export or the ids in `hook.jsonl` `shown` entries. Then `relatehack doctor` on it.
5. With every session in that repo closed (their MCP servers open the store on each call), put the repaired
   file in place and run `relatehack index` (or let the next Stop re-index) to bring the code graph up to date.

Any other `storage error` on a file that exists: back it up, then `relatehack export-lessons` from the newest
copy that opens. If none opens, re-create the store with `relatehack setup-claude` and re-import the lessons.

If any of this stops matching how the tool behaves, tell me and I will update this file.
