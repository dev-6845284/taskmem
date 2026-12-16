"""Handoff tickets, hand release and double-claim findings (TASK LOCK; fields in claim.py).

`task_reserve` holds a free task for an agent that is about to start (e.g. one Orca launches): it returns a
one-time ticket and writes only its sha256 to the task note with a short expiry. The agent converts it with
session_attach(…, ticket=…); until then, or until it expires, every other attach gets E_CONFLICT naming the
reservation. `task_release` frees a task by hand: it detaches every node holding it (their later writes with
node= are refused) and drops a reservation.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta

from ..clock import iso_z, utc_now
from ..errors import TmError
from ..schema import Finding
from ..store import Store
from ..vault import VaultIndex
from . import claim as cl
from .attach import yield_claim
from .session import _task_index, iter_nodes

RESERVE_TTL_MIN = 10
RESERVE_MAX_MIN = 24 * 60
_TTL_RE = re.compile(r"^\s*(\d+)\s*([smh]?)\s*$")


def parse_ttl(value) -> int:
    """Minutes from `10m`, `2h`, `90s` (rounded up) or a bare number of minutes; E_SCHEMA otherwise."""
    if isinstance(value, int) and not isinstance(value, bool):
        n, unit = value, "m"
    else:
        m = _TTL_RE.match(str(value or ""))
        if not m:
            raise TmError("E_SCHEMA", f"ttl {value!r}: give minutes, or a number with s, m or h (10m, 2h)")
        n, unit = int(m.group(1)), m.group(2) or "m"
    minutes = {"s": -(-n // 60), "m": n, "h": n * 60}[unit]
    if not 1 <= minutes <= RESERVE_MAX_MIN:
        raise TmError("E_SCHEMA", f"ttl must be 1 minute to {RESERVE_MAX_MIN // 60} hours")
    return minutes


def _open_task(store: Store, task_id: str):
    idx = _task_index(store)
    item = idx.task_by_id.get(task_id)
    if item is None or item.kind != "task":
        raise TmError("E_NOT_FOUND", f"task {task_id!r} not found in the vault")
    if item.archived or item.status in idx.complete_statuses:
        raise TmError("E_STATE", f"task {task_id} is finished ({'archived' if item.archived else item.status})")
    return item


def task_reserve(store: Store, task_id: str, ttl="10m", by: str | None = None, now: datetime | None = None) -> dict:
    """Reserve a free task; returns {task_id, ticket, until, by}. E_CONFLICT when held or already reserved."""
    now, minutes = utc_now(now), parse_ttl(ttl)
    with store.lock():
        item = _open_task(store, task_id)
        valid, _ = cl.holders(list(iter_nodes(store)), task_id, now)
        if valid:
            names = [h.basename for h in valid]
            raise TmError("E_CONFLICT", f"task {task_id} is held by {', '.join(names)}; release it first",
                          holders=names)
        resv = cl.reservation(item.meta, now)
        if resv:
            raise TmError("E_CONFLICT", f"task {task_id} is already reserved for {resv.get('by') or 'a handoff'} "
                                        f"until {resv.get('until')}",
                          reservation={"by": resv.get("by"), "until": resv.get("until")})
        ticket = secrets.token_hex(18)  # hex: never starts with "-", which argparse would read as an option
        until = iso_z(now + timedelta(minutes=minutes))
        record = {"ticket": cl.ticket_hash(ticket), "until": until, "by": (by or "").strip() or None}
        cl.task_store(store).set_claim_keys(task_id, {cl.RESERVE_KEY: record})
    return {"task_id": task_id, "ticket": ticket, "until": until, "by": record["by"],
            "attach": f'session_attach(node=…, task_id="{task_id}", ticket="{ticket}")'}


def task_release(store: Store, task_id: str, node: str | None = None, reason: str = "",
                 now: datetime | None = None) -> dict:
    """Free a task by hand: detach its holders (only `node` when given) and drop its reservation."""
    now = utc_now(now)
    why = "released by hand" + (f": {reason.strip()}" if reason and reason.strip() else "")
    with store.lock():
        idx = _task_index(store)
        item = idx.task_by_id.get(task_id)
        if item is None or item.kind != "task":
            raise TmError("E_NOT_FOUND", f"task {task_id!r} not found in the vault")
        held = [n for n in iter_nodes(store) if n.meta.get("task_id") == task_id and n.meta.get("state") == "live"]
        if node:
            held = [n for n in held if node in (n.basename, n.meta.get("id"))]
        released = [yield_claim(store, n, now, "release", why) for n in held]
        updates = {}
        if node is None and item.meta.get(cl.RESERVE_KEY) is not None:
            updates[cl.RESERVE_KEY] = None
        claim = cl.task_claim(item.meta)
        if node is None and claim.get("node"):
            updates[cl.CLAIM_KEY] = {"gen": claim["gen"], "node": None, "at": iso_z(now)}
        if updates:
            cl.task_store(store).set_claim_keys(task_id, updates)
    return {"task_id": task_id, "released": released, "reservation_cleared": cl.RESERVE_KEY in updates}


def _lineage_groups(nodes: list, by_bn: dict) -> list[list]:
    groups: list[list] = []
    for n in nodes:
        home = next((g for g in groups if any(cl.related(by_bn, n.basename, x.basename) for x in g)), None)
        if home is None:
            groups.append([n])
        else:
            home.append(n)
    return groups


def double_claim_findings(idx: VaultIndex, now: datetime | None = None) -> list[Finding]:
    """W_DOUBLE_CLAIM: two lineages hold valid claims on one task (e.g. a vault sync race). The claim with the
    higher generation, then the earlier claim, stands; the others yield (their node= writes are refused)."""
    now = utc_now(now)
    nodes = [n for n in idx.tm.values() if n.meta.get("kind") in ("session", "sub")]
    by_bn = {n.basename: n for n in nodes}
    by_task: dict[str, list] = {}
    for n in nodes:
        if n.meta.get("task_id") and cl.lease_valid(n.meta, now):
            by_task.setdefault(n.meta["task_id"], []).append(n)
    out = []
    for task_id, held in sorted(by_task.items()):
        groups = _lineage_groups(held, by_bn)
        if len(groups) < 2:
            continue
        first = cl.winner([cl.winner(g) for g in groups])
        for g in groups:
            if first in g:
                continue
            for n in g:
                out.append(Finding("claims", "W_DOUBLE_CLAIM", "warning", idx.rel(n.path),
                                   f"task {task_id} is also held by {first.basename} (another lineage, claimed "
                                   "first): this later claim yields; detach it, or release the task and re-attach"))
    return out
