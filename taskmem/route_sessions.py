"""The route mode of each Claude Code session, pinned at SessionStart (`~/.taskmem/route-sessions.json`).

The MCP server picks its mode once, when it starts; hooks run once per event. Without a pin,
`tm-route mode remote` in the middle of a session sent that session's next Stop hook to the other
vault, where the heartbeat created a second node: one session split across two vaults. So SessionStart
records the mode it resolved, keyed by session id, and the session's later hooks use it.

The file is small and disposable: entries older than KEEP_S go, at most MAX_ENTRIES stay, writes are
atomic (temp file + replace), and a missing or corrupt file reads as empty (the hook then falls back
to the default mode, which is what tm-route did before pins).
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

MODES = ("local", "remote")
KEEP_S = 2 * 86400          # a pin not seen for two days is dropped
REFRESH_S = 6 * 3600        # a later hook refreshes its pin's time when it is older than this
MAX_ENTRIES = 200


def read(file: Path) -> dict[str, dict]:
    """session id -> {"mode", "ts"}; malformed entries are skipped, a broken file is empty."""
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {sid: {"mode": e["mode"], "ts": float(e["ts"])} for sid, e in data.items()
            if isinstance(e, dict) and e.get("mode") in MODES and isinstance(e.get("ts"), (int, float))}


def prune(entries: dict[str, dict], now: float) -> dict[str, dict]:
    """Drop entries older than KEEP_S, then keep the newest MAX_ENTRIES."""
    fresh = [(sid, e) for sid, e in entries.items() if now - e["ts"] < KEEP_S]
    fresh.sort(key=lambda item: item[1]["ts"], reverse=True)
    return dict(fresh[:MAX_ENTRIES])


def write(file: Path, entries: dict[str, dict]) -> None:
    """Atomic: a reader sees the old file or the new one, never half of it."""
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{file.name}.", suffix=".tmp", dir=file.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(entries, fh, indent=1, sort_keys=True)
        os.replace(tmp, file)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def pin(file: Path, session_id: str, mode: str, keep: bool = False, now: float | None = None) -> str:
    """Record `mode` for the session and return the mode it now has. With `keep` an existing pin wins
    (a compacted session goes on in the same process, beside the same MCP server)."""
    now = time.time() if now is None else now
    entries = read(file)
    if keep and session_id in entries:
        mode = entries[session_id]["mode"]
    entries[session_id] = {"mode": mode, "ts": now}
    write(file, prune(entries, now))
    return mode


def lookup(file: Path, session_id: str, now: float | None = None) -> str | None:
    """The session's pinned mode, or None. Refreshes an old pin so a long session keeps it."""
    now = time.time() if now is None else now
    entries = read(file)
    entry = entries.get(session_id)
    if entry is None or now - entry["ts"] >= KEEP_S:
        return None
    if now - entry["ts"] > REFRESH_S:
        entry["ts"] = now
        write(file, prune(entries, now))
    return entry["mode"]
