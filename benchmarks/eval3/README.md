# Eval 3: does a lesson stop an agent repeating a mistake?

The plan is `docs/public-eval-plan.md`, claim 1. The harness is `src/relatehack/eval3.py` (`relatehack eval3`).

## A task

`tasks/<id>/`:

- `task.toml`: `repo` (`self` for this repo, or a dev repo in `benchmarks/repos.toml`; never a held-out one),
  `commit` (a dev repo defaults to its pin), `prompt`, `timeout_s`, `status`, `[check]`, and what to remove from the
  tree in every arm (`delete`, `[[scrub]]`). `link_venv = true` points the tree's `.venv` at this repo's.
- `lessons.jsonl`: the task's lessons, in `export-lessons` format.
- `check/`: the check's files. They are copied in after the agent finishes, so it never sees them.
- `solution.patch`: a correct change. `mistake.patch` (optional): the pitfall made.

The prompt changes the anchored code or something 1 to 2 hops from it, and doesn't mention the pitfall. Remove
the lesson's own text from the repo (`CLAUDE.md`, docs, seed files, comments) with `delete` and `[[scrub]]`, or
arm A has it too.

## Status

- `candidate`: being written. Only arm A runs, as the pilot.
- `registered`: frozen. Runs in every arm, and only from a commit with `tasks/` clean (pre-registration).
- `dropped`: the pilot showed arm A never makes the mistake. Kept, and disclosed in the write-up.

## Order

```
relatehack eval3 --list
relatehack eval3 --task <id> --validate                 # solution passes, mistake fails; no agent
relatehack eval3 --task <id> --arm D --dry-run          # builds the tree, shows the agent command; no agent
relatehack eval3 --task <id> --arm A --runs 3           # pilot; keep the task if A fails at least once
# set status = "registered" for the kept tasks, commit, then:
relatehack eval3 --task <id> --arm A --arm B --arm C --arm D --runs 5
relatehack eval3 --summary benchmarks/results/eval3-<date>.jsonl
```

Each run appends one line to `benchmarks/results/eval3-<date>.jsonl`, with the model, the Claude Code version, the
git SHA, the base commit, the lessons the hook showed, and the check's result. Home-folder paths
are recorded as `~`.

A run happens in `%PUBLIC%\runs` (`/var/tmp/runs` elsewhere), outside this repo, so an agent going up from its working
folder doesn't meet the tasks. Its finished tree then moves to `.cache/eval3/` (`--discard` deletes it instead), so the
next agent doesn't meet it either; a run refuses to start while the folder holds another tree. Run one at a time. Trees
get random names so the agent's working directory doesn't name the task; the line's
`run_dir` says which is which.

Real runs use your Claude usage: about 8 tasks x 4 arms x 5 runs = 160 runs (modelled).
