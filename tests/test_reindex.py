"""The Stop hook's re-index: it skips, fast and without the store, when no source file changed since the last
successful re-index, and re-ingests exactly as before when one did."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from relatehack import env, hook, lessons as L, sources
from relatehack.extract import FRONTENDS, extract_repo
from relatehack.store import ingest as ingest_mod
from relatehack.store.ingest import BrokenAnchoredFiles, ingest

FIXTURE = Path(__file__).parent / "conformance" / "py_basic"
HOOK = [sys.executable, "-m", "relatehack.hook"]


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "fx"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("expected.json"))
    store = str(tmp_path / "s" / "g.rl")
    Path(store).parent.mkdir()
    with env.store(store, write=True) as con:
        ingest(con, extract_repo(root, "fx"))
    cfg = hook.Config(store=store, repo="fx", root=root, log=str(tmp_path / "hook.jsonl"))
    return root, cfg, tmp_path


def _fp(cfg):
    return hook._fingerprint_path(cfg.store, "fx", Path(cfg.root).resolve())


def _no_store(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("the store was opened")
    monkeypatch.setattr(env, "store", refuse)


def _log(tmp):
    return [json.loads(x) for x in (tmp / "hook.jsonl").read_text(encoding="utf-8").splitlines()]


def _age(root: Path, seconds: float = 60) -> None:
    """Back-date every file, so none is racy (just written) when the fingerprint is taken."""
    t = time.time() - seconds
    for p in root.rglob("*"):
        if p.is_file():
            os.utime(p, (t, t))


def test_listing_suffixes_match_the_parsers():
    assert set(FRONTENDS) == sources.SUFFIXES


def test_unchanged_repo_is_skipped_without_opening_the_store(repo, monkeypatch):
    root, cfg, tmp = repo
    _age(root)
    first = hook.reindex(cfg)
    assert first["invariants"] == "ok" and _fp(cfg).exists()
    _no_store(monkeypatch)
    t0 = time.perf_counter()
    again = hook.reindex(cfg)
    assert again == {"repo": "fx", "unchanged": True, "files": again["files"]} and again["files"] > 0
    assert time.perf_counter() - t0 < 3.0  # loose: CI load; the real check is that the store is never opened


def test_just_written_files_are_compared_by_content(repo, monkeypatch):
    root, cfg, tmp = repo
    _age(root)
    f = root / "pkg" / "util.py"
    os.utime(f)  # just edited
    hook.reindex(cfg)
    assert json.loads(_fp(cfg).read_text())["racy"] == ["pkg/util.py"]
    _no_store(monkeypatch)
    assert hook.reindex(cfg)["unchanged"]  # same bytes: still a skip
    # Same size, same mtime, different bytes: a stat can't see it, the content hash does.
    st = f.stat()
    f.write_bytes(f.read_bytes())  # rewritten with the same bytes
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert hook.reindex(cfg)["unchanged"]
    f.write_bytes(f.read_bytes().replace(b"def ", b"def_", 1))
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert f.stat().st_size == st.st_size
    with pytest.raises(AssertionError, match="store was opened"):
        hook.reindex(cfg)


def test_changed_file_is_reingested(repo):
    root, cfg, tmp = repo
    _age(root)
    hook.reindex(cfg)
    (root / "pkg" / "new.py").write_text("def fresh_fn():\n    return 1\n")
    r = hook.reindex(cfg)
    assert "seconds" in r and r["invariants"] == "ok"
    with env.store(cfg.store, write=True) as con:
        assert L.remember(con, "fx", "x", ["pkg/new.py::fresh_fn"])["action"] == "created"
    (root / "pkg" / "new.py").unlink()  # a deletion is a change too
    assert "seconds" in hook.reindex(cfg)


def test_failed_ingest_writes_no_fingerprint(repo, monkeypatch):
    root, cfg, tmp = repo
    _age(root)
    monkeypatch.setattr(ingest_mod, "ingest", lambda con, ex: (_ for _ in ()).throw(BrokenAnchoredFiles(["x.py"])))
    assert hook.reindex(cfg)["broken"] == ["x.py"]
    assert not _fp(cfg).exists()

    def boom(con, ex):
        raise RuntimeError("disk full")
    monkeypatch.setattr(ingest_mod, "ingest", boom)
    with pytest.raises(RuntimeError):
        hook.reindex(cfg)
    assert not _fp(cfg).exists()
    monkeypatch.undo()

    from relatehack.store import invariants
    monkeypatch.setattr(invariants, "check", lambda con, ex: ["dangling edge"])
    assert hook.reindex(cfg)["invariants"] == ["dangling edge"]
    assert not _fp(cfg).exists()


def test_a_failed_ingest_after_a_good_one_keeps_retrying(repo, monkeypatch):
    root, cfg, tmp = repo
    _age(root)
    hook.reindex(cfg)
    before = _fp(cfg).read_text()
    (root / "pkg" / "new.py").write_text("def fresh_fn():\n    return 1\n")
    _age(root)
    monkeypatch.setattr(ingest_mod, "ingest", lambda con, ex: (_ for _ in ()).throw(BrokenAnchoredFiles(["x.py"])))
    hook.reindex(cfg)
    assert _fp(cfg).read_text() == before  # the old fingerprint no longer matches, so the next stop retries
    monkeypatch.undo()
    assert "seconds" in hook.reindex(cfg)


def test_a_recreated_store_is_reindexed(repo):
    root, cfg, tmp = repo
    _age(root)
    hook.reindex(cfg)
    os.remove(cfg.store)
    env.ensure_store(cfg.store)  # empty, at the same path
    assert "seconds" in hook.reindex(cfg)


def test_head_moving_is_a_change(repo):
    root, cfg, tmp = repo
    run = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True,
                                    stdin=subprocess.DEVNULL, **sources.no_window())
    run("init", "-q")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "a")
    _age(root)
    hook.reindex(cfg)
    assert hook.reindex(cfg).get("unchanged")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "b")
    assert "seconds" in hook.reindex(cfg)


def test_stop_hook_logs_each_outcome_with_ms(repo):
    root, cfg, tmp = repo
    _age(root)
    e = {**os.environ, "RELATEHACK_STORE": cfg.store, "RELATEHACK_REPO": "fx", "RELATEHACK_ROOT": str(root),
         "RELATEHACK_HOOK_LOG": cfg.log}
    run = lambda: subprocess.run(HOOK + ["reindex"], input=json.dumps({"session_id": "s1", "cwd": str(root)}),
                                 capture_output=True, text=True, env=e, timeout=60)
    assert run().returncode == 0
    assert run().returncode == 0
    # A held lock: the unchanged check doesn't need the store, so it still skips at once.
    with env.store(cfg.store, write=True):
        assert run().returncode == 0
        (root / "pkg" / "new.py").write_text("def fresh_fn():\n    return 1\n")
        busy = run()  # this one needs the lock: it gives up after the wait instead of blocking
        assert busy.returncode == 0 and "locked" in busy.stderr
    recs = _log(tmp)
    assert [r["outcome"] for r in recs] == ["indexed", "unchanged", "unchanged", "busy"]
    assert all(r["mode"] == "reindex" and isinstance(r["ms"], float) and r["session"] == "s1" for r in recs)
    assert recs[0]["seconds"] >= 0 and recs[1]["files"] > 0


def test_head_from_git_files_matches_git(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    run = lambda *a, cwd=root: subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t",
                                               *a], check=True, capture_output=True, text=True,
                                              stdin=subprocess.DEVNULL, **sources.no_window()).stdout.strip()
    assert sources.head(root) == ""  # not a repo yet
    run("init", "-q")
    run("commit", "-q", "--allow-empty", "-m", "a")
    assert sources.head(root) == run("rev-parse", "HEAD")  # loose ref
    run("pack-refs", "--all")
    assert sources.head(root) == run("rev-parse", "HEAD")  # packed ref
    run("commit", "-q", "--allow-empty", "-m", "b")
    run("checkout", "-q", "--detach", "HEAD~1")
    assert sources.head(root) == run("rev-parse", "HEAD")  # detached
    wt = tmp_path / "wt"
    run("worktree", "add", "-q", "-b", "side", str(wt), "HEAD")
    run("commit", "-q", "--allow-empty", "-m", "c", cwd=wt)
    assert sources.head(wt) == run("rev-parse", "HEAD", cwd=wt) != sources.head(root)  # a worktree
