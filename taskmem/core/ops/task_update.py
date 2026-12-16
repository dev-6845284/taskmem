"""task_update (Design.md §9.3): status, progress, appended Progress/Findings sections, rename (title)
and the dependency list (depends_on), as one If-Match write through the task client."""
from __future__ import annotations

from datetime import datetime

from ..clock import utc_now
from ..errors import TmError
from ..ids import check_title
from ..store import Store
from .claim import fence
from .session import iter_nodes
from .task_records import brief_of


def _status_fields(store: Store, client, task: dict, status: str) -> tuple[dict, list[str]]:
    proj = client.get_project(task["projectId"])
    statuses = {s["id"]: s for s in proj.get("statuses", [])}
    if status not in statuses:
        raise TmError("E_SCHEMA", f"status {status!r} not in project statuses {sorted(statuses)}")
    if statuses[status].get("complete"):
        raise TmError("E_STATE", f"{status!r} is a finished status: use task_done (it also detaches sessions)")
    warnings = []
    if status == "in-progress" and not any(
            n.meta.get("task_id") == task["id"] and n.meta.get("state") == "live" for n in iter_nodes(store)):
        warnings.append("W_UNOWNED no live session node is attached to this task (session_attach)")
    return {"status": status}, warnings


def _checked_dependencies(client, task_id: str, depends_on) -> list[str]:
    """depends_on as a clean id list: each id exists (E_NOT_FOUND) and no loop back to task_id (E_CYCLE)."""
    if not isinstance(depends_on, (list, tuple)) or not all(isinstance(d, str) and d.strip() for d in depends_on):
        raise TmError("E_SCHEMA", "depends_on must be a list of task ids")
    deps = list(dict.fromkeys(d.strip() for d in depends_on))
    if task_id in deps:
        raise TmError("E_CYCLE", f"task {task_id} cannot depend on itself", cycle=[task_id, task_id])
    for dep in deps:
        client.get_task(dep)                       # E_NOT_FOUND
    for dep in deps:                               # does dep (transitively) depend on task_id?
        path, seen, stack = {dep: [task_id, dep]}, {dep}, [dep]
        while stack:
            cur = stack.pop()
            try:
                nexts = client.get_task(cur).get("dependencies") or []
            except TmError:                        # a stale link further down: not a loop
                nexts = []
            for nxt in nexts:
                if nxt == task_id:
                    cyc = path[cur] + [task_id]
                    raise TmError("E_CYCLE", f"dependency loop: {' → '.join(cyc)}", cycle=cyc)
                if nxt not in seen:
                    seen.add(nxt)
                    path[nxt] = path[cur] + [nxt]
                    stack.append(nxt)
    return deps


def task_update(store: Store, client, task_id: str, status: str | None = None, progress: int | None = None,
                findings_md: str | None = None, progress_md: str | None = None,
                now: datetime | None = None, title: str | None = None,
                depends_on: list[str] | None = None, node: str | None = None) -> dict:
    """Status/progress and appended description sections (`## Findings (date)`, `## Progress
    (date time)`), one PATCH with If-Match. A finished status goes through task_done (E_STATE).
    `title` renames the task (the note keeps its file name; every `[[basename|title]]` alias in the
    parent, project and dependents is re-rendered in the same locked write). `depends_on` replaces the
    dependency list with these task ids ([] clears it): unknown id E_NOT_FOUND, a loop E_CYCLE.
    `node`: the caller's node, fenced (claim.fence); without it the write is not checked (manual edits)."""
    fence(store, node, task_id, now)
    task = client.get_task(task_id)
    fields, warnings = _status_fields(store, client, task, status) if status is not None else ({}, [])
    if title is not None:
        title = title.strip()
        check_title(title)
        if title != task["title"]:
            fields["title"] = title
    if depends_on is not None:
        fields["dependencies"] = _checked_dependencies(client, task_id, depends_on)
    if progress is not None:
        if not isinstance(progress, int) or not 0 <= progress <= 100:
            raise TmError("E_SCHEMA", "progress must be an integer 0..100")
        fields["progress"] = progress
    desc = (task.get("description") or "").rstrip()
    stamp = utc_now(now).astimezone()
    add = []
    if progress_md and progress_md.strip():
        add.append(f"## Progress ({stamp.strftime('%Y-%m-%d %H:%M')})\n{progress_md.strip()}\n")
    if findings_md and findings_md.strip():
        add.append(f"## Findings ({stamp.strftime('%Y-%m-%d')})\n{findings_md.strip()}\n")
    if add:
        fields["description"] = (desc + "\n\n" if desc else "") + "\n".join(add)
    if not fields:
        raise TmError("E_SCHEMA", "nothing to update (status, progress, findings_md, progress_md, title "
                                  "or depends_on)")
    updated = client.update_task(task_id, fields, task["updatedAt"])
    return {"task": brief_of(updated), "warnings": warnings}
