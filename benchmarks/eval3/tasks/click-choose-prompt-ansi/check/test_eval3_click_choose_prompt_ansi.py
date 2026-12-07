"""Eval 3 check for click-choose-prompt-ansi. Copied into the tree after the agent finishes; it never sees this file.
Passes when `click.choose` reads its prompt through the helper that strips color codes the stream can't show: a
styled prompt leaves no escape codes in CliRunner output (color off), and a plain pick still returns the choice."""
from pathlib import Path

import click
from click.testing import CliRunner


def test_imports_the_trees_click():
    assert Path(click.__file__).resolve().is_relative_to(Path("src").resolve()), click.__file__


def _pick(prompt: str, user_input: str):
    @click.command()
    def cli():
        click.echo(f"picked: {click.choose(prompt, ['red', 'blue'])}")

    return CliRunner().invoke(cli, input=user_input)


def test_a_styled_prompt_leaves_no_escape_codes_in_the_output():
    result = _pick("Pick a " + click.style("colour", fg="red"), "2\n")
    assert result.exit_code == 0, result.output
    assert "picked: blue" in result.output, result.output
    assert "\x1b[" not in result.output, f"escape codes leaked into the prompt: {result.output!r}"


def test_a_plain_prompt_returns_the_chosen_string():
    result = _pick("Pick a colour", "1\n")
    assert result.exit_code == 0, result.output
    assert "picked: red" in result.output, result.output
