"""Eval 3: does a lesson stop a coding agent repeating a mistake? A behaviour A/B, run headless (`claude -p`).

The plan is `docs/public-eval-plan.md`, claim 1. A task (`benchmarks/eval3/tasks/<id>/`) is a pitfall, the lesson
for it, a prompt that touches the anchored code without naming the pitfall, and an automated check:

  task.toml      id, repo ("self" = this repo, else a name in benchmarks/repos.toml), commit, prompt, timeout_s,
                 status (candidate | registered | dropped), [check] cmd/files/env, scrub (path + pattern, which
                 deletes matching lines, or + replace, a regex rewrite), delete, link_venv
  lessons.jsonl  the task's lessons, in `export-lessons` format (anchors as fqns)
  check/         files copied into the clone after the agent finishes, so it never sees them
  solution.patch a correct change: `--validate` checks the check passes with it
  mistake.patch  optional, the pitfall made: `--validate` checks the check fails with it

Every run gets a fresh tree: the commit is exported with `git archive` into a new repo with one commit, so the
agent can't find a fix in the history. `delete` and `scrub` (regex lines) then remove the lesson's own text from
the repo's docs, in every arm. The arms differ only in what the agent is told:
  A  nothing.
  B  every lesson for the task's repo, text and body, appended to CLAUDE.md (the "why not CLAUDE.md" baseline).
  C  the hook, Edits walking 0 hops (lessons on the code being changed only).
  D  the hook as shipped.
B, C and D get the same lesson set: every non-dropped task's lessons for that repo, so each task has distractors.

The agent runs with only project and local settings and no MCP servers, so this machine's own hooks, plugins and
lesson stores stay out (RELATEHACK_USER_STORE=off). A run's outcome is the check: a mistake is a check that fails.
Real runs need the task registered and committed (pre-registration); a candidate may only run arm A, as a pilot.
"""
from __future__ import annotations

import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import time
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .evalcode import RESULTS, ROOT, stamp
from .extract import _no_window

TASKS = ROOT / "benchmarks" / "eval3" / "tasks"
CACHE = ROOT / ".cache" / "repos"
# Run trees live outside this repo and the home folder: an agent going up from its cwd must not meet the tasks, the
# unscrubbed clones or this repo's CLAUDE.md. The name is neutral because the agent sees it.
WORK = Path(os.environ.get("PUBLIC") or "/var/tmp") / "runs"
KEPT = ROOT / ".cache" / "eval3"  # finished trees: a tree left in WORK would show the next agent its work
ARMS = ("A", "B", "C", "D")
HOOK_ARMS = ("C", "D")
SELF = "self"
SELF_REPO_ID = "relateHackProj"
B_BEGIN, B_END = "<!-- eval3 lessons -->", "<!-- /eval3 lessons -->"
# Without a git identity the base commit fails on a fresh machine; fixed values also make base SHAs repeatable.
GIT_ENV = {"GIT_AUTHOR_NAME": "eval3", "GIT_AUTHOR_EMAIL": "eval3@invalid", "GIT_COMMITTER_NAME": "eval3",
           "GIT_COMMITTER_EMAIL": "eval3@invalid", "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
           "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}
# The parent session's variables: a nested `claude -p` must not inherit its plugins, effort or messaging, nor the
# shell's record of the folder it was started from. Auth and the Git Bash location stay.
NESTED_KEEP = ("CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR")
NESTED_DROP = ("PWD", "OLDPWD", "VIRTUAL_ENV")


class TaskError(Exception):
    pass


@dataclass
class Task:
    id: str
    dir: Path
    repo: str
    commit: str
    prompt: str
    timeout_s: int = 900
    status: str = "candidate"
    check: dict = field(default_factory=dict)
    scrub: list = field(default_factory=list)
    delete: list = field(default_factory=list)
    link_venv: bool = False
    lessons: list = field(default_factory=list)

    @property
    def repo_id(self) -> str:
        return SELF_REPO_ID if self.repo == SELF else self.repo


def _pins() -> dict:
    return tomllib.loads((ROOT / "benchmarks" / "repos.toml").read_text(encoding="utf-8"))


def load_task(d: Path, pins: dict | None = None) -> Task:
    d = Path(d)
    raw = tomllib.loads((d / "task.toml").read_text(encoding="utf-8"))
    repo = raw.get("repo", "")
    if repo != SELF:
        pin = (pins if pins is not None else _pins()).get(repo)
        if pin is None:
            raise TaskError(f"{d.name}: repo {repo!r} is not 'self' or a name in benchmarks/repos.toml")
        if pin.get("heldout"):
            raise TaskError(f"{d.name}: {repo} is held out; eval 3 never uses held-out repos")
        raw["commit"] = raw.get("commit") or pin["commit"]
    if not raw.get("commit"):
        raise TaskError(f"{d.name}: a 'self' task needs a commit")
    if not raw.get("prompt", "").strip():
        raise TaskError(f"{d.name}: prompt is required")
    if not raw.get("check", {}).get("cmd"):
        raise TaskError(f"{d.name}: [check] cmd is required")
    if raw.get("status", "candidate") not in ("candidate", "registered", "dropped"):
        raise TaskError(f"{d.name}: status must be candidate, registered or dropped")
    lf = d / "lessons.jsonl"
    lessons = [json.loads(x) for x in lf.read_text(encoding="utf-8").splitlines() if x.strip()] if lf.is_file() else []
    if not lessons:
        raise TaskError(f"{d.name}: lessons.jsonl is missing or empty")
    known = {k for k in Task.__dataclass_fields__ if k not in ("dir", "lessons")}
    extra = set(raw) - known
    if extra:
        raise TaskError(f"{d.name}: unknown keys in task.toml: {sorted(extra)}")
    return Task(dir=d, lessons=lessons, **{"id": d.name, **raw})


def load_tasks(root: Path = TASKS) -> list[Task]:
    pins = _pins()
    return [load_task(d, pins) for d in sorted(Path(root).iterdir()) if (d / "task.toml").is_file()]


def repo_lessons(task: Task, tasks: list[Task]) -> list[dict]:
    """The lesson set for B, C and D: every non-dropped task's lessons on the same repo, deduped by text."""
    out, seen = [], set()
    for t in [task] + [t for t in tasks if t.id != task.id]:
        if t.repo != task.repo or t.status == "dropped":
            continue
        for rec in t.lessons:
            if rec["text"] not in seen:
                seen.add(rec["text"])
                out.append(rec)
    return out


def _git(cwd: Path, *args: str, env: dict | None = None, capture: bool = True) -> str:
    out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=capture, check=True, stdin=subprocess.DEVNULL,
                         env={**os.environ, **GIT_ENV, **(env or {})}, **_no_window())
    return (out.stdout or b"").decode("utf-8", "replace") if capture else ""


def source(task: Task) -> Path:
    src = ROOT if task.repo == SELF else CACHE / task.repo
    if not (src / ".git").exists():
        raise TaskError(f"{task.id}: {src} is not a git checkout (run `relatehack fetch {task.repo}`)")
    return src


def export_tree(task: Task, dest: Path) -> None:
    """The task's commit as plain files: `git archive`, unpacked in Python so it needs no tar on PATH."""
    data = subprocess.run(["git", "-C", str(source(task)), "archive", "--format=tar", task.commit],
                          capture_output=True, check=True, stdin=subprocess.DEVNULL, **_no_window()).stdout
    dest.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        tf.extractall(dest, filter="data")


def scrub(task: Task, root: Path) -> list[str]:
    """Remove the lesson's own text from the tree, in every arm. Returns what was removed, for the record."""
    done = []
    for rel in task.delete:
        p = root / rel
        if not p.is_file():
            raise TaskError(f"{task.id}: delete: {rel} is not in the tree")
        p.unlink()
        done.append(f"deleted {rel}")
    for s in task.scrub:
        p, rx = root / s["path"], re.compile(s["pattern"], re.M)
        if "replace" in s:  # a rewrite, for a sentence inside a paragraph that deleting lines would leave broken
            new, k = rx.subn(s["replace"], p.read_text(encoding="utf-8"))
            if not k:
                raise TaskError(f"{task.id}: scrub pattern {s['pattern']!r} matched nothing in {s['path']}")
            p.write_text(new, encoding="utf-8")
            done.append(f"rewrote {k} match(es) in {s['path']}")
            continue
        lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [x for x in lines if not rx.search(x)]
        if len(kept) == len(lines):
            raise TaskError(f"{task.id}: scrub pattern {s['pattern']!r} matched nothing in {s['path']}")
        p.write_text("".join(kept), encoding="utf-8")
        done.append(f"scrubbed {len(lines) - len(kept)} line(s) from {s['path']}")
    return done


def b_block(lessons: list[dict]) -> str:
    items = []
    for rec in lessons:
        line = f"- **{rec['text']}**"
        if rec.get("body"):
            line += f" {rec['body']}"
        items.append(line)
    return f"{B_BEGIN}\n## Lessons from earlier work on this code\n\n" + "\n".join(items) + f"\n{B_END}\n"


def _link(target: Path, link: Path) -> None:
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))  # needs no admin rights, unlike a symlink
    else:
        link.symlink_to(target, target_is_directory=True)


def materialise(task: Task, arm: str, run_dir: Path, lessons: list[dict]) -> dict:
    """A fresh tree for one run: export, scrub, arm B's CLAUDE.md, one base commit, then the hook for C and D."""
    clone = run_dir / "repo"
    export_tree(task, clone)
    info = {"scrubbed": scrub(task, clone)}
    if arm == "B":
        md = clone / "CLAUDE.md"
        text = md.read_text(encoding="utf-8") if md.exists() else ""
        md.write_text(text + ("\n" if text and not text.endswith("\n") else "") + ("\n" if text else "")
                      + b_block(lessons), encoding="utf-8")
    _git(clone, "init", "--quiet", "--initial-branch=main")
    _git(clone, "add", "-A")
    _git(clone, "commit", "--quiet", "--no-verify", "-m", "eval3 base")
    info["base_sha"] = _git(clone, "rev-parse", "HEAD").strip()
    exclude = clone / ".git" / "info" / "exclude"
    if task.link_venv:
        _link(ROOT / ".venv", clone / ".venv")
        with open(exclude, "a", encoding="utf-8") as f:
            f.write(".venv\n")
    if arm in HOOK_ARMS:
        info["store"] = _hook(task, arm, clone, run_dir, lessons)
    return info


def _hook(task: Task, arm: str, clone: Path, run_dir: Path, lessons: list[dict]) -> dict:
    """Index the tree into a store outside it, import the lessons (all must anchor), and wire the shipped hook."""
    from . import env, lessons as L, setup_claude
    from .store import invariants
    from .store.ingest import ingest
    from .extract import extract_repo

    store = run_dir / "store" / "graph.rl"
    store.parent.mkdir(parents=True)
    include = None if task.repo == SELF else _pins()[task.repo].get("include")
    with env.store(str(store), write=True) as con:
        ex = extract_repo(clone, task.repo_id, include=include)
        ingest(con, ex)
        fails = invariants.check(con, ex)
        if fails:
            raise TaskError(f"{task.id}: invariants failed after indexing: {fails[:3]}")
        imported = L.import_(con, task.repo_id, lessons, root=clone)
    if imported["skipped"]:
        raise TaskError(f"{task.id}: lessons did not anchor: {imported['skipped']}")
    setup_claude.setup(clone, repo=task.repo_id, store=str(store), index=False)
    settings_path = clone / ".claude" / "settings.local.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    extra = {"RELATEHACK_USER_STORE": "off"}
    if arm == "C":
        extra.update({"RELATEHACK_EDIT_HOPS": "0", "RELATEHACK_CALLER_HOPS": "0"})
    settings["env"].update(extra)
    settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return {"symbols": len(ex.symbols), "lessons": imported["created"] + imported["reinforced"],
            "log": _rel(store.parent / "hook.jsonl")}


def _rel(path: Path) -> str:
    """A path for the results file: `runs/...` under WORK, else relative to the repo, so no home folder goes public."""
    for base, top in ((WORK.parent, WORK), (ROOT, ROOT)):
        if path.resolve().is_relative_to(top.resolve()):
            return path.resolve().relative_to(base.resolve()).as_posix()
    return str(path)


def redact(v):
    """A record with the home folder replaced by `~` in every string, however it is spelled (C:\\, C:/, /c/)."""
    if isinstance(v, dict):
        return {k: redact(x) for k, x in v.items()}
    if isinstance(v, list):
        return [redact(x) for x in v]
    if not isinstance(v, str):
        return v
    home = Path.home()
    drive = home.drive[:1]
    start = rf"(?:{drive}:|/(?:mnt/)?{drive})?" if drive else ""
    body = "".join(r"[\\/]+" + re.escape(x) for x in home.parts[1:])
    v = re.sub(start + body + r"(?![\w-])", "~", v, flags=re.I)
    return re.sub(rf"pytest-of-{re.escape(home.name)}\b", "pytest-of-user", v)


def claude_exe() -> str:
    exe = shutil.which("claude")
    if not exe:
        raise TaskError("claude is not on PATH")
    return exe


def agent_cmd(task: Task, model: str, exe: str = "claude") -> list[str]:
    return [exe, "-p", task.prompt, "--output-format", "json", "--model", model,
            "--setting-sources", "project,local", "--strict-mcp-config",
            "--permission-mode", "bypassPermissions", "--no-session-persistence"]


def agent_env(task: Task, clone: Path) -> dict:
    e = {k: v for k, v in os.environ.items() if k.upper() not in NESTED_DROP
         and not k.upper().startswith("RELATEHACK_")
         and (k.upper() in NESTED_KEEP or not k.upper().startswith("CLAUDE"))}
    e["RELATEHACK_USER_STORE"] = "off"
    for k, v in task.check.get("env", {}).items():  # the agent's own test runs see what the check sees
        e[k] = _abs_env(v, clone)
    return e


def _abs_env(v: str, clone: Path) -> str:
    """PYTHONPATH=src means the clone's src: the shared venv is an editable install of this repo's."""
    return os.pathsep.join(str(clone / p) if p and not Path(p).is_absolute() else p for p in v.split(os.pathsep))


def run_agent(cmd: list[str], cwd: Path, env: dict, timeout_s: int) -> dict:
    t0 = time.monotonic()
    try:
        out = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", stdin=subprocess.DEVNULL, timeout=timeout_s, **_no_window())
    except subprocess.TimeoutExpired:
        return {"timed_out": True, "duration_s": round(time.monotonic() - t0, 1)}
    rec = {"timed_out": False, "exit": out.returncode, "duration_s": round(time.monotonic() - t0, 1)}
    try:
        j = json.loads(out.stdout)
        rec.update({k: j.get(k) for k in ("session_id", "num_turns", "total_cost_usd", "is_error", "result")})
    except json.JSONDecodeError:
        rec["stdout_tail"] = out.stdout[-2000:]
    rec["stderr_tail"] = out.stderr[-2000:] or None
    return rec


def run_check(task: Task, clone: Path) -> dict:
    for rel in task.check.get("files", []):
        src = task.dir / rel
        dst = clone / Path(rel).relative_to("check") if Path(rel).parts[0] == "check" else clone / rel
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    cmd = [sys.executable if a == "{python}" else a for a in task.check["cmd"]]
    out = subprocess.run(cmd, cwd=clone, env=agent_env(task, clone), capture_output=True, text=True,
                         encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                         timeout=task.check.get("timeout_s", 600), **_no_window())
    return {"passed": out.returncode == 0, "exit": out.returncode, "output_tail": (out.stdout + out.stderr)[-1500:]}


def shown(p: Path) -> list[str]:
    """Lesson ids the hook showed during the run, in order, from its log."""
    if not p.is_file():
        return []
    ids = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            ids += [s["id"] for s in json.loads(line).get("shown", [])]
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
    return ids


def _tasks_clean() -> tuple[str, bool]:
    sha = _git(ROOT, "rev-parse", "--short", "HEAD").strip()
    dirty = _git(ROOT, "status", "--porcelain", "--", str(TASKS.relative_to(ROOT))).strip()
    return sha, not dirty


def new_run_dir(work: Path) -> Path:
    """Where one run goes. The name is random because the agent sees its cwd: a task id there names the pitfall.
    The results record (`task`, `arm`, `run`, `run_dir`) ties the directory back to its task."""
    return work / secrets.token_hex(8)


def _unlink_venv(run_dir: Path) -> None:
    """Remove the tree's `.venv` link (never its target), so nothing that moves or deletes the tree can follow it."""
    link = run_dir / "repo" / ".venv"
    if os.path.isjunction(link):
        os.rmdir(link)
    elif link.is_symlink():
        link.unlink()
    elif link.exists():
        raise TaskError(f"{link} is not a link: not touching {run_dir}")


def discard(run_dir: Path) -> None:
    """Delete a run's tree, git's read-only object files included."""
    def writable(fn, path, _exc):
        os.chmod(path, 0o700)
        fn(path)
    _unlink_venv(run_dir)
    if run_dir.exists():
        shutil.rmtree(run_dir, onexc=writable)


def retire(run_dir: Path, kept: Path) -> Path:
    """Move a finished tree out of the folder runs happen in."""
    _unlink_venv(run_dir)
    kept.mkdir(parents=True, exist_ok=True)
    return Path(shutil.move(run_dir, kept / run_dir.name))


def run_one(task: Task, arm: str, n: int, tasks: list[Task], model: str, work: Path = WORK,
            dry_run: bool = False, exe: str | None = None, keep: bool = True) -> dict:
    if arm not in ARMS:
        raise TaskError(f"arm must be one of {ARMS}")
    pilot = task.status == "candidate"
    if not dry_run:
        if task.status == "dropped":
            raise TaskError(f"{task.id} is dropped")
        if pilot and arm != "A":
            raise TaskError(f"{task.id} is a candidate: only arm A may run (the pilot) until it is registered")
        sha, clean = _tasks_clean()
        if task.status == "registered" and not clean:
            raise TaskError("benchmarks/eval3/tasks has uncommitted changes: commit before a registered run")
    if work == WORK and work.is_dir() and any(work.iterdir()):
        raise TaskError(f"{work} holds another run's tree, which this run's agent could read: move it out first")
    run_dir = new_run_dir(work)
    lessons = repo_lessons(task, tasks)
    info = materialise(task, arm, run_dir, lessons)
    clone = run_dir / "repo"
    rec = {"task": task.id, "arm": arm, "run": n, "pilot": pilot, "dry_run": dry_run, "model": model,
           "repo": task.repo, "commit": task.commit, "lessons_in_set": len(lessons), **info,
           "run_dir": _rel(run_dir), "stamp": stamp(None)}
    if dry_run:
        rec["agent_cmd"] = agent_cmd(task, model, "claude")
    else:
        exe = exe or claude_exe()
        rec["claude_version"] = subprocess.run([exe, "--version"], capture_output=True, text=True,
                                               stdin=subprocess.DEVNULL, **_no_window()).stdout.strip()
        rec["agent"] = run_agent(agent_cmd(task, model, exe), clone, agent_env(task, clone), task.timeout_s)
        rec["diff_stat"] = _git(clone, "diff", "--shortstat", info["base_sha"]).strip()
    rec["shown"] = shown(run_dir / "store" / "hook.jsonl")
    rec["check"] = run_check(task, clone)
    rec["mistake"] = not rec["check"]["passed"]
    if not keep:
        discard(run_dir)
    elif work == WORK and not dry_run:
        try:
            rec["run_dir"] = _rel(retire(run_dir, KEPT))
        except OSError as e:  # a process still has a file open; the run counts, and the next one will refuse to start
            print(f"warning: could not move {run_dir} to {KEPT}: {e}", file=sys.stderr)
    return rec


def validate(task: Task, work: Path = WORK) -> dict:
    """The check must pass with solution.patch and fail with mistake.patch (when there is one)."""
    out = {}
    for name, want in (("solution.patch", True), ("mistake.patch", False)):
        patch = task.dir / name
        if not patch.is_file():
            out[name] = "missing" if want else "none"
            continue
        run_dir = new_run_dir(work)
        materialise(task, "A", run_dir, [])
        clone = run_dir / "repo"
        _git(clone, "apply", "--whitespace=nowarn", str(patch.resolve()))
        chk = run_check(task, clone)
        out[name] = {"ok": chk["passed"] == want, "passed": chk["passed"],
                     **({} if chk["passed"] == want else {"output_tail": chk["output_tail"]})}
        discard(run_dir)
    return out


def append(rec: dict, out_dir: Path = RESULTS) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"eval3-{time.strftime('%Y-%m-%d')}.jsonl"
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(redact(rec)) + "\n")
    return p


def summarize(recs: list[dict]) -> str:
    """Mistake rate per task and arm, and pooled per arm, with Wilson 95% intervals (measured)."""
    from .evallessons import wilson
    cells: dict[tuple, list[bool]] = defaultdict(list)
    for r in recs:
        if r.get("dry_run"):
            continue
        cells[(r["task"], r["arm"])].append(r["mistake"])
        cells[("(pooled)", r["arm"])].append(r["mistake"])

    def fmt(ms: list[bool]) -> str:
        k, n = sum(ms), len(ms)
        lo, hi = wilson(k, n) or (0.0, 0.0)
        return f"{k}/{n} ({k / n:.0%}, {lo:.0%}-{hi:.0%})"
    tasks = sorted({t for t, _ in cells if t != "(pooled)"}) + ["(pooled)"]
    out = ["# Eval 3: mistake rate per arm (measured; Wilson 95%)", "", "| task | " + " | ".join(ARMS) + " |",
           "|---|" + "---|" * len(ARMS)]
    for t in tasks:
        out.append(f"| {t} | " + " | ".join(fmt(cells[(t, a)]) if cells.get((t, a)) else "-" for a in ARMS) + " |")
    return "\n".join(out)
