"""Persistent cache of the parsed task notes, `.tm/taskindex.json` (B3 latency decision).

Each CLI call and hook is a new process, and parsing every note under Projects/ costs about half a
second on a real vault. The cache keeps each note's parsed frontmatter and body keyed by its path and
its (mtime_ns, size) stamp, so a cold TaskIndex re-parses only the notes that changed since the last
save. An entry is used only when the stamp still matches, so a hand edit in Obsidian (which writes no
changes.jsonl line) is seen like a store write. The file is plain JSON (data, never code); a missing,
unreadable or foreign-version file counts as empty, and a failed save is ignored: it is only a cache.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

NAME = "taskindex.json"
VERSION = 1


def _stable(meta: dict) -> bool:
    """True when the frontmatter survives a JSON round trip (YAML allows int keys, sets, …)."""
    try:
        return json.loads(json.dumps(meta)) == meta
    except (TypeError, ValueError):
        return False


def load(path: Path) -> dict[str, tuple[tuple[int, int], dict, str]]:
    """{vault-relative path: ((mtime_ns, size), meta, body)}; {} when there is no usable cache."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("v") != VERSION or not isinstance(data.get("files"), dict):
        return {}
    out = {}
    for rel, entry in data["files"].items():
        if (isinstance(entry, list) and len(entry) == 4 and all(isinstance(x, int) for x in entry[:2])
                and isinstance(entry[2], dict) and isinstance(entry[3], str)):
            out[rel] = ((entry[0], entry[1]), entry[2], entry[3])
    return out


def save(path: Path, items) -> None:
    """Write the cache atomically from TaskIndex items (rel, stamp, meta, body)."""
    files = {i.rel: [i.stamp[0], i.stamp[1], i.meta, i.body] for i in items if _stable(i.meta)}
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"v": VERSION, "files": files}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
