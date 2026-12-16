"""wave_move (B19): move a wave, and every later wave of its core, to another task core of the same realm.

Used when one core collected the waves of two subjects (say a research core XX that also carried the
animation waves XX-W04…W10). The moved run keeps its titles and numbers, so the target core must have no
wave with one of those numbers. Only the first moved wave gets a new parent (the target core); the later
ones already chain behind it. Its `prev: [[…]]` description link to the wave left behind becomes plain
text, so no edge ties the two cores together. Both cores re-chain. Every change is one `update_project`.
"""
from __future__ import annotations

import re

from ..clock import utc_now
from ..errors import TmError
from ..store import Store
from .chain import api_core, api_waves, relink_live
from .realm import realm_for_core
from .task_records import basename

_PREV_RE = re.compile(r"(?m)^prev:\s*\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")


def plain_prev(description: str, source: str) -> str:
    """`prev: [[W]]` → `prev: W (core …, before wave_move <date>)` (the first one only)."""
    return _PREV_RE.sub(lambda m: f"prev: {m.group(1)} (core {source}, before wave_move "
                                  f"{utc_now().date().isoformat()})", description or "", count=1)


def _plan(client, wave_id: str, core_id: str) -> tuple[dict, dict, list[dict]]:
    wave = client.get_project(wave_id)
    if not wave.get("parentId"):
        raise TmError("E_STATE", f"{wave.get('title')!r} is a task core, not a wave")
    src, dst = api_core(client, wave), client.get_project(core_id)
    if dst.get("parentId"):
        raise TmError("E_STATE", f"{dst['title']!r} is not a task core (a top-level project)")
    if dst["id"] == src["id"] or dst.get("archived"):
        raise TmError("E_STATE", f"target {dst['title']!r} is the wave's own core or archived")
    projects = client.list_projects(include_archived=True) or []
    waves = api_waves(projects, src["id"])
    n0 = next(n for n, _, w in waves if w["id"] == wave_id)
    moving = [w for n, _, w in waves if n >= n0]
    taken = {n for n, _, _ in api_waves(projects, dst["id"])} & {n for n, _, _ in waves if n >= n0}
    if taken:
        raise TmError("E_STATE", f"core {dst['title']!r} already has wave number(s) {sorted(taken)}")
    return src, dst, moving


def wave_move(store: Store, client, wave_id: str, core_id: str) -> dict:
    """Move `wave_id` and the later waves of its core under task core `core_id` (same realm)."""
    src, dst, moving = _plan(client, wave_id, core_id)
    realm, dst_realm = realm_for_core(store, basename(src)), realm_for_core(store, basename(dst))
    if not dst_realm or realm != dst_realm:
        raise TmError("E_INVARIANT", f"core {dst['title']!r} is in realm {dst_realm!r}, the wave in {realm!r}; "
                                     "list the target core in the same realm first (task_core_place)")
    first = client.get_project(moving[0]["id"])
    client.update_project(first["id"], {"parentId": dst["id"],
                                        "description": plain_prev(first.get("description"), src["title"])})
    chain = relink_live(client, dst["id"]) + relink_live(client, src["id"])
    return {"moved": [w["title"] for w in moving], "from": src["title"], "to": dst["title"], "realm": realm,
            "chain": chain}
