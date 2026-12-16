"""TaskStore behind the test FakeClient's surface, so the ops tests run unchanged on the real store (B2 parity).

Test-only additions over TaskStore:
- fake-style sequential ids (`p0001`, `t0002`, …; one counter, as FakeClient), so tests that name ids keep working;
- `add_project` / `add_task` seeding: the note is created through TaskStore, then fixture-only fields
  (`createdAt`, `completed`, `path`, …) are written straight into it, as a fixture would;
- the call log `calls` with FakeClient's tuple shapes and the failure switches `fail_after` / `fail_archive`;
- live `projects` / `tasks` views: reads come from the store, item assignment writes through it.
"""
from __future__ import annotations

import contextlib
from collections.abc import MutableMapping
from pathlib import Path, PurePosixPath

from taskmem.core import notes, taskmove, taskwrite
from taskmem.core.errors import TmError
from taskmem.core.taskstore import TaskStore

CREATE_KEYS = {"title", "type", "status", "priority", "tags", "description", "parentId", "dependencies", "progress",
               "start", "due", "assignees", "timeEstimate"}
SKIP_KEYS = {"id", "projectId", "updatedAt", "position", "archived", "path"}


def _iso_ms(value: str) -> str:
    return value if "." in value else value.replace("Z", ".000Z")


class _Live(dict):
    """A record whose item assignment writes through to the store."""

    def __init__(self, record: dict, write):
        super().__init__(record)
        self._write = write

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self._write({key: value})

    def update(self, *args, **kw):
        changes = dict(*args, **kw)
        super().update(changes)
        self._write(changes)


class _View(MutableMapping):
    def __init__(self, ids: list, get, write, add):
        self._ids, self._get, self._write, self._add = ids, get, write, add

    def __getitem__(self, key):
        if key not in self._ids:
            raise KeyError(key)
        return _Live(self._get(key), lambda changes: self._write(key, changes))

    def __setitem__(self, key, record):
        self._add(key, record)

    def __delitem__(self, key):
        raise NotImplementedError("the store does not delete")

    def __iter__(self):
        return iter(list(self._ids))

    def __len__(self):
        return len(self._ids)


class StoreClient(TaskStore):
    def __init__(self, vault: Path):
        Path(vault).mkdir(parents=True, exist_ok=True)
        super().__init__(Path(vault))
        self.calls, self.n, self.fail_after, self.fail_archive = [], 0, None, False
        self._task_ids, self._project_ids = [], []
        self.tasks = _View(self._task_ids, self.get_task, self._write_task, self._alias_task)
        self.projects = _View(self._project_ids, self.get_project, self._write_project, None)

    # ---- ids -------------------------------------------------------------------------------------
    def _id(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}{self.n:04d}"

    @contextlib.contextmanager
    def _ids(self, prefix: str, fixed: str | None = None):
        """New ids made inside are fake-style (drawn lazily: a refused create draws none, like the fake)."""
        made, saved = [], (taskwrite.new_task_id, taskmove.new_task_id)

        def nid(*_a, **_k):
            made.append(fixed or self._id(prefix))
            return made[-1]

        taskwrite.new_task_id = taskmove.new_task_id = nid
        try:
            yield made
        finally:
            taskwrite.new_task_id, taskmove.new_task_id = saved

    # ---- the client surface, logged like FakeClient ----------------------------------------------
    def create_task(self, project_id, fields):
        self.calls.append(("create_task", project_id, dict(fields)))
        if self.fail_after is not None and sum(c[0] == "create_task" for c in self.calls) > self.fail_after:
            raise TmError("E_DOTPM_DOWN", "dotpm went away")
        return self._create_task(project_id, fields)

    def _create_task(self, project_id, fields, fixed_id=None):
        with self._ids("t", fixed_id):
            out = super().create_task(project_id, fields)
        self._task_ids.append(out["id"])
        return out

    def update_task(self, task_id, fields, expected_updated_at=None):
        self.calls.append(("update_task", task_id, dict(fields), expected_updated_at))
        return super().update_task(task_id, fields, expected_updated_at)

    def create_project(self, fields):
        self.calls.append(("create_project", dict(fields)))
        return self._create_project(fields)

    def _create_project(self, fields):
        with self._ids("p"):
            out = super().create_project(fields)
        self._project_ids.append(out["id"])
        return out

    def update_project(self, project_id, fields, expected_updated_at=None):
        self.calls.append(("update_project", project_id, dict(fields)))
        return super().update_project(project_id, fields, expected_updated_at)

    def move_task(self, task_id, **move):
        self.calls.append(("move_task", task_id, move))
        return super().move_task(task_id, **move)

    def archive_project(self, project_id, archived=True):
        self.calls.append(("archive_project", project_id, archived))
        if self.fail_archive:
            raise TmError("E_DOTPM_DOWN", "dotpm went away")
        return super().archive_project(project_id, archived)

    def archive_task(self, task_id, archived=True):
        self.calls.append(("archive_task", task_id, archived))
        return super().archive_task(task_id, archived)

    def search_tasks(self, query=None, project_id=None, status=None, include_archived=None, limit=None,
                     assignee=None):
        self.calls.append(("search_tasks", query, project_id, status, assignee))
        return super().search_tasks(query=query, project_id=project_id, status=status,
                                    include_archived=include_archived, limit=limit, assignee=assignee)

    # ---- seeding (not logged, like FakeClient.add_*) ---------------------------------------------
    def add_project(self, title, parent=None, archived=False, description=""):
        """A wave under a wave is created under the core first, then re-parented (as wave_open does), so its
        folder stays directly under the core."""
        top = parent
        while top and super().get_project(top).get("parentId"):
            top = super().get_project(top)["parentId"]
        out = self._create_project({"title": title, "parentId": top, "description": description})
        if parent != top:
            out = super().update_project(out["id"], {"parentId": parent})
        return super().archive_project(out["id"]) if archived else out

    def add_task(self, project_id, **f):
        out = self._create_task(project_id, {k: v for k, v in f.items() if k in CREATE_KEYS})
        raw = {k: (_iso_ms(v) if k == "createdAt" else v) for k, v in f.items()
               if k not in CREATE_KEYS | SKIP_KEYS}
        if raw:
            self._patch(out["path"], raw)
        if f.get("path") and f["path"] != out["path"]:
            self._rename(out["path"], f["path"])
        if f.get("archived"):
            super().archive_task(out["id"])
        return self.get_task(out["id"])

    def _patch(self, rel: str, changes: dict):
        note = notes.read(self.vault / rel)
        self.store.write(rel, {**note.meta, **changes}, note.body, expected_rev=note.meta.get("rev") or 0)

    def _rename(self, rel: str, new_rel: str):
        """Fixture-only: give the note another file name (odd names are what some tests are about)."""
        src, dst = self.vault / rel, self.vault / new_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        old, new = PurePosixPath(rel).stem, PurePosixPath(new_rel).stem
        for p in self.vault.rglob("*.md"):
            text = p.read_text(encoding="utf-8")
            if f"[[{old}|" in text:
                p.write_text(text.replace(f"[[{old}|", f"[[{new}|"), encoding="utf-8")

    # ---- live views --------------------------------------------------------------------------------
    def _write_task(self, task_id, changes: dict):
        for key, value in changes.items():
            if key == "archived":
                super().archive_task(task_id, bool(value))
            elif key in ("projectId", "parentId"):
                super().move_task(task_id, **{key: value})
            elif key in CREATE_KEYS:
                super().update_task(task_id, {key: value})
            else:
                self._patch(self.get_task(task_id)["path"], {key: value})

    def _alias_task(self, task_id, record: dict):
        """`tasks[new_id] = {...}`: a second task with that id (FakeClient keeps both entries)."""
        fields = {k: v for k, v in record.items() if k in CREATE_KEYS}
        self._create_task(record["projectId"], fields, fixed_id=task_id)

    def _write_project(self, project_id, changes: dict):
        for key, value in changes.items():
            if key == "archived":
                super().archive_project(project_id, bool(value))
            elif key in ("parentId", "description"):
                super().update_project(project_id, {key: value})
            else:
                raise NotImplementedError(f"StoreClient: {key} is computed by the store, not set")
