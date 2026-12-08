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

**Real use is small.** In the first run on another project, the hook showed lessons 13 times: 3 helped, 10 did not apply
and 0 were wrong (measured count; each rating judged by the agent). Most of the 13 were the same two lessons repeating,
so each is now shown once per session. Source: `docs/decisions.md`, 2026-11-17.

**The graph did not improve code search.** On 145 queries over three public repos, plain vector search scored 0.596
MRR@10 and adding graph neighbours lowered it to 0.361 (measured). So search uses vectors alone, and the graph is used
for lessons. That run was made on day 1, with extractor version 2 and uncommitted code; it has not been repeated on
the current version. Source: `benchmarks/results/dev-v2.md`.

**Not measured:** whether following calls finds better lessons than looking only at the function being edited, and how
accurate the statuses are on public code. Both are planned in `docs/public-eval-plan.md`. The status rules are tested
on small fixtures.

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
