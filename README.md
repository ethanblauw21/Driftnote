# relateHackProj (working name)

A code graph and **code-anchored agent memory** in one embedded [Relate](https://relatedb.ai) graph file.
An entry for the NODES 2026 Relate hackathon. Work in progress; started 2026-11-12.

Lessons an agent learns are anchored to the code symbols they are about, with the symbol's content hash
at write time. When a coding agent reads or edits a file, a hook looks up the lessons anchored to that
code and its call/import neighbourhood, and injects one-line pointers. A lesson whose symbol changed is
shown as `stale`, never silently dropped.

## Status

Working, and being dogfooded:
- the code graph (Python, TypeScript and JavaScript, including CommonJS);
- command lessons: lessons on the programs an agent runs (`cmd:npx`, `cmd:git push --force`), shown before a
  Bash or PowerShell command, per project or for the whole machine;
- lessons anchored to it, with derived freshness (`fresh | drifted | stale | orphaned`);
- a Claude Code hook that shows lesson pointers before Read and Edit;
- MCP servers for the code graph (read-only) and for lessons (writes).

Plan: `docs/roadmap.md`. Design: `docs/lessons-design.md`. Measured results and decisions: `docs/decisions.md`.
What to keep doing while it is in use: `docs/upkeep.md`.

## Use it on your own repo with Claude Code

```
relatehack setup-claude     # index the repo, import lessons/seed.jsonl, add the hook to .claude/settings.local.json
```

Then run the two `claude mcp add` commands it prints. Details, and what the hook shows: `docs/dogfooding.md`.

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

`relatehack-lessons-mcp` is the write side: `remember`, `lessons_for`, `lesson`, `list_lessons`, `feedback`,
`supersede`, `reanchor_proposals`, `reanchor` and `reindex`. It's configured with `RELATEHACK_STORE`,
`RELATEHACK_REPO` and `RELATEHACK_ROOT`. Both servers open the store per call, because Relate locks a store per
process.

Relate telemetry is switched off in every process this package starts (`RELATE_TELEMETRY=0`, `DO_NOT_TRACK=1`).

## Prior art

Design inspiration only, no code reused: the author's own codebase-indexer, segmem, claude-conductor and
arming-room projects. Details go in this section before submission.

## License

MIT
