"""wave_list (B18): a task core's waves in order, with the newest wave and the pivot, in one dotpm call.

Agents do not walk the graph: the wave chain (chain.py) is for people looking at Obsidian. This gives the
same picture as data — no title parsing, no extra graph edge to the newest wave (a link from the core to
it would close a loop with the chain).

  newest       the highest-numbered wave (same-kind follow-ups go there; a new kind of work, or a crowded or
               finished wave, gets wave_open, which opens the next one after it)
  crowded      per wave: its tasks, subtasks included, are at or past wave_fit.ADVISE_TOTAL
  newest_open  the highest-numbered wave that is not archived
  pivot        the wave whose dotpm parent is the core (the first open wave, else the newest)

  kinds        {kind of work: waves} of the core (wave_groups)
  work_kind    per wave: its kind of work; group: the group it is shown in (null when the core's waves are
               not grouped)

Task counts come from dotpm's own taskCount/doneCount (every task of the wave, subtasks included).
"""
from __future__ import annotations

from ..errors import TmError
from ..store import Store
from .chain import api_waves
from .task_records import basename
from .upkeep import realm_cores
from .wave_fit import ADVISE_TOTAL
from .wave_groups import group_waves, kind_counts, stored_kind


def _wave_row(w: dict, n: int, by_id: dict) -> dict:
    parent = by_id.get(w.get("parentId")) or {}
    return {"n": n, "wave": w["title"], "wave_id": w["id"], "archived": bool(w.get("archived")),
            "tasks": w.get("taskCount"), "done": w.get("doneCount"),
            "crowded": (w.get("taskCount") or 0) >= ADVISE_TOTAL, "parent": parent.get("title"),
            "work_kind": stored_kind(w.get("work_kind"))}


def _ref(row: dict | None) -> dict | None:
    return {"wave": row["wave"], "wave_id": row["wave_id"]} if row else None


def core_waves(projects: list[dict], core: dict, realm: str | None) -> dict:
    by_id = {p["id"]: p for p in projects}
    rows = [_wave_row(w, n, by_id) for n, _, w in api_waves(projects, core["id"])]
    groups = group_waves([(r["wave_id"], r["work_kind"]) for r in rows])
    for r in rows:
        r["group"] = groups.get(r["wave_id"])
    open_ = [r for r in rows if not r["archived"]]
    pivot = next((r for r in rows if by_id[r["wave_id"]].get("parentId") == core["id"]), None)
    return {"core": basename(core), "core_id": core["id"], "realm": realm, "waves": rows,
            "newest": _ref(rows[-1] if rows else None), "newest_open": _ref(open_[-1] if open_ else None),
            "pivot": _ref(pivot), "kinds": kind_counts(r["work_kind"] for r in rows)}


def match_core(p: dict, core: str) -> bool:
    """True when `core` names this project (id, title or basename)."""
    return core in (p["id"], p.get("title"), basename(p))


def wave_list(store: Store, client, core: str | None = None, realm: str | None = None) -> list[dict]:
    """Waves of one core (id, title or basename), of a realm's cores, or of every realm-listed core."""
    projects = client.list_projects(include_archived=True) or []
    listed = {c: r for r, c in realm_cores(store)}
    tops = [p for p in projects if not p.get("parentId")]
    if core:
        picked = [p for p in tops if match_core(p, core)]
        if not picked:
            raise TmError("E_NOT_FOUND", f"no task core {core!r} (a top-level dotpm project)")
    else:
        picked = [p for p in tops if basename(p) in listed and (realm is None or listed[basename(p)] == realm)]
        if realm and not picked:
            raise TmError("E_NOT_FOUND", f"realm {realm!r} lists no task core")
    return [core_waves(projects, p, listed.get(basename(p))) for p in picked]
