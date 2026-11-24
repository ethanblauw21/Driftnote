# Dogfooding feedback protocol (moved from CLAUDE.md)

May overlap docs/dogfooding.md; merge rather than duplicate.

If the `relatehack-lessons` MCP tools are available (`docs/dogfooding.md`):
- When you make a mistake, hit surprising behaviour, or the user corrects you about specific code, call
  `remember`: one line, anchored to the symbols it's about. Use `reindex` first if the code is new this turn.
- When the hook shows a lesson, send `feedback` for it with the file you were changing as `path`:
  - `helped` if it changed what you did (this also re-verifies it against the current code, so only send it when
    you actually checked the lesson still holds);
  - `not_applicable` if it couldn't inform this change, even if it's correct (this never counts against the
    lesson);
  - `wrong` if it's false (this retires it), or `supersede` it if you know the correct version.
- When a shell command fails or surprises you because of the environment (execution policy, a missing `.cmd`
  shim, Git Bash path mangling, a tool that behaves differently here), `remember` it with a command anchor:
  `cmd:<program>` plus any arguments it depends on (`cmd:git push --force`), and `where` (`os:windows`,
  `shell:powershell`) when it only holds there. If it holds for every project on this machine, tell the user they
  can share it with `relatehack promote <id>`; never promote it yourself.
- Don't write lessons about the task in hand, only about how the code behaves.
