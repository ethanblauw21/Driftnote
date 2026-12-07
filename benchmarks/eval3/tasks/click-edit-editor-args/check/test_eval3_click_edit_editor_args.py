"""Eval 3 check for click-edit-editor-args. Copied into the tree after the agent finishes; it never sees this file.
Passes when Editor.edit_files runs an editor value that is the path of an existing file as that one program (even
with spaces in it) and still splits an editor value that is a command line, quoted path included."""
import subprocess
from pathlib import Path

import click
import click._termui_impl as impl


def test_imports_the_trees_click():
    assert Path(click.__file__).resolve().is_relative_to(Path("src").resolve()), click.__file__


def _argv(monkeypatch, editor: str) -> list:
    """The argv edit_files hands to Popen for this editor value; nothing is run."""
    calls: list = []

    class FakePopen:
        def __init__(self, args=None, **kwargs):
            calls.append(list(args))

        def wait(self):
            return 0

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    impl.Editor(editor=editor).edit_files(["f.txt"])
    return calls[0]


def test_the_path_of_an_existing_file_runs_as_that_program(monkeypatch, tmp_path):
    exe = tmp_path / "My Editor" / "ed.exe"
    exe.parent.mkdir()
    exe.write_text("", encoding="utf-8")
    assert _argv(monkeypatch, str(exe)) == [str(exe), "f.txt"]


def test_an_editor_command_line_is_split_into_program_and_options(monkeypatch):
    got = _argv(monkeypatch, "vim -n")
    assert got == ["vim", "-n", "f.txt"], f"editor arguments were not split: got {got!r}"


def test_a_quoted_path_with_options_is_split_and_unquoted(monkeypatch):
    got = _argv(monkeypatch, '"C:/Program Files/ed.exe" --wait')
    assert got == ["C:/Program Files/ed.exe", "--wait", "f.txt"], f"editor arguments were not split: got {got!r}"
