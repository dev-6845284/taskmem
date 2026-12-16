"""QUIET UPKEEP: reviewed memory_topology findings that should not be offered again.

Every finding carries a `key`: `<issue>:<target>:<to>:<target rev>`. memory_topology(dismiss=[key, …])
records those keys in TaskMem/.tm/topology-dismissed.json {realm: [key, …]} and leaves out every finding
whose key is recorded. The target's rev is part of the key, so a finding comes back as soon as its note
changes (a misrouted fact edited, a branch rewritten). The file is advisory state: it is not part of the
vault notes and not in backups; losing it only brings reviewed findings back.
"""
from __future__ import annotations

import json
import os
import re

from ..errors import TmError
from ..notes import Note
from ..store import Store

FILE = "topology-dismissed.json"
KEY_RE = re.compile(r"^[a-z_]+:[^:\s]+:[^:\s]*:\d+$")


def finding_key(issue: str, n: Note, to: str | None = None) -> str:
    return f"{issue}:{n.basename}:{to or ''}:{n.meta.get('rev') or 0}"


def _path(store: Store):
    return store.state_dir / FILE


def load(store: Store) -> dict[str, list[str]]:
    try:
        data = json.loads(_path(store).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {r: [k for k in v if isinstance(k, str)] for r, v in data.items() if isinstance(v, list)} \
        if isinstance(data, dict) else {}


def dismissed(store: Store, realm: str) -> set[str]:
    return set(load(store).get(realm, []))


def dismiss(store: Store, realm: str, keys: list[str]) -> set[str]:
    """Record finding keys as reviewed for a realm (idempotent); E_SCHEMA for a malformed key."""
    bad = [k for k in keys if not isinstance(k, str) or not KEY_RE.match(k)]
    if bad:
        raise TmError("E_SCHEMA", f"dismiss takes finding keys from memory_topology (issue:target:to:rev); "
                                  f"bad: {bad[:5]}")
    with store.lock():
        data = load(store)
        have = data.setdefault(realm, [])
        have += [k for k in dict.fromkeys(keys) if k not in have]
        store.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = _path(store).with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, _path(store))
        return set(have)
