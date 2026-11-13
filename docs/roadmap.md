# Roadmap (theorized) — relateHackProj

Status: **plan, not commitment.** Written 2026-11-12, day 1. Revisit at each weekly check-in and update this file
when the plan changes. The design behind phases 1–2 is in `docs/lessons-design.md`.

**Progress (2026-11-12, end of day 1):**
- Phase 0 is done.
- Phase 1 week A is done, and part of week B (re-anchoring, supersede, feedback).
- Enough of phase 2 is done to dogfood: the hook, its Claude Code adapter, and the lessons MCP server.

Still open in phase 1: drift tuning, plus the lesson gold set and eval 2. See `docs/decisions.md`.

Submission target: **2026-12-10**, a day before the deadline of 2026-12-11 18:00 PST. Thanksgiving falls on Thursday,
2026-11-26, so assume that week is short.

## What this project is

**Agent lessons, anchored to code, that know when they've gone stale.** The code graph and search exist to give
lessons something to anchor to and a neighbourhood to spread through. They are supporting infrastructure, not the
product.

Priority order:

1. Lessons anchored to symbols: the anchor model, freshness, drift, and 1–2 hop retrieval.
2. The hook that puts those lessons in front of a coding agent at the right moment.
3. Non-code anchors: commands and libraries first, concepts last.
4. Everything else.

## Stance on the indexer

**Freeze it, but don't remove it or replace it with a link.**

- The judging criteria include whether the project **works end to end from the setup instructions**. A judge won't
  install a second project to try this one. Lessons can't anchor to anything without the indexer.
- Only work done during the contest is judged, and reused work must be disclosed. If the indexer were an external
  prior project, the core dependency would be prior work.
- It already works: the extractor, sweep, invariants, embeddings, vector search and MCP tools all pass. It's done
  enough. No more retrieval tuning, extra languages or new search arms unless something blocks the lessons work.
- In the write-up, describe the earlier codebase-indexer as prior art whose *lessons* shaped this design, with no code
  reused. Link it there, not as a substitute component.

The open items in `HANDOFF.md` (the query-prefix A/B, the DESCRIBED-query vector, the held-out run) move to the
stretch list. Run the held-out repos once near the end, only if there's time, for honest numbers.

## Phase 0 — today and tomorrow

- First commit. Contest-period work is judged, and commit timestamps are the evidence.
- Check the Relate 1.0.1 feature list at the end of `docs/lessons-design.md` (zero-length paths, `COUNT {}`, the
  `ON MATCH SET` + `CASE` behaviour). A missing feature changes the queries, so this comes before any schema work.
- Confirm the official Devpost rules. The draft rules disagreed on the start date and on whether earlier work can be
  extended.

## Phase 1 — lessons graph core (Nov 13–26, two weeks)

This is the most important phase, and it's all graph work.

| Week | Deliverables |
|---|---|
| Nov 13–19 | `:Anchor` model and constraint. `body_changed_at`, `mtime` and `size` recorded at ingest. Derived freshness (`fresh`/`stale`/`orphaned`) with the lazy three-tier cascade. `remember` write tool. Freshness mutation suite (eval 1) green. |
| Nov 20–26 | Drift across 1–2 hops. Hook retrieval query with hop decay and degree penalty. `supersede`, `feedback` and re-anchoring proposals. About 40 seeded lessons and the hook-retrieval gold set (eval 2), measured against the 0-hop baseline. |

Done when: eval 1 passes on every scripted edit, and eval 2 shows whether the hops beat the 0-hop baseline. If the
hops don't help, record that honestly and decide whether to change the scoring or narrow the window.

## Phase 2 — hook and non-code anchors (Nov 27–Dec 3)

- **Hook core:** JSON in, pointer lines out, agent-neutral. Plus a thin Claude Code adapter (PreToolUse on Read and
  Edit).
  - Latency budget: it must feel instant. Anchor-based retrieval is pure graph, so the hook never loads the
    embedding model. Keep it that way.
- **Sessions:** `:Session`, `LEARNED`, and `SAW` with outcomes.
- **Non-code anchors, one type at a time:**
  1. `:External` (libraries), fingerprinted by package version. The nodes already exist.
  2. `:Command`, fingerprinted by tool version and invocation shape, triggered by Bash calls.
  3. `:Concept`, only with a small fixed vocabulary and `IMPLEMENTED_BY` links to code. Skip it if time is short.
- **Behaviour A/B (eval 3):** seeded tasks with and without the hook, labelled as judged, honest n.

## Phase 3 — ship (Dec 4–10)

Each of these maps to a judging criterion. Budget the full week; it always takes longer than expected.

- **Setup from a clean clone** (completeness). One install command, and a committed demo store (`store/demo.rl`) with
  pre-indexed repos and seeded lessons, so a judge can try it in under five minutes without the roughly 2-minute
  embedding run (measured on CPU, see `docs/decisions.md`). Test it on a machine or VM that has never seen the repo.
- **Demo video, 3 minutes or less** (clarity). Script:
  1. The problem: an agent repeats a mistake.
  2. A lesson is written and anchored.
  3. A later edit two hops away surfaces it.
  4. The code changes and the lesson flips to `stale`.
  5. A rename, and the anchor is re-attached.
  6. The A/B result.
- **Visuals** (clarity, public vote). One graph picture of Lesson → Anchor → Symbol → callers. Cheapest option first:
  Relate's playground or a screenshot. A WebAssembly viewer only if everything else is done.
- **Write-up** (all criteria). The problem, how it works, what the graph does that vectors can't (three concrete
  queries), measured results with labels, limitations, and a prior-art and AI-tool disclosure.
- **Relate features statement.** Embedded store, Cypher traversals, vector and fulltext indexes on the same nodes,
  MCP.

## If there's a spare week

Ranked by value to the judges:

1. **Dogfooding evidence.** Run the hook on this project's own development from phase 2 onwards. Real lessons caught
   while building it are stronger proof than seeded ones, and they make honest demo data (the repo is public, so
   there's no data concern).
2. **A second agent adapter** (Codex or another CLI agent). This shows the hook core really is agent-neutral, as
   designed.
3. **Shared lessons across projects** (`docs/lessons-design.md`, "Shared lessons across projects"). This needs the
   External and Command anchors from phase 2. It adds a per-machine commons store, publishing only with the user's
   explicit approval, and freshness by tool identity. Demo: a lesson learned in one project prevents the same
   mistake in another. It's the strongest fit for the "Context, Connected" theme, so it comes first if phase 2
   finishes early.
4. **Concept anchors** with the fixed vocabulary, if phase 2 skipped them.
5. **Held-out eval run** for retrieval and hook gold on lru-cache and bullmq, reported separately.
6. **Retrieval polish** from the `HANDOFF.md` list. Last, because judges weigh it least.

## Explicitly out of scope

- New languages beyond Python and TypeScript.
- More retrieval arms or tuning beyond the frozen vector default.
- A server or hosted mode. Embedded is the point of Relate.
- Any employer or customer code or data, anywhere.

## Risks

| Risk | Mitigation |
|---|---|
| Relate 1.0.1 lacks a Cypher feature the queries assume | Check in phase 0. Rewrite with fallbacks listed in the design doc. |
| Hop retrieval is too noisy on hub symbols | The degree penalty, a confidence floor of 0.9, a pointer cap, and the noise-per-edit metric in eval 2. |
| The hops don't beat the 0-hop baseline | Report it. The freshness and drift features still stand on their own. |
| Hook latency annoys the agent or the user | No model load in the hook, and lazy checks scoped to the touched file. |
| Phase 3 gets squeezed | Phase 3 starts on Dec 4 no matter what. Unfinished phase 2 items move to the stretch list. |
| Rules change (start date, prior work) | Check the official rules in phase 0 and again before submission. |
