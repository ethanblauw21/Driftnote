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
- Changing the symbol properties or the extractor means bumping `EXTRACTOR_VERSION` and rebuilding stores. The
  fulltext index's field list only applies to a fresh store (the DDL uses `IF NOT EXISTS`).

## Lessons while working on this repo (dogfooding)

If the `relatehack-lessons` MCP tools are available: call `remember` (one line, anchored to the symbols it's
about) when you make a mistake, hit surprising behaviour or are corrected about specific code; send `feedback`
(`helped` / `not_applicable` / `wrong` / `supersede`, with the file you were changing as `path`) for every lesson
the hook shows. Shell failures caused by the environment get a `cmd:<program>` anchor (plus `where`); never
`relatehack promote` yourself. No lessons about the task in hand. Full protocol: `docs/dogfooding-protocol.md` and `docs/dogfooding.md`.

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
.venv/Scripts/relatehack eval3 --task <id> --validate | --arm D --dry-run  # eval 3; benchmarks/eval3/README.md
.venv/Scripts/relatehack lessons --store .relatehack/graph.rl              # list lessons
.venv/Scripts/relatehack lessons <path> --lines 40-55 --store ...          # what the hook would show
```

Keep `.rl` stores in a scratch folder; `*.rl` is gitignored except `store/*.rl`.

## Architecture

Pipeline: `extract` → `store.ingest` → `store.invariants` → `embed` → (`search` | `evalcode` | `mcp_server`).
Lessons sit on top: `lessons` (model, freshness, retrieval) ← `hook` (agent hook) and `lessons_mcp` (write tools).
`cli.py` wires them together. Per-module notes (extractor resolution rules, ingest sweep, embed, search arms,
eval, lessons freshness, command anchors, hook, MCP): `docs/architecture.md`. Lessons design:
`docs/lessons-design.md`. Read the code when the two disagree; the code wins.
