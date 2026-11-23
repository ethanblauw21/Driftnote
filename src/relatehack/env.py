"""Process environment and the one place that opens a Relate store.

Relate locks a store per process (measured on 1.0.1): while one process has it open read-write, no other
process can open it at all; while readers have it open, a writer can't. Readers can share. So nothing that
runs alongside an agent (the MCP servers, the hook) may hold a store open between operations: open it with
`store()`, do the work, close it. `store()` retries while the lock is held by someone else.

A store Relate refuses to open raises `StoreBroken`; a held lock that outlasts the wait raises `StoreBusy`. Both are
`StoreUnavailable`. Busy is transient and quiet; broken is permanent and must be reported loudly (the hook, the MCP
servers and `relatehack doctor` do).
"""

import os
from pathlib import Path
import time
from contextlib import contextmanager

# Relate sends anonymous telemetry by default. Every process that touches a store goes through here.
os.environ.setdefault("RELATE_TELEMETRY", "0")
os.environ.setdefault("DO_NOT_TRACK", "1")

import relate  # noqa: E402  (must import after the telemetry opt-out)


class StoreUnavailable(RuntimeError):
    """The store can't be opened right now. Callers that only need to report it catch this."""


class StoreBusy(StoreUnavailable):
    """Another process held the store's lock for the whole wait."""


class StoreBroken(StoreUnavailable):
    """The store file is there but Relate refuses to open it, so it won't heal on its own.

    Seen on 2026-11-19 (Relate 1.0.1): a checkpoint published at the commit timestamp of the first WAL record after
    it, so every open's replay fails with "WAL commit timestamp N must advance past N". Recovery is in
    docs/upkeep.md, "A store that won't open"."""

    def __init__(self, path: str, cause: str):
        self.path, self.cause = path, cause
        super().__init__(f"relatehack store {path} can't be opened: {cause}. Lessons and the code graph are off for "
                         f"this repo until it is repaired; run `relatehack doctor --store {path}`")


def connect(path: str, read_only: bool = False) -> "relate.Connection":
    return relate.connect(path, read_only=read_only)


def _locked(e: Exception) -> bool:
    return "storage locked" in str(e)


def _broken(path: str, e: Exception) -> bool:
    """A storage error on a file that exists, other than the lock: retrying or waiting won't fix it."""
    msg = str(e)
    storage = getattr(e, "kind", None) == "StorageError" or msg.startswith("storage error")
    return storage and not _locked(e) and "database not found" not in msg and Path(path).exists()


def connect_retry(path: str, read_only: bool = False, wait: float = 3.0) -> "relate.Connection":
    deadline, delay = time.monotonic() + wait, 0.02
    while True:
        try:
            return connect(path, read_only=read_only)
        except Exception as e:  # relate raises OperationalError; match on the message, not the class
            if _broken(path, e):
                raise StoreBroken(path, str(e)) from e
            if not _locked(e):
                raise
            if time.monotonic() >= deadline:
                raise StoreBusy(f"store {path} is locked by another process (an index run or a writer); "
                                f"retry in a moment") from e
            time.sleep(delay)
            delay = min(delay * 2, 0.25)


@contextmanager
def store(path: str, write: bool = False, wait: float = 3.0):
    """Open, yield the connection, commit on success when writing, always close.

    A writer checkpoints first (`flush()`, Relate's synchronous checkpoint). Relate 1.0.1 checkpoints on its own
    when one connection's WAL passes 64 MB or 10,000 commits, on a background thread that reads the graph's commit
    timestamp after releasing the WAL lock. If the writer's next statement commits in that gap, the checkpoint is
    published one timestamp ahead of its LSN and no open ever succeeds again (2026-11-19, docs/decisions.md). A
    clean close checkpoints, but a killed process (a hook timeout) leaves its WAL for the next opener, so WAL from
    several killed re-indexes can add up past 64 MB. Checkpointing at open folds that WAL into the snapshot
    before any of our commits; a single re-index writes about 18 MB (measured, claude-conductor), well short of
    the threshold. Cost: about 0.04 s on a clean store, 0.4 s on one with 27 MB of inherited WAL (measured)."""
    con = connect_retry(path, read_only=not write, wait=wait)
    try:
        if write:
            con.flush()
        yield con
        if write:
            con.commit()
    finally:
        try:
            con.close()
        except Exception:
            pass


# ---- the machine store ---------------------------------------------------------------------
# Command lessons are usually about the machine, not the project ("PowerShell's execution policy blocks unsigned
# scripts here"), so by default they live in one per-user store that every project's hook also reads.

MACHINE_REPO = "_machine"


def user_store_path() -> str | None:
    """RELATEHACK_USER_STORE, or ~/.relatehack/user.rl. 'off' (or empty) turns machine lessons off."""
    raw = os.environ.get("RELATEHACK_USER_STORE")
    if raw is not None:
        return None if raw.strip().lower() in ("", "off", "none", "0") else raw
    return str(Path.home() / ".relatehack" / "user.rl")


def ensure_store(path: str) -> None:
    """Create a store with the schema (no code in it) if it doesn't exist yet."""
    if Path(path).exists():
        return
    from .store import schema
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with store(path, write=True) as con:
        schema.apply(con.cursor())
