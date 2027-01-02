"""TaskStore writes, part 1: the Draft (notes touched by one write) and create/update/merge of tasks.

Every write runs under the store lock: refresh the index, check (If-Match on `updatedAt`, ids, statuses),
edit metas and descriptions in a Draft, render the store-owned body blocks, then commit the touched
notes as one journal (a single note is written directly). `updatedAt` changes only when the API
record changes; a parent whose checklist or child list changes gets a new `rev` only, so it never
causes a spurious If-Match conflict.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from . import journal, tasksettings
from .clock import local_today, parse_dt
from .errors import TmError
from .ids import check_title
from .links import LINK_RE
from .taskbody import project_description, render_project, render_task, task_description
from .taskindex import Item
from .tasknotes import TASKS_DIR, new_task_id, slug_basename, with_envelope
from .taskrecords import ref_id

TASK_FIELDS = ("title", "description", "type", "status", "priority", "start", "due", "progress", "assignees",
               "tags", "dependencies", "timeEstimate")


def now_ms_iso(previous: str | None = None) -> str:
    """UTC now with milliseconds; strictly later than `previous` (the If-Match token must change)."""
    now = datetime.now(timezone.utc)
    prev = parse_dt(previous) if previous else None
    if prev is not None and now <= prev:
        now = prev + timedelta(milliseconds=1)
    return now.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def task_link(basename: str, title: str) -> str:
    return f"[[{basename}|{title}]]"


def project_path_link(item: Item) -> str:
    return f"[[{item.rel[:-3]}]]"


class Draft:
    """Notes touched by one write, keyed by id: {"item", "meta", "desc", "rel", "new"}."""

    def __init__(self, ts):
        self.ts, self.idx = ts, ts.idx
        self.entries: dict[str, dict] = {}

    def touch(self, item: Item) -> dict:
        e = self.entries.get(item.id)
        if e is None:
            desc = task_description(item.body) if item.kind == "task" else project_description(item.body)
            meta = with_envelope(item.meta)
            if item.kind != "task" and not meta.get("work_kind"):
                meta.pop("work_kind", None)     # emptied by hand (Obsidian): the schema would refuse the write
            e = {"item": item, "meta": meta, "desc": desc, "rel": item.rel, "new": False}
            self.entries[item.id] = e
        return e

    def add(self, meta: dict, desc: str, rel: str) -> dict:
        e = {"item": None, "meta": meta, "desc": desc, "rel": rel, "new": True}
        self.entries[meta["id"]] = e
        return e

    def _status_of(self, link: str) -> str | None:
        item = self.idx.resolve(link)
        if item is not None:
            return (self.entries.get(item.id) or {"meta": item.meta})["meta"].get("status")
        stem = (LINK_RE.match(link).group(1) if LINK_RE.match(link) else "").strip()
        new = next((e for e in self.entries.values() if e["new"] and PurePosixPath(e["rel"]).stem == stem), None)
        return new["meta"].get("status") if new else None

    def _items(self, links: list, complete: set[str]) -> list[tuple[str, str, bool]]:
        out = []
        for link in links or []:
            m = LINK_RE.match(link.strip()) if isinstance(link, str) else None
            if m:
                out.append((m.group(1), m.group(2) or m.group(1), self._status_of(link) in complete))
        return out

    def render(self, e: dict, complete: set[str]) -> str:
        m = e["meta"]
        if m.get("kind") == "task":
            footer = ("Parent", m["parentId"]) if m.get("parentId") else ("Project", m.get("projectId"))
            return render_task(e["desc"], footer[0], footer[1], self._items(m.get("subtaskIds"), complete))
        return render_project(m.get("icon"), m.get("title"), e["desc"], self._items(m.get("taskIds"), complete))

    def steps(self, complete: set[str]) -> list[dict]:
        steps = []
        for e in self.entries.values():
            body = self.render(e, complete)
            if e["new"]:
                steps.append({"op": "create", "path": e["rel"], "meta": e["meta"], "body": body})
                continue
            item, rev = e["item"], e["item"].meta.get("rev") or 0
            if e["rel"] != item.rel:
                steps.append({"op": "move_write", "src": item.rel, "dst": e["rel"], "expected_rev": rev,
                              "meta": e["meta"], "body": body})
            elif e["meta"] != with_envelope(item.meta) or body != item.body:
                steps.append({"op": "update", "path": item.rel, "expected_rev": rev, "meta": e["meta"],
                              "body": body})
        return steps

    def commit(self, name: str) -> int:
        steps = self.steps(tasksettings.complete_ids(self.ts.settings()))
        if len(steps) == 1:
            journal.precheck(self.ts.store, steps)
            journal.apply_step(self.ts.store, steps[0])
        elif steps:
            journal.run(self.ts.store, name, steps)
        return len(steps)


def _check_enum(value, items: list[dict], what: str):
    ids = [i["id"] for i in items]
    if value not in ids:
        raise TmError("E_SCHEMA", f"{what} {value!r} is not one of {ids}", field=what)


@contextlib.contextmanager
def locked(ts):
    """Take the store lock with a fresh index. The first (possibly cold, full) refresh runs before the
    lock, so the lock is held only for the incremental one and the write itself (K3 lock budget)."""
    ts.idx.refresh()
    with ts.store.lock():
        ts.idx.refresh()
        yield


class TaskWrites:
    """create_task / update_task / merge_list (mixed into TaskStore)."""

    def _dep_links(self, ids) -> list[str]:
        out = []
        for dep in ids or []:
            item = self._task(dep)
            out.append(task_link(item.basename, item.title))
        return out

    def _new_task_meta(self, project: Item, parent: Item | None, fields: dict, basename: str) -> dict:
        settings, created = self.settings(), now_ms_iso()
        tid = new_task_id(int(parse_dt(created).timestamp() * 1000), set(self.idx.by_id))
        meta = {"pm-task": True, "projectId": task_link(project.basename, project.title),
                "parentId": task_link(parent.basename, parent.title) if parent else None, "id": tid,
                "title": fields["title"], "type": fields.get("type") or ("subtask" if parent else "task"),
                "status": fields.get("status") or "todo", "priority": fields.get("priority") or "medium",
                "start": fields.get("start") or local_today(), "due": fields.get("due") or "",
                "progress": int(fields.get("progress") or 0), "assignees": list(fields.get("assignees") or []),
                "tags": list(fields.get("tags") or []), "subtaskIds": [],
                "dependencies": self._dep_links(fields.get("dependencies")), "createdAt": created,
                "updatedAt": created}
        _check_enum(meta["status"], settings["statuses"], "status")
        _check_enum(meta["priority"], settings["priorities"], "priority")
        if meta["status"] in tasksettings.complete_ids(settings):
            meta["completed"] = local_today()
        if fields.get("timeEstimate") is not None:
            meta["timeEstimate"] = fields["timeEstimate"]
        return with_envelope(meta)

    def create_task(self, project_id: str, fields: dict) -> dict:
        check_title(fields.get("title", ""))
        with locked(self):
            project = self._project(project_id)
            parent = self._task(fields["parentId"]) if fields.get("parentId") else None
            if parent is not None and ref_id(self.idx, parent.meta.get("projectId")) != project.id:
                raise TmError("E_SCHEMA", "the parent task belongs to another project")
            taken = set(self.idx.by_basename)
            basename = slug_basename(fields["title"], taken)
            rel = (PurePosixPath(project.rel).parent / TASKS_DIR / f"{basename}.md").as_posix()
            draft = Draft(self)
            meta = self._new_task_meta(project, parent, fields, basename)
            draft.add(meta, fields.get("description") or "", rel)
            holder = draft.touch(parent or project)["meta"]
            key = "subtaskIds" if parent else "taskIds"
            holder[key] = list(holder.get(key) or []) + [task_link(basename, fields["title"])]
            draft.commit("create_task")
        return self.get_task(meta["id"])

    def _set_status(self, draft: Draft, item: Item, e: dict, status: str):
        settings = self.settings()
        _check_enum(status, settings["statuses"], "status")
        complete = tasksettings.complete_ids(settings)
        was = e["meta"].get("status") in complete
        e["meta"]["status"] = status
        if (status in complete) != was:
            if status in complete:
                e["meta"]["completed"] = local_today()
            else:
                e["meta"].pop("completed", None)
            holder = self.idx.resolve(item.meta.get("parentId")) or self.idx.resolve(item.meta.get("projectId"))
            if holder is not None:
                draft.touch(holder)

    def _rename(self, draft: Draft, item: Item, title: str):
        """New title: the file keeps its basename (links stay valid); aliases are re-rendered."""
        new_link = task_link(item.basename, title)
        holder = self.idx.resolve(item.meta.get("parentId")) or self.idx.resolve(item.meta.get("projectId"))
        if holder is not None:
            hm = draft.touch(holder)["meta"]
            key = "subtaskIds" if holder.kind == "task" else "taskIds"
            hm[key] = [new_link if self.idx.resolve(x) is item else x for x in hm.get(key) or []]
        for other in self.idx.tasks():
            if self.idx.resolve(other.meta.get("parentId")) is item:
                draft.touch(other)["meta"]["parentId"] = new_link
            deps = other.meta.get("dependencies") or []
            if any(self.idx.resolve(d) is item for d in deps if isinstance(d, str)):   # dependents' aliases
                om = draft.touch(other)["meta"]
                om["dependencies"] = [new_link if isinstance(d, str) and self.idx.resolve(d) is item else d
                                      for d in om.get("dependencies") or []]
        draft.entries[item.id]["meta"]["title"] = title

    def _apply(self, draft: Draft, item: Item, fields: dict):
        e = draft.touch(item)
        for key, value in fields.items():
            if key in ("projectId", "parentId"):
                raise TmError("E_SCHEMA", f"{key} changes with move_task, not update_task")
            if key not in TASK_FIELDS:
                continue                       # unknown keys are dropped, as dotpm did (F3)
            if key == "description":
                e["desc"] = value or ""
            elif key == "dependencies":
                e["meta"]["dependencies"] = self._dep_links(value)
            elif key == "status":
                self._set_status(draft, item, e, value)
            elif key == "title":
                self._rename(draft, item, value)
            elif key == "priority":
                _check_enum(value, self.settings()["priorities"], "priority")
                e["meta"]["priority"] = value
            elif key == "timeEstimate" and value is None:
                e["meta"].pop("timeEstimate", None)
            else:
                e["meta"][key] = value
        e["meta"]["updatedAt"] = now_ms_iso(item.meta.get("updatedAt"))

    def update_task(self, task_id: str, fields: dict, expected_updated_at: str | None = None) -> dict:
        """PATCH with If-Match: E_CONFLICT when `expected_updated_at` is not the task's updatedAt."""
        if "title" in fields:
            check_title(fields["title"])
        with locked(self):
            item = self._task(task_id)
            if expected_updated_at is not None and item.meta.get("updatedAt") != expected_updated_at:
                raise TmError("E_CONFLICT", f"task {task_id} changed (updatedAt {item.meta.get('updatedAt')}); "
                                            "re-read and retry")
            draft = Draft(self)
            self._apply(draft, item, fields)
            draft.commit("update_task")
        return self.get_task(task_id)

    def set_claim_keys(self, task_id: str, updates: dict) -> None:
        """TaskMem's claim bookkeeping keys (`tm-claim`, `tm-reserve`; None removes a key) on a task note.
        Not part of the API record: `updatedAt` stays, so a claim never causes an If-Match conflict."""
        with locked(self):
            item = self._task(task_id)
            draft = Draft(self)
            meta = draft.touch(item)["meta"]
            for key, value in updates.items():
                if value is None:
                    meta.pop(key, None)
                else:
                    meta[key] = value
            draft.commit("set_claim_keys")

    def merge_list(self, task_id: str, field: str, add=(), remove=()) -> dict:
        """tags/dependencies: read, merge, write in one locked step."""
        with self.store.lock():
            task = self.get_task(task_id)
            values = [v for v in task.get(field) or [] if v not in set(remove)]
            values += [v for v in add if v not in values]
            return self.update_task(task_id, {field: values}, task["updatedAt"])
