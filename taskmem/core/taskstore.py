"""TaskStore: projects, waves and tasks as TaskMem-owned notes under Projects/.

It keeps the dotpm Local API's surface (method names, arguments, record shapes, error codes), so the
ops did not change when it replaced the HTTP client. Reads come from the TaskIndex; writes go through
tm's Store (lock, rev CAS, journal, atomic rename, change log) — see taskwrite.py and taskmove.py. There
is no network and no running Obsidian: E_DOTPM_DOWN is never raised.
"""
from __future__ import annotations

from pathlib import Path

from . import indexcache, tasksettings
from .errors import TmError
from .store import Store
from .taskindex import Item, TaskIndex
from .taskmove import MoveWrites
from .taskrecords import project_record, task_record, tree_order
from .taskwrite import TaskWrites

_SHARED: dict[Path, TaskStore] = {}


def shared(vault: str | Path) -> TaskStore:
    """The long-lived TaskStore of this process for `vault` (MCP server, CLI, hooks). Its index stays warm
    between calls, and every read re-stats each note under Projects/ (TaskIndex.refresh: mtime_ns and size),
    so a write by another process (CLI, hook, a second MCP server, Obsidian) is seen on the next read.
    `.store` is the one Store of this vault in the process: its lock is re-entrant, two Stores' locks are not."""
    key = Path(vault).resolve()
    ts = _SHARED.get(key)
    if ts is None:
        ts = _SHARED[key] = TaskStore(key)
    return ts


class TaskStore(TaskWrites, MoveWrites):
    def __init__(self, store_or_vault: Store | str | Path, cache: bool = True):
        """`cache=False`: no `.tm/taskindex.json` (the migration leaves `.tm` as it found it)."""
        self.store = store_or_vault if isinstance(store_or_vault, Store) else Store(Path(store_or_vault))
        self.vault = self.store.vault
        self.idx = TaskIndex(self.vault, cache=self.store.state_dir / indexcache.NAME if cache else None)

    def __repr__(self):
        return f"TaskStore({str(self.vault)!r})"

    # ---- index access ----------------------------------------------------
    def settings(self) -> dict:
        return tasksettings.load(self.vault)

    def _project(self, project_id: str) -> Item:
        item = self.idx.by_id.get(project_id)
        if item is None or item.kind not in ("project", "wave"):
            raise TmError("E_NOT_FOUND", f"no project {project_id!r}")
        return item

    def _task(self, task_id: str) -> Item:
        item = self.idx.by_id.get(task_id)
        if item is None or item.kind != "task":
            raise TmError("E_NOT_FOUND", f"no task {task_id!r}")
        return item

    # ---- reads -------------------------------------------------------------
    def health(self) -> dict:
        self.idx.refresh()
        return {"ok": True, "store": "taskmem", "projects": len(self.idx.projects()),
                "tasks": len(self.idx.tasks()), "unreadable": len(self.idx.errors)}

    def list_projects(self, include_archived: bool = False) -> list[dict]:
        self.idx.refresh()
        settings = self.settings()
        recs = [project_record(self.idx, p, settings, full=False) for p in self.idx.projects()]
        recs.sort(key=lambda r: r["path"])
        return [r for r in recs if include_archived or not r["archived"]]

    def get_project(self, project_id: str) -> dict:
        self.idx.refresh()
        return project_record(self.idx, self._project(project_id), self.settings())

    def list_tasks(self, project_id: str, include_archived: bool = False) -> list[dict]:
        self.idx.refresh()
        project = self._project(project_id)
        tasks = [t for t in self.idx.tasks_of(project.id) if include_archived or not t.in_archive]
        return [task_record(self.idx, t) for t in tree_order(self.idx, tasks)]

    def get_task(self, task_id: str) -> dict:
        self.idx.refresh()
        return task_record(self.idx, self._task(task_id))

    def search_tasks(self, query=None, project_id=None, status=None, include_archived=None, limit=None,
                     assignee=None) -> list[dict]:
        """Title match (case-insensitive), newest change first. Archived tasks only when asked."""
        self.idx.refresh()
        q = (query or "").lower()
        hits = []
        for t in self.idx.tasks():
            rec = task_record(self.idx, t)
            if (q and q not in rec["title"].lower()) or (project_id and rec["projectId"] != project_id) \
                    or (status and rec["status"] != status) or (assignee and assignee not in rec["assignees"]) \
                    or (rec["archived"] and not include_archived):
                continue
            hits.append(rec)
        hits.sort(key=lambda r: r["updatedAt"] or "", reverse=True)
        if limit is not None:
            if not isinstance(limit, int) or not 1 <= limit <= 500:
                raise TmError("E_SCHEMA", "limit must be an integer from 1 to 500")
            hits = hits[:limit]
        return hits

    def complete_statuses(self, project_id: str) -> set[str]:
        self.idx.refresh()
        self._project(project_id)
        return tasksettings.complete_ids(self.settings())
