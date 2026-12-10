# Public evaluation plan

How to test relatehack in a way that is useful and can be shown publicly. Written 2026-11-17, at the end of week 1
of 4. Plan, not commitment: revisit at each check-in. Numbers are labelled measured, modelled or judged.

## What we have, and what it cannot show

- Real use is the best signal for fixing the tool, and the weakest evidence for judges. Most of it is on work
  repos, which can only be reported as redacted counts and cannot be checked by anyone else.
- So far (measured): 4 helped in three scripted dogfood sessions on this repo (2026-11-13), and 3 helped, 10 not
  applicable, 0 wrong out of 13 showings on one other repo (2026-11-17). Most of the 13 were the same two lessons
  shown again, so the distinct count is much smaller.
- That is enough to say lessons are read and sometimes change what the agent does. It is not enough to say they
  prevent mistakes, or that the graph walk adds anything over the lessons on the code being edited.
- Real lessons only appear when something breaks, a few a week per project (judged). By 2026-12-10, real use
  alone should give somewhere around tens of distinct showings (modelled, a rough guess). That is enough for an
  overall helped rate with a wide interval, and not enough to split it by hops.

The public evidence has to be constructed, reproducible, and on public code. Real use is reported alongside it,
not instead of it.

## Four claims, one test each

### Claim 1: a lesson stops an agent repeating a mistake (eval 3, the headline)
Status (2026-11-30): two arm A pilots, 0/18 mistakes (measured); no task registered, arms B–D not run. See docs/eval3-null-result.md.

Behaviour A/B with a coding agent run headless (`claude -p`) on public repos.

Tasks. Each task has:
- a pitfall: something an agent gets wrong in this code;
- the lesson for it, written before any run and anchored to the code;
- a task prompt that changes the anchored code or something 1 to 2 hops from it, and does not mention the
  pitfall;
- an automated check: a test that fails if the mistake is made, or a grep where a test is not practical.

Where tasks come from:
- This repo's own pitfalls (the store lock, `ON MATCH SET` order, never blocking the hook, syntax errors cutting
  anchors). This code was written in November 2026, after the model's training data, so the model cannot already
  know the answer. These are the strongest tasks.
- Fixed bugs with regression tests in the pinned dev repos (click, p-queue, zustand) and express. The model may
  have seen the fix, so these need the pilot below to show they are actually hard.
- Never the held-out repos (lru-cache, bullmq) until the final run, and never work code.

Arms:
- A: no hook.
- B: the lesson text pasted into `CLAUDE.md`, along with every other lesson for that repo. This is the "why not
  just use CLAUDE.md" baseline, and judges will ask it. If relatehack does not beat B, the pitch changes to
  freshness and scoping, and that is worth knowing early.
- C: the hook, edits at 0 hops (only lessons on the code being changed).
- D: the hook as shipped.

Runs: a fresh clone per run, the same pinned model and Claude Code version in every arm, recorded with each
result. Pilot arm A with 3 runs per candidate task and keep tasks where A fails at least once. Disclose that
selection. Then about 8 tasks x 4 arms x 5 runs = 160 runs. At roughly 5 minutes each that is about 13 hours
serial (modelled), so run 3 to 4 in parallel overnight.

Report: mistake rate per arm with a Wilson interval (measured, from the check), per task and pooled. Also report
whether the agent mentioned the lesson and what feedback it sent (judged).

Pre-register it. Commit the tasks, lessons, checks, arms and n to `benchmarks/eval3/` before the first real run.
That is cheap and it is the thing that makes a small n believable.

Build: `scripts/eval3.py` takes a task folder, an arm and a run count, sets up the clone and the
`.claude/settings.local.json` for that arm, runs `claude -p` with a timeout, runs the check, and appends one JSON
line per run to `benchmarks/results/eval3-<date>.jsonl`.

### Claim 2: lessons know when they have gone stale (eval 1 on real code)

The freshness mutation suite already passes on fixtures. Run the same scripted edits against click and zustand
(whitespace, body edit, callee edit at 1 and 2 hops, rename, move, delete, branch switch) with lessons anchored
to real symbols. Publish the expected and actual status for each, before and after a re-index. This is mostly a
script around what already exists (`scripts/eval1_public.py`), and it is the claim vectors cannot make.

### Claim 3: the graph earns its place (eval 2)
Status (2026-12-09): not shown. Real use on claude-conductor, 2026-11-14 to 12-09: the graph walk added 3 showings, none
rated; all 33 helped were command lessons (measured). The gold set was not built. `benchmarks/results/eval2-conductor-2026-12-09.md`.

Two parts.
- The constructed gold set from `docs/lessons-design.md`: about 40 lessons across click, p-queue and zustand,
  and a set of edit events with the lessons that should and must not show. Report precision, recall and noise per
  edit for 0 hops, callers at 1 hop, and callers at 2 hops. This is what decides caller hops with an n larger
  than two.
- `eval-lessons` from real use on public projects (this repo and any of your public repos), saved weekly into
  `benchmarks/results/`. Work projects as redacted counts only, labelled as coming from private repos.

If the hops do not beat 0 hops, say so. Anchors, freshness, drift and re-anchoring still stand without the walk,
and they are graph features too.

### Claim 4: a lesson learned in one project helps in another

A scripted, recorded run on two public repos. A command fails in repo A, the agent writes a command lesson, you
promote it, and in repo B the same command shows the lesson before it runs. Use a public, reproducible quirk (Git
Bash path mangling on Windows is a good one, since it is already a real lesson). This is the demo for the
"Context, Connected" theme and it should take a day at most.

## Making it checkable

- A GitHub Actions workflow on Ubuntu and Windows: clean clone, the one install command, `setup-claude` on a
  pinned public repo, the test suite, and one scripted hook call whose output is checked. A green badge is
  evidence that setup works from the instructions, which is a judging criterion.
- `store/demo.rl` with pre-indexed public repos and seed lessons, so a judge can try it without the embedding run.
- Every result file stamped with the git SHA, model, Claude Code version and date. `eval-lessons --save` must not
  write work paths into this repo first (`docs/precision.md`, "Also queued").

## Public dogfooding

Real use on public code counts as evidence, and you already have public projects. Running the hook on
codebase-indexer is fine: the clean-room rule is about copying code into this repo, not about using the tool on
another one. Lessons from public repos can be published as they are. Commit this repo's `eval-lessons` results
weekly so there is a dated trail.

## Schedule

- Week of 11-17: the precision fixes. Start the eval 3 harness and pick candidate tasks.
  Start the hook on at least one public repo besides this one.
- Week of 11-24 (short, Thanksgiving): pre-register eval 3, run the pilot and the full runs overnight. Eval 1 on
  public code. The eval 2 gold set.
- 12-01 to 12-06: CI workflow, demo store, the claim 4 recording. Features freeze on 12-06.
- 12-07 to 12-10: write-up, video, a fresh-machine setup run, the history check for internal names, submit.

## What to cut if time runs short, in order

1. The eval 2 gold set (keep real-use eval 2).
2. Arm C in eval 3.
3. Eval 1 on zustand (keep click).

Never cut eval 3 arm B, the pre-registration, or the setup check.
