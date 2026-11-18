# Dogfooding: lessons in your own Claude Code sessions

How to run relatehack's lesson hook on this repo (or any Python, TypeScript or JavaScript repo) while you work with Claude Code.

## One-time setup (per machine, per repo)

From the repo root, with the venv installed (`uv pip install --python .venv -e ".[dev]"`):

```
.venv/Scripts/relatehack setup-claude        # Windows
.venv/bin/relatehack setup-claude            # Linux/macOS
```

The command does three things:

0. **Checks the hook runs** (`relatehack-hook check`) and that the MCP entry points exist. If not, it stops
   before changing anything. A missing hook would otherwise fail silently, since PreToolUse fails open.
1. **Indexes the repo** (no embeddings, about a second) into `.relatehack/graph.rl`.
2. **Imports `lessons/seed.jsonl`**: lessons committed to the repo, re-anchored to the code in this checkout.
   Dedupe makes a second import harmless.
3. **Merges into `.claude/settings.local.json`**, Claude Code's per-machine, uncommitted settings file:
   - the `RELATEHACK_*` env vars, with this machine's absolute paths;
   - a `PreToolUse` hook on `Read|Edit|MultiEdit|Write|Bash|PowerShell` that shows lesson pointers before the
     tool runs (code lessons for file tools, command lessons for shell commands);
   - a `Stop` hook that re-indexes at the end of each turn, so code written that turn can be anchored and drift
     shows up;
   - a `SessionStart` hook on `compact` that lets lessons show again after the conversation is compacted.

With `--claude-md` it also writes the agent's lessons instructions into `CLAUDE.md`, or into `CLAUDE.local.md`
with `--claude-md CLAUDE.local.md` (kept out of git). Without the flag it prints the block if neither file has
it. Without those instructions the agent sees lessons but never sends feedback or writes new ones.

It keeps any settings you already have. Then run the two `claude mcp add --scope local ...` commands it prints.
They register:
- `relatehack-lessons`: remember, lessons_for, lesson, feedback, supersede, reanchor and reindex;
- `relatehack-code`: callers, callees, blast_radius, symbol and source.

Restart Claude Code in the repo afterwards.

Setup also adds `.relatehack/` and `.claude/settings.local.json` to the repo's `.git/info/exclude`. That's git's
local ignore list: it's never committed, and the repo's `.gitignore` isn't touched. So lessons and the hook log
can't be committed by accident in any repo, including work repos.

## What you'll see

Before an Edit, or before a Read of a line range, the agent gets context like this:

```
<relatehack-lesson id="L-f8dd9b5b">Relate locks a store per process: never hold a connection ... (pitfall; fresh; on store)</relatehack-lesson>
<relatehack-lesson id="L-21b9d777">The hook must never block or fail ... (convention; fresh; caller pointers_for, 1 hop)</relatehack-lesson>
relatehack: each relatehack-lesson above is anchored to the code or command you are about to touch. Status: ...
```

One tag per lesson, the text first and the details after it. The last line, the legend, shows once per session,
after the first lessons; it comes back after compaction.

Reads show only the lessons on the code being read: no call-graph walk, because reading is navigation and the
edit is the moment that matters. `RELATEHACK_READ_HOPS=1` widens that for experiments. Edits walk up to 2 hops.
A whole-file Read, or one wider than 200 lines, only shows lessons anchored in that file. Nothing is printed
when there's nothing to say.

Each lesson shows **once per session**. Later Reads and Edits that match it again leave it out (the agent still
has it in context) and log it under `repeats` in `hook.jsonl`. After Claude Code compacts the conversation, a
`SessionStart` hook (`relatehack-hook forget`) clears the session's list so lessons can show again. The list is
one small file per session in `.relatehack/seen/`; files older than a week are pruned. `RELATEHACK_DEDUPE=0`
turns this off.

## The loop that makes it useful

The hook only shows lessons; somebody has to write them. `CLAUDE.md` asks the agent to:

- `remember` a lesson when it hits a mistake, a surprising behaviour, or a correction from you about specific code,
  anchored to the symbols it's about;
- send `feedback` for each lesson it's shown: `helped` if it changed what the agent did (this also re-verifies
  the lesson against the current code, so it shows `fresh` again), `not_applicable` if it
  couldn't inform this change (this never counts against the lesson), and `wrong` if it's false (this retires
  it);
- `supersede` a lesson it can correct.

You can do the same by hand:

```
relatehack remember "never hold a store open in a server" -a src/relatehack/env.py::store --store .relatehack/graph.rl
relatehack lessons --store .relatehack/graph.rl                        # list
relatehack lessons src/relatehack/env.py --lines 40-55 --store ...     # what the hook would show
relatehack feedback L-xxxxxxxx not_applicable --path src/app.py --store ...
relatehack reanchor --store ...                                       # renamed or moved code
relatehack export-lessons --store ... --out lessons/seed.jsonl         # share lessons via the repo
```

## Command lessons

Some lessons aren't about code but about running things: "from Git Bash, call `npx.cmd`", "execution policy blocks
unsigned scripts, so use `-ExecutionPolicy Bypass -File`", "never `git push --force` to main". These anchor to a
command instead of a symbol:

```
remember(text="...", anchors=["cmd:powershell", "cmd:pwsh"], where=["os:windows"])       # MCP
relatehack remember "..." -a "cmd:git push --force" --store .relatehack/graph.rl         # CLI
```

- **What matches.** The hook reads the command before the Bash or PowerShell tool runs it. It finds every program
  the command runs, including inside `&&` chains, pipes, `$(...)`, `bash -c`, `powershell -Command/-File` and
  `cmd /c`. A lesson on `cmd:git push --force` shows when `git` runs with `push` and later `--force`. A lesson on
  `cmd:git` shows for any git command. An argument with `*` in it is a glob on one argument: `cmd:git show *:*`
  shows for `git show HEAD:src/x.py` but not for `git show HEAD`. `*` is the only wildcard. Program names are lower-case, with paths and `.exe/.cmd/.bat` dropped, so
  `C:\Tools\NPX.CMD` is `npx`.
- **where** narrows a lesson to `os:windows|linux|macos`, `shell:bash|powershell`, `host:this` (this
  machine's name), `repo:<repo id>` (the project the hook is set up for, or the checkout's folder name) or
  `remote:<glob>`. A remote is matched against the `origin` URL of the checkout the command runs in, as
  `host/owner/name`: `remote:github.com/someone/*` covers every repo that account owns, and
  `git@github.com:someone/x.git` and `https://github.com/someone/x` are the same remote. It is part of the
  lesson's identity, so the same text for Windows and for Linux are two lessons.
- **Project or machine.** Agents write command lessons to the project store. When one holds everywhere on this
  machine, share it with every project:

  ```
  relatehack promote L-1234abcd        # in the project's folder; elsewhere add --store <project>/.relatehack/graph.rl
  ```

  This copies it to the machine store (`~/.relatehack/user.rl`, or `RELATEHACK_USER_STORE`; `off` disables it)
  and marks the project's copy `promoted`. Only you can do this. There is no MCP tool for it, because sharing
  beyond a project should need your say-so. The hook reads both stores. A Claude Code session in a folder without
  relatehack set up still sees machine lessons, as long as the hook is configured there.
- **Check what would show:** `relatehack lessons --command "pwsh -File x.ps1" --shell bash --store ...`
  (`--machine` for the machine store alone).
- `export-lessons` leaves out `host:`-scoped lessons, because a machine name isn't portable and exports get
  shared. It also leaves out `repo:` and `remote:` lessons unless you pass `--include-remote`, because they name a
  project, org or account.
- Command lessons have no code to go stale, so they always show `fresh`. `wrong` retires one, and `supersede`
  corrects one. `supersede` keeps the old lesson's `where` unless you pass `--where` (same keys as `remember`,
  repeatable or comma-separated) to re-scope it, or `--where anywhere` to drop it:
  `relatehack supersede L-1234abcd "..." --where remote:github.com/someone/* --store ...`.
- The hook now runs before every shell command, which costs one Python start-up per command. Measured on Linux,
  as a subprocess with a machine store: 123-165 ms, with or without a match. Windows not measured yet; expect
  more.

## Bringing in lessons you already have

If you've kept notes on things that broke, whether in a markdown file, a `CLAUDE.md`, memory files or anything
else, convert them to a JSONL file. Use one JSON object per line:

```
{"text": "one-line pointer, <=240 chars", "anchors": ["src/app/db.py::connect"], "kind": "pitfall", "polarity": "dont", "body": "optional detail"}
```

- `anchors` are symbol fqns (`path::Class.method`, as `relatehack lessons` and the code MCP's `find_symbol` show
  them), a name that's unique in the repo, or a file path. Every lesson needs at least one anchor.
- `kind` is `pitfall`, `convention`, `fix` or `fact`. `polarity` is `do` or `dont`.

Check the file first, then import it:

```
relatehack import-lessons my-lessons.jsonl --dry-run --store .relatehack/graph.rl   # writes nothing
relatehack import-lessons my-lessons.jsonl --store .relatehack/graph.rl
```

The dry run lists every line whose anchor doesn't resolve, with the reason and close matches. Re-importing is
harmless: a lesson with the same targets and near-identical text is reinforced, not duplicated.

**Have Claude Code do the conversion.** After `setup-claude`, in the project you want to seed, a prompt like this
works:

> Read my existing notes on things that broke in this repo: [where they are]. For each one that is about
> specific code, find the function, method or file it's about with the relatehack-code tools or by reading the
> code. Then write a line to `.relatehack/import.jsonl` with a one-line `text`, the `anchors` as fqns, a
> `kind`, a `polarity`, and the original wording in `body`. Run `relatehack import-lessons
> .relatehack/import.jsonl --dry-run --store .relatehack/graph.rl` and fix every skipped line. Then import for
> real. List the notes you left out because they aren't about specific code.

The notes that aren't about specific code are things like process rules, tool and command quirks, and general
habits. They can't be stored yet. Anchors for libraries, commands and concepts come in phase 2. Keep that list,
because it's the test set for that work.

## What to look at afterwards

Every hook call appends one JSON line to `.relatehack/hook.jsonl`: the path, the ranges, the lesson ids it showed,
their status, hops and direction, which tier of the freshness check settled each file, and the time taken. It
also records an `outcome`: `ok`, `busy` (the store was locked, so nothing was shown), `error` (with the exception and the line it came from) or `outside_root`. `needle_missing: true` means the Edit's `old_string` wasn't found on disk, so the whole file was used. An empty `shown` with `outcome: ok` means there really were no lessons. This log
is the raw material for eval 2 (`docs/lessons-design.md`). It shows which pointers were noise, which were missing,
and whether 2-hop caller lessons earn their place.

### Eval 2

```
.venv/Scripts/relatehack eval-lessons --store .relatehack/graph.rl --since 2026-11-14 --save eval2-<name>
```

This joins each feedback report to the showing it was about: the latest earlier showing of that lesson within two
hours, preferring the same session and then the same path. It then counts helped, not applicable, wrong and
unreported per pointer, split by hops and direction. The `0-hop baseline` row is what a hook without the graph walk
would have shown; `added by graph walk` is what the walk contributed, including noise. Use `--since` or
`--exclude-session` to leave scripted test runs out. The `distinct (session, lesson)` row counts each lesson once per
session, with its best outcome (wrong, then helped, then not applicable), so logs from before once-per-session
showing aren't inflated by repeats. Unreported is not unhelpful: the numbers only mean something
if agents send feedback when a lesson is shown.

## Known limits (2026-11-12)

- Only `.py`, `.ts`/`.tsx`/`.mts`/`.cts` and `.js`/`.jsx`/`.mjs`/`.cjs` files are indexed (not `*.min.js`,
  `*.bundle.js`, or `.js` files over 500 KB, which are almost always built or vendored). A lesson can't anchor to a JSON, YAML or Markdown file yet; that
  comes with non-code anchors (phase 2).
- Drift (a callee changed since the lesson was written) is only as current as the last index run. The `Stop` hook
  keeps it at most one turn behind.
- While a file has a syntax error, its lessons show as `stale`, not `orphaned`. The end-of-turn re-index is skipped
  if that file has lessons anchored in it, so the anchors can't be cut. It runs again next turn.
- If an index run holds the store's lock, the hook shows nothing for that call rather than wait more than 0.5 s.
