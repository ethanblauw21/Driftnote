# relateHackProj (working name)

A code graph and **code-anchored agent memory** in one embedded [Relate](https://relatedb.ai) graph file.
An entry for the NODES 2026 Relate hackathon. Work in progress; started 2026-11-12.

Lessons an agent learns are anchored to the code symbols they are about, with the symbol's content hash
at write time. When a coding agent reads or edits a file, a hook looks up the lessons anchored to that
code and its call/import neighbourhood, and injects one-line pointers. A lesson whose symbol changed is
shown as `stale`, never silently dropped.

## Status

Week 1 (extractor, schema, idempotent ingest, invariants). See `docs/` as it fills in.

## Quick start (dev)

```
uv venv --python 3.12 .venv
uv pip install --python .venv -e ".[dev]"
.venv/Scripts/relatehack fetch click            # clones the pinned public repo into .cache/repos
.venv/Scripts/relatehack index --pinned click --store scratch.rl   # parses, loads and embeds (~2 min on CPU)
.venv/Scripts/relatehack search "pick the best text encoding" --store scratch.rl --repo click
```

### MCP server

`relatehack-mcp` is a stdio MCP server with read-only template tools: `find_symbol`, `symbol`, `callers`,
`callees`, `blast_radius`, `source` and `schema`. Each answer is rows plus `path:start-end` citations. Configure it
with `--store` or the `RELATEHACK_STORE` env var:

```json
{ "mcpServers": { "relatehack": { "command": "relatehack-mcp", "env": { "RELATEHACK_STORE": "/path/to/store.rl" } } } }
```

Relate telemetry is switched off in every process this package starts (`RELATE_TELEMETRY=0`, `DO_NOT_TRACK=1`).

## Prior art

Design inspiration only, no code reused: the author's own codebase-indexer, segmem, claude-conductor and
arming-room projects. Details go in this section before submission.

## License

MIT
