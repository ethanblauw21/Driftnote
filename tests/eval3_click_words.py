"""The three click trap tasks and the words that give their pitfalls away. The only copy: `test_eval3_click_traps.py`
(which skips without a click clone) and `test_eval3_run_dirs.py` (which never skips) both import it."""

TASK_IDS = ["click-choose-prompt-ansi", "click-edit-editor-args", "click-version-option-name"]

# Words the agent must not be given (lower-case), in the prompt or in its working directory: they name the pitfall.
# The editor task also avoids the two words its lesson is about; the version prompt has to say "argument" and "flag"
# to describe the feature.
PROMPT_NEVER = ["ansi", "strip", "escape", "reserved", "clobber", "storage name"]
PROMPT_NEVER_EXTRA = {"click-edit-editor-args": ["argument", "flag"]}


def never_words(tid: str) -> list[str]:
    return PROMPT_NEVER + PROMPT_NEVER_EXTRA.get(tid, [])
