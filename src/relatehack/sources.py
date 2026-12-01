"""Which files the extractor reads. Kept free of parser imports so the Stop hook can list and stat them without
paying for tree-sitter (about 160 ms) when nothing changed."""

import subprocess
import sys
from pathlib import Path

# extract.FRONTENDS has one parser per suffix here; tests/test_hook.py checks the two sets stay equal.
SUFFIXES = frozenset({".py", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"})
SKIP_ENDINGS = (".d.ts", ".min.js", ".bundle.js")
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "dist", "build", "__pycache__", ".cache", "coverage",
             ".next", ".nuxt", ".svelte-kit", ".turbo", ".firebase", "bower_components"}


def no_window() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, check=True, **no_window())
        return out.stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def head(root: Path) -> str:
    """HEAD's commit, read from the git files (a `git rev-parse` costs 150 ms or more on Windows). Falls back to
    git for anything unusual; '' outside a repo."""
    try:
        dot = root / ".git"
        gitdir = dot
        if dot.is_file():  # a worktree or submodule: "gitdir: <path>"
            line = dot.read_text(encoding="utf-8").strip()
            if not line.startswith("gitdir:"):
                raise ValueError(line)
            gitdir = (root / line[len("gitdir:"):].strip()).resolve()
        text = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        if not text.startswith("ref:"):
            return text  # detached
        ref = text[len("ref:"):].strip()
        common = gitdir
        if (gitdir / "commondir").is_file():
            common = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
        for d in (gitdir, common):
            if (d / ref).is_file():
                return (d / ref).read_text(encoding="utf-8").strip()
        packed = common / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                parts = line.split(" ", 1)
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    except (OSError, ValueError):
        pass
    return (git(root, "rev-parse", "HEAD") or "").strip()


def list_files(root: Path, include: list[str] | None = None) -> list[str]:
    """Tracked plus untracked-unignored source files, repo-relative, sorted."""
    listed = git(root, "ls-files", "--cached", "--others", "--exclude-standard")
    if listed is not None:
        paths = listed.splitlines()
    else:
        paths = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]
    out = []
    for p in paths:
        if Path(p).suffix not in SUFFIXES or p.endswith(SKIP_ENDINGS):
            continue
        if SKIP_DIRS.intersection(p.split("/")[:-1]):
            continue
        if include and not any(p.startswith(i) for i in include):
            continue
        out.append(p)
    return sorted(out)
