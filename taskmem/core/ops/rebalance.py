"""Wave rebalance (Design.md §4 "wave → branch tasks 12/20, action at soft cap: open the next wave").

A wave above its soft cap keeps its first 12 branch tasks (by creation time) and gives the rest to
overflow waves `<CODE>-W<nn> <label> 2`, `… 3` (a wave named `<label> 2` overflows into
`<label> 3`, `… 4`), each filled to the soft cap: what wave_open would
have produced had the cap been honoured when the tasks were created. Finished tasks count too — the
wave note lists every task (I3), so a wave that grew one finished task at a time still overflows.

  plan   (read-only) — the wave, how many tasks stay, and which move to which overflow label.
  commit — wave_open each overflow wave (idempotent by label, same realm) and move_task the tasks
           (subtasks follow their branch). A re-run after a failure fills the same overflow waves.

overfull_waves lists every over-cap wave of every realm's task cores (the nightly job), and
unlinked_cores the task cores with waves that no realm lists (their waves escape realm upkeep).
"""
from __future__ import annotations

import re

from ..errors import TmError
from ..store import Store
from . import wave as wv
from .chain import api_core, api_waves
from .realm import realm_for_core
from .task import WAVE_CAPS
from .task_records import basename, children, proj_ref
from .upkeep import realm_cores
from .wave_groups import stored_kind

SOFT = WAVE_CAPS[0]


def _branch_tasks(client, wave: dict) -> list[dict]:
    return sorted(children(client, wave["id"], None), key=lambda t: (t.get("createdAt") or "", t["id"]))


def _wave_core(client, wave_id: str) -> tuple[dict, dict, re.Match]:
    wave = client.get_project(wave_id)
    m = wv.WAVE_RE.match(wave.get("title") or "")
    if not wave.get("parentId") or not m:
        raise TmError("E_STATE", f"{wave.get('title')!r} is not a wave (<CODE>-W<nn> sub-project of a task core)")
    if wave.get("archived"):
        raise TmError("E_STATE", f"wave {wave['title']!r} is archived")
    return wave, api_core(client, wave), m


_NUMBERED = re.compile(r"^(?P<base>.*\S)\s+(?P<n>\d+)$")


def _base_label(wave: dict, m) -> tuple[str, int]:
    """(label without a trailing overflow number, first overflow number). Rebalancing `<label> 2` gives
    `<label> 3`, `<label> 4`, never `<label> 2 2` (a label that already ends in a number counts as numbered)."""
    label = (wave["title"][m.end():]).strip() or "overflow"
    num = _NUMBERED.match(label)
    return (num["base"], int(num["n"]) + 1) if num else (label, 2)


def _overflow_label(base: tuple[str, int], i: int) -> str:
    """The label of overflow wave i (0-based)."""
    return f"{base[0]} {base[1] + i}"


def wave_rebalance(store: Store, client, wave_id: str, mode: str = "plan") -> dict:
    if mode not in ("plan", "commit"):
        raise TmError("E_SCHEMA", "mode must be plan or commit")
    wave, core, m = _wave_core(client, wave_id)
    tasks = _branch_tasks(client, wave)
    overflow, base = tasks[SOFT:], _base_label(wave, m)
    realm = realm_for_core(store, basename(core))
    out = {"wave": proj_ref(wave), "core": basename(core), "realm": realm, "tasks": len(tasks),
           "keep": min(len(tasks), SOFT), "soft_cap": SOFT}
    if mode == "plan":
        out["moves"] = [{"label": _overflow_label(base, i // SOFT),
                         "tasks": [{"id": t["id"], "title": t["title"]} for t in overflow[i:i + SOFT]]}
                        for i in range(0, len(overflow), SOFT)]
        return out
    out["moved"] = _commit(store, client, core, m.group("code"), wave, base, realm, overflow)
    return out


def _commit(store, client, core, code, wave, base, realm, overflow) -> list[dict]:
    moved, k = [], 0
    while overflow:
        res = wv.wave_open(store, client, core["id"], _overflow_label(base, k), code=code, realm=realm,
                           work_kind=stored_kind(wave.get("work_kind")),
                           description=f"Overflow of {basename(wave)} (wave_rebalance: soft cap {SOFT} "
                                       "branch tasks). Plain text, not a link: waves link only as a chain.")
        target = res["project"]
        room = max(0, SOFT - len(children(client, target["id"], None)))
        batch, overflow = overflow[:room], overflow[room:]
        for t in batch:
            client.move_task(t["id"], projectId=target["id"])
        if batch:
            moved.append({"wave": target["title"], "wave_id": target["id"], "created": not res["existing"],
                          "tasks": [t["title"] for t in batch]})
        k += 1
    return moved


def _realm_cores(store: Store) -> dict[str, str]:
    """{task core basename: realm} for every realm note's task_cores."""
    return {core: r for r, core in realm_cores(store)}


def overfull_waves(store: Store, client, realm: str | None = None) -> list[dict]:
    """Open waves (of realm-listed task cores) holding more than the soft cap of branch tasks."""
    cores = {c: r for c, r in _realm_cores(store).items() if realm is None or r == realm}
    projects = client.list_projects(include_archived=False) or []
    out = []
    for core in (p for p in projects if not p.get("parentId") and basename(p) in cores):
        for _, _, w in api_waves(projects, core["id"]):
            n = len(children(client, w["id"], None))
            if n > SOFT:
                out.append({"wave": basename(w), "wave_id": w["id"], "realm": cores[basename(core)], "tasks": n})
    return out


def unlinked_cores(store: Store, client) -> list[str]:
    """Top-level projects that have waves but are in no realm's task_cores."""
    linked = set(_realm_cores(store))
    projects = client.list_projects(include_archived=False) or []
    return sorted(basename(p) for p in projects
                  if not p.get("parentId") and basename(p) not in linked and api_waves(projects, p["id"]))
