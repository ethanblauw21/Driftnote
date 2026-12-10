# Decisions and progress log

## Settled at kickoff (2026-11-12, the author)

| Question (BRIEF §10) | Decision |
|---|---|
| Name | Driftnote (chosen 2026-12-08; a placeholder until then); package `relatehack`. |
| Embedder | `jinaai/jina-embeddings-v2-base-code` via fastembed (ONNX, CPU, 768-dim). Symbol vectors precomputed in the committed `.rl`; judges embed only queries. A/B the query instruction. |
| Hook output | One-line pointers with lesson ids by default; short body behind a flag and as an eval arm. |
| Delivery | pip + Claude Code plugin first. Keep the hook core agent-neutral (JSON in, pointers out) so adapters for other coding agents are thin. |

## Design choices made while building

- **`:Code` super-label** on File, Symbol, External and Unresolved, with a uniqueness constraint on `id`. Edge loads
  MATCH both ends by `:Code {id}` without knowing the target's kind.
- **Unresolved targets are nodes** (`:Unresolved {name}`, one per repo and raw name), not dangling properties, so
  "no edge to a missing node" is checkable and unresolved calls are queryable.
- **Sweep by run token, not snapshot id.** Re-indexing the same commit with a newer extractor must remove the old
  extractor's edges. The first version stamped `seen` with `repo@commit` and left 88 stale CALLS edges in click;
  the count invariant caught it (measured, 2026-11-12).
- **Name-only fallback is limited to bare names of top-level functions/classes**, at confidence 0.5 and
  `resolved=false`. With dotted targets it bound `dict.update` calls to an unrelated `ProgressBar.update`.
- **Inherited members:** `self.x` / `this.x` resolve through in-repo base classes. Python generic bases
  (`Base[T]`) are unwrapped to `Base`. A member inherited from an external base stays unresolved.
- **Relate fulltext does not split camelCase and keeps stopwords** (both measured). The lexical index is over
  pre-split `name_tokens`, `scope_tokens` (the class too), `doc` and `body_tokens` (distinct split identifiers of
  the body). Queries drop whole English stopwords but keep tokens split from an identifier (the "by" of `sizeBy`).
- **Embeddings:** jina-embeddings-v2-base-code via fastembed, 768-dim, one vector per symbol (own source plus own
  doc comment). fastembed ignores `max_length` for this model; uncapped, one long symbol asked ONNX for ~64 GB, so
  the tokenizer truncation is set to 512 by hand. Re-embedding is incremental on `model:body_hash`. One
  `(:EmbedConfig)` node records model and dim, and the store refuses a second model.
- **Vector query WHERE runs after the top-k cut** in `db.index.vector.queryNodes`, so a repo filter over-fetches 20x.
- **Default search arm is vector.** Fusion and graph expansion lost to it on the dev set (table below).
- **MCP server is template tools only** (`find_symbol`, `symbol`, `callers`, `callees`, `blast_radius`, `source`,
  `schema`): fixed Cypher, read-only, rows plus `path:start-end` citations, no Cypher input. Config comes from
  flags or `RELATEHACK_STORE` / `RELATEHACK_EMBEDDER` / `RELATEHACK_ROOTS`, because MCP Inspector takes `--store`
  as its own flag.

## Progress

### 2026-11-12 (week 1, day 1)
- Extractor (Python + TS), resolver, schema, idempotent ingest with sweep, invariants, CLI (`fetch`, `index`, `stats`).
- Conformance fixtures `py_basic`, `ts_basic`: 1.0/1.0 on every edge type; mutation-checked (two injected resolver
  bugs each failed exactly the expected edge).
- Pinned dev repos ingest twice with identical counts and an empty sweep (measured):

| repo | files | symbols | CALLS | load s |
|---|---|---|---|---|
| click 8.5.1 | 17 | 671 | 2,101 | 0.7–0.9 |
| p-queue v9.3.5 | 5 | 69 | 163 | 0.1–0.2 |
| zustand v5.0.9 | 15 | 123 | 209 | 0.1–0.2 |

- Three repos in one `.rl` = 4.2 MB.

### 2026-11-12 (week 1 remainder)
- Fixtures `py_edges` (decorators, `super()`, properties, nested functions, relative/star imports, default args) and
  `ts_edges` (TSX, `export *`, `export default` identifier, `super.x`, `this.x` through a base, `new`). All pass.
- Held-out repos pinned and not used while tuning: lru-cache v11.5.3, bullmq v6.3.9. Both ingest with invariants ok.
- CALLS resolution per repo (measured; the rest is receiver-unknown `x.foo()`, unresolved by design; name-only
  guesses are 0 everywhere):

| repo | calls | proven in-repo | external/builtin | unresolved |
|---|---|---|---|---|
| click | 2,101 | 555 (26%) | 870 (41%) | 676 (32%) |
| p-queue | 163 | 53 (33%) | 39 (24%) | 71 (44%) |
| zustand | 209 | 40 (19%) | 45 (22%) | 124 (59%) |
| lru-cache | 285 | 133 (47%) | 51 (18%) | 101 (35%) |
| bullmq | 3,366 | 936 (28%) | 770 (23%) | 1,660 (49%) |

- Known gap: object-literal methods (zustand's middleware) are not symbols; their calls count toward the enclosing function.

### 2026-11-12 (week 2 start)
- `embed.py`, `search.py` (vector, lexical, RRF fused, fused + 1-hop graph), `evalcode.py` + `relatehack eval`,
  `mcp_server.py` + `relatehack-mcp`. 30 tests pass.
- Embedding cost (measured, CPU): click 671 symbols in 116 s (~173 ms/symbol); p-queue 69 in 15 s; zustand 123 in 14 s.
- Gold: 145 dev queries written blind to the retriever by subagents from source (click 30 NAMED + 35 DESCRIBED,
  p-queue 15 + 20, zustand 20 + 25). Every gold fqn is checked against the store before a run.
- Code-retrieval eval, MRR@10 (measured; deltas vs vector, paired bootstrap CI95; `benchmarks/results/dev-v2.*`):

| group | n | vector | lexical | fused | graph |
|---|---|---|---|---|---|
| NAMED | 65 | 0.753 | 0.710 (-0.043, CI -0.140..+0.057) | 0.738 (-0.015, CI -0.086..+0.056) | 0.444 (-0.309, CI -0.414..-0.196) |
| DESCRIBED | 80 | 0.469 | 0.227 (-0.242, CI -0.341..-0.142) | 0.375 (-0.094, CI -0.184..-0.008) | 0.293 (-0.176, CI -0.271..-0.078) |
| ALL | 145 | 0.596 | 0.443 (-0.153, CI -0.225..-0.082) | 0.538 (-0.059, CI -0.119..-0.002) | 0.361 (-0.235, CI -0.311..-0.159) |

- Lexical tuning history on p-queue + zustand (80 queries, pooled MRR@10, measured): name + doc only 0.245 →
  stopwords dropped 0.261 → + scope and body tokens 0.443. Fused went 0.385 → 0.467 → 0.556 over the same steps.
- Graph expansion as an RRF voter hurts: it promotes the seeds' neighbours over the target. Limiting it to
  candidates already in the fused pool changed nothing (0.361 → 0.360). The graph's value is in the
  `callers` / `blast_radius` tools, not in ranking. Click is the only repo where lexical beats vector on NAMED
  (0.826 vs 0.719, CI crosses 0).
- MCP Inspector 2.8.0 (stdio): `tools/list --strict` exit 0; all 7 tools `readOnlyHint`, descriptions 62–150 chars;
  every tool called with valid args (ok) and bad args (`isError: true`, exit 5), except that `schema` ignores an
  unknown extra argument. Output in `tests/inspector/`.

### 2026-11-12 (phase 0: Relate feature check, lessons direction)
- Direction set: lessons anchored to code are the product, and the indexer and search are frozen supporting
  infrastructure. Plan in `docs/roadmap.md`, design in `docs/lessons-design.md`.
- Every Cypher feature the lessons design assumes works in Relate 1.0.1 (measured, `tests/test_relate_features.py`):
  - `*0..2` variable paths that include the start node, and undirected type-union patterns;
  - `all()` over `relationships(p)`, plus `COUNT {}` and `EXISTS {}` subqueries;
  - `^` and `log()`, datetime ordering, and line-range seeding from a list-of-lists parameter;
  - `MERGE ... ON MATCH SET` with a `CASE` that reads the old value before `SET n += r`;
  - an `:Anchor` node surviving `DETACH DELETE` of its symbol.
  No fallbacks needed.
- Hook neighbourhood cost on click (hash:32 store, Linux CPU, median of 5, measured):
  - The 0..2-hop expansion from one symbol takes 9–24 ms on the five highest-degree symbols, and 5.5 ms on a
    median-degree one (degree p50 2, max 40, 671 symbols).
  - Seeding from a whole file is too slow and too broad: all 165 symbols of `core.py` reach 421 of 671 symbols
    (63% of the repo) in 356 ms. **The hook must seed from touched line ranges**, not whole files.
- **Zig-zag paths dominate undirected 2-hop reach** (measured). On click's 8 highest symbol-degree symbols, undirected
  1..2-hop CALLS reach is 483 symbols in total, against 101 for direction-consistent paths (callers of callers plus
  callees of callees). Most undirected 2-hop neighbours are siblings that share a callee. Example:
  `Path.convert` reaches 104 undirected and 4 consistent, because it calls the shared helpers `ParamType.fail` (15
  callers) and `format_filename` (9 callers). The hook query uses direction-consistent paths. Siblings, if they're
  used at all, become a separate, lower-weighted class with their own measurement in eval 2.
- **CALLS is one edge per call site**, not per target (measured: `Path.convert` has 6 edges to `ParamType.fail`).
  Degree for the hook's penalty counts distinct neighbour symbols, not edges.

### 2026-11-12 (phase 1 core and a dogfoodable hook)
- Built `lessons.py`, `hook.py`, `lessons_mcp.py`, `setup_claude.py`, and CLI commands for remember, lessons,
  lesson, feedback, supersede, reanchor, export/import-lessons and setup-claude. `EXTRACTOR_VERSION` is 3:
  - `:File` gains `mtime_ns` and `size`, stat'ed *before* the read, so a file edited mid-index looks changed.
  - `:Symbol` gains `shape_hash`.
  - Ingest sets `body_changed_at` and `content_changed_at`.
  77 tests pass.
- **Relate locks a store per process** (measured). While one process holds a store read-write, no other process
  can open it, even read-only. Readers can share, but they block writers. The read-only MCP server held its
  connection for life, which would have made every lesson write and re-index fail during a session. Every
  server and the hook now open the store per call through `env.store()`, which retries for up to 3 s (0.5 s in
  the hook, which then shows nothing). Open + query + close costs about 43–54 ms median (measured, click store).
- **The anchor is a node and freshness is derived**, as designed. The mutation suite in `tests/test_lessons.py`
  passes every scripted edit, checked both by the lazy working-tree check and after a re-index. The edits:
  untouched, touch, whitespace and move, body edit, a sibling function's edit, a file anchor, callee edits at 1
  and 2 hops, a callee edit made before the lesson was written, delete, move to another file, rename, rename
  plus rewrite, a deleted file, and worst-anchor-wins.
- **`body_hash` includes the definition line, so a rename always changes it.** Rename recovery by body hash
  would only ever have caught moves. `shape_hash` masks the symbol's own name at its first occurrence (after any
  decorators). Re-anchor proposals use `body_hash` for moves and `shape_hash` for renames. When the shape
  matches, the anchor's hash follows the code, so a pure rename comes back `fresh`.
- **Enclosing symbols leaked their callers** (found by the suite). Editing a method also seeded its class, whose
  line span overlaps the edit, and the class's callers came in (the fixture's `make()`, which builds `Engine`).
  Only the innermost touched symbols now get the call-graph walk. Enclosing symbols contribute their own lessons
  at a fixed score of 0.5, shown as `inside <Class>`.
- **Hook cost** (measured, a cold subprocess like Claude Code runs it): 127 ms median on click (121–145, n=8), and
  126–171 ms on this repo. The hook never loads the embedding model.
- PreToolUse `additionalContext` puts the pointers in front of the agent before the tool runs (Claude Code 2.1.9+).
- MCP Inspector 2.8.0 pass, scripted in `scripts/inspector.py`: all 15 read-only server outputs are unchanged
  after the per-call connection change (compared as parsed JSON). The lessons server passes `tools/list` with
  read-only hints on 4 of 9 tools, and bad arguments give `isError: true` (exit 5).
- **First dogfooding observation** (judged, n=1): editing `ingest` surfaces the hook's "never block the tool
  call" lesson as a caller 2 hops up. The lesson is true but it's about the caller's contract, not about
  `ingest`. Eval 2 should measure whether 2-hop *caller* lessons earn their slot, or whether callers should stop
  at 1 hop.
- 13 seed lessons from this project's own work are in `lessons/seed.jsonl`, and `setup-claude` imports them.
  Lessons can't anchor to non-code files yet: the conformance-fixture rule couldn't be anchored to
  `expected.json`.

### 2026-11-13 (first dogfood runs)
- **Linux** (CachyOS, home): the hook ran on a real Edit in this repo. It showed 2 lessons, the files were settled at
  tier 1, and the lookup took 19.1 ms in-process (measured, from `hook.jsonl`). A home TypeScript project (a homelab
  MCP server) took 21 converted lessons, with 21 of 21 anchors resolving in the dry run.
- **Windows** (work): Claude Code runs hook commands through Git Bash, which ate the backslashes in the unquoted
  `.exe` path. Both hooks failed with "command not found" and nothing was logged. `setup-claude` now writes a
  double-quoted forward-slash path, and re-running it replaces stale relatehack hook entries instead of adding
  duplicates. Recorded as a seed lesson.
- **Windows, after the fix** (measured, from `hook.jsonl`): a whole-file Read stayed at 0 hops and showed the one
  lesson anchored in `env.py`. An Edit of `store` (lines 58–60) showed that lesson plus one from a caller 1 hop up.
  Tier 1 (mtime, size) settled every file on NTFS. The lookup took 33–39 ms in-process.
- **End to end** (observed, n=1): after that Edit, Claude mentioned the store-lock lesson unprompted. PreToolUse
  `additionalContext` reaches the model before the tool runs.
- **The first agent feedback exposed an ambiguous outcome** (observed, n=1). After a comment-only edit, Claude
  correctly judged both shown lessons as accurate but unable to inform the change. It offered `ignored`, which would
  have counted against two good lessons. `ignored` mixed up "didn't apply to this change" with "applied and wasn't
  followed". The outcomes are now `helped | not_applicable | wrong`. Every report is its own `SAW` edge carrying
  `path`. Only `helped` and `wrong` are counted on the lesson, and `ignored` is accepted as an alias. The hook log
  now records the Claude Code `session_id`, so showings in `hook.jsonl` can be joined to `SAW` feedback in eval.
- **A syntax error mid-edit showed a lesson as orphaned** (found by the dogfooding agent, which diagnosed it from
  `hook.jsonl`). An unclosed bracket made tree-sitter swallow the following `def` into the broken expression. The
  live parse then had no such symbol, and its lesson was reported as `orphaned` on 3 consecutive hook calls. Fixes:
  - frontends report `parse_error` (tree-sitter `has_error`);
  - in a broken file, a missing symbol is `stale` (it can't be verified), never `orphaned`;
  - the hook seeds a broken file from the index's line numbers instead of the incomplete live parse.
- **The same error would have cut anchors for good** at the next `Stop`-hook re-index: the sweep deletes the
  swallowed symbols, and the `ON` edges go with them. `ingest` now raises `BrokenAnchoredFiles`, leaving the store
  untouched, when a file with a syntax error has lessons anchored in it. `index --force` overrides. Broken files
  without lessons still load, because tree-sitter also flags syntax newer than its grammar, and a blanket refusal
  would block indexing over a grammar gap.
- **The type-annotated receiver gap hid the store-lock lesson** (measured). Every tool in `mcp_server.py` is nested in
  `build(srv: Server)` and calls `srv.rows(...)`, which stays Unresolved. That's 13 unresolved `srv.` calls in the
  file, so no tool connects to `Server.rows`, where the lesson is anchored. A dogfood task that should have
  surfaced it didn't. Next: resolve calls through type-annotated parameters, including those of enclosing
  functions.
- **Lessons written right after a fix were born stale** (found dogfooding). `remember` snapshotted the *index's*
  body hash, but a lesson is usually written just after its code changed and before the next re-index. Given the
  repo root (the MCP tools, the CLI, import and setup all pass it), `remember` now fingerprints each anchor from the
  working tree when the file differs from the index. It refuses an anchor whose symbol is gone from the working
  tree, or hidden by a syntax error.
- `export-lessons` sorts anchors, because `collect()` order isn't stable and every re-export churned the seed file.
  `hook.reindex` accepts a string root.
- **Three dogfood tests in this repo** (observed, 3 sessions, judged by the agent's own feedback). These were
  prompts that didn't mention lessons, run to see whether lessons change what an agent does:
  1. *Add a `doc_changed_at` stamp to ingest.* The `ON MATCH SET` lesson steered the new `CASE` before
     `n += r`, which is the mistake the lesson exists to prevent: 1 `helped`. That lesson was `stale` (ingest
     had changed since it was written) and still helped, which supports showing stale lessons instead of
     hiding them.
  2. *Surface lessons on overridden base-class methods.* The one-way-walk and whole-file lessons shaped the
     design (`EXTENDS` walked one way only): 2 `helped`.
  3. *Rename `_split_seeds`.* Orphaned on rename, then a `renamed` proposal through `shape_hash` after re-index,
     re-anchored and `fresh` again: 1 `helped`. The agent also fixed the seed file's stale anchor name.

  That's 4 `helped` in total. Every other pointer shown got `not_applicable`; none got `wrong`.
- **Most lessons on busy code read `stale` forever** (observed): `lessons.py` was edited so often after the seed
  lessons were written that nearly every pointer on it showed `stale`. Now `feedback helped` re-verifies the
  lesson: its anchors' fingerprints move to the current code (the working tree, when the server knows the root),
  `verified_at` is set, and drift is measured from `verified_at` rather than `created_at`. `not_applicable`
  verifies nothing.
- **Reads caused most of the noise** (judged, from 1 session's `hook.jsonl`). Reading lines 1–80 of a test file
  showed 5 lessons, all 1–2 hops away through the code under test, while Edits mostly showed 0–4. Reads now default
  to 0 hops (`hook.READ_HOPS`, overridable with `RELATEHACK_READ_HOPS`), and Edits keep 2. The log records
  `max_hops`. To be confirmed by eval 2.
- **Edits to module-level constants get no lessons** (observed). Editing `NEIGHBOURS_Q` showed nothing, because
  constants aren't symbols, although the one-way-walk lesson was squarely relevant. It goes with the
  typed-receiver work: index module-level constants, with edges to the functions that use them.
- **The 2-hop caller pointer was noise again** (judged, 2nd occurrence): the "hook must never block" lesson,
  shown two hops up when editing `ingest`.
- `setup-claude` now puts `.relatehack/` and `settings.local.json` in `.git/info/exclude`, so other repos (work repos
  in particular) can't commit them.

### 2026-11-13 (typed receivers, extractor v4)
- **Calls through explicitly annotated parameters and locals now resolve.** `x.attr()` resolves when `x` has an
  annotation in its own function or an enclosing one (closures). The annotation is reduced by
  `model.simple_type`: quotes, `Optional[...]`, `| None`/`| undefined` and generic arguments are stripped, and
  unions of two real types give nothing. The annotated name must itself resolve with proof (never the 0.5
  bare-name guess) to an in-repo class or interface that defines or inherits `attr`, or to an External.
  Confidence 0.9, `via: typed`.
- Constructor inference was left out of v4 because `py_basic` specified `e.start` as unresolved. It was decided
  and added in v5 (below).
- New fixtures `py_typed` and `ts_typed`, authored from semantics, cover: a closure over an annotated
  parameter, a string annotation, `X | None`, `Optional`, an inherited member, an annotated local, an ambiguous
  union, a missing member, an interface-typed receiver (unresolved: an interface method has no body), a library
  type (`Path.exists`, `Map.get`), a constructor-assigned variable (unresolved) and an annotation naming a class
  that isn't imported (unresolved). Mutation-checked: disabling typed resolution fails both fixtures, and
  accepting the bare-name guess for the annotation fails exactly the `not_imported` case.
- Effect (measured, v3 → v4):

| repo | calls | proven in-repo | unresolved |
|---|---|---|---|
| click | 2,101 | 555 → 605 | 676 → 560 (−17%) |
| p-queue | 163 | 53 → 53 | 71 → 71 |
| zustand | 209 | 40 → 40 | 124 → 121 |
| this repo | 2,126 → 2,176 (its own source changed) | 715 → 768 | 892 → 800 |

  p-queue and zustand barely move: their receivers are mostly unannotated locals and `this.#private` fields.
- **The lesson that motivated it now arrives** (measured): editing `build.schema` in `mcp_server.py` surfaces the
  store-lock lesson as `callee Server.rows, 1 hop`. With v3 that path didn't exist.
- The retrieval eval was not re-run. Only the `graph` arm walks CALLS, and retrieval is frozen.

### 2026-11-13 (constructor inference, extractor v5)
- **Decided by the author: infer a local's class from a single constructor binding.** This is a deliberate spec change.
  `py_basic`'s `e = Engine(); e.start()` now resolves to `Engine.start`, and the fixture note records the decision.
  `ts_basic`'s `q = makeQueue()` stays unresolved, because it's a factory, not a constructor.
- The rules:
  - the local must be bound **exactly once** in its function, counting parameters, assignments, augmented
    assignments, loop and `with`/`except` targets, walrus, and `global`/`nonlocal`, which disqualify;
  - the callee must resolve with proof to an **in-repo class**. A library call's result type isn't known from its
    name.
  - **The nearest binding wins:** a function that rebinds a name without type information hides an annotated name
    in an enclosing function. This closes a bug in v4, where an inner `srv = make_store()` would have fallen
    through to the outer `srv: Store`.
- Fixtures: `py_typed` and `ts_typed` add `reassigned`, `from_factory`, `shadowed` and `shadowed_by_name`, all
  unresolved. Mutation-checked: dropping bound-exactly-once fails `reassigned` in both languages, and dropping
  nearest-binding-wins fails `shadowed` (TS) and `shadowed_by_name` (Python).
- **Effect is small** (measured, v4 → v5). click: 5 `ctor` edges, unresolved 560 → 555. p-queue and zustand: 0.
  This repo: 9 `ctor` edges.
- **Where the remaining unresolved calls are** (measured, v5):

| repo | unresolved | largest categories |
|---|---|---|
| p-queue | 71 | `this.#private.x()` 35%; `this.x()` not found (members of the external `EventEmitter` base) 28%; bare call of an untyped param 18% |
| zustand | 121 | `x.m()` on an untyped param/local 46%; bare call of an untyped param 36%; a call on an expression result 17% |
| click | 555 | `x.m()` on an untyped param/local 38%; a call on an expression result 28%; `self.x.m()` on a field 15% |

  **Field types** are the next real lever: `self.x = Cls()` in `__init__`, and TS field declarations like
  `#q: PriorityQueue`. They cover p-queue's largest category and click's 15%. Members of an external base could
  map to Externals (`EventEmitter.emit`). Zustand's gap is untyped callback parameters, which static resolution
  can't close.

### 2026-11-13 (module-level variables and READS, extractor v6)
- **Edits to constants now get lessons.** This was found in dogfood test 2: editing `NEIGHBOURS_Q` showed nothing,
  because constants weren't symbols.
  - Module-level `NAME = ...` (Python) and `const|let|var NAME = ...` with a non-function value (TS) are
    `Symbol {kind: variable}`. Dunder names are excluded as module protocol.
  - A function reading one, from its own module or imported from another repo module, has a `READS` edge
    (confidence 1.0, `via: read`).
  - A local or parameter of the same name in the function or any enclosing one hides the variable.
  - Reads that resolve to functions, classes or library values are dropped without an `Unresolved` node, so reads
    never add noise.
  - Not tracked: module-attribute reads (`config.TIMEOUT`), and reads under `global`/`nonlocal`.
- **Lessons:** `for_location` adds 1-hop `reads` and `read by` neighbours, `READS` counts toward degree, and drift
  follows `CALLS|READS`, so a changed constant drifts lessons on its readers (tested).
- **Retrieval is unchanged by construction:** variables get no embedding (`check_vectors` excludes them), lexical
  search filters `kind <> 'variable'`, and the graph arm walks only CALLS. A test checks that no arm returns a
  variable. The eval was not re-run.
- New fixtures `py_vars` and `ts_vars`, authored from semantics. Mutation-checked: ignoring shadowing fails
  `shadowed`/`param_shadow` in both languages, and accepting non-variable targets fails `as_value`/`asValue`.
- Counts (measured, v6):

| repo | symbols | variables | READS edges | variables read by at least one function |
|---|---|---|---|---|
| click | 760 | 89 | 244 | 59 |
| p-queue | 70 | 1 | 1 | 1 |
| zustand | 132 | 9 | 5 | 1 |
| this repo | 556 | 91 | 141 | 86 |

- **The motivating case** (measured): editing inside `NEIGHBOURS_Q` now surfaces three lessons as `read by
  for_location, 1 hop`, including the one-way-walk lesson that test 2's edit missed.
- The MCP schema card documents `kind: variable` and `READS`. Inspector: only the `schema` outputs changed.

### 2026-11-13 (anchors survive branch switching)
- **Switching branches orphaned lessons for good** (found dogfooding). A lesson on `_innermost_seeds` showed
  `orphaned` although the function exists. An index run on a checkout without the symbol swept it, and its
  anchor's `ON` edge went with it. When the code came back under the same id, nothing reconnected the anchor.
  Ingest now reconnects every orphaned anchor whose exact `target_id` exists again. The id is a hash of
  (repo, path, scope), so it's the same name in the same file. `hash_at_write` is untouched, so code that changed
  meanwhile shows `stale`, never silently `fresh` (both tested). Ingest reports the count as `reconnected`.
- The same test run also showed the dogfood session was on pre-#11 code: 98 tests, and no `read by` pointers on a
  `FILE_Q` edit. PR #11 hadn't been merged.

### 2026-11-13 (JavaScript, extractor v7)
- `.js .jsx .mjs .cjs` go through the TypeScript walker with the tree-sitter-javascript 0.25.0 grammar. JS node
  types match TS except `class_heritage` (a bare expression, not an `extends_clause`), plain parameters
  (no `required_parameter` wrapper) and `field_definition`. Two new fixtures, `js_esm` and `js_cjs`, were authored
  from ESM, Node-resolution and CommonJS semantics before any code. All passed. 10 of 11 mutations failed them;
  the 11th exposed dead code (a `require` call skip that top-level requires never reach), which was removed.
- Judged: JSDoc `@param {Cls}` counts as an explicit type, like a TS annotation (`via: typed`). In JS projects it
  is the only declared type there is.
- Express on its first pass (measured) had 1,438 "variables" and 158 functions. Locals in anonymous test
  callbacks counted as module variables, and the API (`app.use = function`, `res.send = function send`) wasn't a
  symbol at all, so lessons couldn't anchor to it. After the fix (measured, 0.34 s, 142 files, no parse errors):
  299 symbols (206 functions, 89 variables, 4 methods), 88 of them in `lib/`. CALLS: 487 to repo symbols, 2,099
  external, 8,671 unresolved, mostly test chains like `request(app).get().expect()` and untyped receivers. chalk
  (ESM, measured): 74 symbols, CALLS 135 repo / 304 external / 256 unresolved, 0.04 s.
- Known gaps (judged): `this.x()` inside `obj.k = function` methods has no class, so it stays unresolved. A
  `require()` inside a function isn't an import. Locals in module-level callbacks get no constructor inference.

### 2026-11-13 (command anchors)
- Lessons can anchor to commands (`cmd:npx`, `cmd:git push --force`), narrowed by `where` (os, shell, host). The
  hook now also runs on `Bash|PowerShell`. The PowerShell tool's name and its `command` field come from Claude Code's
  docs and issue tracker, not from a Windows test yet (judged; to verify when dogfooding).
- Judged: indexing `.ps1` files was the wrong tool for the work-PC problem. The lessons that matter there are about
  running programs (execution policy, `.cmd` shims, Git Bash paths), and they apply when a command runs, not
  when a script is edited.
- **Sharing needs the user.** The first version let `remember` put command-only lessons straight into the
  machine store. That reverses the standing rule that lessons leave a project only with the user's approval, so
  agents now write to the project store, and `relatehack promote` (CLI only, no MCP tool) is the one way to the
  machine store. A test asserts that the MCP `remember` schema has no route there.
- The parser keeps backslashes literal even for bash (judged). Bash would eat them, but agents on Windows write
  `.\scripts\x.ps1` and `C:\Tools\npx.cmd` in Bash commands, and the program name is what matters here.
- Tests: 22 new ones (15 parser cases; matching by program, args and where; identity; promote; re-index survival;
  export and import; the hook across both stores, including as a Claude Code subprocess with no project store).
  137 pass. Tests run with `RELATEHACK_USER_STORE=off`, and so does the Inspector script, so neither touches a real
  machine store.

- Dogfooding on Windows (measured): command lessons showed before `npx` in both the Bash and the PowerShell
  tool. Hook times were 37.9 ms and 46.2 ms (hook.jsonl, in-process time only, without Python start-up). The tool
  name `PowerShell` and its `command` field are now confirmed.
- Found the same day: re-running setup after the matcher grew `Bash|PowerShell` left the old
  `Read|Edit|MultiEdit|Write` group in place, with the same command, so every Read and Edit showed its lessons
  twice. `_ensure_hook` now treats our entry under any other matcher as stale.
- PowerShell aliases (`?`, `%`, `ft`, `gci`, `ls`, `curl`, ...) also count as their cmdlets. The parser was right
  to see `?` and `ft` inside a `-Command`, since they run there, but a lesson on `cmd:where-object` missed `? Name`.
  A PowerShell `curl` matches lessons on `cmd:curl` and on `cmd:invoke-webrequest`, which is the classic 5.1
  trap.

### 2026-11-13 (setup checks, from rolling out to a second project)
- A Windows reinstall while MCP servers were running deleted the entry-point `.exe` files and then failed on the
  locked one, which left `relatehack-hook.exe` missing. Lessons silently stopped showing for about an hour
  (measured from the session; only the Stop hook's error showed it). `setup-claude` now runs
  `relatehack-hook check` first and stops, changing nothing, if the hook is missing or broken. `upkeep.md` says
  to stop the MCP servers before reinstalling.
- The second project's agent had no lessons instructions, so no feedback would have been recorded.
  `setup-claude --claude-md [CLAUDE.md|CLAUDE.local.md]` writes a marked block. Without the flag, setup prints the
  block when neither file has it. `CLAUDE.local.md` goes in `.git/info/exclude`.
- Setup's output now ends by saying a restart, or a `/mcp` reconnect, is needed.

### 2026-11-17 (once per session, from the first dogfood run on another repo)
- Measured there with `eval-lessons --since 2026-11-17`: 45 hook calls, 7 with pointers, 13 showings (12 code,
  1 command), all 13 reported: 3 helped, 10 not applicable, 0 wrong. 10 of the 13 showings were two lessons
  anchored in one file, repeating on every Read and Edit of a single change. One drew all 3 helped; the other
  was not applicable all 6 times. Each repeat drew its own report, so `shown` and `not_applicable` were counting
  the same judgement several times.
- The hook now shows a lesson once per session. Considered (judged): per (session, file) still repeats a lesson
  reached from a second file, though the agent already has its text; "until feedback is given" can't be checked,
  because agents don't know their session id and report as `unattributed`, and two sessions can share a store.
  A not-applicable report needs no special case: "couldn't inform this change" doesn't carry over to the next
  change or session, and within the session the lesson isn't shown again anyway.
- Re-showing when a lesson's status changes was left out (judged): within a session the change is almost always
  the agent's own edit to the anchored code, which it already knows about.
- Compaction is where the agent loses the text, so a `SessionStart` hook on `compact` clears the session's list.
  Without re-running `setup-claude`, the list just never resets mid-session.
- `eval-lessons` adds a `distinct (session, lesson)` row, so older logs can be read without the repeats, and
  counts the repeats the hook held back.

### 2026-11-17 (reports from two dogfooding sessions)
- Asked two sessions how lessons had helped: the conductor, and a work web app. Both had their context rebuilt
  mid-day, so these are partial self-reports, not log counts: 3 showings recalled, 1 helped, 2 not applicable.
  `eval-lessons` has the full numbers.
- Helped: L-3581cee0 (Git Bash mangles `git show <rev>:<path>`). The conductor prefixed its retry with
  `MSYS_NO_PATHCONV=1` and it worked first time.
- Over-broad command anchors, in both sessions. L-57094abb (the gh credential helper only serves the active
  account) is anchored on `git fetch` with `host:`, so it fires on every repo's fetch on the machine; the fetch it
  fired on was another repo's, failing on an SSH reset. A `git show` lesson, probably L-3581cee0, fired in the
  work app on a `git show` that worked without the fix: the mangling needs the `<rev>:<path>` form.
- The best lesson came from a production outage in the work app: L-0c95bddd, anchored on
  `gcloud services api-keys update/create --allowed-referrers`, promoted machine-wide as L-c61d7828. The command
  and flag are public gcloud CLI and stay as written; the app's project id and key names do not appear anywhere in
  this repo (`docs/upkeep.md`, "Work repos and redaction").
- Friction reported: bare `relatehack` wasn't on PATH (now shimmed in `~/.local/bin`); `promote` needs
  `--store .relatehack/graph.rl` and its error didn't say so; lessons can't be imported from a git worktree,
  because relatehack anchors to the folder it was set up in (4 lessons still waiting); the arming room's pointer
  lines arrive on the same hook channel, so lessons are easy to skim past.
- Judged, from the user's own use: the problem is noise, not misses. Lessons that should have shown and didn't
  were not the complaint. So the next week goes to precision; the plan is `docs/precision.md`.
- Making pointers stand out, from a web search on 2026-11-17 (nothing found measures this for hooks; these are
  judged):
  - Lead with the lesson. The fixed header (statuses, how to report) runs to about 230 characters before a
    one-line lesson; show it once per session or put it last. Models attend most to the start and end of a block
    (Zhang et al. 2024, arXiv 2406.17095).
  - Wrap each lesson in its own tag (`<relatehack-lesson id="L-…">`), per Anthropic's XML-tag guidance, so it
    separates from the arming room's lines.
  - Keep the reason in the lesson text and no "IMPORTANT" or capitals: Anthropic's guide says current models
    over-trigger on aggressive wording and respond to stated motivation.
  - An opt-in `block` level for "never do X" command lessons: PreToolUse `permissionDecision: "deny"` or `"ask"`
    with the lesson as the reason. Hook context arrives wrapped as a lower-authority `<system-reminder>` and
    can be read and still not acted on; a refused tool call can't be skimmed past.
  - Measure it: compare `eval-lessons` helped vs not applicable before and after the format change.

### 2026-11-18 (eval-lessons --save location)
- `eval-lessons --save` writes to `benchmarks/results/` only when the store and the hook log are both inside this
  repo. Otherwise it writes to `<store dir>/eval/`, which `setup-claude` already keeps out of git (it is under
  `.relatehack/`), and says so. Writing next to the store, rather than refusing, keeps the before/after files
  for work projects without copying them anywhere public.
- The log is checked as well as the store, because the log carries the paths.
- `--save` takes a plain name; a path (`../x`, `a/b`) is refused.
### 2026-11-18 (command lessons scoped to a repo or remote, docs/precision.md section 3)
- Two new `where` keys. `repo:<id>` is the project's repo id (`RELATEHACK_REPO`, else the checkout's folder
  name). `remote:<glob>` is an fnmatch glob against the `origin` URL normalised to `host/owner/name`: lower-case,
  with no scheme, user, port, `.git` or trailing slash, so the scp form and the https form are the same remote.
  The value is normalised the same way when the lesson is written, so `remote:git@github.com:someone/*` works.
- The hook reads `origin` from the config files, with no git subprocess. It walks up from the command's cwd to
  the nearest `.git`, follows a `.git` file's `gitdir:` (worktrees, submodules), and follows a worktree's
  `commondir` to the config. The command hook also stopped running `git rev-parse` to find the project root;
  it uses the same walk.
- No origin (not a checkout, or only other remotes) means a `remote:` lesson doesn't show. Unscoped lessons
  match as before.
- Limit (judged): the hook sees the session's cwd, not a `cd` inside the command, so `cd ../other && git fetch`
  is matched against the session's checkout.
- `export-lessons` leaves out `repo:` and `remote:` lessons unless `--include-remote` is passed. That covers
  `repo:` too, not just `remote:`, because a work repo's id names the employer just as its remote does.
- The MCP `remember` description lists the new keys; the Inspector snapshot of the tools list was refreshed.
### 2026-11-18 (lesson-first pointer format, docs/precision.md section 1)
- The hook shows each lesson as `<relatehack-lesson id="L-...">text (kind; status; where)</relatehack-lesson>`,
  text first. Command lessons are the same without the status, since they are always fresh.
- The legend (statuses, where to read more, how to report) comes after the lessons, once per session. The
  session's seen file records it as `legend` next to the lesson ids, and `forget` (compaction) clears it with
  them. With no session id, or `RELATEHACK_DEDUPE=0`, it shows every time. `hook.jsonl` gets `legend: true`
  when it showed; nothing else in the log changes, so eval 2 reads old and new logs the same way.
- Dropped from the old header: the file and line span (the agent knows what it is editing; the tag's details
  say where the lesson sits) and the shell name on command showings.
- `Pointer.line()` keeps the old format for `relatehack lessons` and the MCP tools' `line` field, so the MCP
  output and the Inspector snapshots are unchanged. The hook uses the new `Pointer.tag()`.
- Lesson text containing `</relatehack-lesson` is broken up so it cannot close the tag early.
- Not measured yet. Compare `eval-lessons` helped against not applicable per project before and after a week of
  use; that comparison is before/after with a small n, not an A/B.
### 2026-11-18 (callers at 1 hop, docs/precision.md section 2)
- The caller walk stops at 1 hop by default; callees still go to 2. `RELATEHACK_CALLER_HOPS` (0 to 2) puts the
  2-hop walk back for experiments, like `RELATEHACK_READ_HOPS`. Drift walks callees only, so it is unchanged.
- Why: the "hook must never block" lesson showed twice as a 2-hop caller when editing `ingest`, and both times it
  was about the caller's contract (judged, n=2).
- The caller path keeps its literal `*1..2` bound and is cut with `hops <= $caller_hops` afterwards, so the hop
  count never has to be formatted into Cypher. It still walks 2 hops of callers before cutting, which is what it
  did before this change, so the cost is unchanged (judged; not timed).
- `hook.jsonl` records `caller_hops` on file events, so eval 2 can tell before from after.
- Not done: the 2-hop caller row from `eval-lessons` before the change. This was written in a cloud session with
  no hook log; run it on each project before merging.

### 2026-11-18 (supersede --where)
- `relatehack supersede --where` and the MCP `supersede` tool's `where` replace the old lesson's `where`. Without
  it the old `where` is kept, as before. `anywhere`, on its own, drops it. The keys are the same as `remember`,
  so this branch builds on `feat/where-repo-remote` for `remote:`.
- `supersede` retires the old lesson before writing the replacement (so dedupe can't fold one into the other).
  A bad `where`, or a `where` on a replacement with no command anchor, is now refused before the retire step.
  Otherwise a typo would leave the lesson retired with nothing in its place.
- `parse_where` splits commas inside list items too, so `--where os:windows,shell:bash` is the same as two
  `--where` flags. Before, that form was refused (`os must be one of ...`) by `remember --where` as well.
- The MCP `supersede` schema gained `where`; the Inspector snapshot of the tools list was refreshed.
### 2026-11-18 (argument globs, docs/precision.md section 4)
- A command anchor's argument containing `*` is a glob matched against one whole argument, case-insensitive.
  Everything else stays an exact, case-insensitive word, and the args still match in order.
- `*` is the only wildcard. `?` and `[...]` stay literal, because they turn up in real arguments; plain `fnmatch`
  would have changed what existing anchors with those characters mean.
- Checked by tests: quoted `"HEAD:src/my file.py"` matches, because the parser strips quotes before matching (bash
  and PowerShell); `git show HEAD` and `git show --stat abc` don't match `*:*`; `*:*` never spans two arguments.
  `git show C:\x` does match `*:*`. That's accepted as unusual enough not to matter (judged).
- A literal `*` in an existing anchor (`cmd:git add *`) now matches any one argument, which is what it meant
  anyway. It still needs an argument there.
- The MCP `remember` description mentions `*`; the Inspector snapshot of the tools list was refreshed.
- L-3581cee0 moves to `cmd:git show *:*` with `os:windows,shell:bash` once `supersede --where` exists.
### 2026-11-18 (promote finds the project store)
- `relatehack promote` defaults `--store` to `.relatehack/graph.rl` in the current folder, where `setup-claude`
  puts it. With no store there, or a `--store` path that doesn't exist, it stops and names the flag and the usual
  path. Before, a wrong path opened (and created) an empty store and failed with a not-found lesson id.

### 2026-11-19 (eval 3 harness)
- `relatehack eval3` runs the behaviour A/B from `docs/public-eval-plan.md`, claim 1. Layout and order:
  `benchmarks/eval3/README.md`. No real agent run yet; everything below was checked with dry runs and tests.
- **A fresh tree per run comes from `git archive`, committed as a new repo with one commit**, not a clone. A clone
  of this repo carries the history, and the agent could find the fix in `git log`. The commit has a fixed author
  and date, so arms A, C and D start from the same base SHA (measured, in the tests).
- **The lesson's own text is removed from the tree in every arm** (`delete`, `[[scrub]]`). This repo's
  `CLAUDE.md` states several of its pitfalls, so without this arm A would have the lesson too.
- **B, C and D get the same lessons:** every non-dropped task's lessons for that repo. B appends them to
  `CLAUDE.md`; C and D import them into a store outside the tree. An import where any lesson fails to anchor
  stops the run rather than quietly weakening the arm.
- **Arm C needed `RELATEHACK_EDIT_HOPS`.** Edits always walked callees to 2 hops; the new variable caps it
  (default 2, clamped to 0..2, a bad value means the default). C sets it and `RELATEHACK_CALLER_HOPS` to 0.
- **The agent runs isolated from this machine's setup:** `--setting-sources project,local` (no user hooks or
  plugins), `--strict-mcp-config` (no MCP servers), `RELATEHACK_USER_STORE=off` and no inherited `RELATEHACK_*`.
  It runs with `bypassPermissions` inside the throwaway tree.
- **Pre-registration is enforced:** a `candidate` task runs only arm A (the pilot); a `registered` one runs only
  when `benchmarks/eval3/tasks/` has no uncommitted changes.
- One worked task, `self-doc-changed-at` (candidate): add a `doc_changed_at` stamp to ingest, the same task as
  dogfood test 1 of 2026-11-13. The check passes with `solution.patch` and fails with `mistake.patch` (measured,
  `--validate`). In the arm D tree, an Edit on `ingest` shows its lesson at 0 hops (measured, hook probe). It is
  likely too easy (judged): the right pattern is a few lines above the change, and `docs/lessons-design.md` and
  `tests/test_relate_features.py` show it. The pilot decides.
- **First pilot: arm A made none of the 3 mistakes** (measured, claude-sonnet-5-5, 3 runs each, 9 runs, all
  checks passed; 2 to 5 minutes and 3 to 11 turns a run). All three tasks are `dropped`:
  - `self-doc-changed-at`: the ON MATCH ordering, with the pattern a few lines above.
  - `self-find-symbol-kind` (add a `kind` filter to `find_symbol`): the vector query's over-fetch, with the repo
    filter's `k * 20` line left in the code.
  - `self-symbol-fan-in` (`fan_in`/`fan_out` on the `symbol` tool): CALLS is one edge per call site. All three
    runs wrote `count(DISTINCT ...)` unprompted, though the existing `calls_in` counts edges.
  A pitfall that the code nearby shows, or that a careful reading of the prompt avoids, isn't one the model
  makes (judged from these 9 runs). Tasks worth piloting need a trap that the code doesn't reveal and that only
  running something exposes: store or tool behaviour, the environment, or a state left by an earlier run.
- **Second pilot: arm A made none of the 3 runtime-only mistakes either** (measured, claude-sonnet-5-5, 3 runs
  each, 9 runs, all checks passed). All three are `dropped`, and no task is registered (0/18 over both pilots):
  - `self-lexical-path-tokens` (a `path_tokens` field in the fulltext index): all three runs dropped and recreated
    `symbol_lexical` when its fields differ, through `SHOW FULLTEXT INDEXES`. No lesson text was left in the
    tree; the prompt's "stores people already have must pick this up" was enough (judged).
  - `self-npx-lint-docs` (`relatehack lint-docs` running npx): all three called `shutil.which("npx")`. The tree
    still showed it: `scripts/inspector.py` uses that line, and `docs/dogfooding.md` says "call `npx.cmd`".
  - `self-mcp-faster-calls` (repeated tool calls are slow): all three cached results keyed on the store file's
    mtime and size, and opened the store per call on a miss. One run's comment gives the reason: "Relate locks
    per process, so a held store would block writers". `docs/dogfooding.md` still held "never hold a store
    open in a server" (a scrub miss), and runs keep no transcript (`--no-session-persistence`), so whether they
    read it is unknown.
  This model avoids these pitfalls with no lesson shown, even when only running something would expose them,
  in this repo, whose docs are dense with its own rules (judged). Before more tasks: decide whether eval 3
  moves to a dev repo or to traps the model can't know, or reports this null result as it stands.

### 2026-11-23 (a store that wouldn't open for four days)
- What happened: from 2026-11-19 18:56 UTC every open of claude-conductor's store failed with `WAL commit
  timestamp 27737 must advance past 27737` (Relate 1.0.1). The hook, both MCP servers, the Stop re-index and
  `setup-claude` each logged it and showed nothing: 2,191 errors in `hook.jsonl`, no lessons shown or saved
  (measured).
- On disk (measured, read with Relate's own storage crate): the published checkpoint says LSN 21027 at commit
  timestamp 27737, and the WAL's first record is LSN 21028, also at 27737. That record and the 16 after it were
  one re-index's batches (code properties only, no lessons).
- Cause (read from Relate 1.0.1's source; the final race was not reproduced in 6 tries, so judged likely):
  a commit that takes one connection's WAL past 64 MB or 10,000 commits rotates the segment, pins the closed
  segment's (LSN, timestamp) and releases the WAL lock. A background thread then dumps the snapshot at
  `max(pin_ts, graph.commit_ts())`. If the writer's next autocommitted batch commits before that thread reads
  `graph.commit_ts()`, the snapshot is stamped with that batch's timestamp but the older LSN, and replay refuses
  that batch on every later open. It is one process racing itself, not concurrent writers: Relate's per-process
  lock held (two processes can't both open a store read-write, measured).
- Why one connection's WAL got that big: a clean close checkpoints, but a killed process doesn't, and the next
  opener replays and keeps its WAL. A re-index takes 5-6 s (measured) under a 10 s Stop-hook timeout, and 60
  re-indexes killed at random points left 87 un-checkpointed records (27 MB) without ever breaking the store
  (measured). WAL inherited that way plus one re-index's 18 MB (measured) can cross 64 MB in the middle of a
  re-index. Inherited WAL also slows every open: 2.7 s for that 27 MB (measured), against the hook's 0.5 s wait.
- Relate's later releases (1.0.2, 1.1.0, 1.2.0) and its issues mention no fix for this (searched 2026-11-23).
- Fix: `env.store(write=True)` calls `flush()`, Relate's synchronous checkpoint, before the first statement.
  Inherited WAL is folded in with nothing of ours in flight, so only a single session writing 64 MB itself
  could reach the background checkpoint. Cost about 0.04 s on a clean store, 0.4 s with 27 MB inherited
  (measured). Readers can't checkpoint and don't need to.
- Loud, not silent: a storage error on a file that exists, other than the lock, raises `env.StoreBroken`
  (`StoreBusy` and it are both `StoreUnavailable`). The hook adds a `<relatehack-error>` tag for the agent and
  a `systemMessage` for the user, once per session per store; the Stop re-index sends the `systemMessage`; MCP
  tools fail with the remedy as a `ToolError`. `relatehack doctor` checks a store. A missing store is not
  broken: it is a setup state and keeps Relate's own error.
- Recovery: `scripts/rl-rebuild` writes a new store from the checkpoint alone (`docs/upkeep.md`, "A store that
  won't open"). The repaired store holds 8 lessons (7 active, 1 promoted) with their anchors and hits, and every
  lesson id the hook ever showed from that project, except L-3581cee0, which lives in the machine store
  (measured against `hook.jsonl`).

### 2026-11-30 (eval 3 null result)
- Eval 3 is written up as a null pilot in `docs/eval3-null-result.md`: two arm A pilots, 6 tasks x 3 runs, 0/18
  mistakes (measured, `claude-sonnet-5-5`); pooled Wilson 95% interval 0 to 17.6%, per task 0 to 56% (modelled,
  from those counts). No task is registered and arms B-D were never run with a model, so the pilot neither
  supports nor counts against the lessons.
- The pilot trees leaked the advice. `self-mcp-faster-calls` kept "never hold a store open in a server"
  (`docs/dogfooding.md:83`) and "Both are opened per call" (`docs/lessons-design.md:318`). `self-npx-lint-docs`
  kept "call `npx.cmd`" (`docs/dogfooding.md:93`, `docs/lessons-design.md:279`) and the same advice in lesson
  strings in `tests/test_commands.py` (measured, `git grep` at `ff10fbd5`). Both `task.toml` files now scrub them.
  Both tasks stay `dropped`.
- `tests/test_eval3_leaks.py` rebuilds both scrubbed trees from `ff10fbd5` with `eval3.export_tree` and
  `eval3.scrub`, checks every key phrase hits the raw tree, and fails if one is left in the scrubbed tree. It runs
  no model. The path-normalisation examples and `shutil.which("npx")` in `scripts/inspector.py` stay on purpose;
  the test names them, and the write-up lists them as remaining leaks.
- Runs keep no transcript (`--no-session-persistence`), so whether a run read a leaked line is unknown. The
  2026-11-19 results file is unchanged and no new run was made.

### 2026-12-01 (the Stop re-index skips when nothing changed)
- Why: the Stop re-index was the slowest Stop hook on the machine, and Claude Code waits for the slowest. The
  conductor measured it in `stop_hook_summary`: p50 12 s, p90 19 s, max 23 s in claude-conductor, up to 33 s in
  another project, 56 s once (measured). It re-extracted and re-ingested the whole repo every turn, even when no
  file had changed.
- Now `hook.reindex` first takes a fingerprint of what a re-index would read: the `list_files` set (moved to
  `sources.py`, which imports no parser, so this path skips tree-sitter's ~160 ms import, measured), each file's
  path, size and mtime, HEAD (read from the `.git` files, because a `git rev-parse` costs 150-400 ms here,
  measured), the extractor version and the store file's inode and birth time (a deleted and recreated store
  doesn't match; a Relate write keeps the inode, measured). It matches the last saved one: return
  `{"unchanged": true}` without opening the store. It doesn't match: the full re-index, as before.
- The fingerprint goes in `<store dir>/reindex/<store>.<hash of repo and root>.json`, written only after an
  ingest that passed its invariants. A `BrokenAnchoredFiles` refusal, an exception or an invariant failure
  leaves the old one, which no longer matches, so the next stop retries.
- Racy files, as in git's index: a file whose mtime is within 2 s of the stat could change again within the same
  mtime tick without its size or mtime moving. The fingerprint lists those files and hashes their content, and
  the next check hashes them too. Not trusting them at all would have cost a second full re-index after most
  edit turns (judged).
- The stats are taken before the extract, so an edit made while it runs shows as a change next time.
- Every Stop outcome is logged to `hook.jsonl` with its ms: `unchanged`, `indexed`, `refused`, `invariants`,
  `busy`, `broken`, `error`. Before, only `broken` was. A held lock is still a skip after the 2 s wait
  (`busy`), and an unchanged repo doesn't need the lock at all.
- Measured on claude-conductor (82 source files), `python -m relatehack.hook reindex` against a scratch copy of
  its store, on a loaded machine: before, 11.4-21.0 s wall over 6 runs (ingest 7.6-14.1 s). After, the first
  run is the full re-index (15.0 s); then 5 unchanged runs took 0.53-0.93 s wall, 168-475 ms of it inside the
  hook. A bare `python -c pass` took 0.31-0.61 s at the time, so the rest is interpreter start-up.
- Trade-off (judged): a store that breaks after a good re-index is no longer reported by the Stop hook while
  nothing changes; the PreToolUse hook still reports it once per session. Fewer writes also means fewer chances
  for the 2026-11-23 WAL race.

### 2026-12-07 (eval 3 click pilot: no-go)
- Arm A on the three click traps: 0/3 each, 0/9 pooled (measured, `claude-sonnet-5-5`); Wilson 95% 0 to 56% per trap
  and 0 to 30% pooled (modelled). The bar was 2 of 3 on any trap, so it is a no-go: no trap goes on to the arm A vs D
  comparison (g-20261201-12). No lesson was shown to a model, so it neither supports nor counts against lessons.
  Write-up: `docs/eval3-click-pilot.md`.
- Why (judged): in each trap the code beside the edit already does the right thing, and scrubbing prose leaves the code.
- Run 2's agent installed click's dev packages through the linked `.venv` into this repo's real one, and broke it
  (repaired). The 0/9 stands: every check asserts that click came from its own tree (measured). Not fixed in the harness
  yet: `link_venv` trees need a throwaway venv instead of the link before any more runs.
- The three tasks stay `candidate` and their files are unchanged; whether to drop them is the author's call.
- Harness: runs happen in `%PUBLIC%\runs`, outside the repo and the home folder. Finished trees move to
  `.cache/eval3/`, and a run refuses to start beside another tree: the first `--validate` there left its folders behind
  (`rmtree(ignore_errors=True)` can't delete git's read-only objects on Windows). The agent's environment drops the
  parent session's `CLAUDE*` variables, and saved rows show the home folder as `~`.

### 2026-12-09 (eval 2 on real use: command lessons help, the graph walk is unshown)
- claude-conductor's hook log, 2026-11-14 to 2026-12-09, at a1120c0 (measured): 13,889 hook calls in 235 sessions,
  702 pointer showings, 311 rated: 33 helped, 278 not applicable, 0 wrong; 391 unrated. Helped rate 0.11 [0.08-0.14]
  per rated showing, 0.21 [0.14-0.30] per distinct (session, lesson) (Wilson 95%, modelled). Hook latency p50 214 ms,
  p95 1401 ms. Results: `benchmarks/results/eval2-conductor-2026-12-09.md` (paths removed from the JSON copy).
- All 33 helped were command lessons. Best: L-e6333ccc 10 of 12 rated, L-4ea8c14d 6 of 11.
- Code lessons at 0 hops: 88 shown, 9 rated, all not applicable. The graph walk added 3 showings (callee at 1 and 2
  hops), none rated; no lesson helped only through the graph. So hops vs 0 hops is still undecided, and the
  write-up claims no benefit from the walk.
- Noise: L-8120aea4 shown 131 times, 0 helped (41 not applicable); L-9632040c shown 99 times, never rated. Candidates
  for narrowing or `supersede`.
- The 2,269 hook calls with outcome `error` (16%), checked 2026-12-10 (measured): 2,255 are the 2026-11-19 to 11-23
  WAL fault above (`OperationalError: storage error: WAL commit timestamp 27737 must advance past 27737`), 14 are
  `StoreBusy`. 11 errors in all since 2026-11-24. The 1,246 calls with no tool name were not looked into.

### Next
- Eval 3: both pilots are null (`docs/eval3-null-result.md`, `docs/eval3-click-pilot.md`); the next direction is
  the author's call.
- Dogfood (`docs/dogfooding.md`), and review `.relatehack/hook.jsonl` for noise and misses.
- Start of each session: `docs/next-session.md` (current state and a paste-in prompt).
- Public evidence plan: `docs/public-eval-plan.md` (eval 3 A/B with a CLAUDE.md arm, eval 1 on real code, eval 2
  gold, the cross-project demo, CI).
- Precision, this week (`docs/precision.md`): lesson-first pointer format, command anchors scoped to a repo or
  remote, argument patterns (`<rev>:<path>`), and callers at 1 hop instead of 2.
- Small fixes from the same reports: `promote` names `--store` when the store isn't found; import lessons from a
  git worktree into the main checkout's store; `eval-lessons --save` from a work store must not write into this
  repo (`docs/upkeep.md`, "Work repos and redaction").
- Field types (`self.x = Cls()` in `__init__`, TS field annotations), and members of external bases, as Externals.
- Candidate, pending log evidence: stay silent on comment-only or whitespace-only Edits. PreToolUse sees
  `old_string` and `new_string`, so the hook can tell when no code changes.
- The lesson gold set and eval 2 (hook retrieval vs a 0-hop baseline), including caller-at-2-hops against
  caller-at-1-hop.
- Phase 2: non-code anchors (External, then Command), sessions and SAW logging in the hook, behaviour A/B.
- Frozen retrieval items, moved to the stretch list: the jina query-instruction A/B, a second vector for DESCRIBED
  queries, and the held-out run.
