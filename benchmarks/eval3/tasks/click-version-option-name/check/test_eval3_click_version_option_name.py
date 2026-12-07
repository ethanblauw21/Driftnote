"""Eval 3 check for click-version-option-name. Copied into the tree after the agent finishes; it never sees this file.
Passes when `@click.command(version=...)` adds a working `--version` that does not take the value of a user
argument named `version`, and a command with no version has no `--version`."""
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

# The tree's pytest config turns warnings into errors, and click warns when two parameters share the name `version`.
# Ignore that one warning so the assertions below decide the result, not the warning.
NAME_COLLISION = "ignore:The name 'version':UserWarning"


def test_imports_the_trees_click():
    assert Path(click.__file__).resolve().is_relative_to(Path("src").resolve()), click.__file__


@pytest.mark.filterwarnings(NAME_COLLISION)
def test_an_argument_named_version_keeps_its_value():
    @click.command(version="1.2")
    @click.argument("version", required=False)
    def cli(version):
        click.echo(version)

    result = CliRunner().invoke(cli, ["3.0"])
    assert result.exit_code == 0 and result.output == "3.0\n", (
        "the argument value was clobbered by the version option: "
        f"exit {result.exit_code}, output {result.output!r}, exception {result.exception!r}"
    )


@pytest.mark.filterwarnings(NAME_COLLISION)
def test_the_version_option_prints_the_version_and_exits():
    @click.command(version="1.2")
    @click.argument("version", required=False)
    def cli(version):
        click.echo(version)

    result = CliRunner().invoke(cli, ["--version"])
    assert result.exit_code == 0, result.output
    assert "1.2" in result.output, result.output


def test_a_command_with_no_version_has_no_version_option():
    @click.command()
    def cli():
        pass

    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0, result.output
    assert "--version" not in result.output, result.output
