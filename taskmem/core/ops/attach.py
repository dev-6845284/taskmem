"""session_attach with the TASK LOCK rules (see claim.py for the fields).

A node may attach a task when no other node holds a valid claim on it (a holder whose lease expired is
detached, from any host), when every holder is in its own lineage and it passes shared=true (a sub-agent
working on its parent's task), with the reservation's one-time ticket, or with force=true (a deliberate
takeover, logged in both node notes and in the task). A new claim raises the task's claim generation; a
lineage share keeps it.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .. import links
from ..clock import iso_z, utc_now
from ..errors import TmError
from ..notes import Note
from ..store import Store
from . import claim as cl
from .realm_hint import task_realm, with_write_realm
from .session import _append, _log_line, _save, _task_index, detach_meta, find_node, iter_nodes, node_summary


def yield_claim(store: Store, holder: Note, now: datetime, by: str, why: str) -> str:
    """Detach `holder` from its task and mark the claim lost (its later writes with node= are refused)."""
    n = find_node(store, holder.basename)
    task_id = n.meta.get("task_id")
    m, body = detach_meta(n, now, f"({why} by {by})")
    m["claim_lost"] = {"task_id": task_id, "by": by, "at": iso_z(now), "why": why}
    _save(store, n, m, body)
    return n.basename


def _ticket_ok(resv: dict | None, ticket: str) -> bool:
    return bool(resv) and resv.get("ticket") == cl.ticket_hash(ticket)


def _decide(by_bn: dict, me: str, valid: list[Note], resv: dict | None, task_id: str,
            shared: bool, force: bool, ticket: str | None) -> str:
    """fresh | share | force | ticket, or E_CONFLICT."""
    names = [h.basename for h in valid]
    if ticket and not force:
        if not _ticket_ok(resv, ticket):
            raise TmError("E_CONFLICT", f"ticket for task {task_id} is not valid (wrong, used or expired)")
        if valid:
            raise TmError("E_CONFLICT", f"task {task_id} is held by {', '.join(names)}", holders=names)
        return "ticket"
    if resv and not force:
        raise TmError("E_CONFLICT", f"task {task_id} is reserved for {resv.get('by') or 'a handoff'} until "
                                    f"{resv.get('until')}; attach with its ticket, or force=true to take it",
                      reservation={"by": resv.get("by"), "until": resv.get("until")})
    if not valid:
        return "force" if force and resv else "fresh"
    if force:
        return "force"
    if shared and all(cl.related(by_bn, me, h.basename) for h in valid):
        return "share"
    why = ("shared=true is only for the holder's own lineage (a sub-agent of the holding session)" if shared
           else "pass shared=true if you are its sub-agent, or force=true to take it over")
    raise TmError("E_CONFLICT", f"task {task_id} is held by {', '.join(names)}; {why}", holders=names)


def _log_force(store: Store, task_id: str, me: str, taken: list[str], resv: dict | None, now: datetime):
    from .task_update import task_update
    what = ", ".join(taken) if taken else ""
    if resv:
        what = (what + "; " if what else "") + f"reservation for {resv.get('by') or 'a handoff'}"
    try:
        task_update(store, cl.task_store(store), task_id, now=now,
                    progress_md=f"force attach: {me} took the claim from {what or 'nobody'}")
    except TmError:      # a task note the store cannot write (hand-made, invalid): the node logs suffice
        pass


def _claim_task(store: Store, item, mode: str, me: str, resv_raw, now: datetime) -> int | None:
    """The claim generation the node holds; None when the task note cannot record one (an invalid,
    hand-made note): the node then holds the claim the pre-1.3 way, without a generation."""
    claim = cl.task_claim(item.meta)
    if mode == "share":
        return claim["gen"] if cl.CLAIM_KEY in item.meta else None
    gen = claim["gen"] + 1
    updates = {cl.CLAIM_KEY: {"gen": gen, "node": me, "at": iso_z(now)}}
    if resv_raw is not None:
        updates[cl.RESERVE_KEY] = None          # used, overridden or expired: gone with the new claim
    try:
        cl.task_store(store).set_claim_keys(item.id, updates)
    except TmError as exc:
        if exc.code != "E_SCHEMA":
            raise
        return None
    return gen


def _current(note: Note, item, nodes: list[Note], now: datetime) -> bool:
    """The node already holds this task with a current claim (a re-attach only renews the lease)."""
    m = note.meta
    gen = cl.task_claim(item.meta)["gen"]
    if isinstance(m.get("claim_gen"), int) and m["claim_gen"] != gen:
        return False
    by_bn = {n.basename: n for n in nodes}
    valid, _ = cl.holders(nodes, item.id, now, exclude=note.basename)
    others = [h for h in valid if not cl.related(by_bn, note.basename, h.basename)]
    return not any(cl.precedence(h.meta) < cl.precedence(m) for h in others)


def _attach_locked(store: Store, node: str, item, shared: bool, force: bool, ticket: str | None,
                   now: datetime) -> Note:
    note = find_node(store, node)
    if note.meta.get("state") != "live":
        raise TmError("E_STATE", f"{note.basename} is {note.meta.get('state')}; only live nodes hold a task")
    nodes = list(iter_nodes(store))
    if note.meta.get("task_id") == item.id and not ticket and not force and _current(note, item, nodes, now):
        cl.renew(store, note, cl.LEASE_IDLE_MIN, now)
        return find_node(store, node)
    by_bn = {n.basename: n for n in nodes}
    valid, expired = cl.holders(nodes, item.id, now, exclude=note.basename)
    resv = cl.reservation(item.meta, now)
    mode = _decide(by_bn, note.basename, valid, resv, item.id, shared, force, ticket)
    taken = [yield_claim(store, h, now, note.basename, "force attach") for h in (valid if mode == "force" else [])]
    freed = [yield_claim(store, h, now, note.basename, "lease expired") for h in expired]
    gen = _claim_task(store, item, mode, note.basename, item.meta.get(cl.RESERVE_KEY), now)
    if mode == "force":
        _log_force(store, item.id, note.basename, taken, resv, now)
    return _write_node(store, note.basename, item, mode, gen, taken + freed, now)


def _write_node(store: Store, bn: str, item, mode: str, gen: int | None, displaced: list[str], now: datetime) -> Note:
    note = find_node(store, bn)
    m, body = dict(note.meta), note.body
    if m.get("task_id") and m.get("task_id") != item.id:
        body = _append(body, _log_line(now, f"detach {m['task_id']} (switch)"))
    m.pop("claim_lost", None)
    m.pop("claim_gen", None)
    m.update(task=links.render(item.basename), task_id=item.id, claimed_at=iso_z(now),
             lease_until=iso_z(now + timedelta(minutes=cl.LEASE_IDLE_MIN)), heartbeat=iso_z(now))
    if gen is not None:
        m["claim_gen"] = gen
    extra = {"share": " shared", "ticket": " ticket", "force": " force"}.get(mode, "")
    if displaced:
        extra += f" (took the claim from {', '.join(displaced)})"
    body = _append(body, _log_line(now, f'attach {item.id} "{item.title}"{extra}'))
    return _save(store, note, m, body)


def session_attach(store: Store, node: str, task_id: str, shared: bool = False, force: bool = False,
                   ticket: str | None = None, now: datetime | None = None) -> dict:
    """Attach a node to a task (module docstring). The result adds `write_realm` (the realm of the task's
    core, else the node's realm) and, when that differs from the node's realm, a `hint` line."""
    now = utc_now(now)
    idx = _task_index(store)
    item = idx.task_by_id.get(task_id)
    if item is None or item.kind != "task":
        raise TmError("E_NOT_FOUND", f"dotpm task {task_id!r} not found in the vault")
    if item.archived or item.status in idx.complete_statuses:
        raise TmError("E_STATE", f"task {task_id} is finished ({'archived' if item.archived else item.status})")
    t_realm = task_realm(store, idx, item)
    with store.lock():
        item = cl.task_item(store, task_id) or item         # re-read under the lock: claim keys may have moved
        note = _attach_locked(store, node, item, shared, force, ticket, now)
        return with_write_realm(node_summary(note, store), t_realm)
