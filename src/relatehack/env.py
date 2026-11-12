"""Process environment and the one place that opens a Relate store."""

import os

# Relate sends anonymous telemetry by default. Every process that touches a store goes through here.
os.environ.setdefault("RELATE_TELEMETRY", "0")
os.environ.setdefault("DO_NOT_TRACK", "1")

import relate  # noqa: E402  (must import after the telemetry opt-out)


def connect(path: str, read_only: bool = False) -> "relate.Connection":
    return relate.connect(path, read_only=read_only)
