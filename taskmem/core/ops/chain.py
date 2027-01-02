"""Wave chain: the waves of a task core link as a chain in the graph, not as a star around the core.

Every sub-project note carries `parent: "[[<parent project path>]]"` and Obsidian draws it as an edge. With
every wave parented to its core, N waves form a star, and their `prev:` links turn it into a mesh. The
chain rule sets each wave's parent to a neighbouring wave instead:

  - the pivot wave — the lowest-numbered wave that is not archived (else the newest) — has the core as parent;
  - a wave after the pivot has the wave before it as parent  (W(k) → W(k-1));
  - a wave before the pivot has the wave after it as parent  (W(k) → W(k+1)).

Every parent edge then joins the same pair of waves as a `prev:` link, and only the pivot touches the core.
A project counts as archived when any ancestor is; waves are archived in number order (wave_archive
enforces it), so no open wave ever has an archived ancestor: archived waves hang behind the pivot.
Wave folders stay directly under the core folder; a relink changes only the wave's parent, through
`update_project` (TaskStore: under the store lock, with the cycle check), applied from the pivot outwards
so that no intermediate step forms a cycle.

`findings`/`relink` work on the vault index (files), so `tm doctor --fix` keeps the chain for every realm;
`relink_live` works on the client's project records (the ops' view).
"""
from __future__ import annotations

import re

from ..errors import TmError
from ..taskstore import TaskStore
from ..vault import TaskItem, VaultIndex

WAVE_RE = re.compile(r"^(?P<code>[A-Z][A-Z0-9]{0,5})-W(?P<n>\d{1,3})\b")
NUMBER_RE = re.compile(r"^(?:[A-Z][A-Z0-9]{0,5}-)?W(?P<n>\d{1,3})\b")   # also legacy "W01 …" (no code)


def _projects(idx: VaultIndex) -> dict[str, TaskItem]:
    return {i.basename: i for i in idx.task_items.values() if i.kind == "project"}


def root(projects: dict[str, TaskItem], bn: str) -> str:
    """The top-level ancestor (task core) of a project basename."""
    seen = set()
    while projects.get(bn) and projects[bn].project in projects and bn not in seen:
        seen.add(bn)
        bn = projects[bn].project
    return bn


def core_waves(idx: VaultIndex) -> dict[str, list[TaskItem]]:
    """{core basename: its waves in (number, path) order}; a wave is a `<CODE>-W<nn>` project below a core."""
    projects, out = _projects(idx), {}
    for item in projects.values():
        m = NUMBER_RE.match(item.title or "")
        core = root(projects, item.basename)
        if m and core != item.basename:
            out.setdefault(core, []).append((int(m.group("n")), item))
    return {c: [w for _, w in sorted(ws, key=lambda x: (x[0], x[1].path))] for c, ws in out.items()}


def _pivot(archived: list[bool]) -> int:
    open_ = [i for i, a in enumerate(archived) if not a]
    return open_[0] if open_ else len(archived) - 1


def wanted_parents(core: str, waves: list[TaskItem], archiving: frozenset = frozenset()) -> dict[str, str]:
    """{wave basename: the parent basename the chain rule gives it}."""
    if not waves:
        return {}
    p = _pivot([w.archived or w.basename in archiving for w in waves])
    return {w.basename: core if i == p else waves[i - 1 if i > p else i + 1].basename
            for i, w in enumerate(waves)}


def _rank(waves: list, archived: list[bool]) -> dict:
    """Distance of each wave from the pivot: relinking nearest first never forms a parent cycle."""
    p = _pivot(archived) if waves else 0
    return {id(w): abs(i - p) for i, w in enumerate(waves)}


def findings(idx: VaultIndex, core: str | None = None, archiving: frozenset = frozenset()) -> list[dict]:
    """Waves whose parent breaks the chain: {wave, id, path, parent, want}, nearest the pivot first."""
    out = []
    for c, waves in core_waves(idx).items():
        if core is not None and c != core:
            continue
        want = wanted_parents(c, waves, archiving)
        rank = _rank(waves, [w.archived or w.basename in archiving for w in waves])
        for w in sorted(waves, key=lambda w: rank[id(w)]):
            if w.project != want[w.basename]:
                out.append({"wave": w.basename, "id": w.id, "path": w.path, "parent": w.project,
                            "want": want[w.basename]})
    return out


def relink(store_or_vault, idx: VaultIndex, core: str | None = None,
           archiving: frozenset = frozenset()) -> tuple[list[str], list[str]]:
    """Give every wave that breaks the chain its chain parent (TaskStore.update_project; doctor --fix).
    Pass the Store when its lock is held (the lock is re-entrant per Store). Returns (fixed, not_fixed)."""
    projects, ts, fixed, failed = _projects(idx), TaskStore(store_or_vault), [], []
    for f in findings(idx, core, archiving):
        line, target = f"wave chain: {f['wave']} parent {f['parent']} → {f['want']}", projects.get(f["want"])
        try:
            if not target or not f["id"]:
                raise TmError("E_NOT_FOUND", "no parent target or no wave id")
            ts.update_project(f["id"], {"parentId": target.id})
            fixed.append(line)
        except TmError as e:
            failed.append(f"{line} not written ({e.code}: {e.message})")
    return fixed, failed


# ---- API side (dotpm records) ------------------------------------------------------------------------
def api_core(client, project: dict) -> dict:
    """The task core (top-level ancestor) of a dotpm project record."""
    seen = set()
    while project.get("parentId") and project["id"] not in seen:
        seen.add(project["id"])
        project = client.get_project(project["parentId"])
    return project


def api_waves(projects: list[dict], core_id: str) -> list[tuple[int, str, dict]]:
    """(number, code or None, project) of every `[<CODE>-]W<nn>` project below the core (any depth), in
    (number, path) order, the order of `core_waves`."""
    by_id, out = {p["id"]: p for p in projects}, []
    for p in projects:
        m, top, seen = NUMBER_RE.match(p.get("title") or ""), p, set()
        while top.get("parentId") in by_id and top["id"] not in seen:
            seen.add(top["id"])
            top = by_id[top["parentId"]]
        if m and top["id"] == core_id and p["id"] != core_id:
            code = WAVE_RE.match(p["title"])
            out.append((int(m.group("n")), code.group("code") if code else None, p))
    return sorted(out, key=lambda x: (x[0], x[2]["path"]))


def relink_live(client, core_id: str, archiving: frozenset = frozenset()) -> list[str]:
    """Relink the waves of one core (records from `client`) with `client.update_project`. `archiving`:
    ids of waves about to be archived (they count as archived). Returns "wave → parent" lines."""
    projects = client.list_projects(include_archived=True) or []
    by_id = {p["id"]: p for p in projects}
    waves = [w for _, _, w in api_waves(projects, core_id)]
    archived = [bool(w.get("archived")) or w["id"] in archiving for w in waves]
    if not waves:
        return []
    p, rank = _pivot(archived), _rank(waves, archived)
    done = []
    for w in sorted(waves, key=lambda w: rank[id(w)]):
        i = waves.index(w)
        want = core_id if i == p else waves[i - 1 if i > p else i + 1]["id"]
        if w.get("parentId") != want:
            client.update_project(w["id"], {"parentId": want})
            done.append(f"{w['title']} → {by_id.get(want, {}).get('title', want)}")
    return done
