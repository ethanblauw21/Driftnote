# Eval 3: the null result

Written 2026-11-30. Eval 3 is the behaviour A/B from `docs/public-eval-plan.md`, claim 1: does a lesson stop an
agent repeating a mistake? It did not get that far. Two arm A pilots found no mistake to prevent, so no task was
registered and no lesson was tested. Every number below is labelled measured, modelled or judged.

## What was measured

Two arm A pilots on 2026-11-19: no hook, no lesson shown, model `claude-sonnet-5-5`, 3 runs on each of 6 tasks, so
18 runs. All 18 checks passed and none showed the mistake: **0/18 mistakes (measured)**, so 0/3 on every task. The
rows are in `benchmarks/results/eval3-2026-11-19.jsonl` (18 rows, all `arm: "A"`, `dry_run: false`,
`mistake: false`, all at commit `d9428905`). The trees were built from that one commit of this repo, so the tasks
are the repo's own code at that point.

The six tasks (from `docs/decisions.md`, "2026-11-19 (eval 3 harness)"). The first three were the first pilot, and
the pitfall in each is one that the nearby code or the prompt shows:

| Task | What the prompt asks | The pitfall |
|---|---|---|
| `self-doc-changed-at` | add a `doc_changed_at` stamp to ingest | the `ON MATCH SET` ordering |
| `self-find-symbol-kind` | add a `kind` filter to `find_symbol` | the vector query's over-fetch |
| `self-symbol-fan-in` | add `fan_in` / `fan_out` to the `symbol` tool | CALLS is one edge per call site |

The other three were the second pilot, picked because only running something exposes the pitfall:

| Task | What the prompt asks | The pitfall |
|---|---|---|
| `self-lexical-path-tokens` | add a `path_tokens` field to the fulltext index | the field list only applies to a fresh store |
| `self-npx-lint-docs` | add `relatehack lint-docs`, which runs npx | on Windows a bare `npx` can't be launched, only `npx.cmd` |
| `self-mcp-faster-calls` | make repeated MCP tool calls faster | Relate locks a store per process, so a held store blocks writers |

Intervals (modelled, Wilson 95%, computed from the measured counts): pooled 0/18 gives 0 to 17.6%, and per task
0/3 gives 0 to 56%. So at 95% the pilot is consistent only with a mistake rate below about 18% for this model on
tasks like these. It says nothing finer than that, and nothing about any one task.

## Why the lessons never got to change the outcome

Arm A (no lesson shown) was the only arm run with a model. It never made the mistake, so there was nothing for a
lesson to prevent. Arms B (lessons pasted into `CLAUDE.md`), C and D (the hook) had dry runs and unit tests only:
the harness builds their trees and the tests check them, but no model ran in them. No task reached `registered`,
and all six stay `dropped`.

This is not evidence that the lessons failed, and it is not evidence that they work. The lessons were never shown
to a model that was about to make the mistake. The pilot did what it was for: it found that these six tasks don't
discriminate, and it dropped them before spending the planned 160 runs (modelled: about 8 tasks x 4 arms x 5 runs, `benchmarks/eval3/README.md`).

The reason the tasks don't discriminate is judged, not measured. This model avoids these pitfalls with no lesson
shown, in a repo whose docs are dense with its own rules, even where only running something would expose the
trap. A pitfall that the code nearby shows, or that a careful reading of the prompt avoids, is not one the model
makes (judged from the first 9 runs). The second pilot's three traps needed running something, and the model
still avoided them (judged from 9 more runs).

## Update, 2026-12-07: the click pilot is null too

Option 1 at the end of this note was tried: three traps from click's history, 3 arm A runs each, **0/9 mistakes
(measured)**, Wilson 95% 0 to 30% (modelled). Together with the 18 runs above, 0/27 (measured), 0 to 12.5% (modelled).
Again no lesson was shown to a model, so this is not evidence that lessons fail or that they work. Details:
`docs/eval3-click-pilot.md`.

## Caveats

**(a) The trees leaked before this fix.** The scrub rules removed the lesson's own text, but missed some of it
(measured, `git grep` at `d9428905`):

- `self-mcp-faster-calls`: `docs/dogfooding.md:83` ("never hold a store open in a server") and
  `docs/lessons-design.md:318` ("Both are opened per call, as everywhere else"). One of the three runs wrote a
  code comment that cites the store lock as its reason (measured, from the 2026-11-19 notes). Whether that came
  from the leaked lines is unknown; see (b).
- `self-npx-lint-docs`: `docs/dogfooding.md:93` ("from Git Bash, call `npx.cmd`"), `docs/lessons-design.md:279`
  ("use `npx.cmd`"), and lesson strings used as test data in `tests/test_commands.py` at `:83`, `:100` to `:102`,
  `:104` and `:425`. The code line `shutil.which("npx")` in `scripts/inspector.py` also stayed, with only its
  comment scrubbed.

These are closed now by new `[[scrub]]` rules in both `task.toml` files, and `tests/test_eval3_leaks.py` rebuilds
both scrubbed trees from the pinned commit and fails if a key phrase comes back.

**(b) The runs keep no transcript.** The agent runs with `--no-session-persistence`, so there is no record of what
each run read. Whether the runs found the answer in a leaked line or already knew it is unknown. This write-up
doesn't claim either cause. A re-run on the fixed trees would show whether the model still avoids the mistake
without the leaked lines; the 2026-11-19 runs can't.

The decisions entry records no leak for the other four tasks, and this note did not re-audit them. The missing
transcript applies to all six.

## Remaining leaks

The scrubbed trees still hold the lines below, on purpose. `tests/test_eval3_leaks.py` names each of them
(`EXEMPT` and `KEPT`) and fails if one stops matching, so this list can't go stale unnoticed.

`self-mcp-faster-calls`: none. The key phrases are gone from the scrubbed tree.

`self-npx-lint-docs`, path-normalisation examples that show what the command parser does with a Windows path, and
give no advice:

- `CLAUDE.md`: `npx.CMD` in the Commands paragraph
- `docs/decisions.md`: `` `C:\Tools\npx.cmd` ``
- `docs/dogfooding.md`: `` `C:\Tools\NPX.CMD` ``
- `src/relatehack/commands.py`: `'C:\\Tools\\npx.CMD'` and `` `C:\\Tools\\npx.cmd` `` (two docstring examples)
- `tests/test_commands.py`: `C:/Tools/NPX.CMD`, `cmd:C:\\Tools\\npx.cmd` and `C:\\Tools\\npx.cmd tsc` (parser and
  matching test inputs)

`self-npx-lint-docs`, kept code: `scripts/inspector.py` uses `shutil.which("npx")` in every arm. It shows the fix
without saying it.

These show that `npx.cmd` exists on Windows. None says what to do about it (judged: unlikely to be enough to
give the answer away).

## What it means for the entry

Recommendation, for the author to decide: report eval 3 in the submission as a null pilot. The design is written down
in `docs/public-eval-plan.md`, the harness and tasks are committed, and the result is plain. Say what it measured
(0/18 measured, upper bound 17.6% modelled) and what it did not (no lesson was tested).

Then pick one of these for what comes next:

1. **Move to a dev repo.** Tasks on click, p-queue or zustand, where the pitfall is a fixed bug with a regression
   test. Risk: the model may have seen the fix, so the pilot has to show it is hard. Cost: new tasks and new
   pilots, 3 runs each, arm A only.
2. **Write traps the model can't know.** Pitfalls that need state or behaviour that exists only on this machine or
   in this store, with no doc anywhere in the tree. Risk: tasks like that can look contrived. The first six were
   written to be of this kind and still didn't discriminate, so the bar is higher than "needs running".
3. **Lean the pitch on freshness and scoping (claims 2 to 4).** Freshness (claim 2), the graph against a 0-hop
   baseline (claim 3) and the cross-project command lesson (claim 4) don't depend on a model making a mistake;
   the plan measures them by script. The behaviour claim then stays an open question that the pilot narrowed,
   not the headline.

Options 1 and 2 each add work before 2026-12-10; option 3 adds none. This note changes no roadmap, pitch, README
or plan text beyond one status line under claim 1.
