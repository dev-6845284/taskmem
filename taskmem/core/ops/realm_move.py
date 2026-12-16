"""Moves between realms (REALM MOVE): a task core's listing, and a memory fact.

Realms stay isolated: nothing is shared, the item changes owner. Both moves are explicit operator actions,
used when a project was filed under the wrong realm.

- `core_move_realm`: a core no realm lists yet gets its first listing; otherwise it is dropped from every note
  that lists it (realm notes and trunks of any realm) and listed by the target realm's note, created if missing.
  Waves, tasks and summaries are dotpm notes and follow the core; per-realm caches (upkeep, cluster advice) read
  the listing, so they follow too.
- `memory_move_realm`: the fact is copied into an active branch of the target realm (new id, same title,
  type, tags and body plus a "moved from" line) and the old fact becomes `superseded` by the copy, the
  normal state of a replaced fact. History stays readable in the old realm and the two notes link each
  other (`supersedes` / `superseded_by`) as the one touching point the move leaves.
"""
from __future__ import annotations

import glob

from .. import links, notes
from ..errors import TmError
from ..store import Store
from .memory import find_memory, memory_add, refresh_active_leaves, summary
from .realm import REALM_RE, _drop, _set_cores, core_listings, ensure_realm, find_realm, link_core_to_realm


def core_move_realm(store: Store, core_basename: str, realm: str) -> dict:
    """List the task core under `realm` only. Idempotent: a core already listed there alone is unchanged."""
    if not REALM_RE.match(realm or ""):
        raise TmError("E_SCHEMA", f"bad realm {realm!r}")
    with store.lock():
        before = [(r, p.stem) for r, c, p in core_listings(store) if c == core_basename]
        if not before and not any(store.vault.glob(f"Projects/**/{glob.escape(core_basename)}.md")):
            raise TmError("E_NOT_FOUND", f"no dotpm project note {core_basename!r} and no realm lists it")
        if before and [r for r, _ in before] == [realm] and before[0][1] == find_realm(store, realm).stem:
            return {"core": core_basename, "realm": realm, "from": before, "changed": False}
        ensure_realm(store, realm)
        for r, c, p in core_listings(store):
            if c == core_basename and r != realm:
                _set_cores(store, p, _drop(core_basename))
        link_core_to_realm(store, realm, core_basename)
        return {"core": core_basename, "realm": realm, "from": before, "changed": True}


def memory_move_realm(store: Store, ref: str, realm: str, branch: str) -> dict:
    """Copy an active fact into `branch` of `realm` and supersede the old one by the copy."""
    with store.lock():
        old = find_memory(store, ref, kinds=("fact",))
        src = old.meta.get("realm")
        if old.meta.get("state") != "active":
            raise TmError("E_STATE", f"{old.basename} is {old.meta.get('state')}; only an active fact moves")
        if src == realm:
            raise TmError("E_STATE", f"{old.basename} is already in realm {realm}; use memory_move for branches")
        dest = find_memory(store, branch, kinds=("branch",))
        if dest.meta.get("realm") != realm:
            raise TmError("E_INVARIANT", f"branch {dest.basename} is in realm {dest.meta.get('realm')}, not {realm}")
        body = old.body.rstrip("\n") + f"\n\n_Moved from realm {src} (`{old.basename}`)._\n"
        new = memory_add(store, realm, old.meta["title"], body, old.meta.get("type") or "project",
                         branch=dest.basename, source=old.meta.get("source") or "manual",
                         tags=old.meta.get("tags") or None)
        fresh_new = notes.read(store.vault / new["path"])
        store.write(fresh_new.path, {**fresh_new.meta, "supersedes": links.render(old.basename)}, fresh_new.body,
                    expected_rev=fresh_new.meta["rev"])
        fresh_old = notes.read(old.path)
        store.write(old.path, {**fresh_old.meta, "state": "superseded", "superseded_by": links.render(new["node"])},
                    fresh_old.body, expected_rev=fresh_old.meta["rev"])
        try:
            refresh_active_leaves(store, find_memory(store, old.meta["up"], kinds=("branch",)))
        except TmError:
            pass
        moved = find_memory(store, new["node"], kinds=("fact",))
        return summary(moved, store, moved_from=old.basename, from_realm=src, warnings=new.get("warnings", []))
