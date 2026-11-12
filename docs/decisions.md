# Decisions and progress log

## Settled at kickoff (2026-11-12, the author)

| Question (BRIEF §10) | Decision |
|---|---|
| Name | `relateHackProj` placeholder; package `relatehack`. Rename before submission. |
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

### Next
- Query-instruction A/B for jina (`relatehack eval --query-prefix`).
- DESCRIBED queries are the weak class (vector 0.469). Try a doc-only or signature-only second vector per symbol.
- Run the held-out repos once the retrieval config is frozen, and report them separately.
- Weeks 3+: lessons, anchors and staleness; sessions and tool calls; the Read/Edit hook (agent-neutral core plus a
  Claude Code adapter).
