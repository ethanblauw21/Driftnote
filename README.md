# Driftnote

**Notes a coding agent leaves on your code, kept in a [Relate](https://relatedb.ai) graph, that know when the code
has changed.** An entry for the Relate by Neo4j hackathon (NODES 2026), started 2026-11-12.

## Use case

Coding agents forget. What one session learns about a function is gone in the next, and a note in a docs file
goes out of date without anyone noticing.

Here, a lesson is anchored to the function it is about. Before an agent reads or edits code, a hook shows the lessons
on that code, one line each. Before an edit, it also follows the call graph to lessons nearby. If the function has
changed since the lesson was written, the lesson says so. It is for anyone who uses a coding agent on the same code
day after day.

The relationships that matter:

```
(:Lesson)-[:ANCHORED]->(:Anchor)-[:ON]->(:Symbol)-[:CALLS]->(:Symbol)
```

## How it uses Relate, and why

- **Mode: single file.** One `.rl` file per project, opened inside the hook, the CLI and the MCP servers.
- **Why this mode:** the hook is a new process each time the agent touches a file, so the data has to outlive the
  process and there can be no server to start. A single file can also be copied, deleted, or committed for you to
  try (`store/demo.rl`).
- **What the graph models:** functions, classes, files and variables; what calls, imports, extends and reads what;
  and the lessons anchored to them.
- **Why a graph:** three jobs need the relationships.
  1. **Finding lessons.** A lesson on a function up to two calls below the one being edited is shown too.
  2. **Going out of date.** If something a lesson's function calls has changed, the lesson is marked `drifted`.
  3. **Surviving renames.** The anchor is its own node, so when a function is renamed the lesson is kept as
     `orphaned` and can be attached to the new name.

Relate features used: the embedded Python library, Cypher with variable-length paths, uniqueness constraints, a
vector index, a full-text index, read-only opens and `flush()` checkpoints.

## Setup and run

You need git and [uv](https://docs.astral.sh/uv/). No account or API key. The command is called `relatehack`. From a clone of this
repo:

```
uv venv --python 3.12 .venv
uv pip install --python .venv -e ".[dev]"
```

Then activate the environment: `source .venv/bin/activate` on Linux and macOS, `source .venv/Scripts/activate` in
Git Bash, or `.venv\Scripts\activate` in cmd and PowerShell.

### See it work

```
relatehack fetch click
python scripts/demo.py
```

The first command gets the public code the demo uses, at a pinned commit. The demo works on copies, so it can be run
again. It shows a lesson reaching an agent two calls away, going `stale` when its function is edited, and following
its function through a rename.

### Look inside the graph

```
python scripts/cypher.py store/demo.rl
python scripts/cypher.py store/demo.rl "MATCH (a:Symbol)-[:CALLS]->(b:Symbol {name: 'echo'}) RETURN DISTINCT a.fqn"
```

### Search code by meaning

The first search downloads the embedding model (about 640 MB).

```
relatehack search "pick the best text encoding" --store store/demo.rl --repo click
```

To build that index yourself (2 to 4 minutes on a CPU):

```
relatehack index --pinned click --store scratch.rl
```

### Use it on your own repo with Claude Code

With the environment active, from your repo's folder:

```
relatehack setup-claude
```

It indexes the repo and adds the hook to `.claude/settings.local.json`. Then run the two `claude mcp add` commands it
prints and restart Claude Code. This is the only part that needs an AI service: it uses your own Claude Code login.
Details: `docs/dogfooding.md`.

Python, TypeScript and JavaScript are supported. Lessons can also be anchored to commands (`cmd:git show`), and are
then shown before the agent runs one.

## Where the data lives

- `store/demo.rl`: the committed store. The code graph of [click](https://github.com/pallets/click) 8.5.1
  (BSD-3-Clause), its embeddings, and the five lessons in `lessons/click-demo.jsonl`.
- `.relatehack/graph.rl`: your project's own store, made by `setup-claude` and not committed.
- `~/.relatehack/user.rl`: optional command lessons shared by every project on the machine.

## What has and hasn't been shown

It runs end to end. In four weeks of the author's own use (2026-11-14 to 2026-12-09, 235 sessions, one private
project), lessons on commands helped 33 times and none was rated wrong; lessons on code, including those found by
following calls, did not help (measured). Across every store on the machine, 3 ratings were `wrong`. It has **not**
been shown that lessons prevent mistakes, or that following the call graph finds helpful ones.
Results, including the unflattering ones: `docs/entry/writeup.md`.

## MCP servers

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

## More

Design: `docs/lessons-design.md`. Code tour: `docs/architecture.md`. Decisions and measurements: `docs/decisions.md`.
Tests: `python -m pytest -q`.

## Prior art

Design inspiration only, no code reused: the author's own codebase-indexer, segmem, claude-conductor and arming-room
projects. Everything here was written during the contest.

## About this repository

Developed privately from 2026-11-12 and published from a cleaned copy with the commit history preserved: private
notes, an email address and links to private AI coding sessions were removed, and the commit dates are unchanged.
That changed the commit ids, so ids in the raw files under `benchmarks/results/`, and one in a commit message, are
from before the cleanup.

## License

MIT
