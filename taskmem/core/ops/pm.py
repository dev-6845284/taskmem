"""Plain project and task access for agents (B17): what the dotpm MCP server used to provide.

Thin wrappers over the task client (TaskStore), so agents need only the taskmem server. Each keeps one
TaskMem rule the raw client call would skip:

  project_create   refuses a wave-named sub-project (`<CODE>-W<nn> …`): wave_open numbers it, chains it
                   and lists its core in the realm.
  project_archive  refuses a wave: wave_archive writes the wave summary, keeps the chain and archives in order.
  task_move        enforces the wave cap (branch tasks) and branch cap (subtasks) of the destination.
"""
from __future__ import annotations

from ..errors import TmError
from .chain import WAVE_RE
from .task import BRANCH_CAPS, WAVE_CAPS, _cap
from .task_records import children


def _is_wave(project: dict) -> bool:
    return bool(project.get("parentId")) and bool(WAVE_RE.match(project.get("title") or ""))


def project_create(client, title: str, description: str | None = None, parent_id: str | None = None,
                   icon: str | None = None, color: str | None = None) -> dict:
    if parent_id and WAVE_RE.match(title):
        raise TmError("E_STATE", f"{title!r} is a wave name: open waves with wave_open(core_project_id, label), "
                                 "which numbers, chains and links them")
    fields = {k: v for k, v in (("title", title), ("description", description), ("parentId", parent_id),
                                ("icon", icon), ("color", color)) if v is not None}
    return client.create_project(fields)


def project_archive(client, project_id: str, archived: bool = True) -> dict:
    project = client.get_project(project_id)
    if archived and _is_wave(project):
        raise TmError("E_STATE", f"{project['title']!r} is a wave: close it with wave_archive(wave_id), which "
                                 "writes its summary and keeps the wave chain")
    return client.archive_project(project_id, archived=archived)


def _destination(client, task: dict, project_id: str | None, parent_id: str | None,
                 top_level: bool) -> tuple[str, str | None]:
    if parent_id:
        return client.get_task(parent_id)["projectId"], parent_id
    if top_level or project_id:
        return project_id or task["projectId"], None
    return task["projectId"], task.get("parentId")


def _move_caps(client, task: dict, project_id: str, parent_id: str | None) -> list[str]:
    if (project_id, parent_id) == (task["projectId"], task.get("parentId")):
        return []                                   # a reorder among siblings
    n = len([t for t in children(client, project_id, parent_id) if t["id"] != task["id"]]) + 1
    if parent_id:
        parent = client.get_task(parent_id)
        return _cap(n, BRANCH_CAPS, f"branch {parent['title']!r} subtasks", "split the branch (task_split)")
    project = client.get_project(project_id)
    if not _is_wave(project):
        return []
    return _cap(n, WAVE_CAPS, f"wave {project['title']!r} branch tasks", "open the next wave (wave_open)")


def task_move(client, task_id: str, project_id: str | None = None, parent_id: str | None = None,
              top_level: bool = False, before: str | None = None, after: str | None = None) -> dict:
    """Move a task to another project, under another task (parent_id), to the top level, or reorder it."""
    if parent_id and top_level:
        raise TmError("E_SCHEMA", "give parent_id or top_level, not both")
    task = client.get_task(task_id)
    dest_project, dest_parent = _destination(client, task, project_id, parent_id, top_level)
    warnings = _move_caps(client, task, dest_project, dest_parent)
    move = {k: v for k, v in (("projectId", project_id), ("parentId", parent_id), ("before", before),
                              ("after", after)) if v is not None}
    if top_level:
        move["parentId"] = None
    if not move:
        raise TmError("E_SCHEMA", "nothing to do: give project_id, parent_id, top_level, before or after")
    return {"task": client.move_task(task_id, **move), "warnings": warnings}
