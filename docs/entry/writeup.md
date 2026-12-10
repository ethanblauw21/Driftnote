# Driftnote write-up (draft for Devpost)

Paste everything below the line into Devpost.
Title: Driftnote. Tagline: "Notes a coding agent leaves on your code, that know when the code has changed."

---

## The problem

A coding agent starts every session from nothing. If it learned yesterday that a function has a trap, today it can
fall into it again. The usual fix is a notes file, with two problems: the agent reads all of it whatever it is
working on, and nothing tells it when a note is out of date.

This is for developers who use a coding agent on the same code day after day.

## What it does

When an agent learns something, it saves a one-line lesson anchored to the function it is about. Before any later
edit, a hook looks up that code in a Relate graph and shows the lessons that apply.

In the demo, the agent is about to edit `secho()` in click, a public Python library. The lesson is on
`should_strip_ansi()`, two calls away. The agent is told:

> Never strip ANSI codes or test isatty() before echo(): echo already asks should_strip_ansi
> (pitfall; fresh; callee should_strip_ansi, 2 hops)

Each lesson carries a status, worked out when it is shown:

- `fresh`: the code is as it was when the lesson was written.
- `stale`: that code has changed.
- `drifted`: something it calls has changed.
- `orphaned`: the code is gone. After a rename, the lesson can be attached to the new name.

## How it uses Relate, and why

**What connects to what:** `(:Lesson)-[:ANCHORED]->(:Anchor)-[:ON]->(:Symbol)-[:CALLS]->(:Symbol)`

The relationships do three jobs:

1. **Finding lessons.** From the function being edited, a variable-length path over `CALLS` finds lessons on the
   functions it depends on. Their text may have nothing in common with the code on screen.
2. **Spreading staleness.** A change to a function marks lessons on its callers as `drifted`, up to two calls away.
3. **Surviving renames.** The anchor is a node, not a property on an edge. Re-indexing deletes the old function but
   not the anchor, so the lesson is never silently lost.

**Mode: a single `.rl` file.** The hook is a new short-lived process each time the agent touches code. An embedded
file needs no server, outlives the process, and can be committed: `store/demo.rl` is in the repo.

**Relate features used:** the embedded Python library, Cypher, variable-length paths, uniqueness constraints, a vector
index, a full-text index, read-only opens, and `flush()` checkpoints.

## What we measured

**Real use in one project: command lessons help, and none was rated wrong.** From 2026-11-14 to 2026-12-09 the hook
ran in the author's own orchestration project: 13,889 hook calls in 235 Claude Code sessions, showing a lesson 702 times
(measured). The agent rated 311 of those showings: 33 helped, 278 did not apply, and **0 were wrong** (measured counts;
each rating is the agent's own judgement). That is a helped rate of 0.11 per rated showing (95% interval 0.08 to 0.14),
or 0.21 (0.14 to 0.30) counting each lesson once per session (intervals modelled).

- **All 33 helps came from command lessons**, the ones shown before the agent runs a command such as `git show`. The
  best one helped 10 times out of 12 rated showings, the next 6 out of 11.
- **Lessons on code did not help in this period.** Lessons on the code being edited were rated 9 times, all "did not
  apply". Following calls to nearby code added only 3 showings, and none was rated. So no lesson has yet helped because
  of the graph walk. The two-hop lesson in the demo is a prepared example.
- **Some lessons are noise.** One was shown 131 times and never helped; another was shown 99 times and never rated.
- **Over half the showings (391 of 702) were never rated**, so the helped rate covers only the rated ones.
- **For four days the store would not open.** From 2026-11-19 to 2026-11-23 a Relate 1.0.1 write-ahead-log fault left
  the store unreadable, so the hook showed nothing; that accounts for 2,255 of the 2,269 hook calls that logged an
  error (measured). The hook failed open, so the agent's work was never blocked. Since the fix on 2026-11-24, 11 calls
  have logged an error (measured). Account: `docs/decisions.md`, 2026-11-23.

This is one project, used by one person, and it is private, so these numbers can't be checked by anyone else. Source:
`benchmarks/results/eval2-conductor-2026-12-09.md`.

**Across every store on the machine** (that project and others, as of 2026-12-08), agents rated lessons helpful 62
times, not applicable 332 times and **wrong 3 times** (measured counts). These are feedback reports, not showings, and
at least 4 of the helps came from deliberate tests (`docs/decisions.md`, "Three dogfood tests"). Two lessons about Git
Bash account for 23 of the 62.

Two examples are in the video. On 2026-12-01, an agent changing this project's hook rated the lesson "The hook must
never block or fail the agent's tool call" as helpful, noting "reindex_hook now catches every exception, logs it and
returns '' instead of re-raising". The other is a re-enactment: Git Bash on Windows garbles some `git show <rev>:<path>`
commands, and the lesson gives the fix.

**The graph did not improve code search.** On 145 queries over three public repos, plain vector search scored 0.596
MRR@10 and adding graph neighbours lowered it to 0.361 (measured). So search uses vectors alone, and the graph is used
for lessons. That run was made on day 1, with extractor version 2 and uncommitted code; it has not been repeated on
the current version. Source: `benchmarks/results/dev-v2.md`.

**Not shown:** that following calls finds better lessons than looking only at the function being edited. In real use it
added too few showings to tell (above), and the planned test set for it was not built. **Not measured:** how accurate
the statuses are on public code. The status rules are tested on small fixtures. Plan: `docs/public-eval-plan.md`.

## Does a lesson prevent a mistake?

We don't know yet. We gave a coding agent (`claude-sonnet-5-5`) nine tasks with a known trap, six on this repo and three
on click, and ran each three times with no lessons, to see which traps catch it. None did: 0 mistakes in 27 runs, 18 on
this repo and 9 on click (measured; 95% interval 0 to 12.5%, modelled). With no mistake to prevent, we stopped before
showing the agent any lesson, so this is evidence neither for nor against lessons.

The runs were not fully isolated. They shared a Python environment (`.venv`), and one click run changed it for the runs
after it. Some of this repo's task folders also still contained the advice we meant to hide. Full account:
`docs/eval3-null-result.md` and `docs/eval3-click-pilot.md`.

## Third-party tools

Relate 1.0.1 (`relate-db`), tree-sitter and its Python, TypeScript and JavaScript grammars, fastembed, NumPy, the MCP
Python SDK, and uv and pytest for development. The embedding model is `jinaai/jina-embeddings-v2-base-code`, run
locally. The demo store contains the code graph of click 8.5.1 (BSD-3-Clause).

Nothing needs an API key. The live hook needs Claude Code with the user's own login; the demo does not.

## AI tools used

Most of the code and docs were written with Claude Code (Claude Opus 5.5 and Sonnet 5.5), directed by the author. The
lesson test above ran Claude as the agent being tested.

## Prior art

Four of the author's earlier projects shaped the design: codebase-indexer, segmem, claude-conductor and arming-room.
**They were design inspiration only; no code was reused from any of them.** This project was started on 2026-11-12,
inside the contest period.
