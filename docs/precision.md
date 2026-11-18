# Precision fixes

Plan for the week of 2026-11-17. Starting notes, not a finished design. Each section says what the problem is,
what the change should be, and how we will know it worked. Every number is labelled measured, modelled or judged.

## Why precision and not recall

From the 2026-11-17 check-in (judged): the friction in real use has been noise, not misses. No one reported a
lesson that should have shown and did not. What came up instead was lessons that showed when they could not
apply, and lessons that were easy to skim past because they arrive next to other hooks' output.

What we have so far (measured, `eval-lessons --since 2026-11-17` on one non-hackathon repo): 13 showings, 3
helped, 10 not applicable, 0 wrong. Ten of those thirteen were repeats, which the once-per-session change already
handles. Nothing has come back wrong, so the lessons themselves are not the problem. When they show, and how they
look when they do, is.

## 1. Lead with the lesson (done 2026-11-18, `feat/lesson-first-format`)

Today a code pointer looks like this:

```
relatehack lessons for src/relatehack/env.py 50 (status: fresh | drifted | stale = code changed since the lesson | orphaned = code gone; detail: lesson tool or `relatehack lesson <id>`; report: feedback helped|not_applicable|wrong):
  L-f8dd9b5b  pitfall  [fresh; on store]  Relate locks a store per process: never hold a connection ...
```

The header is about 230 characters (measured) before the first lesson, and each line puts the id, kind, status
and hop info ahead of the text. The text is the only part that should change what the agent does.

Proposed:

```
<relatehack-lesson id="L-f8dd9b5b">Relate locks a store per process: never hold a connection ... (pitfall; fresh; on store)</relatehack-lesson>
```

- One tag per lesson, text first, the bracketed details after it. The id stays on the tag because the agent
  needs it for `feedback`.
- The legend (what the statuses mean, how to report) shows once per session, after the lessons, not in front of
  them. The session's seen file in `<store dir>/seen/` already exists, so it can record that the legend was shown.
  It goes back to unshown on compact along with everything else.
- The same format for command lessons.
- No capitals or "IMPORTANT". Lessons that need weight carry their reason in the text.

Where: `hook.py` (`code_pointers`, `command_pointers`), `lessons.Pointer.line`. The hook tests that assert on the
output text will need updating. `hook.jsonl` does not change, so eval 2 keeps working across the change.

How we know: record `eval-lessons` helped against not applicable for each project before merging, then compare
after a week of use. The n will be small and the comparison is before/after, not an A/B, so it gets labelled
that way.

Open question: whether `relatehack-lesson` tags get read as more authoritative than plain lines, or just more
separable. We do not have a way to measure the first one, only whether helped goes up.

## 2. Callers at 1 hop (done 2026-11-18, `fix/caller-hops`)

The "hook must never block" lesson has shown as a 2-hop caller twice when editing `ingest`, and both times it was
about the caller's contract, not the code being changed (judged, n=2). The one-way walk still takes callers out to
2 hops (`lessons.NEIGHBOURS_Q`).

Proposed: callers stop at 1 hop by default, callees stay at 2. `RELATEHACK_CALLER_HOPS=2` puts it back for
experiments, the same way `RELATEHACK_READ_HOPS` works for Reads. Drift is not affected, since it only walks
callees.

Before changing it, run `eval-lessons` on every project and write the 2-hop caller row into `docs/decisions.md`.
If that row has any helped at all, look at what they were first. If it is all not applicable, that is the
evidence.

This is the smallest of the four and the easiest to undo, so it should go first.

Note on Cypher: Relate may not accept a parameter for the upper bound of a variable-length path. If it does
not, build the two query strings with the hop count as an int at import time rather than formatting user input
into the query.

## 3. Command lessons scoped to a repo or remote (done 2026-11-18, `feat/where-repo-remote`)

L-57094abb (the gh credential helper only serves the active account) is anchored on `git fetch`, scoped only by
`host:`. It is true for repos owned by the account that is not active, and noise for every other fetch on the
machine. In one session it fired on a fetch that was failing for an unrelated reason (an SSH reset).

Proposed: two new `where` keys.

- `repo:<name>`: the project's repo id, as the hook already knows it (`cfg.repo` or the root folder name).
- `remote:<glob>`: matched against the `origin` URL of the repo the command runs in, normalised to
  `host/owner/name` (so `git@github.com:owner/name.git` and `https://github.com/owner/name` are the same).
  `remote:github.com/<other-account>/*` covers the credential lesson.

Where: `commands.here()` gains `repo` and `remote`, `parse_where` accepts the keys, and `where_matches` uses
`fnmatch` for `remote`. The hook should read the remote from `.git/config` directly rather than run `git`, since
it runs before every shell command and a subprocess on Windows is not cheap. A worktree has a `.git` file that
points at the real git dir, so that case needs handling.

Redaction: a `remote:` value names an org or account, and a work one would name the employer. `export-lessons`
should leave out `remote:` lessons from work stores the same way it leaves out `host:` lessons. The simplest
version is to leave out every `remote:` lesson unless `--include-remote` is passed. See `docs/upkeep.md`,
"Work repos and redaction".

Once this is in, re-scope L-57094abb with `supersede`.

## 4. Argument patterns (done 2026-11-18, `feat/arg-globs`)

A `git show` lesson, probably L-3581cee0 (Git Bash mangles `git show <rev>:<path>`), fired on a `git show` that
did not use the `<rev>:<path>` form and worked fine (observed, n=1). Args only match as exact words in order
(`commands.args_match`), so there is no way to say "an argument shaped like `<rev>:<path>`".

Proposed: an argument containing `*` is a glob, matched with `fnmatch` against one argument. Everything else
stays an exact, case-insensitive match. L-3581cee0 becomes `cmd:git show *:*` with `where` `os:windows,
shell:bash`.

Things to check before calling it done:
- A Windows path like `C:\x` also has a colon. `git show C:\x` is unusual enough that it should not matter, but
  it is worth a test.
- Whether the parser hands back arguments with their quotes stripped, so `"HEAD:src/x.py"` still matches.
- `*` as a literal argument (`git add *`) would now be a glob that matches any one argument. That seems like the
  same meaning anyway.

## 5. Candidate, if the logs support it: silent on comment-only Edits

Already in the `docs/decisions.md` list. PreToolUse sees `old_string` and `new_string`, so the hook can tell when
an Edit changes no code. Only worth doing if `hook.jsonl` shows not-applicable reports clustering on edits like
that. Leave it until the other four have been in use for a few days.

## Also queued, smaller

- Done 2026-11-18 (`fix/promote-store-hint`): `promote` defaults to `.relatehack/graph.rl` in the current folder
  and names `--store` when it cannot find the store.
- Importing lessons from a git worktree into the main checkout's store (4 lessons are waiting on this).
- Done 2026-11-18 (`fix/eval-save-location`): `eval-lessons --save` writes into this repo's `benchmarks/results/`
  only for this repo's own store and log, and next to the store otherwise.

## Not in this week

- The opt-in `block` level for "never do X" command lessons. It is the strongest demo moment and fits after
  these, but it changes what the hook is allowed to do. When it comes, only the user should be able to set it,
  the same way only the user can `promote`.
- Extractor work (field types, members of external bases). Judges will not see it, and it does not reduce noise.

If any of this turns out wrong once it is in use, update this file rather than working around it.
