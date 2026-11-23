# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Relate hackathon entry (deadline 2026-12-11 18:00 PST, submit 12-10). Code graph + code-anchored lessons in one
embedded Relate `.rl` file. The kickoff brief and source lessons live outside this repo (read-only). Decisions,
measured results and the next-steps list live in `docs/decisions.md`; read it before changing retrieval or the schema.

## Rules that are easy to break

- **No employer or customer data, names or content** anywhere: fixtures, demo, eval, docs. Public repos only.
  The tool is used on work repos and that is fine; what comes back from them into this repo is redacted first.
  Redact internal app, repo and project names, cloud project ids, key names, hostnames, URLs, work paths and
  symbols, and people. Public commands and flags (`gcloud ...`, `gh ...`, `git ...`) stay as written. Lesson ids
  and counts are fine. The full list and the places it leaks are in `docs/upkeep.md`, "Work repos and redaction".
- **Clean-room.** codebase-indexer, segmem, claude-conductor, arming-room are inspiration only; copy no code.
- **Relate is pinned to 1.0.1.** Open stores only through `relatehack.env.connect` (it sets `RELATE_TELEMETRY=0`
  and `DO_NOT_TRACK=1`). Any Relate CLI call needs both env vars too.
- **Every number in docs is labelled measured, modelled or judged.**
- Conformance fixtures (`tests/conformance/*/expected.json`) are authored from language semantics. Never edit one to
  match the extractor; fix the extractor or record the disagreement in `docs/decisions.md`.
- **Held-out repos** (`heldout = true` in `benchmarks/repos.toml`) are for final numbers only. Never tune on them;
  `relatehack eval` refuses them without `--heldout`.
- Subprocesses: `stdin=DEVNULL` and `CREATE_NO_WINDOW` on Windows (see `extract._no_window`).
- After changing any MCP tool, rerun the MCP Inspector 2.8.0 pass: `.venv/Scripts/python scripts/inspector.py`
  (`--check` compares only). It refreshes `tests/inspector/`.
- **Never hold a Relate store open between operations** in anything that runs alongside an agent (MCP servers,
  the hook). Relate locks per process; use `env.store(...)` per call.

## Lessons while working on this repo (dogfooding)

If the `relatehack-lessons` MCP tools are available (`docs/dogfooding.md`):
- When you make a mistake, hit surprising behaviour, or the user corrects you about specific code, call
  `remember`: one line, anchored to the symbols it's about. Use `reindex` first if the code is new this turn.
- When the hook shows a lesson, send `feedback` for it with the file you were changing as `path`:
  - `helped` if it changed what you did (this also re-verifies it against the current code, so only send it when
    you actually checked the lesson still holds);
  - `not_applicable` if it couldn't inform this change, even if it's correct (this never counts against the
    lesson);
  - `wrong` if it's false (this retires it), or `supersede` it if you know the correct version.
- When a shell command fails or surprises you because of the environment (execution policy, a missing `.cmd`
  shim, Git Bash path mangling, a tool that behaves differently here), `remember` it with a command anchor:
  `cmd:<program>` plus any arguments it depends on (`cmd:git push --force`), and `where` (`os:windows`,
  `shell:powershell`) when it only holds there. If it holds for every project on this machine, tell the user they
  can share it with `relatehack promote <id>`; never promote it yourself.
- Don't write lessons about the task in hand, only about how the code behaves.

## Commands

```
uv pip install --python .venv -e ".[dev]"
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m pytest -q tests/test_mcp.py -k callers            # one test
.venv/Scripts/relatehack fetch [names]                                     # clone pinned repos into .cache/repos/
.venv/Scripts/relatehack index --pinned click --store <scratch>.rl         # --embedder hash:32 skips the ~2 min model run
.venv/Scripts/relatehack eval --store <scratch>.rl --save <name>           # dev repos, 4 arms -> benchmarks/results/
RELATEHACK_STORE=<scratch>.rl .venv/Scripts/relatehack-mcp                 # stdio MCP server
.venv/Scripts/relatehack setup-claude                                      # dogfood: index + hook config
.venv/Scripts/relatehack lessons --store .relatehack/graph.rl              # list lessons
.venv/Scripts/relatehack lessons <path> --lines 40-55 --store ...          # what the hook would show
```

Keep `.rl` stores in a scratch folder; `*.rl` is gitignored except `store/*.rl`.

## Architecture

Pipeline: `extract` → `store.ingest` → `store.invariants` → `embed` → (`search` | `evalcode` | `mcp_server`).
Lessons sit on top: `lessons` (model, freshness, retrieval) ← `hook` (agent hook) and `lessons_mcp` (write tools).
`cli.py` wires them together. The design is in `docs/lessons-design.md`.

- **Extract** (`src/relatehack/extract/`). The per-language front-ends (`python.py`, `typescript.py`, which also
  handles JavaScript with the tree-sitter-javascript grammar) emit only
  per-file facts: symbols, import bindings and raw references (`model.py`). All cross-file work happens in
  `__init__.py`. `_Modules` maps import specifiers to files, `_Resolver` turns refs into edges, and
  `extract_repo` builds node and edge rows.
  - A call becomes an edge to a Symbol only when exactly one target is provable (confidence 0.9–1.0).
  - Library and builtin calls go to `:External` nodes.
  - Everything else is an `:Unresolved` node. The bare-name fallback is the exception: it gives confidence 0.5
    and `resolved=false`.
  - `x.foo()` resolves when `x` is a parameter or local with an explicit annotation (`x: Cls`), in this function
    or an enclosing one, and `Cls` resolves with proof to an in-repo class or interface that defines or
    inherits `foo` (confidence 0.9, `via: typed`), or to an External. Otherwise the receiver is unknown and
    the call stays unresolved by design.
  - Constructor inference: a local bound **exactly once** in its function, to `Cls(...)` or `new Cls()` where `Cls`
    is an in-repo class, has that class (`via: ctor`). Bound twice, bound to a factory, or hidden by a nearer
    untyped binding (the nearest binding wins), it stays unresolved.
- **JavaScript.** Top-level `require()` is an import binding, never a call: `x = require(m)` binds `module.exports`
  (its single value when the module assigns `module.exports = X`), `{a, b: c} = require(m)` binds exports.
  `module.exports = {run: helper}` aliases run to helper. `exports.k = function`, `obj.k = function` and
  `Foo.prototype.k = function` define functions (the last is a method of Foo when Foo is in the file). JSDoc
  `@param {Cls} name` counts as an explicit annotation. Declarations inside an anonymous module-level callback
  (a test's `describe`) are not module variables; the callback isn't a symbol, so its calls belong to the file.
- **Module-level variables** (`NAME = ...`, `const NAME = ...` whose value isn't a function; dunders excluded) are
  Symbols with `kind: variable`. A function reading one has a `READS` edge to it. Reads are kept only when they
  reach a repo variable, of its own module or imported, and aren't hidden by a local or parameter of the same name.
  Reads of functions, classes or library values give no edge. Variables are never embedded and are filtered out of
  lexical search, so retrieval results are unchanged.
- **Identity.** Every code node carries the `:Code` super-label with a unique `id`, so edge loads match both ends
  without knowing their kind.
  - A symbol's id is a hash of (repo, path, scope), so it survives an edit.
  - `body_hash` ignores whitespace and position, and drives incremental re-embedding.
  - Edges MERGE on a `key`, which allows one relationship per edge key.
- **Ingest** (`store/`). The DDL runs first, then MERGE per element. A sweep then deletes everything not stamped
  with this run's uuid token. It sweeps by run token, not snapshot id, so re-indexing the same commit still
  removes stale edges. `invariants.check` runs after every load and must come back empty.
- **Embed** (`embed.py`). `Embedder` protocol with two implementations: `JinaCode` (jina-v2-base-code via
  fastembed, 768-dim) and `HashEmbedder` (tests).
  - One `(:EmbedConfig)` node pins the model and dim, and the store refuses a second model.
  - Tokenizer truncation is set to 512 by hand. Without it, ONNX tries to allocate tens of GB.
- **Search** (`search.py`). The arms are `vector`, `lexical` (fulltext over pre-split name, scope, body tokens and
  doc), `fused` (RRF over ranks only) and `graph` (fused + 1-hop CALLS neighbours).
  - Vector is the default because it measured best.
  - Relate's fulltext keeps stopwords and doesn't split camelCase, so `lexical_query` handles both.
  - A WHERE after `queryNodes` filters after the top-k cut, so filtered vector queries over-fetch.
- **Eval** (`evalcode.py`). It computes MRR@10 per arm on `benchmarks/gold/<repo>.jsonl` with a paired bootstrap
  CI95, reported separately for NAMED and DESCRIBED queries. Each result is stamped with the model, dim, extractor
  version and git SHA.
  - Gold fqns are checked against the store before every run.
  - Changing the symbol properties or the extractor means bumping `EXTRACTOR_VERSION` and rebuilding stores.
  - The fulltext index's field list only applies to a fresh store, because the DDL uses `IF NOT EXISTS`.
- **Lessons** (`lessons.py`). `(:Lesson)-[:ANCHORED]->(:Anchor)-[:ON]->(:Symbol|:File)`. The Anchor is its own
  node so the sweep's `DETACH DELETE` only cuts `ON`, and the lesson shows as `orphaned` instead of vanishing.
  - Freshness (`fresh | drifted | stale | orphaned`) is derived at read time. `Live` overlays the working tree in
    three tiers: (mtime, size), then file hash, then a parse. It never writes.
  - Drift: a callee within 2 proven hops has `body_changed_at` > the lesson's `created_at`. Ingest sets
    `body_changed_at` in `ON MATCH SET`, before `n += r` overwrites the hash.
  - `for_location` seeds from line ranges only: innermost symbols get one-way CALLS walks (callers to 1 hop,
    `RELATEHACK_CALLER_HOPS` overrides; callees to 2), and enclosing symbols contribute only their own lessons. `READS` adds 1-hop `reads`
    (the constants a function reads) and `read by` (the functions reading a constant), and counts toward degree.
  - Renames are re-anchored by `shape_hash` (the body with its own name masked) and moves by `body_hash`, as
    proposals only.
- **Commands** (`commands.py`). A command anchor is `(:Anchor {kind: 'command', command, args, where})-[:ON]->
  (:Command {id: 'cmd:<program>'})`; `:Command` isn't `:Code`, so the ingest sweep never touches it. The parser
  splits a Bash or PowerShell command line into invocations (program, args, shell). It skips env assignments,
  wrappers and shell keywords, normalises `C:\\x\\npx.CMD` to `npx`, and looks inside `bash -c`,
  `powershell -Command/-File` and `cmd /c`. A lesson matches when an invocation runs its program with its args as
  an in-order subsequence (an arg with `*` is a glob on one argument; nothing else is a wildcard), in an
  environment its `where` allows (os, host, shell, repo, `remote` glob on the `origin` URL read from
  `.git/config`, no git subprocess). The **machine store**
  (`RELATEHACK_USER_STORE`, default `~/.relatehack/user.rl`, repo id `_machine`) holds command lessons for every
  project on the machine. Only the user writes it, with `relatehack promote`. Tests set it to `off`.
- **Hook** (`hook.py`). The agent-neutral core plus a Claude Code adapter (`relatehack-hook claude-code`). Fails
  open: any error or a busy store means no output and exit 0, except a store Relate refuses to open (`env.StoreBroken`),
  which it reports once per session (`docs/upkeep.md`, "A store that won't open"). It never loads the embedder. Lessons show as one
  `<relatehack-lesson id>` tag each, text first, with the legend after them once per session. Each lesson shows once
  per session (`<store dir>/seen/<session>.json`); repeats are logged as `repeats`, and `relatehack-hook forget`
  (SessionStart on compact) clears the list.
- **MCP** (`mcp_server.py`). Fixed-Cypher, read-only template tools return rows plus `path:start-end` citations.
  Bad input raises `ToolError` (so the client sees `isError`). Config comes from flags or the
  `RELATEHACK_STORE` / `RELATEHACK_EMBEDDER` / `RELATEHACK_ROOTS` env vars, because Inspector takes `--store` as
  its own flag.
