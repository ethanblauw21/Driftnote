# Video script

Length: about 1:45. **The limit is 2:00** (contest rules, section 4). It shows public code only and reads the same
whatever eval 3 finds.

## Before recording

1. In a clone with the environment set up and active (README, "Setup and run"), run `relatehack fetch click`.
2. Run `python scripts/demo.py` once, so the recording doesn't hit a slow first start.
3. Full-screen terminal, about 110 columns, 18 pt or larger. Hide work paths and notifications. In Git Bash, set a
   short prompt: `PS1='$ '`.
4. Open the README's "How it uses Relate" section in a browser tab.
5. Type `clear`. Use no music and no logos, so there is nothing to get permission for.

In `--pause` mode, the demo waits for Enter before each step. Press it where the script says **[Enter]**.

## 0:00–0:15 The problem

On screen: an empty terminal.

> Coding agents forget. What one session learns about your code, the next one doesn't know. And if you write it down,
> nothing tells you when it's out of date. This keeps those lessons in a Relate graph, attached to the code.

## 0:15–0:35 The graph

Type: `python scripts/cypher.py store/demo.rl`

On screen: the Cypher query, then each lesson, its function and that function's callers.

> This is a Relate file, with the code of click, a public Python library. Each lesson is anchored to a function, and
> the graph knows what calls that function. It's one file with no server, because it's opened fresh every time the
> agent touches code.

## 0:35–0:58 The lesson arrives

Type: `clear`, then `python scripts/demo.py --pause`. **[Enter]**, wait two seconds, **[Enter]**.

On screen: step 1 lists the lessons in one file. Step 2 is the hook's message, which says "2 hops".

> Now an agent is about to edit a function called secho. There's no lesson on secho. But secho calls echo, and echo
> calls should_strip_ansi, which has one. The hook follows those calls, and the agent sees the warning before it
> edits.

## 0:58–1:15 The code changes

**[Enter]**

On screen: step 3. Point at `stale`.

> Then someone changes that function. The lesson might be wrong now, so it's marked stale straight away. It's still
> shown, but the agent knows to check it.

## 1:15–1:35 The code is renamed

**[Enter]**, then **[Enter]** as you say "When we re-index".

On screen: step 4 says `orphaned`. Step 5 takes a few seconds and ends `fresh`, with the new name.

> If it's renamed instead, the lesson loses its function, but it isn't deleted. When we re-index, the graph recognises
> the same code under its new name, and the lesson is fresh again.

## 1:35–1:45 Close

On screen: the README's "How it uses Relate" section.

> Lessons that follow your code, and know when it's changed. The graph is in the repo, so you can try it yourself.

## If it runs long

Cut the last sentence of "The graph" first. Don't cut the two-hop lesson: it shows why this is a graph.
