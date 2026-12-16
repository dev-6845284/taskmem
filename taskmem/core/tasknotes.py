"""Task-family notes (projects, waves, tasks under Projects/): kinds, envelope, ids, basenames, checks.

These notes keep every dotpm key and add a three-key envelope `tmv`, `kind`, `rev`. A
note without the envelope (not migrated yet) is still read; the first store write adds it.
"""
from __future__ import annotations

import json
import re
import secrets
import time
from functools import lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from . import schema
from .schema import Finding

if TYPE_CHECKING:   # imported on first use (see schema.py)
    from jsonschema import Draft202012Validator

TASK_KINDS = ("project", "wave", "task")
PROJECTS_DIR = "Projects"
TASKS_DIR = "_tasks"
ARCHIVE_DIR = "Archive"
ENVELOPE = ("tmv", "kind", "rev")
WAVE_TITLE_RE = re.compile(r"^[A-Z][A-Z0-9]{0,5}-W\d{1,3}\b")
TASK_ID_RE = re.compile(r"^[a-z0-9]{4,32}$")   # TaskStore makes 16; older or hand-made ids vary
BASENAME_MAX = 60
_B36 = "0123456789abcdefghijklmnopqrstuvwxyz"
_SLUG_DROP = re.compile(r'[\\/:*?"<>|#^\[\]]')

TASK_KEYS = ("pm-task", "projectId", "parentId", "id", "title", "type", "status", "priority", "start", "due",
             "progress", "assignees", "tags", "subtaskIds", "dependencies", "createdAt", "updatedAt")
PROJECT_KEYS = ("pm-project", "id", "title", "color", "icon", "taskIds", "parent", "customFields", "teamMembers",
                "savedViews", "createdAt", "updatedAt")


def kind_of(meta: dict) -> str | None:
    """project | wave | task from the dotpm markers (the envelope `kind` is not trusted for this)."""
    if meta.get("pm-task") is True:
        return "task"
    if meta.get("pm-project") is True:
        if meta.get("parent") and WAVE_TITLE_RE.match(str(meta.get("title") or "")):
            return "wave"
        return "project"
    return None


def with_envelope(meta: dict) -> dict:
    """meta with tmv/kind added when missing (rev is set by the store)."""
    out = dict(meta)
    out.setdefault("tmv", 1)
    out["kind"] = out.get("kind") or kind_of(meta)
    return out


def _b36(n: int, width: int) -> str:
    digits = ""
    while n:
        n, r = divmod(n, 36)
        digits = _B36[r] + digits
    return digits.rjust(width, "0")[-width:]


def new_task_id(created_ms: int | None = None, taken: set[str] | frozenset = frozenset()) -> str:
    """dotpm's id scheme: 8 random base36 chars + 8 base36 chars of the creation time in ms."""
    stamp = _b36(created_ms if created_ms is not None else int(time.time() * 1000), 8)
    while True:
        value = "".join(secrets.choice(_B36) for _ in range(8)) + stamp
        if value not in taken:
            return value


def slug_basename(title: str, taken: set[str] | frozenset = frozenset()) -> str:
    """dotpm's task file name: lower case, `: /` etc. dropped or dashed, spaces → '-', ≤ 60 chars.
    A taken name gets `-2`, `-3` …."""
    base = _SLUG_DROP.sub(lambda m: "-" if m.group(0) in ":/\\" else "", title.lower()).replace(" ", "-")
    base = base[:BASENAME_MAX]
    name, n = base, 1
    while name in taken:
        n += 1
        name = f"{base[:BASENAME_MAX - len(str(n)) - 1]}-{n}"
    return name


@lru_cache(maxsize=1)
def _validators() -> dict[str, Draft202012Validator]:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    root = schema.schema_root()
    loaded = {n: json.loads(root.joinpath(f"{n}.schema.json").read_text(encoding="utf-8"))
              for n in ("taskcommon", *TASK_KINDS)}
    registry = Registry().with_resources((s["$id"], Resource.from_contents(s)) for s in loaded.values())
    return {k: Draft202012Validator(loaded[k], registry=registry) for k in TASK_KINDS}


def schema_findings(meta: dict, path: str = "") -> list[Finding]:
    kind = meta.get("kind")
    if kind not in TASK_KINDS:
        return [Finding("schema", "E_SCHEMA", "error", path, f"unknown task-family kind {kind!r}")]
    out = []
    for err in sorted(_validators()[kind].iter_errors(meta), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in err.absolute_path) or "(root)"
        out.append(Finding("schema", "E_SCHEMA", "error", path, f"{where}: {err.message}"))
    return out


def layout_problems(rel: PurePosixPath, meta: dict) -> list[str]:
    """Placement rules for a vault-relative path under Projects/ (I7-T and folder shape)."""
    kind, parts = meta.get("kind"), rel.parts
    if not parts or parts[0] != PROJECTS_DIR:
        return ["task-family notes live under Projects/"]
    if kind_of(meta) != kind:
        return [f"kind {kind!r} does not match the dotpm markers ({kind_of(meta)!r})"]
    problems = []
    if kind == "task":
        folder = parts[-3:-1] if parts[-2] == ARCHIVE_DIR else parts[-2:-1]
        if not folder or folder[0] != TASKS_DIR:
            problems.append("a task note lives in <project>/_tasks/ or <project>/_tasks/Archive/")
    elif rel.stem != rel.parent.name or TASKS_DIR in parts:
        problems.append("a project note is <folder>/<folder>.md with the folder named like the title")
    if kind != "task" and rel.stem != meta.get("title"):
        problems.append("a project's basename is its title")
    return problems
