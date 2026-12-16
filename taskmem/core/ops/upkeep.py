"""Upkeep triggers (Design.md §5), read-only: memory branches/trunks due for memory_summarize
(summarize.archive_plan) and closed waves due for wave_archive.

A wave is due when it is an open wave of a task core that a realm lists in `task_cores`, has tasks, every
task is finished, the last one finished ≥ 7 days ago (wave.CLOSED_DAYS), and every older wave is archived or
due too (waves archive in number order, chain.py).
"""
from __future__ import annotations

from datetime import datetime

from ..clock import local_days_ago, utc_now
from ..errors import TmError
from ..store import Store
from . import wave as wv
from .chain import api_waves
from .realm import core_listings
from .summarize import archive_plan
from .task_records import basename


def realm_cores(store: Store, realm: str | None = None) -> list[tuple[str, str]]:
    """(realm, task core basename) for every task core a realm note or memory trunk lists (B19)."""
    return [(r, c) for r, c, _ in core_listings(store, realm)]


def wave_archive_plan(store: Store, client, realm: str | None = None, now: datetime | None = None) -> list[dict]:
    pairs = realm_cores(store, realm)
    if not pairs:
        return []
    cut = local_days_ago(utc_now(now), wv.CLOSED_DAYS)
    projects = client.list_projects(include_archived=False) or []
    by_base = {basename(p): p for p in projects}
    out = []
    for r, core in pairs:
        cp = by_base.get(core)
        for _, _, w in api_waves(projects, cp["id"]) if cp else ():
            if w.get("archived"):
                continue
            tasks = wv.wave_tasks(client, w)
            open_, last = wv.closed_status(client, tasks) if tasks else ([None], "")
            if open_ or last > cut:
                break      # waves archive in number order: a later wave waits for this one (chain.py)
            out.append({"wave": basename(w), "wave_id": w["id"], "realm": r, "core": core,
                        "tasks": len(tasks), "last_completed": last})
    return out


def upkeep_plan(store: Store, client, realm: str | None = None, now: datetime | None = None) -> dict:
    """Both triggers; a dotpm failure only empties the wave part (reported in `waves_error`)."""
    out = {"memory": archive_plan(store, realm, now=now), "waves": []}
    try:
        out["waves"] = wave_archive_plan(store, client, realm, now)
    except TmError as exc:
        out["waves_error"] = f"{exc.code}: {exc.message}"
    return out
