# Dogfooding: lessons in your own Claude Code sessions

How to run relatehack's lesson hook on this repo (or any Python/TypeScript repo) while you work with Claude Code.

## One-time setup (per machine, per repo)

From the repo root, with the venv installed (`uv pip install --python .venv -e ".[dev]"`):

```
.venv/Scripts/relatehack setup-claude        # Windows
.venv/bin/relatehack setup-claude            # Linux/macOS
```

The command does three things:

1. **Indexes the repo** (no embeddings, about a second) into `.relatehack/graph.rl`.
2. **Imports `lessons/seed.jsonl`**: lessons committed to the repo, re-anchored to the code in this checkout.
   Dedupe makes a second import harmless.
3. **Merges into `.claude/settings.local.json`**, Claude Code's per-machine, uncommitted settings file:
   - the `RELATEHACK_*` env vars, with this machine's absolute paths;
   - a `PreToolUse` hook on `Read|Edit|MultiEdit|Write` that shows lesson pointers before the tool runs;
   - a `Stop` hook that re-indexes at the end of each turn, so code written that turn can be anchored and drift
     shows up.

It keeps any settings you already have. Then run the two `claude mcp add --scope local ...` commands it prints.
They register:
- `relatehack-lessons`: remember, lessons_for, lesson, feedback, supersede, reanchor and reindex;
- `relatehack-code`: callers, callees, blast_radius, symbol and source.

Restart Claude Code in the repo afterwards.

`.relatehack/` and `.claude/settings.local.json` are gitignored.

## What you'll see

Before an Edit, or before a Read of a line range, the agent gets context like this:

```
relatehack lessons for src/relatehack/env.py 50 (status: ...):
  L-f8dd9b5b  pitfall  [fresh; on store]  Relate locks a store per process: never hold a connection ...
  L-21b9d777  convention  [fresh; caller pointers_for, 1 hop]  The hook must never block or fail ...
```

A whole-file Read, or one wider than 200 lines, only shows lessons anchored in that file. Nothing is printed
when there's nothing to say.

## The loop that makes it useful

The hook only shows lessons; somebody has to write them. `CLAUDE.md` asks the agent to:

- `remember` a lesson when it hits a mistake, a surprising behaviour, or a correction from you about specific code,
  anchored to the symbols it's about;
- send `feedback helped|ignored|wrong` when a shown lesson mattered (`wrong` retires it);
- `supersede` a lesson it can correct.

You can do the same by hand:

```
relatehack remember "never hold a store open in a server" -a src/relatehack/env.py::store --store .relatehack/graph.rl
relatehack lessons --store .relatehack/graph.rl                        # list
relatehack lessons src/relatehack/env.py --lines 40-55 --store ...     # what the hook would show
relatehack feedback L-xxxxxxxx wrong --note "..." --store ...
relatehack reanchor --store ...                                       # renamed or moved code
relatehack export-lessons --store ... --out lessons/seed.jsonl         # share lessons via the repo
```

## What to look at afterwards

Every hook call appends one JSON line to `.relatehack/hook.jsonl`: the path, the ranges, the lesson ids it showed,
their status, hops and direction, which tier of the freshness check settled each file, and the time taken. This log
is the raw material for eval 2 (`docs/lessons-design.md`). It shows which pointers were noise, which were missing,
and whether 2-hop caller lessons earn their place.

## Known limits (2026-11-12)

- Only `.py` and `.ts`/`.tsx` files are indexed. A lesson can't anchor to a JSON, YAML or Markdown file yet; that
  comes with non-code anchors (phase 2).
- Drift (a callee changed since the lesson was written) is only as current as the last index run. The `Stop` hook
  keeps it at most one turn behind.
- If an index run holds the store's lock, the hook shows nothing for that call rather than wait more than 0.5 s.
