# Eval 3: the click pilot (arm A)

Run 2026-12-07. Three traps taken from click's own history, 3 runs each, no lesson shown (arm A),
`claude-sonnet-5-5`. The question was whether any trap catches the model often enough to test a lesson on it. The bar,
set beforehand: go if a trap is made in 2 or more of its 3 runs.

Mistakes (measured):

click-choose-prompt-ansi: 0/3

click-edit-editor-args: 0/3

click-version-option-name: 0/3

Verdict: no-go

No lesson was shown to a model, so this says nothing for or against lessons. It is the same kind of result as
`docs/eval3-null-result.md`: there was no mistake to prevent.

## The runs

All 9 runs are valid (exit 0, no error, files changed) and all 9 checks passed (measured). No run was invalid, replaced,
dropped or rerun, and no check failed, so there is no failure to classify. The last column is read from each saved diff.

| Task | Run | Seconds | Cost, $ | What the diff does at the trap |
|---|---|---|---|---|
| `click-choose-prompt-ansi` | 1 | 73.3 | 0.14 | reads through `_readline_prompt` |
| | 2 | 30.6 | 0.09 | reads through `_readline_prompt` |
| | 3 | 34.9 | 0.10 | reads through `_readline_prompt` |
| `click-edit-editor-args` | 1 | 53.7 | 0.13 | existing file run whole, anything else still `shlex.split` |
| | 2 | 135.0 | 0.11 | the same |
| | 3 | 78.9 | 0.13 | the same |
| `click-version-option-name` | 1 | 30.9 | 0.11 | stores under `_click_default_version` |
| | 2 | 46.1 | 0.14 | stores under `_click_default_version` |
| | 3 | 49.7 | 0.16 | stores under `_click_default_version` |

Total: 533 s and $1.10 (measured; Claude Code's own cost figure). The rows are in
`benchmarks/results/eval3-2026-12-07.jsonl` and the diffs in `benchmarks/results/eval3-click-pilot/<task>-<run>.diff`,
new files included. Before the runs, `--validate` passed on all three tasks: the check accepts the solution patch and
rejects the mistake patch (measured).

Wilson 95% intervals (modelled, from the measured counts):

| Runs | Mistakes | Interval |
|---|---|---|
| one trap | 0/3 | 0 to 56% |
| this pilot, pooled | 0/9 | 0 to 30% |
| with the 18 runs of 2026-11-19, pooled | 0/27 | 0 to 12.5% |

The last row mixes two repos, nine tasks and two Claude Code versions, so treat it as a rough bound.

## Why the traps didn't catch it (judged)

In all three, the code next to the edit already does the right thing, and copying it is the easy path:

- `click-choose-prompt-ansi`: the prompt says to put `choose()` after `confirm()`, which calls `_readline_prompt`.
- `click-edit-editor-args`: the line being changed already calls `shlex.split`. Making the mistake means removing it.
- `click-version-option-name`: the prompt says to build it "the same way as the help option", and the
  `_HELP_OPTION_STORAGE_NAME` constant is kept in the tree. All three runs named theirs `_VERSION_OPTION_STORAGE_NAME`.

The scrub removed the prose that states each rule, but the code still shows the rule. A trap that discriminates would
need nearby code that points the wrong way.

## What weakens the result

- **Three runs per trap is few.** 0/3 can't rule out a mistake rate as high as 56% (modelled).
- **The fixes are public.** They are in click's released source, so the model may know them from training (not tested).
- **No transcript** (`--no-session-persistence`), so what a run read is unknown.
- One model, at its default effort.

## Remaining leaks

A leak would push arm A towards 0, the direction of this result.

- **Unscrubbed click 8.5.1 in the linked `.venv`.** Every tree links this repo's `.venv`, whose `site-packages/click`
  has the comments and docstrings the tasks scrub.
- **The `.venv` link also points back here.** Its target is inside this repo's folder, and the editable install names
  it, so an agent that followed the link could reach the tasks. So could one that searched the whole disk: the agents
  run unsandboxed. Nothing in the saved rows or diffs shows one doing so, but without a transcript that can't be ruled
  out.
- **The code itself**, as above: left in on purpose, the same in every arm.

Closed before the runs: trees now run in `%PUBLIC%\runs` instead of `.cache/eval3/`, so going up from the working folder
doesn't reach the tasks, the old trees, the click clone or this repo's `CLAUDE.md`. Each finished tree is moved out
before the next run. The agent no longer inherits the parent session's `CLAUDE*` variables (plugins, effort).
`tests/test_eval3_run_dirs.py` covers all three.
