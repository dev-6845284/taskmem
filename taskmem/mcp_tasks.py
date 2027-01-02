"""taskmem MCP tools for plain projects and tasks (B17; was mcp_dotpm.py): the task store's own tools.

Registered on the taskmem server by mcp_server.py. Reads pass straight through to the TaskStore; the writes
that could break a TaskMem rule go through core/ops/pm.py.
"""
from __future__ import annotations

from .core.ops import pm
from .core.ops import wave_list as wl


def register(server, run, client, store=None) -> None:
    _projects(server, run, client)
    _tasks(server, run, client)
    if store is not None:
        _waves(server, run, client, store)


def _waves(server, run, client, store) -> None:
    @server.tool(name="wave_list", description=(
        "Waves of a task core in number order, in one call: per wave n, title, id, archived, task and done "
        "counts, `crowded` (tasks with subtasks at or past the advice of 24), its chain parent, `work_kind` "
        "and `group` (null unless the core has more than 12 waves); `kinds` (kinds of work in use); plus "
        "`newest` (the highest-numbered wave: same-kind follow-ups go there; a new kind of work or a "
        "crowded or finished wave gets wave_open), "
        "`newest_open` and `pivot` (the wave attached to the core). core = id, title or basename; "
        "without core: every core of `realm`, or of every realm. Use it instead of walking the graph."))
    def wave_list(core: str | None = None, realm: str | None = None) -> list:
        return run(lambda: wl.wave_list(store(), client(), core=core, realm=realm))


def _projects(server, run, client) -> None:
    @server.tool(name="project_list", description=(
        "Every project (task cores and their waves) with id, title, parentId and task counts. "
        "include_archived=true also lists archived ones."))
    def project_list(include_archived: bool = False) -> list:
        return run(lambda: client().list_projects(include_archived=include_archived))

    @server.tool(name="project_get", description=(
        "One project: its statuses (ids, which are complete), priorities, custom fields and parentId. "
        "Read it before writing a task's status or priority."))
    def project_get(project_id: str) -> dict:
        return run(lambda: client().get_project(project_id))

    @server.tool(name="project_create", description=(
        "Create a project: a task core at the root, or a plain sub-project under parent_id. A wave "
        "name (`<CODE>-W<nn> …`) under a parent is refused (E_STATE): open waves with wave_open."))
    def project_create(title: str, description: str | None = None, parent_id: str | None = None,
                       icon: str | None = None, color: str | None = None) -> dict:
        return run(lambda: pm.project_create(client(), title, description, parent_id, icon, color))

    @server.tool(name="project_archive", description=(
        "Archive a project and its sub-projects (archived=false restores). A wave is refused "
        "(E_STATE): close waves with wave_archive, which writes the wave summary and keeps the chain."))
    def project_archive(project_id: str, archived: bool = True) -> dict:
        return run(lambda: pm.project_archive(client(), project_id, archived))


def _tasks(server, run, client) -> None:
    @server.tool(name="task_get", description=(
        "One task with all fields: title, status, progress, projectId, parentId, tags, dependencies, "
        "description (deliverable, acceptance, findings, summaries)."))
    def task_get(task_id: str) -> dict:
        return run(lambda: client().get_task(task_id))

    @server.tool(name="task_list", description=(
        "All tasks of one project (a wave or a core) in tree order; each has parentId and position."))
    def task_list(project_id: str, include_archived: bool = False) -> list:
        return run(lambda: client().list_tasks(project_id, include_archived=include_archived))

    @server.tool(name="task_search", description=(
        "Find tasks across every project: query matches the title (case-insensitive); filter by "
        "project_id, status id or assignee; limit 1–500."))
    def task_search(query: str | None = None, project_id: str | None = None, status: str | None = None,
                    assignee: str | None = None, include_archived: bool | None = None,
                    limit: int | None = None) -> list:
        return run(lambda: client().search_tasks(query=query, project_id=project_id, status=status,
                                                 assignee=assignee, include_archived=include_archived,
                                                 limit=limit))

    @server.tool(name="task_move", description=(
        "Move a task (its subtasks follow): to another project (project_id), under another task "
        "(parent_id), to the top level (top_level=true), or reorder it (before / after a sibling id). "
        "E_CAP above the destination's hard cap (wave 20 branch tasks, branch 15 subtasks); returns "
        "{task, warnings} with W_CAP above the soft cap."))
    def task_move(task_id: str, project_id: str | None = None, parent_id: str | None = None,
                  top_level: bool = False, before: str | None = None, after: str | None = None) -> dict:
        return run(lambda: pm.task_move(client(), task_id, project_id, parent_id, top_level, before, after))

    @server.tool(name="task_archive", description=(
        "Archive a task and its subtasks (archived=false restores). To finish a task use task_done."))
    def task_archive(task_id: str, archived: bool = True) -> dict:
        return run(lambda: client().archive_task(task_id, archived=archived))
