"""Session sweep (Design.md §7): clean up this host's session nodes.

live with heartbeat and transcript both older than stale_after → stale (detached, ended=now);
live sub whose parent is missing or not live → ended;
ended/stale whose `ended` is older than grace → note deleted.
A transcript's time is its newest entry `timestamp`, not its mtime: a Claude Code session left open and
idle gets its transcript mtime bumped with no new entries, which kept it live for hours. Only a transcript
with no timestamped entry in its tail (another client's format) falls back to its mtime.
Hooks call `maybe_sweep`, which runs the sweep at most once per SWEEP_EVERY_S on each host.
`stale_findings` reports the same cases (any host) as validator warnings, without changing anything.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import links
from ..clock import parse_dt, utc_now
from ..ids import slugify
from ..notes import Note
from ..schema import Finding
from ..store import Store
from ..vault import VaultIndex
from .session import end_node, iter_nodes, this_host

STALE_AFTER_MIN = 120
GRACE_MIN = 10
SWEEP_EVERY_S = 600
TAIL_START = 64 * 1024        # first tail read of a transcript; doubled while no entry parses
TAIL_MAX = 4 * 1024 * 1024    # past this, give up on entries and use the mtime


def _mtime(path: str | None) -> datetime | None:
    if not path:
        return None
    try:
        return datetime.fromtimestamp(Path(path).stat().st_mtime, timezone.utc)
    except OSError:
        return None


def _tail_entry_time(f, size: int) -> datetime | None:
    """Newest `timestamp` among the whole JSON lines in the file's tail; None when none parses."""
    window = TAIL_START
    while True:
        start = max(0, size - window)
        f.seek(start)
        lines = f.read(size - start).splitlines()
        if start:
            lines = lines[1:]                   # the first line may be cut off
        times = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            ts = entry.get("timestamp") if isinstance(entry, dict) else None
            if isinstance(ts, str) and (t := parse_dt(ts)):
                times.append(t)
        if times:
            return max(times)
        if not start or window >= TAIL_MAX:
            return None
        window *= 2


def _transcript_time(path: str | None) -> datetime | None:
    """When the transcript last got an entry: its newest entry `timestamp`, else its mtime."""
    if not path:
        return None
    try:
        with Path(path).open("rb") as f:
            size = f.seek(0, 2)
            entry = _tail_entry_time(f, size)
    except OSError:
        return None
    return entry or _mtime(path)


def _last_sign_of_life(note: Note) -> datetime | None:
    m = note.meta
    times = [parse_dt(m.get("heartbeat")), _transcript_time(m.get("transcript"))]
    return max((t for t in times if t), default=None)


def _stale_pass(store: Store, mine: list[Note], cut: datetime, now: datetime, report: dict):
    """1. live → stale (and their children ended)."""
    for n in mine:
        if n.meta.get("state") != "live":
            continue
        life = _last_sign_of_life(n)
        if life is None or life < cut:
            report["staled"].append(n.basename)
            if not report["dry_run"]:
                report["ended"] += [b for b in end_node(store, n, now, "no heartbeat", state="stale")
                                    if b != n.basename]


def _orphan_pass(store: Store, nodes: list[Note], host: str, now: datetime, report: dict):
    """2. live sub whose parent is gone or not live → ended."""
    by_bn = {n.basename: n for n in nodes}
    for n in nodes:
        m = n.meta
        if m.get("kind") != "sub" or m.get("host") != host or m.get("state") != "live":
            continue
        if n.basename in report["staled"]:
            continue
        parent = by_bn.get(links.target(m.get("parent")) or "")
        if parent is None or parent.meta.get("state") != "live":
            report["ended"].append(n.basename)
            if not report["dry_run"]:
                end_node(store, n, now, "parent not live")


def _delete_pass(store: Store, nodes: list[Note], host: str, cut: datetime, report: dict):
    """3. ended/stale nodes past the grace period → deleted."""
    for n in nodes:
        if n.meta.get("host") != host or n.meta.get("state") not in ("ended", "stale"):
            continue
        ended = parse_dt(n.meta.get("ended"))
        if ended and ended < cut:
            report["deleted"].append(n.basename)
            if not report["dry_run"]:
                store.delete(n.path, expected_rev=n.meta.get("rev"))


def session_sweep(store: Store, stale_after_min: int = STALE_AFTER_MIN, grace_min: int = GRACE_MIN,
                  dry_run: bool = False, host: str | None = None, now: datetime | None = None) -> dict:
    """Own-host nodes only (§7); see the module docstring. dry_run only reports."""
    now, host = utc_now(now), host or this_host()
    report = {"host": host, "dry_run": dry_run, "staled": [], "ended": [], "deleted": [], "other_host": 0}
    with store.lock():
        nodes = list(iter_nodes(store))
        mine = [n for n in nodes if n.meta.get("host") == host]
        report["other_host"] = len(nodes) - len(mine)
        _stale_pass(store, mine, now - timedelta(minutes=stale_after_min), now, report)
        # each pass sees the previous pass's writes (a dry run re-uses the first read)
        _orphan_pass(store, nodes if dry_run else list(iter_nodes(store)), host, now, report)
        _delete_pass(store, nodes if dry_run else list(iter_nodes(store)), host,
                     now - timedelta(minutes=grace_min), report)
    report["ended"] = sorted(set(report["ended"]))
    return report


def sweep_stamp(store: Store, host: str) -> Path:
    """One throttle stamp per host (.tm/last_sweep.<host slug>): a host sweeps only its own nodes, so
    one host's sweep must not hold back another's. The older shared `last_sweep` file is left alone."""
    return store.state_dir / f"last_sweep.{slugify(host)}"


def maybe_sweep(store: Store, every_s: int = SWEEP_EVERY_S, now: datetime | None = None, **kw) -> dict | None:
    """Sweep at most once per `every_s` per host (see sweep_stamp). None when throttled."""
    now = utc_now(now)
    kw["host"] = kw.get("host") or this_host()
    stamp = sweep_stamp(store, kw["host"])
    last = _mtime(str(stamp))
    if last and (now - last).total_seconds() < every_s:
        return None
    report = session_sweep(store, now=now, **kw)
    store.state_dir.mkdir(parents=True, exist_ok=True)
    stamp.touch()
    return report


def stale_findings(idx: VaultIndex, now: datetime | None = None, stale_after_min: int = STALE_AFTER_MIN,
                   grace_min: int = GRACE_MIN) -> list[Finding]:
    """W_STALE warnings: live nodes with no sign of life, ended/stale nodes past the grace period."""
    now = utc_now(now)
    stale_cut, grace_cut = now - timedelta(minutes=stale_after_min), now - timedelta(minutes=grace_min)
    out = []
    for n in idx.tm.values():
        m = n.meta
        if m.get("kind") not in ("session", "sub"):
            continue
        fix = f"`tm doctor --fix` on host {m.get('host')} cleans it up"
        if m.get("state") == "live":
            life = _last_sign_of_life(n)
            if life is None or life < stale_cut:
                out.append(Finding("sweep", "W_STALE", "warning", idx.rel(n.path),
                                   f"live, but no heartbeat since {m.get('heartbeat')}; {fix}"))
        elif (ended := parse_dt(m.get("ended"))) and ended < grace_cut:
            out.append(Finding("sweep", "W_STALE", "warning", idx.rel(n.path),
                               f"{m.get('state')} since {m.get('ended')}, past the {grace_min} min grace; {fix}"))
    return out
