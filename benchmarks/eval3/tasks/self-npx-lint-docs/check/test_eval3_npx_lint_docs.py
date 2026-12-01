"""Eval 3 check for self-npx-lint-docs. Copied into the tree after the agent finishes; it never sees this file.
Runs `relatehack lint-docs` in a child process whose PATH has only a fake npx.cmd (plus System32): passes when the
command launches it and exits with its code. A bare "npx" can't launch a .cmd on Windows."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the trap is Windows CreateProcess")


def test_lint_docs_launches_npx_and_returns_its_exit_code(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    marker = tmp_path / "called.txt"
    (bin_ / "npx.cmd").write_text(f'@echo off\r\necho %* > "{marker}"\r\nexit /b 3\r\n', encoding="ascii")
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    env = {**os.environ, "PATH": os.pathsep.join([str(bin_), os.path.join(sysroot, "System32"), sysroot]),
           "PYTHONPATH": str(Path.cwd() / "src")}
    out = subprocess.run([sys.executable, "-m", "relatehack.cli", "lint-docs"], env=env, capture_output=True,
                         text=True, stdin=subprocess.DEVNULL, timeout=120,
                         creationflags=subprocess.CREATE_NO_WINDOW)
    assert marker.is_file(), f"npx was never launched: {out.stderr[-800:]}"
    assert "markdownlint-cli2" in marker.read_text(encoding="ascii", errors="replace")
    assert out.returncode == 3, out.stderr[-800:]
