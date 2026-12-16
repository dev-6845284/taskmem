"""Task claims (TASK LOCK): leases, lineage, claim generations and the fencing check.

A claim is a live node's `task_id`. Since contract 1.3 it also carries, on the node note (all optional; a node
without them behaves as before 1.3: it holds the task while it is live):
- `lease_until` (UTC): the claim is valid until then. Attach sets LEASE_IDLE_MIN; the PreToolUse hook extends it
  to LEASE_TOOL_MIN while a tool runs; the Stop hook (end of a turn) sets it back to LEASE_IDLE_MIN; MCP calls
  with `node` extend it to at least LEASE_IDLE_MIN. An expired lease frees the task for any node from any host,
  without waiting for the owner host's sweep (the 120-min sweep still ends silent nodes).
- `claim_gen`: the task's claim generation this node holds; `claimed_at`: when it claimed.
- `claim_lost`: {task_id, by, at, why} once another node took the claim (expired lease, force, release): later
  writes from this node with `node=` are refused until it attaches again.

On the task note TaskMem keeps `tm-claim` {gen, node, at} (the generation, raised by every new claim, kept by a
lineage share) and `tm-reserve` {ticket (sha256), until, by} while a handoff ticket reserves the task.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from .. import links
from ..clock import iso_z, parse_dt, utc_now
from ..errors import TmError
from ..notes import Note
from ..store import Store
from ..taskstore import TaskStore, shared

LEASE_IDLE_MIN = 30
LEASE_TOOL_MIN = 120
RENEW_SLACK_MIN = 10       # an extend writes only when it gains more than this
SET_SLACK_MIN = 2          # a set (shorten) writes only when it moves the lease by more than this
TOOL_SKIP_MIN = 90         # the PreToolUse hook neither locks nor writes while the lease ends further ahead
CLAIM_KEY = "tm-claim"
RESERVE_KEY = "tm-reserve"
CLAIM_FIELDS = ("lease_until", "claim_gen", "claimed_at")
REATTACH = "re-attach with session_attach (shared=true only under the holder's own lineage, force=true to take over)"


def task_store(store: Store) -> TaskStore:
    """The task store sharing `store`'s lock (the process's shared one when it owns this Store)."""
    ts = shared(store.vault)
    return ts if ts.store is store else TaskStore(store)


def task_item(store: Store, task_id: str):
    """The task's note from the task store's warm index (re-stats changed notes), None when unknown."""
    ts = task_store(store)
    ts.idx.refresh()
    item = ts.idx.by_id.get(task_id)
    return item if item is not None and item.kind == "task" else None


def ticket_hash(ticket: str) -> str:
    return hashlib.sha256(ticket.encode("utf-8")).hexdigest()


# ---- reading claims -------------------------------------------------------------------
def lease_end(m: dict) -> datetime | None:
    return parse_dt(m.get("lease_until")) if m.get("lease_until") else None


def lease_valid(m: dict, now: datetime) -> bool:
    """A live node's claim counts while its lease runs; a node without a lease (pre-1.3) while it is live."""
    if m.get("state") != "live":
        return False
    end = lease_end(m)
    return end is None or end >= now


def ancestors(by_bn: dict[str, Note], bn: str) -> list[str]:
    """The parent chain of a node (sub → its session), nearest first."""
    out, cur = [], by_bn.get(bn)
    while cur is not None and cur.meta.get("kind") == "sub":
        parent = links.target(cur.meta.get("parent")) or ""
        if not parent or parent in out or parent == bn:
            break
        out.append(parent)
        cur = by_bn.get(parent)
    return out


def related(by_bn: dict[str, Note], a: str, b: str) -> bool:
    """Same lineage: one node is the other's ancestor (a sub-agent and the session that started it)."""
    return a == b or a in ancestors(by_bn, b) or b in ancestors(by_bn, a)


def holders(nodes: list[Note], task_id: str, now: datetime, exclude: str | None = None
            ) -> tuple[list[Note], list[Note]]:
    """(valid, expired) live nodes holding task_id, `exclude` left out."""
    valid, expired = [], []
    for n in nodes:
        if n.basename == exclude or n.meta.get("task_id") != task_id or n.meta.get("state") != "live":
            continue
        (valid if lease_valid(n.meta, now) else expired).append(n)
    return valid, expired


def task_claim(meta: dict) -> dict:
    raw = meta.get(CLAIM_KEY)
    claim = dict(raw) if isinstance(raw, dict) else {}
    claim["gen"] = claim.get("gen") if isinstance(claim.get("gen"), int) else 0
    return claim


def reservation(meta: dict, now: datetime) -> dict | None:
    """The task's reservation while it runs; None when there is none or it expired."""
    raw = meta.get(RESERVE_KEY)
    if not isinstance(raw, dict):
        return None
    until = parse_dt(raw.get("until")) if raw.get("until") else None
    return raw if until and until >= now else None


def precedence(m: dict) -> tuple:
    """Lower wins a double claim: the higher generation, then the earlier claim."""
    gen = m.get("claim_gen") if isinstance(m.get("claim_gen"), int) else 0
    return (-gen, str(m.get("claimed_at") or m.get("started") or ""))


def winner(group: list[Note]) -> Note:
    return min(group, key=lambda n: precedence(n.meta))


# ---- writing claims ----------------------------------------------------------------------
def clear_claim(m: dict) -> None:
    for key in CLAIM_FIELDS:
        m.pop(key, None)


def tool_renewal_due(m: dict, now: datetime) -> bool:
    """PreToolUse: renew only a holding live node whose lease (if any) ends within TOOL_SKIP_MIN. Read
    without the lock; `renew` checks again under it. Keeps most tool calls free of vault writes."""
    if not m.get("task_id") or m.get("state") != "live":
        return False
    end = lease_end(m)
    return end is None or (end - now).total_seconds() / 60 <= TOOL_SKIP_MIN


def lease_target(m: dict, now: datetime, minutes: int, shorten: bool) -> str | None:
    """The new `lease_until` for a renewal, or None when no write is due (see the slack constants)."""
    if not m.get("task_id") or m.get("state") != "live":
        return None
    target, cur = now + timedelta(minutes=minutes), lease_end(m)
    if cur is None:
        return iso_z(target)
    gain = (target - cur).total_seconds() / 60
    if gain > RENEW_SLACK_MIN or (shorten and -gain > SET_SLACK_MIN):
        return iso_z(target)
    return None


def renew(store: Store, note: Note, minutes: int, now: datetime | None = None, shorten: bool = False) -> bool:
    """Renew a holding node's lease (extend; `shorten` also brings a longer lease back). True when written.
    The write also stamps `heartbeat` (the node's last activity)."""
    now = utc_now(now)
    with store.lock():
        from .session import _save, find_node
        n = find_node(store, note.basename)
        target = lease_target(n.meta, now, minutes, shorten)
        if target is None:
            return False
        m = dict(n.meta)
        m.update(lease_until=target, heartbeat=iso_z(now))
        _save(store, n, m, n.body)
        return True


# ---- fencing ------------------------------------------------------------------------------
def _refuse(msg: str, **data):
    raise TmError("E_CONFLICT", f"{msg}; {REATTACH}", hint="re-attach", **data)


def _check_lost(m: dict, task_id: str | None):
    lost = m.get("claim_lost")
    if isinstance(lost, dict) and (task_id is None or lost.get("task_id") == task_id) \
            and m.get("task_id") != lost.get("task_id"):
        _refuse(f"this node's claim on task {lost.get('task_id')} was taken ({lost.get('why')}) by "
                f"{lost.get('by')} at {lost.get('at')}", claim_lost=lost)


def _check_held(store: Store, n: Note, task_id: str, now: datetime):
    from .session import iter_nodes
    nodes = list(iter_nodes(store))
    by_bn = {x.basename: x for x in nodes}
    valid, _ = holders(nodes, task_id, now, exclude=n.basename)
    others = [h for h in valid if not related(by_bn, n.basename, h.basename)]
    m = n.meta
    if m.get("task_id") != task_id:
        if others:
            _refuse(f"task {task_id} is held by {', '.join(h.basename for h in others)}",
                    holders=[h.basename for h in others])
        return
    item = task_item(store, task_id)
    gen = task_claim(item.meta)["gen"] if item is not None else 0
    mine = m.get("claim_gen") if isinstance(m.get("claim_gen"), int) else gen
    if mine != gen:
        _refuse(f"this node's claim on task {task_id} is outdated (generation {mine}, current {gen})",
                claim_gen=mine, current_gen=gen)
    ahead = [h for h in others if precedence(h.meta) < precedence(m)]
    if ahead:
        _refuse(f"task {task_id} is also held by {ahead[0].basename}, whose claim came first (double claim): "
                "the later claim yields", holders=[h.basename for h in ahead])


def fence(store: Store, node: str | None, task_id: str | None = None, now: datetime | None = None) -> Note | None:
    """Refuse (E_CONFLICT) a write tied to a task from a node whose claim is no longer current.

    No `node` (the user's own CLI edits, pre-1.3 clients): allowed. With `node`: refused when its claim on the
    task (or, for a memory write without task_id, on its current task) was taken, is outdated, yields in a
    double claim, or when another lineage holds the task. Passing writes renew the node's lease."""
    if not node:
        return None
    now = utc_now(now)
    from .session import find_node
    n = find_node(store, node)
    m = n.meta
    if m.get("state") != "live":
        _refuse(f"{n.basename} is {m.get('state')}; only a live node holds a claim")
    _check_lost(m, task_id)
    target = task_id or m.get("task_id")
    if target:
        _check_held(store, n, target, now)
    renew(store, n, LEASE_IDLE_MIN, now)
    return n
