"""API records from the task index: the same dicts the dotpm Local API returned.

Semantics checked against a read-only snapshot of the live API (2026-12-11):
  - a task is `archived` only when its file is in `_tasks/Archive/` (an archived wave does not archive
    its tasks); a project is archived by its own flag or an archived ancestor;
  - `position` = index in the parent's `subtaskIds` (or the project's `taskIds`);
  - `taskCount` / `doneCount` count the project's non-archived tasks / those with a finished status;
  - list_tasks is tree order (depth first by position); list_projects returns a subset of get_project.
"""
from __future__ import annotations

from .taskbody import project_description, task_description
from .taskindex import Item, TaskIndex

PROJECT_LIST_KEYS = ("id", "path", "title", "icon", "color", "parentId", "archived", "taskCount", "doneCount",
                     "work_kind")


def ref_id(idx: TaskIndex, link) -> str | None:
    item = idx.resolve(link)
    return item.id if item is not None else None


def ancestors(idx: TaskIndex, item: Item) -> list[Item]:
    out, seen = [], {item.id}
    cur = idx.resolve(item.meta.get("parent"))
    while cur is not None and cur.id not in seen:
        out.append(cur)
        seen.add(cur.id)
        cur = idx.resolve(cur.meta.get("parent"))
    return out


def project_archived(idx: TaskIndex, item: Item) -> bool:
    return bool(item.meta.get("archived")) or any(a.meta.get("archived") for a in ancestors(idx, item))


def project_tasks(idx: TaskIndex, project: Item) -> list[Item]:
    return idx.tasks_of(project.id)


def project_record(idx: TaskIndex, item: Item, settings: dict, full: bool = True) -> dict:
    m = item.meta
    live = [t for t in project_tasks(idx, item) if not t.in_archive]
    complete = {s["id"] for s in settings["statuses"] if s.get("complete")}
    rec = {"id": item.id, "path": item.rel, "title": item.title, "icon": m.get("icon"), "color": m.get("color"),
           "parentId": ref_id(idx, m.get("parent")), "archived": project_archived(idx, item),
           "taskCount": len(live), "doneCount": sum(t.meta.get("status") in complete for t in live),
           "work_kind": m.get("work_kind")}
    if not full:
        return {k: rec[k] for k in PROJECT_LIST_KEYS}
    rec.update({"description": project_description(item.body), "teamMembers": list(m.get("teamMembers") or []),
                "customFields": list(m.get("customFields") or []),
                "statuses": [dict(s) for s in settings["statuses"]],
                "priorities": [dict(p) for p in settings["priorities"]],
                "createdAt": m.get("createdAt"), "updatedAt": m.get("updatedAt")})
    return rec


def siblings_list(idx: TaskIndex, task: Item) -> list:
    parent = idx.resolve(task.meta.get("parentId"))
    holder = parent if parent is not None else idx.resolve(task.meta.get("projectId"))
    if holder is None:
        return []
    return list(holder.meta.get("subtaskIds" if parent is not None else "taskIds") or [])


def position(idx: TaskIndex, task: Item) -> int:
    links = siblings_list(idx, task)
    for i, link in enumerate(links):
        hit = idx.resolve(link)
        if hit is not None and hit.id == task.id:
            return i
    return len(links)


def task_record(idx: TaskIndex, item: Item) -> dict:
    m = item.meta
    deps = [ref_id(idx, d) for d in m.get("dependencies") or []]
    return {"id": item.id, "projectId": ref_id(idx, m.get("projectId")), "parentId": ref_id(idx, m.get("parentId")),
            "position": position(idx, item), "path": item.rel, "title": item.title,
            "description": task_description(item.body), "type": m.get("type"), "status": m.get("status"),
            "priority": m.get("priority"), "start": m.get("start") or "", "due": m.get("due") or "",
            "completed": m.get("completed") or "", "progress": m.get("progress"),
            "assignees": list(m.get("assignees") or []), "tags": list(m.get("tags") or []),
            "dependencies": [d for d in deps if d], "recurrence": None, "timeEstimate": m.get("timeEstimate"),
            "timeLogs": [], "customFields": {}, "archived": item.in_archive,
            "createdAt": m.get("createdAt"), "updatedAt": m.get("updatedAt")}


def tree_order(idx: TaskIndex, tasks: list[Item]) -> list[Item]:
    """Depth first by position; tasks whose parent is not in `tasks` count as roots."""
    ids = {t.id for t in tasks}
    kids: dict[str | None, list[Item]] = {}
    for t in tasks:
        parent = ref_id(idx, t.meta.get("parentId"))
        kids.setdefault(parent if parent in ids else None, []).append(t)
    out: list[Item] = []

    def walk(parent_id):
        for t in sorted(kids.get(parent_id, []), key=lambda t: (position(idx, t), t.meta.get("createdAt") or "")):
            out.append(t)
            walk(t.id)

    walk(None)
    return out
