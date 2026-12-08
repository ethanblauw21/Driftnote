# Video script

Silent, about 1:45. **The contest allows 1 to 2 minutes.** The captions are the lines starting with `#`: they are pasted
into the terminal, where Bash ignores them, so no video editing is needed.

## Before recording

1. Use **Git Bash on Windows** (shot 2 needs it), in the repo's folder, with the README's setup done. Then paste:

   ```bash
   source .venv/Scripts/activate
   relatehack fetch click
   python scripts/demo.py
   unset MSYS_NO_PATHCONV MSYS2_ARG_CONV_EXCL
   export RELATEHACK_USER_STORE=off GIT_PAGER=cat
   PS1='$ '; printf '\e]0;Driftnote\a'; clear
   ```

   The last three lines make shot 2 fail as it should, keep this machine's own lessons off screen, and hide the user,
   computer and folder names.
2. Full-screen the terminal, about 110 columns, 18 pt or larger. Turn off notifications. No music, no logos.
3. Keep this page on another screen. For each block: copy it, paste it, press Enter, then hold until the next time.

## 0:00–0:10 Opening

```bash
# Driftnote: notes a coding agent leaves on your code,
# kept in a Relate graph. They know when the code has changed.
```

## 0:10–0:38 Shot 1: a real success

Paste at 0:10. On screen: the lesson.

```bash
clear
# REAL CASE 1. A lesson saved in this project:
grep -o 'The hook must never[^"]*' lessons/seed.jsonl
```

Paste at 0:18. On screen: the commit's date, then the code. Hold until 0:38.

```bash
# 2026-12-01: an agent changing hook.py rated that lesson "helped". Its note:
# "reindex_hook now catches every exception, logs it and returns '' instead of re-raising"
git log -1 --date=short --format='%ad  %s' 7d78ea0
sed -n '457,468p' src/relatehack/hook.py
```

## 0:38–1:06 Shot 2: a real success, re-enacted

Paste at 0:38. On screen: `fatal: ambiguous argument 'heads\main;.gitignore'`.

```bash
clear
# REAL CASE 2: a re-enactment of a recurring problem. Git Bash garbles this command:
git show heads/main:.gitignore
```

Paste at 0:47. On screen: the lesson.

```bash
# The lesson an agent is shown before it runs a command like that:
relatehack lessons --command "git show heads/main:.gitignore" --shell bash --store store/demo.rl --repo click
```

Paste at 0:57. On screen: the file's contents. Hold until 1:06.

```bash
# With the lesson's fix:
MSYS_NO_PATHCONV=1 git show heads/main:.gitignore
```

## 1:06–1:33 Shot 3: demo

Paste at 1:06. It waits for Enter before each step.

```bash
clear
# DEMO: a prepared example on click, a public Python library.
# The lesson is two calls away from the edit. Then its code changes, and it goes stale.
python scripts/demo.py --pause --short
```

- 1:12 **[Enter]**: step 1, the lessons on one file.
- 1:17 **[Enter]**: step 2, what the agent is told. Look for `2 hops`.
- 1:25 **[Enter]**: step 3, the code changed. Look for `stale`. Hold until 1:33.

## 1:33–1:45 Close

Paste at 1:33. Hold until 1:45, then stop.

```bash
clear
# Agents' own ratings so far: 62 helped, 332 not applicable, 3 wrong.
# Not yet shown: that lessons prevent mistakes.
head -n 4 README.md
```

## If it runs long

Cut the Opening. Don't cut the two-hop lesson or the stale step. Stop before 2:00.
