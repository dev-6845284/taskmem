"""Verification report of `tm migrate dotpm` (any non-zero count is an error).

  1. counts per kind, task status and archive view, before and after;
  2. the field diff per note (in migrate_dotpm.note_diff);
  3. API parity with a dotpm snapshot (`--against`), with the three known normalisations reported apart:
     descriptions that differ only in trailing newlines (tasks and projects), project descriptions
     the API returns empty although the note has text (dotpm served them from its cache), and the order of
     list_projects (the store lists by path);
  4. wikilinks: unresolved targets before and after (the migration adds no link, so they must be equal);
  5. tm validate on the vault.
Results carry ids, field names and counts only, never note text.
"""
from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

from .. import notes
from ..links import INLINE_LINK_RE, target
from ..taskindex import TaskIndex
from ..tasknotes import PROJECTS_DIR, kind_of
from ..taskstore import TaskStore
from ..vault import TM_DIR
from .validate import validate

LINK_ROOTS = (PROJECTS_DIR, TM_DIR)


# ---- 1. counts -----------------------------------------------------------------------------------
def counts(metas: dict[str, dict]) -> dict:
    """{rel: meta} of the task-family notes → the §5.3 counts."""
    kinds = {rel: kind_of(m) for rel, m in metas.items()}
    tasks = {rel: m for rel, m in metas.items() if kinds[rel] == "task"}
    in_archive = {rel for rel in tasks if "Archive" in Path(rel).parts[:-1]}
    archived_waves = {Path(rel).stem for rel, m in metas.items() if kinds[rel] == "wave" and m.get("archived")}
    below = [rel for rel, m in tasks.items() if rel not in in_archive and target(m.get("projectId")) in archived_waves]
    return {"kinds": dict(sorted(Counter(kinds.values()).items())),
            "task_status": dict(sorted(Counter(str(m.get("status")) for m in tasks.values()).items())),
            "archived_waves": len(archived_waves), "archived_task_files": len(in_archive),
            "tasks_below_archived_waves": len(below)}


def vault_metas(vault: Path) -> dict[str, dict]:
    idx = TaskIndex(Path(vault)).refresh()
    return {i.rel: i.meta for i in idx.by_relstem.values()}


# ---- 4. links --------------------------------------------------------------------------------------
def _names(vault: Path) -> set[str]:
    out = set()
    for _dirpath, dirnames, filenames in os.walk(vault):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for f in filenames:
            out.add(f)
            if f.endswith(".md"):
                out.add(f[:-3])
    return out


def link_texts(vault: Path):
    """(rel, text) of every note under Projects/ and TaskMem/."""
    for root in LINK_ROOTS:
        for dirpath, dirnames, filenames in os.walk(Path(vault) / root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for f in filenames:
                if f.endswith(".md"):
                    p = Path(dirpath) / f
                    yield p.relative_to(vault).as_posix(), p.read_text(encoding="utf-8", errors="replace")


def links(vault: Path, texts=None) -> dict:
    """Wikilinks and unresolved targets over `texts` ((rel, text) pairs; default: the vault's notes)."""
    names = _names(Path(vault))
    total = unresolved = 0
    for _, text in texts if texts is not None else link_texts(vault):
        for m in INLINE_LINK_RE.finditer(text):
            total += 1
            name = m.group(1).strip().rsplit("/", 1)[-1]
            unresolved += name not in names and name.removesuffix(".md") not in names
    return {"links": total, "unresolved": unresolved}


# ---- 3. API parity ---------------------------------------------------------------------------------
def _compare(kind: str, rid: str, ours: dict, api: dict, known: Counter) -> list[dict]:
    diffs = []
    for key in sorted(set(ours) | set(api)):
        a, b = ours.get(key), api.get(key)
        if a == b:
            continue
        if key == "description" and isinstance(a, str) and isinstance(b, str) and a.rstrip("\n") == b.rstrip("\n"):
            known[f"{kind}_description_trailing_newline"] += 1
        elif key == "description" and kind == "project" and b == "" and a:
            known["project_description_cache_only_empty"] += 1
        else:
            diffs.append({"kind": kind, "id": rid, "field": key,
                          "side": "missing in store" if key not in ours else "missing in API" if key not in api
                          else "value"})
    return diffs


def _match(kind: str, ours: list[dict], api: list[dict], known: Counter) -> list[dict]:
    mine, theirs = {r["id"]: r for r in ours}, {r["id"]: r for r in api}
    diffs = [{"kind": kind, "id": i, "field": "*", "side": "missing in store"} for i in theirs.keys() - mine.keys()]
    diffs += [{"kind": kind, "id": i, "field": "*", "side": "missing in API"} for i in mine.keys() - theirs.keys()]
    for i in sorted(mine.keys() & theirs.keys()):
        diffs += _compare(kind, i, mine[i], theirs[i], known)
    return diffs


def parity(ts: TaskStore, snap: dict) -> dict:
    known: Counter = Counter()
    ours = ts.list_projects(include_archived=True)
    diffs = _match("project", ours, snap["projects"], known)
    if [p["id"] for p in ours] != [p["id"] for p in snap["projects"]]:
        known["list_projects_order"] += 1
    ids = {p["id"] for p in ours}
    for pid, api in (snap.get("project_details") or {}).items():
        diffs += _compare("project", pid, ts.get_project(pid), api, known) if pid in ids else [
            {"kind": "project", "id": pid, "field": "*", "side": "missing in store"}]
    tasks = 0
    for pid, api_tasks in snap["tasks"].items():
        mine = ts.list_tasks(pid, include_archived=True) if pid in ids else []
        tasks += len(api_tasks)
        diffs += _match("task", mine, api_tasks, known)
        if [t["id"] for t in mine] != [t["id"] for t in api_tasks]:
            diffs.append({"kind": "task-list", "id": pid, "field": "order", "side": "value"})
    return {"projects": len(snap["projects"]), "tasks": tasks, "diffs": diffs, "known": dict(sorted(known.items()))}


# ---- 5. validate -------------------------------------------------------------------------------------
def validation(vault: Path) -> dict:
    res = validate(Path(vault))
    return {"errors": len(res["errors"]), "warnings": len(res["warnings"]), "task_note_findings": len(res["dotpm"]),
            "error_codes": dict(Counter(e.get("code") for e in res["errors"]))}


def planned_metas(steps: list[dict]) -> dict[str, dict]:
    return {s["rel"]: notes.parse(s["new"]).meta for s in steps}
