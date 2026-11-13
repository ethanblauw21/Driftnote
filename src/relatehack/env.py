"""Process environment and the one place that opens a Relate store.

Relate locks a store per process (measured on 1.0.1): while one process has it open read-write, no other
process can open it at all; while readers have it open, a writer can't. Readers can share. So nothing that
runs alongside an agent (the MCP servers, the hook) may hold a store open between operations: open it with
`store()`, do the work, close it. `store()` retries while the lock is held by someone else.
"""

import os
from pathlib import Path
import time
from contextlib import contextmanager

# Relate sends anonymous telemetry by default. Every process that touches a store goes through here.
os.environ.setdefault("RELATE_TELEMETRY", "0")
os.environ.setdefault("DO_NOT_TRACK", "1")

import relate  # noqa: E402  (must import after the telemetry opt-out)


class StoreBusy(RuntimeError):
    """Another process held the store's lock for the whole wait."""


def connect(path: str, read_only: bool = False) -> "relate.Connection":
    return relate.connect(path, read_only=read_only)


def _locked(e: Exception) -> bool:
    return "storage locked" in str(e)


def connect_retry(path: str, read_only: bool = False, wait: float = 3.0) -> "relate.Connection":
    deadline, delay = time.monotonic() + wait, 0.02
    while True:
        try:
            return connect(path, read_only=read_only)
        except Exception as e:  # relate raises OperationalError; match on the message, not the class
            if not _locked(e):
                raise
            if time.monotonic() >= deadline:
                raise StoreBusy(f"store {path} is locked by another process (an index run or a writer); "
                                f"retry in a moment") from e
            time.sleep(delay)
            delay = min(delay * 2, 0.25)


@contextmanager
def store(path: str, write: bool = False, wait: float = 3.0):
    """Open, yield the connection, commit on success when writing, always close."""
    con = connect_retry(path, read_only=not write, wait=wait)
    try:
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
