# Lessons, anchors and staleness — design draft

Status: **phase 1 core built 2026-11-12** (`src/relatehack/lessons.py`, `hook.py`, `lessons_mcp.py`; tests in
`tests/test_lessons.py`). Where the code and this doc differ, the code wins; differences found while building are
logged in `docs/decisions.md`. This is the primary feature of the entry. The code graph and search exist to serve
it. Every Cypher block below is untested against Relate 1.0.1; the "Verify in Relate" list at the end says what to
check first.

## Goal

An agent should not make the same mistake twice in the same code. Concretely:

1. When an agent learns something about a piece of code, it records a **lesson** anchored to the symbols the
   lesson is about.
2. When an agent later reads or edits code, a hook surfaces the lessons anchored to that code **and to code
   1–2 hops away in the call graph**, as one-line pointers.
3. When the anchored code changes, the lesson is shown as `stale`. When code it depends on changes, the lesson is
   shown as `drifted`. When the anchored symbol disappears, it is shown as `orphaned`. A lesson is never silently
   dropped.

The graph has to do work that a vector store can't. In this design it does three jobs: it chooses lessons by call
neighbourhood, it spreads staleness along dependencies, and it re-attaches anchors after a rename.

## Model

```
(:Session {id, agent, started_at})
   -[:LEARNED]->(:Lesson)
   -[:SAW {at, hops, status, outcome}]->(:Lesson)      // injection log + feedback

(:Lesson {id, text, body, kind, polarity, state, created_at, updated_at, hits})
   -[:ANCHORED]->(:Anchor)-[:ON]->(:Symbol | :File)
   -[:EVIDENCED_BY]->(:ToolCall {id, tool, args_digest, error, at})
   -[:SUPERSEDES | :CONTRADICTS | :REFINES]->(:Lesson)

(:Anchor {id, repo, kind: symbol|file, target_id, fqn_at_write, path_at_write, scope_at_write,
          hash_at_write, shape_at_write, created_at})
```

- `text` is the one-line pointer the hook shows. `body` is the short explanation behind `lesson(id)`.
- `kind` is one of `pitfall | convention | fix | fact`. `polarity` is `do | dont`.
- `state` is the lesson's lifecycle: `active | superseded | retired`. It is set by writes.
- **Freshness** (`fresh | stale | drifted | orphaned`) is *derived at read time* and never stored. A stored
  freshness flag goes out of date the moment someone edits code without running the indexer.

### Why `:Anchor` is a node and not a relationship property

The obvious model is `(:Lesson)-[:ABOUT {hash_at_write}]->(:Symbol)`. It fails because of the ingest sweep:
`DETACH DELETE` on a symbol that disappeared takes the `ABOUT` edge with it, and the lesson silently loses its
anchor. Putting the anchor in its own node (reification) means the sweep only cuts `(:Anchor)-[:ON]->`. The
anchor survives with `fqn_at_write` and `hash_at_write`, so the lesson can be shown as `orphaned`. The anchor
also keeps enough to be re-attached when the symbol reappears.

Anchors are not `:Code`, so the sweep never touches them. Add a uniqueness constraint on `Anchor.id`.

## Ingest change: record when a body changed

Symbol ids are a hash of (repo, path, scope), so they survive an edit. The current `SET n += r` overwrites
`body_hash` and forgets that it changed. Drift detection needs to know *when* a body last changed. Record it during
the MERGE, before the overwrite:

```cypher
UNWIND $rows AS r
MERGE (n:Code {id: r.id})
  ON CREATE SET n.body_changed_at = $now
  ON MATCH  SET n.body_changed_at = CASE WHEN n.body_hash <> r.body_hash THEN $now ELSE n.body_changed_at END
SET n:Symbol, n += r, n.seen = $snap
```

`$now` is the run's datetime (or a monotonically increasing run sequence number, which is safer than wall-clock time
if two runs happen in the same second). Files get the same treatment with `content_hash`.

Mutation test this: whitespace-only edit → unchanged, body edit → changed, move within file → unchanged.

## Freshness, derived

```cypher
// One lesson's freshness, per anchor
MATCH (l:Lesson {id: $id})-[:ANCHORED]->(a:Anchor)
OPTIONAL MATCH (a)-[:ON]->(t)
RETURN a.id AS anchor, a.fqn_at_write AS fqn,
       CASE
         WHEN t IS NULL                          THEN 'orphaned'
         WHEN t.body_hash <> a.hash_at_write THEN 'stale'
         ELSE 'fresh'
       END AS status
```

A lesson's overall status is the worst status across its anchors. `drifted` is checked only for anchors that come
out `fresh`.

### Drift: staleness spreads down the call graph

If a lesson is about `A`, and `A` calls `B`, and `B` changed after the lesson was written, the lesson may no
longer hold. This is the multi-hop query that justifies using a graph.

```cypher
MATCH (l:Lesson {state: 'active'})-[:ANCHORED]->(a:Anchor)-[:ON]->(s:Symbol)
WHERE s.body_hash = a.hash_at_write                    // own anchor still fresh
MATCH p = (s)-[:CALLS*1..2]->(c:Symbol)
WHERE all(e IN relationships(p) WHERE e.confidence >= 0.9)  // proven edges only
  AND c.body_changed_at > l.created_at
RETURN l.id AS lesson, min(length(p)) AS hops, collect(DISTINCT c.fqn)[..5] AS changed_deps
```

Direction is deliberate. A lesson on a caller depends on its callees' behaviour, so drift travels from callee to
caller. A change to a caller says nothing about a lesson on a callee.

Keep the depth at 2 and the confidence floor at 0.9. Unresolved and name-only edges (0.5) would produce false
drift alarms, and false alarms train agents to ignore the label.

### Re-anchoring after a rename or move

As built: `body_hash` includes the definition line, so a rename always changes it, and the body-hash match below
only catches **moves**. Renames are matched on `shape_hash`, the body with the symbol's own name masked. When the
shape matches, re-anchoring carries the verification over and the anchor's hash follows the code
(`lessons.reanchor_proposals`, `lessons.reanchor`).

A symbol's id changes on a rename or a move to another file, so its anchor becomes `orphaned`. Try to recover it:

```cypher
MATCH (a:Anchor) WHERE NOT EXISTS { MATCH (a)-[:ON]->() }
MATCH (s:Symbol {repo: a.repo, body_hash: a.hash_at_write})
WITH a, collect(s) AS cands
WHERE size(cands) = 1                                       // only when unambiguous
RETURN a.id, cands[0].fqn AS proposed
```

The same body hash in exactly one place means a pure rename or move. Propose the re-anchor; don't apply it
silently. Record the change as `a.reanchored_from = a.fqn_at_write`. If the body changed as well, the anchor stays
orphaned. That's correct: a renamed and rewritten function is a different function.

## Checking freshness cheaply: a three-tier cascade, run lazily

Freshness must be correct for the code the agent is touching *now*, even when the indexer hasn't run since the last
edit. Re-scanning the whole repo on every hook call is too slow, and is never needed.

### The cascade

Each tier runs only if the previous one found a difference.

| Tier | Check | Cost | Answers |
|---|---|---|---|
| 1 | `(mtime, size)` against the values stored on `:File` at index time | stat only, no read | Was the file touched? |
| 2 | File `content_hash` | one read and one hash | Did the bytes really change? This catches false alarms such as `touch` or `git checkout`. |
| 3 | Per-symbol `body_hash` | parse that one file | Which definitions changed? |

Tiers 1 and 2 are **filters that decide which files to parse. They are not statuses.** No lesson is ever labelled
"possibly stale" because of a file-level change. Tier 3 costs milliseconds per file, so the cascade always runs to a
confirmed answer before anything is shown. A lesson anchored to an unchanged function stays `fresh` even when other
functions in its file changed.

Ingest change: store `mtime` and `size` on `:File` next to `content_hash`.

### Scope: only files that matter, only when they're touched

- **Only files that have lessons.** Freshness checking needs only files that contain an anchored symbol:

  ```cypher
  MATCH (a:Anchor)-[:ON]->(s:Symbol)<-[:DEFINES]-(f:File {repo: $repo})
  RETURN DISTINCT f.path, f.mtime, f.size, f.content_hash
  ```

  This is typically a small fraction of the repo, and the other files never matter for lesson staleness.
- **Lazily, at the moment of use.** When the hook fires for `path`, run the cascade on `path`, plus the files of
  any neighbour within the hop window that has a lesson. Nothing else is checked. For the code an agent is
  currently reading, freshness is always current.
- **Lazy results are read-time overlays.** A lazy tier-3 check computes current body hashes in memory and compares
  them with `Anchor.hash_at_write`. It does not write to the code graph. The full re-index stays the only
  writer of code nodes and edges, so the sweep and the invariants keep a single owner. The re-index matters for
  keeping call edges current, but no longer matters for lesson freshness.

Drift is the exception. It needs `body_changed_at` on callees, which only the indexer records. Lazy checks cover
`fresh`/`stale`/`orphaned` for the touched file and its lesson-bearing neighbours. Drift reflects the last index run,
and the pointer says so.

### Stale means unverified, not false

A changed anchor means the lesson hasn't been re-checked against the new code. It doesn't mean the lesson is wrong,
and many lessons survive a refactor. Stale lessons are shown with their label. A lesson is retired only through
`feedback(wrong)` or `supersede`, never automatically because its code changed.

## Retrieval for the hook (the 1–3 hop core)

Input: `{repo, path, line_ranges?}` from a Read or Edit. Output: at most N pointer lines.

**Seeding rule (measured, see `docs/decisions.md`).** Seed from the touched line ranges, never from a whole file.
All 165 symbols of click's `core.py` reach 63% of the repo within 2 hops. An Edit always has a range. A Read with no
range gets 0-hop lessons only: lessons anchored in that file.

**Direction-consistent paths (measured).** An undirected `*1..2` pattern mostly finds *siblings*, symbols that
happen to share a callee such as a common `fail()` helper. On click's 8 highest-degree symbols it reached 483
symbols, against 101 for direction-consistent paths. The query follows calls one way: callers of callers, and
callees of callees.

```cypher
// Seeds: symbols overlapping the touched lines
MATCH (:File {repo: $repo, path: $path})-[:DEFINES]->(s:Symbol)
WHERE any(r IN $ranges WHERE s.start_line <= r[1] AND s.end_line >= r[0])
// Neighbourhood: the seed itself, plus 1..2 hops one way up or one way down, over proven calls only
CALL {
  WITH s RETURN s AS t, 0 AS hops
  UNION
  WITH s MATCH p = (s)-[:CALLS*1..2]->(t:Symbol)
  WHERE all(e IN relationships(p) WHERE e.confidence >= 0.9) RETURN t, length(p) AS hops
  UNION
  WITH s MATCH p = (s)<-[:CALLS*1..2]-(t:Symbol)
  WHERE all(e IN relationships(p) WHERE e.confidence >= 0.9) RETURN t, length(p) AS hops
}
WITH t, min(hops) AS hops
MATCH (t)<-[:ON]-(a:Anchor)<-[:ANCHORED]-(l:Lesson {state: 'active'})
// Degree = distinct neighbour symbols. CALLS is one edge per call site, so counting edges overstates it.
OPTIONAL MATCH (t)-[:CALLS]-(nb:Symbol)
WITH l, a, t, hops, count(DISTINCT nb) AS degree
RETURN l.id AS id, l.text AS text, l.kind AS kind, t.fqn AS via, hops,
       CASE WHEN hops = 0 THEN 1.0 ELSE (0.5 ^ hops) / log(2.0 + degree) END AS score,
       CASE WHEN t.body_hash <> a.hash_at_write THEN 'stale' ELSE 'fresh' END AS status
ORDER BY score DESC LIMIT $n
```

As built, there's one more seeding rule, found by the mutation suite. A class's line span overlaps any edit to
one of its methods, so the class would be seeded too, and walking from it pulls in everything that constructs it.
Only the **innermost** touched symbols get the walk. Enclosing symbols contribute only the lessons anchored on
them, at a fixed score of 0.5, shown as `inside <Class>`.

As built (extractor v6), module-level variables are symbols too. `READS` adds 1-hop `reads` and `read by`
neighbours, and drift follows `CALLS|READS`, so a changed constant drifts lessons on the functions that read it.

`OWNS` (method to class) and `EXTENDS` are left out for now. Walking up to a class and back down reaches every
sibling method, which is the same zig-zag problem. Add them back as their own case, for example "lessons anchored on
the enclosing class", with a measured weight.

Scoring choices, each of which needs its own measurement:

- **Hop decay** (`0.5 ^ hops`). Lessons on the touched symbol come first, and 2-hop lessons only fill the remaining
  slots.
- **Degree penalty** (`1 / log(2 + degree)`, distinct neighbours). Without it, a lesson on a hub like click's `echo`
  shows up on almost every edit. This is the graph equivalent of IDF. It never applies at 0 hops: a lesson on the
  symbol being edited always counts in full.
- **Both directions, never zig-zag.** Editing a callee should surface lessons on its callers (the contract they
  rely on). Editing a caller should surface lessons on its callees (the API's pitfalls). Measure whether one
  direction deserves a higher weight. Siblings, meaning symbols that share a callee, are a separate class to test
  in eval 2, not the default.
- **Stale lessons are shown, not hidden**, labelled as stale. Drift is checked only for the returned rows, not
  for every lesson on every hook call.

Pointer format (one line each):
`L-7f3a  pitfall  [fresh, 1 hop via get_best_encoding]  Don't strip ANSI before checking isatty.`

## Write path

MCP write tools, kept separate from the read-only server so read-only stays provable:

- `remember(text, anchors[], kind, polarity, body?, evidence_toolcall?)` creates a Lesson and one Anchor per fqn,
  and snapshots each target's `body_hash`. It refuses an anchor that doesn't resolve to exactly one symbol.
- `supersede(old_id, new_text, ...)` writes a new lesson, adds `SUPERSEDES`, and sets the old lesson's state to
  `superseded`.
- `feedback(lesson_id, outcome, path)` records one showing as its own `SAW {at, outcome, note, path}` edge. As built,
  the outcomes are `helped | not_applicable | wrong`. Only `helped` and `wrong` are counted on the lesson;
  `not_applicable` stays on the showing and never counts against it. `wrong` is the signal to retire
  a lesson.
- **Dedupe on write:** if there is an active lesson with the same anchor set and close text (start with a lexical
  overlap test), reinforce it with `hits += 1` instead of writing a duplicate.

Open question: should lesson text be embedded? jina-v2-base-code is a code model, and lesson text is English. Begin
without vectors on lessons. Anchors carry most of the retrieval weight here, and adding a second embedding model
breaks the one-model rule in the store.

## Command anchors (built, 2026-11-13)

A lesson can anchor to a program an agent runs, not only to code: `(:Lesson)-[:ANCHORED]->(:Anchor {kind:
'command', command, args, where})-[:ON]->(:Command {id: 'cmd:<program>'})`. The anchor is reified as for code, and
`:Command` is not `:Code`, so re-indexing never cuts it.

- **Retrieval is a match, not a walk.** The hook parses the Bash or PowerShell command into invocations (program,
  arguments, shell), nested shells included. It queries anchors whose `command` is one of the programs, then
  keeps those whose `args` are an in-order subsequence of the invocation's and whose `where` matches the
  environment (os, host, and the shell of that invocation).
- **where is identity.** It belongs to the dedupe key, so "use `npx.cmd`" for Windows and the same text with no
  where are two lessons.
- **Freshness.** Commands have no body hash, so a command lesson is `fresh` until it is retired or superseded.
  Version identity, so a lesson can say "until git 2.45", is the version ladder below.
- **Two stores.** The project store, and a per-user machine store with repo id `_machine`. This is the first, narrow
  piece of the commons below: command lessons only, one machine, and written only by the user's `promote`
  (agents write to the project store; there is no agent tool for promoting). The hook makes two short read-only
  queries, because Relate can't join two `.rl` files.

## Shared lessons across projects (planned, after phase 2's non-code anchors)

Status: design only, apart from the machine store for command lessons above.

### Why, and what can be shared

Each project's store stays private by default. Some lessons belong to more than one project, though. A project
that builds a command line tool may find a dangerous failure while testing it. Every other project that runs the
tool should get that lesson too.

Whether a lesson can be shared depends on its anchor:

- **Symbol and file anchors stay local.** An fqn like `src/app/db.py::connect` means nothing outside its repo.
- **Command, library and concept anchors can be shared.** These things exist in many projects at once. A consumer
  project already has `:External` nodes for the libraries it calls, and will have `:Command` nodes for the
  commands it runs, so a shared lesson has something to attach to there.

**Publishing is re-anchoring, not copying.** A lesson found inside a tool's own code is anchored to an internal
function, which no other project can see. Publishing it translates the anchor to the tool's public identity, the
command or package name that consumers actually use. That's the only part of the tool other projects have in
their graphs.

### Where shared lessons live

- One **commons store per machine** (for example `~/.relatehack/commons.rl`), separate from every project store. A
  work machine and a home machine have different commons, so work and personal lessons never mix.
- A project **advertises** chosen lessons to the commons. It never shares a whole store. The idea of agents
  advertising chosen memory as shared comes from the author's arming-room project, which is credited as prior art.
  The idea is borrowed; no code is.
- The hook queries the project store and then the commons, and merges the results. Relate can't join two `.rl`
  files in one query, so it's two short queries. Both are opened per call, as everywhere else. The commons query
  is restricted to lessons whose anchors match the project's own `:External` and `:Command` nodes.

### Publishing needs the user's explicit approval

- It's never automatic. An agent may propose that a lesson be published. Publishing happens only after an explicit
  yes from the user for that lesson, with a no available.
- The approval is recorded on the published lesson: who approved it, when, from which source project, and the
  original anchor.
- Any future delegate allowed to approve on the user's behalf, such as a session supervisor, must be recorded as a
  distinct approver. It would be opt-in per source, and is out of scope until then.
- Unpublishing removes the lesson from the commons. Consumers then stop seeing it on their next hook call.

### Shared lessons are untrusted input

A shared lesson is text written by one agent that is then put into another agent's context, so it's a prompt
injection path. A confused agent, or hostile content an agent read, could plant a bad lesson that sharing would
spread.

- The explicit-approval gate above is the main control.
- Every shared pointer is labelled with its source project, so the consuming agent and the user can tell it
  from a local lesson.
- Each project chooses which sources it accepts, and `feedback wrong` from a consumer flags the lesson back to
  the source for review.
- Shared lesson text keeps the same 240-character pointer limit, and the hook presents it as a note about the
  tool, never as an instruction.

### Freshness of shared lessons: an identity ladder

Code lessons go stale when a body hash changes. Shared lessons go stale when the **tool's identity** changes. Each
published lesson records the identity it was verified against, and a consumer computes the identity it actually
uses. A mismatch shows as `unverified for this version`, not `stale`: the lesson is probably still relevant,
just not re-checked.

The identity is the first rung of this ladder that's available:

1. **A declared version.** Package metadata, a lockfile entry, or `tool --version`.
2. **A commit.** The tool's git HEAD, plus a dirty flag if its working tree has uncommitted changes.
3. **A surface hash**, for tools with no version and no repo. This is the graph-native rung. Take the tool's entry
   point symbol and every in-repo symbol reachable from it over proven `CALLS` edges, sort their `body_hash`
   values, and hash the sorted list. Only changes to code the command actually runs change the identity.
4. **A file hash** of the executable, when there's no source at all.

A hash of the whole folder (every file sorted by path, then hashed in order, as in the author's homelab drift
check) is deterministic and cheap. Here it's the right *filter* but the wrong *identity*. A README edit or a new
test would mark every shared lesson about the tool as unverified, the same over-sensitivity that makes
file-level anchors weaker than symbol anchors. So it plays the role tiers 1–2 play in the lazy check. If the
folder hash is unchanged, nothing changed and the stored identity holds. If it changed, compute the surface hash
to see whether anything the command runs changed.

### Open questions

- How a consumer resolves a command it runs to the tool's source folder, to compute rungs 2–3. Options are an
  explicit mapping recorded at publish time, or the tool's install location.
- Whether concept lessons are ever shareable, given that concepts need the fixed vocabulary first.
- Measuring it: a lesson learned in project A should prevent the same mistake in project B, as a judged
  behaviour A/B like eval 3.

## Evaluation

Three evals, built in this order. The first two are deterministic and run on every change.

1. **Freshness mutation suite.** This is the conformance-fixture approach applied to lessons. Seed lessons on a
   fixture repo, apply scripted edits (whitespace-only, body edit, callee edit at 1 and 2 hops, rename, move,
   delete, rename plus edit, `touch` with no content change, an edit to a different function in the same file),
   then assert each lesson's expected status twice: once from the lazy cascade with no re-index, and once after a
   re-index. Where the two answers can differ (drift), the expected difference is written down too. Expected statuses are written from
   the definitions above, never from the output.
2. **Hook retrieval gold.** Write about 40 lessons across click, p-queue and zustand. For each of a set of edit
   events, list the lessons that *should* surface and the ones that *must not*. Report precision@N, recall, and
   **noise per edit** (pointers shown that weren't gold). Compare hop decay and degree-penalty variants against a
   0-hop-only baseline. The baseline is the "graph adds nothing" null hypothesis, and the hops have to beat it.
3. **Behaviour A/B (judged, small n).** Seeded tasks where a known pitfall exists. Run the agent with and without
   the hook and count how often it repeats the mistake. Label it judged and keep n honest. This is the headline
   result for "usefulness".

## Milestones (submission 2026-12-10)

| Week | Focus |
|---|---|
| Nov 13–19 | Anchor model, `body_changed_at` plus `mtime`/`size` in ingest, derived freshness with the lazy three-tier cascade, the mutation suite, and `remember`. |
| Nov 20–26 | Hook retrieval query and scoring, lesson gold, eval 2. Measure hops against the 0-hop baseline. |
| Nov 27–Dec 3 | Hook core (JSON in, pointers out) with a Claude Code adapter, `SAW` feedback, supersede, re-anchoring, eval 3. |
| Dec 4–10 | Demo video, write-up with prior-art disclosure, setup instructions tested from a clean clone, submission. |

The first two weeks are entirely graph work. Retrieval stays frozen at the current vector default unless it
blocks something.

## Relate 1.0.1 feature check (done 2026-11-12)

Every feature these queries rely on works, and `tests/test_relate_features.py` pins each one, so a Relate upgrade
that breaks one fails the suite. The cost of the 2-hop expansion is measured in `docs/decisions.md`: 5–24 ms per
seed on click. That check is also what changed the hook query above to range-only seeding and
direction-consistent paths.
