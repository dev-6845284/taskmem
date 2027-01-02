"""TaskStore writes, part 2: move and archive tasks; create, archive and update projects.

A task moved to another project moves its file (and its subtasks' files) to that project's `_tasks/`
folder; archiving moves them into `_tasks/Archive/` and back (basenames never change).
Projects never move: archiving sets the `archived` flag, and `update_project` (new; dotpm had none,
F13) changes the description, icon, colour or the wave-chain `parent`.
"""
from __future__ import annotations

from pathlib import PurePosixPath

from .errors import TmError
from .ids import check_title
from .taskindex import Item
from .tasknotes import ARCHIVE_DIR, PROJECTS_DIR, TASKS_DIR, new_task_id, with_envelope
from .taskrecords import ancestors
from .taskwrite import Draft, locked, now_ms_iso, project_path_link, task_link

PROJECT_FIELDS = ("description", "parentId", "icon", "color", "work_kind")


def task_rel(project: Item, basename: str, archived: bool) -> str:
    folder = PurePosixPath(project.rel).parent / TASKS_DIR
    return ((folder / ARCHIVE_DIR) if archived else folder).joinpath(f"{basename}.md").as_posix()


class MoveWrites:
    """move_task / archive_task / create_project / archive_project / update_project (mixed into TaskStore)."""

    def _descendants(self, item: Item) -> list[Item]:
        out, frontier = [], [item]
        while frontier:
            cur = frontier.pop()
            kids = [t for t in self.idx.tasks() if self.idx.resolve(t.meta.get("parentId")) is cur]
            out += kids
            frontier += kids
        return out

    def _target(self, item: Item, move: dict) -> tuple[Item | None, Item]:
        """(new parent task or None, new project) for a move_task call."""
        old_parent = self.idx.resolve(item.meta.get("parentId"))
        old_project = self.idx.resolve(item.meta.get("projectId"))
        if move.get("parentId"):
            parent = self._task(move["parentId"])
            if parent is item or parent in self._descendants(item):
                raise TmError("E_CYCLE", "a task cannot move under itself or its own subtask")
            return parent, self.idx.resolve(parent.meta.get("projectId"))
        project = self._project(move["projectId"]) if move.get("projectId") else old_project
        if "parentId" in move or project is not old_project:
            return None, project
        return old_parent, old_project

    def _place(self, draft: Draft, item: Item, holder: Item, move: dict) -> None:
        """Insert the task's link into the new holder's list (before/after a sibling, else last)."""
        hm = draft.touch(holder)["meta"]
        key = "subtaskIds" if holder.kind == "task" else "taskIds"
        links = [x for x in hm.get(key) or [] if self.idx.resolve(x) is not item]
        at = len(links)
        for anchor, shift in ((move.get("before"), 0), (move.get("after"), 1)):
            if anchor:
                hits = [i for i, x in enumerate(links) if (self.idx.resolve(x) or item).id == anchor]
                if not hits:
                    raise TmError("E_NOT_FOUND", f"{anchor!r} is not a sibling at the destination")
                at = hits[0] + shift
        links.insert(at, task_link(item.basename, item.title))
        hm[key] = links

    def _unplace(self, draft: Draft, item: Item, holder: Item | None) -> None:
        if holder is None:
            return
        hm = draft.touch(holder)["meta"]
        key = "subtaskIds" if holder.kind == "task" else "taskIds"
        hm[key] = [x for x in hm.get(key) or [] if self.idx.resolve(x) is not item]

    def _relocate(self, draft: Draft, item: Item, project: Item) -> None:
        """projectId link and file folder of a task and its subtasks follow the new project."""
        link = task_link(project.basename, project.title)
        for t in [item, *self._descendants(item)]:
            e = draft.touch(t)
            e["meta"]["projectId"] = link
            e["rel"] = task_rel(project, t.basename, t.in_archive)
            e["meta"]["updatedAt"] = now_ms_iso(t.meta.get("updatedAt"))

    def move_task(self, task_id: str, **move) -> dict:
        """projectId, parentId (None = top level), before / after (a sibling id)."""
        with locked(self):
            item = self._task(task_id)
            parent, project = self._target(item, move)
            draft = Draft(self)
            old_holder = self.idx.resolve(item.meta.get("parentId")) or self.idx.resolve(item.meta.get("projectId"))
            self._unplace(draft, item, old_holder)
            self._place(draft, item, parent or project, move)
            e = draft.touch(item)
            e["meta"]["parentId"] = task_link(parent.basename, parent.title) if parent else None
            if project is not self.idx.resolve(item.meta.get("projectId")):
                self._relocate(draft, item, project)
            e["meta"]["updatedAt"] = now_ms_iso(item.meta.get("updatedAt"))
            draft.commit("move_task")
        return self.get_task(task_id)

    def archive_task(self, task_id: str, archived: bool = True) -> dict:
        """Move the task and its subtasks into `_tasks/Archive/` (archived=False moves them back)."""
        with locked(self):
            item = self._task(task_id)
            project = self.idx.resolve(item.meta.get("projectId"))
            draft = Draft(self)
            for t in [item, *self._descendants(item)]:
                if t.in_archive != archived:
                    e = draft.touch(t)
                    e["rel"] = task_rel(project, t.basename, archived)
                    e["meta"]["updatedAt"] = now_ms_iso(t.meta.get("updatedAt"))
            draft.commit("archive_task")
        return self.get_task(task_id)

    def create_project(self, fields: dict) -> dict:
        title = check_title(fields.get("title", ""))
        with locked(self):
            parent = self._project(fields["parentId"]) if fields.get("parentId") else None
            folder = (PurePosixPath(parent.rel).parent if parent else PurePosixPath(PROJECTS_DIR)) / title
            rel = (folder / f"{title}.md").as_posix()
            if title in self.idx.by_basename or (self.vault / rel).exists():
                raise TmError("E_CONFLICT", f"a note named {title!r} already exists")
            created = now_ms_iso()
            meta = {"pm-project": True, "id": new_task_id(None, set(self.idx.by_id)), "title": title,
                    "color": fields.get("color") or "#8b72be", "icon": fields.get("icon") or "📋", "taskIds": [],
                    **({"parent": project_path_link(parent)} if parent else {}),
                    **({"work_kind": fields["work_kind"]} if fields.get("work_kind") else {}),
                    "customFields": [], "teamMembers": [], "savedViews": [], "createdAt": created,
                    "updatedAt": created}
            draft = Draft(self)
            draft.add(with_envelope(meta), fields.get("description") or "", rel)
            draft.commit("create_project")
        return self.get_project(meta["id"])

    def archive_project(self, project_id: str, archived: bool = True) -> dict:
        with locked(self):
            item = self._project(project_id)
            draft = Draft(self)
            e = draft.touch(item)
            if archived:
                e["meta"]["archived"] = True
            else:
                e["meta"].pop("archived", None)
            if e["meta"] != with_envelope(item.meta):
                e["meta"]["updatedAt"] = now_ms_iso(item.meta.get("updatedAt"))
            draft.commit("archive_project")
        return self.get_project(project_id)

    def _set_parent(self, e: dict, item: Item, parent_id: str | None) -> None:
        if not parent_id:
            if item.kind == "wave":
                raise TmError("E_STATE", "a wave keeps a parent (the core or a neighbouring wave)")
            e["meta"].pop("parent", None)
            return
        parent = self._project(parent_id)
        if parent is item or item in ancestors(self.idx, parent):
            raise TmError("E_CYCLE", "a project cannot be its own ancestor")
        e["meta"]["parent"] = project_path_link(parent)

    def update_project(self, project_id: str, fields: dict, expected_updated_at: str | None = None) -> dict:
        """description, parentId, icon, color, work_kind (empty removes it). Titles (basenames) do not change."""
        bad = sorted(set(fields) - set(PROJECT_FIELDS))
        if bad:
            raise TmError("E_SCHEMA", f"update_project cannot change {bad}")
        with locked(self):
            item = self._project(project_id)
            if expected_updated_at is not None and item.meta.get("updatedAt") != expected_updated_at:
                raise TmError("E_CONFLICT", f"project {project_id} changed; re-read and retry")
            draft = Draft(self)
            e = draft.touch(item)
            for key, value in fields.items():
                if key == "description":
                    e["desc"] = value or ""
                elif key == "parentId":
                    self._set_parent(e, item, value)
                elif key == "work_kind" and not value:
                    e["meta"].pop(key, None)
                else:
                    e["meta"][key] = value
            e["meta"]["updatedAt"] = now_ms_iso(item.meta.get("updatedAt"))
            draft.commit("update_project")
        return self.get_project(project_id)
