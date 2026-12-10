# Eval 2: lesson pointers in use (measured, 2026-12-09T10:40:11, a1120c0)

> Source: claude-conductor, the author's private orchestration project, so these numbers can't be checked publicly. Hook log 2026-11-14 to 2026-12-09, saved by `relatehack eval-lessons --since 2026-11-14` at commit a1120c0. Copied unchanged except that file paths were removed from the JSON (`docs/upkeep.md`, "Work repos and redaction"). Counts are measured; each helped / not applicable / wrong rating is the agent's own judgement.

Hook calls: 13889 in 235 sessions ({'Bash': 9113, 'Edit': 1368, 'Write': 231, 'Read': 1656, 'PowerShell': 275, '?': 1246}); 539 showed at least one pointer. Outcomes: {'ok': 9912, 'outside_root': 589, 'busy': 184, 'error': 2269, 'indexed': 41, 'unchanged': 894}. Edits whose old_string wasn't on disk: 16. Repeats held back (already shown in the session): 1277. Latency p50 214.3 ms, p95 1401.3 ms.

helped rate = helped / reported, Wilson 95% interval. Unreported is not unhelpful. distinct counts each (session, lesson) pair once, with its best outcome.

| group | shown | helped | not applicable | wrong | unreported | helped rate |
|---|---|---|---|---|---|---|
| all pointers | 702 | 33 | 278 | 0 | 391 | 0.11 [0.08–0.14] |
| distinct (session, lesson) | 243 | 21 | 80 | 0 | 142 | 0.21 [0.14–0.30] |
| 0-hop baseline | 88 | 0 | 9 | 0 | 79 | 0.00 [0.00–0.30] |
| added by graph walk | 3 | 0 | 0 | 0 | 3 | – |
| command lessons | 611 | 33 | 269 | 0 | 309 | 0.11 [0.08–0.15] |

| hops | shown | helped | not applicable | wrong | unreported | helped rate |
|---|---|---|---|---|---|---|
| callee (1) | 2 | 0 | 0 | 0 | 2 | – |
| callee (2) | 1 | 0 | 0 | 0 | 1 | – |
| command | 611 | 33 | 269 | 0 | 309 | 0.11 [0.08–0.15] |
| here (0) | 88 | 0 | 9 | 0 | 79 | 0.00 [0.00–0.30] |

| status | shown | helped | not applicable | wrong | unreported | helped rate |
|---|---|---|---|---|---|---|
| fresh | 622 | 33 | 270 | 0 | 319 | 0.11 [0.08–0.15] |
| stale | 80 | 0 | 8 | 0 | 72 | 0.00 [0.00–0.32] |

| lesson | shown | helped | not applicable | wrong | unreported | helped rate |
|---|---|---|---|---|---|---|
| L-6109367e | 147 | 8 | 75 | 0 | 64 | 0.10 [0.05–0.18] |
| L-8120aea4 | 131 | 0 | 41 | 0 | 90 | 0.00 [0.00–0.09] |
| L-9632040c | 99 | 0 | 0 | 0 | 99 | – |
| L-639d3063 | 63 | 1 | 41 | 0 | 21 | 0.02 [0.00–0.12] |
| L-f8eb155d | 59 | 1 | 38 | 0 | 20 | 0.03 [0.01–0.13] |
| L-8032de67 | 40 | 2 | 24 | 0 | 14 | 0.08 [0.02–0.24] |
| L-3581cee0 | 22 | 0 | 0 | 0 | 22 | – |
| L-57094abb | 21 | 0 | 14 | 0 | 7 | 0.00 [0.00–0.21] |
| L-8e969985 | 21 | 3 | 8 | 0 | 10 | 0.27 [0.10–0.57] |
| L-4ea8c14d | 20 | 6 | 5 | 0 | 9 | 0.55 [0.28–0.79] |
| L-15c4c2d8 | 19 | 0 | 9 | 0 | 10 | 0.00 [0.00–0.30] |
| L-677da410 | 15 | 1 | 13 | 0 | 1 | 0.07 [0.01–0.32] |
| L-e6333ccc | 13 | 10 | 2 | 0 | 1 | 0.83 [0.55–0.95] |
| L-7141f19e | 6 | 1 | 4 | 0 | 1 | 0.20 [0.04–0.62] |
| L-0fd38129 | 5 | 0 | 0 | 0 | 5 | – |
| L-2fd465c1 | 5 | 0 | 0 | 0 | 5 | – |
| L-a291113a | 5 | 0 | 2 | 0 | 3 | 0.00 [0.00–0.66] |
| L-93e698a8 | 4 | 0 | 2 | 0 | 2 | 0.00 [0.00–0.66] |
| L-bdb86780 | 4 | 0 | 0 | 0 | 4 | – |
| L-6a6f8ea1 | 3 | 0 | 0 | 0 | 3 | – |

Lessons that helped only when reached through the graph: none yet.
Reports with no showing in the log (outside the window, or reported without a hook showing): 4.
