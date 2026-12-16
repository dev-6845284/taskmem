"""Read-only index of a vault: tm notes under TaskMem/ and task notes (projects, waves, tasks) under Projects/.

Task notes keep the dotpm keys; TaskStore writes them (core/taskstore.py). This index is tm's own view for
validate, caps, counts and briefs: everything below an archived project folder counts as archived here,
while TaskStore's API records report a task archived only when its file is in `_tasks/Archive/` (as dotpm).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import notes, tasksettings
from .links import target
from .notes import FrontmatterError, Note
from .tasknotes import TASK_KINDS

TM_DIR = "TaskMem"
TM_STATE_DIR = ".tm"
DOTPM_SETTINGS = tasksettings.DOTPM_DATA   # deprecated name; statuses now come from tasksettings
# Syncthing conflict copy: `<name>.sync-conflict-<yyyymmdd>-<hhmmss>-<device id prefix>.md`
CONFLICT_RE = re.compile(r"\.sync-conflict-\d{8}-\d{6}-[A-Z0-9]{7}")


def vault_path(explicit: str | os.PathLike | None = None) -> Path:
    """--vault, else TASKMEM_VAULT, else DOTPM_VAULT."""
    value = explicit or os.environ.get("TASKMEM_VAULT") or os.environ.get("DOTPM_VAULT")
    if not value:
        raise SystemExit("no vault: pass --vault or set TASKMEM_VAULT / DOTPM_VAULT")
    return Path(value).expanduser().resolve()


@dataclass
class TaskItem:
    kind: str            # "project" (a core or a wave) | "task" | "file"
    id: str
    title: str
    path: str            # vault-relative
    basename: str
    status: str | None = None
    archived: bool = False
    project: str | None = None   # task: basename of its project link; project: its parent project
    parent_id: str | None = None # task: parent task basename (raw link)
    tags: list = field(default_factory=list)
    type: str | None = None
    size: int = 0
    tm_kind: str | None = None   # envelope kind ("project" | "wave" | "task"), None before migration
    meta: dict = field(default_factory=dict, repr=False)


DotpmItem = TaskItem   # deprecated alias (kept one release for TRAM Kit and other callers)


@dataclass
class VaultIndex:
    root: Path
    tm: dict[str, Note] = field(default_factory=dict)            # basename -> note
    tm_dupes: list[tuple[str, str]] = field(default_factory=list)  # (basename, path) collisions
    tm_misplaced: list[str] = field(default_factory=list)  # tm memory/session notes found under Projects/
    parse_errors: list[tuple[str, str]] = field(default_factory=list)  # (path, message)
    conflicts: list[tuple[str, str]] = field(default_factory=list)  # (conflict copy, original) paths
    task_items: dict[str, TaskItem] = field(default_factory=dict)    # basename -> item
    task_by_id: dict[str, TaskItem] = field(default_factory=dict)
    task_files: list[TaskItem] = field(default_factory=list)          # every .md under Projects/
    other_basenames: set[str] = field(default_factory=set)       # any other .md in the vault
    complete_statuses: set[str] = field(default_factory=lambda: {"done", "cancelled"})

    # deprecated aliases of the task_* fields (kept one release for TRAM Kit and other callers)
    @property
    def dotpm(self) -> dict[str, TaskItem]:
        return self.task_items

    @property
    def dotpm_by_id(self) -> dict[str, TaskItem]:
        return self.task_by_id

    @property
    def dotpm_files(self) -> list[TaskItem]:
        return self.task_files

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def resolves(self, basename: str) -> bool:
        return basename in self.tm or basename in self.task_items or basename in self.other_basenames


def _walk_md(root: Path, sub: str):
    base = root / sub
    if not base.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for f in filenames:
            if f.endswith(".md"):
                yield Path(dirpath) / f


def _conflict(idx: VaultIndex, path: Path) -> bool:
    """Record a sync conflict copy (never indexed: it would duplicate the original's id)."""
    if not CONFLICT_RE.search(path.stem):
        return False
    original = path.with_name(CONFLICT_RE.sub("", path.stem, count=1) + path.suffix)
    idx.conflicts.append((idx.rel(path), idx.rel(original)))
    return True


def _bool(v) -> bool:
    return v is True or (isinstance(v, str) and v.lower() == "true")


def _load_statuses(idx: VaultIndex):
    """The complete statuses: task-settings note, else the dotpm plugin's data.json, else done/cancelled."""
    done = tasksettings.complete_ids(tasksettings.load(idx.root))
    if done:
        idx.complete_statuses = done


def _load_tm(idx: VaultIndex):
    for path in _walk_md(idx.root, TM_DIR):
        if _conflict(idx, path):
            continue
        rel = idx.rel(path)
        try:
            note = notes.read(path)
        except (FrontmatterError, UnicodeDecodeError) as exc:
            idx.parse_errors.append((rel, str(exc)))
            continue
        if "tmv" not in note.meta and "kind" not in note.meta:
            idx.other_basenames.add(path.stem)
            continue  # not a tm note (e.g. Design.md)
        if note.basename in idx.tm:
            idx.tm_dupes.append((note.basename, rel))
            continue
        idx.tm[note.basename] = note


def _task_item(path: Path, rel: str, meta: dict) -> TaskItem:
    size = path.stat().st_size
    kind = meta.get("kind") if meta.get("kind") in TASK_KINDS and "tmv" in meta else None
    if _bool(meta.get("pm-project")):
        return TaskItem("project", str(meta.get("id", "")), str(meta.get("title", "")), rel,
                        path.stem, archived=_bool(meta.get("archived")), project=target(meta.get("parent")),
                        size=size, tm_kind=kind, meta=meta)
    if _bool(meta.get("pm-task")):
        return TaskItem("task", str(meta.get("id", "")), str(meta.get("title", "")), rel, path.stem,
                        status=meta.get("status"), archived="/Archive/" in rel,
                        project=target(meta.get("projectId")), parent_id=target(meta.get("parentId")),
                        tags=list(meta.get("tags") or []), type=meta.get("type"), size=size, tm_kind=kind,
                        meta=meta)
    return TaskItem("file", "", "", rel, path.stem, size=size, meta=meta)


def _load_tasks(idx: VaultIndex):
    """Task notes under Projects/ (read-only). Everything below an archived project is archived (tm's view)."""
    archived_projects: list[str] = []
    for path in _walk_md(idx.root, "Projects"):
        if _conflict(idx, path):
            continue
        rel = idx.rel(path)
        try:
            meta = notes.read(path).meta
        except (FrontmatterError, UnicodeDecodeError):
            meta = {}
        if "tmv" in meta and meta.get("kind") not in TASK_KINDS:
            idx.tm_misplaced.append(rel)
        item = _task_item(path, rel, meta)
        if item.kind == "project" and item.archived:
            archived_projects.append(path.parent.relative_to(idx.root).as_posix() + "/")
        idx.task_files.append(item)
        if item.kind == "file":
            idx.other_basenames.add(item.basename)
            continue
        idx.task_items.setdefault(item.basename, item)
        if item.id:
            idx.task_by_id[item.id] = item
    for item in idx.task_files:
        if any(item.path.startswith(p) for p in archived_projects):
            item.archived = True


def _load_other(idx: VaultIndex):
    """Basenames of every other note, so links to them count as resolved."""
    for dirpath, dirnames, filenames in os.walk(idx.root):
        top = Path(dirpath) == idx.root
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and not (top and d in (TM_DIR, "Projects"))]
        idx.other_basenames.update(f[:-3] for f in filenames if f.endswith(".md"))


def load(root: Path, *, other_notes: bool = True) -> VaultIndex:
    idx = VaultIndex(Path(root))
    _load_statuses(idx)
    _load_tm(idx)
    _load_tasks(idx)
    if other_notes:
        _load_other(idx)
    return idx
