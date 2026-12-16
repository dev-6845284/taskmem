"""Invariant I14 over the task notes under Projects/ (projects, waves, tasks). Pure functions over a VaultIndex.

- A migrated note (it carries the tm envelope `tmv`/`kind`/`rev`) must match its task-family schema and its
  placement rules (tasknotes.layout_problems): errors, like a broken tm note.
- Every task note's child lists must agree with the children's own pointers: a task's `subtaskIds` lists its
  child tasks, a project's `taskIds` its top-level tasks. A mismatch is a warning (the parent's next write
  through TaskStore re-renders the list); a note without the list key is not checked (not written by tm yet).
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath

from .links import target
from .schema import Finding
from .tasknotes import layout_problems, schema_findings
from .vault import TaskItem, VaultIndex


def _envelope(item: TaskItem) -> list[Finding]:
    out = [Finding("I14", f.code, f.severity, item.path, f.message) for f in schema_findings(item.meta, item.path)]
    out += [Finding("I14", "E_INVARIANT", "error", item.path, msg)
            for msg in layout_problems(PurePosixPath(item.path), item.meta)]
    return out


def _bn(name: str) -> str:
    """links.target drops a trailing `.md`; a title ending in `.md` keeps it in the basename (B1)."""
    return name[:-3] if name.endswith(".md") else name


def _children(idx: VaultIndex) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """({task basename: child basenames}, {project basename: top-level task basenames})."""
    kids, top = defaultdict(list), defaultdict(list)
    for item in idx.task_files:
        if item.kind != "task":
            continue
        if item.parent_id:
            kids[_bn(item.parent_id)].append(_bn(item.basename))
        elif item.project:
            top[_bn(item.project)].append(_bn(item.basename))
    return kids, top


def _list_finding(item: TaskItem, key: str, listed: list, actual: list[str]) -> Finding | None:
    have = {_bn(target(v)) for v in listed or [] if isinstance(v, str) and target(v)}
    if have == set(actual):
        return None
    missing, extra = sorted(set(actual) - have), sorted(have - set(actual))
    return Finding("I14", "W_TASK_LIST", "warning", item.path,
                   f"{key} disagrees with the notes pointing here (missing {missing}, extra {extra}); "
                   "the next write of this note re-renders it")


def check(idx: VaultIndex) -> list[Finding]:
    out: list[Finding] = []
    kids, top = _children(idx)
    for item in idx.task_files:
        if item.kind == "file":
            continue
        if item.tm_kind:
            out += _envelope(item)
        key, actual = ("subtaskIds", kids) if item.kind == "task" else ("taskIds", top)
        if key in item.meta:
            f = _list_finding(item, key, item.meta.get(key), actual.get(_bn(item.basename), []))
            if f:
                out.append(f)
    return out
