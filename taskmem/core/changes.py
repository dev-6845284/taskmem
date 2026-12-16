"""Append-only change log `.tm/changes.jsonl` (replaces the dotpm change feed): one line per committed note write.

    {"seq": 41, "ts": "…Z", "op": "write|move|delete", "kind": "task", "id": "…", "path": "Projects/…", "rev": 3}

Readers (the TaskStore index cache, TRAM Kit) compare `seq` to see that something changed. The store
appends under its lock, so `seq` is strictly increasing. At 5 MB the file is rotated to
`changes.1.jsonl` (one old generation kept); `seq` continues across the rotation.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .clock import now_iso

LOG = "changes.jsonl"
OLD = "changes.1.jsonl"
ROTATE_BYTES = 5 * 1024 * 1024


def _last_line(path: Path) -> str | None:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 4096))
            lines = fh.read().decode("utf-8", errors="replace").strip().splitlines()
    except FileNotFoundError:
        return None
    return lines[-1] if lines else None


def last_seq(state_dir: Path) -> int:
    for name in (LOG, OLD):
        line = _last_line(Path(state_dir) / name)
        if line:
            try:
                return int(json.loads(line).get("seq", 0))
            except (ValueError, AttributeError):
                continue
    return 0


def append(state_dir: Path, op: str, meta: dict, path: str) -> int:
    """Log one write; the caller holds the store lock. Returns the new seq."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    log = state_dir / LOG
    seq = last_seq(state_dir) + 1
    if log.exists() and log.stat().st_size >= ROTATE_BYTES:
        os.replace(log, state_dir / OLD)
    entry = {"seq": seq, "ts": now_iso(), "op": op, "kind": meta.get("kind"), "id": meta.get("id"),
             "path": path, "rev": meta.get("rev")}
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return seq
