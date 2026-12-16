"""Task statuses and priorities.

Source order: `TaskMem/_meta/task-settings.md` (frontmatter `statuses`, `priorities`; written by the
migration), else the dotpm plugin's data.json (read for the two lists only; nothing else, never the
token), else the built-in defaults, which equal the lists the vault uses today.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import notes

SETTINGS_NOTE = Path("TaskMem/_meta/task-settings.md")
DOTPM_DATA = Path(".obsidian/plugins/project-manager/data.json")

DEFAULT_STATUSES = [
    {"id": "todo", "label": "To Do", "color": "#8a94a0", "icon": "", "complete": False},
    {"id": "in-progress", "label": "In Progress", "color": "#8b72be", "icon": "", "complete": False},
    {"id": "blocked", "label": "Blocked", "color": "#c47070", "icon": "", "complete": False},
    {"id": "review", "label": "In Review", "color": "#b8a06b", "icon": "", "complete": False},
    {"id": "done", "label": "Done", "color": "#79b58d", "icon": "", "complete": True},
    {"id": "cancelled", "label": "Cancelled", "color": "#767491", "icon": "", "complete": True},
]
DEFAULT_PRIORITIES = [
    {"id": "critical", "label": "Critical", "color": "#c47070", "icon": ""},
    {"id": "high", "label": "High", "color": "#b8a06b", "icon": ""},
    {"id": "medium", "label": "Medium", "color": "#8a94a0", "icon": ""},
    {"id": "low", "label": "Low", "color": "#79b58d", "icon": ""},
]


def _valid(items) -> bool:
    return isinstance(items, list) and bool(items) and all(isinstance(i, dict) and i.get("id") for i in items)


def _from_note(vault: Path) -> dict | None:
    p = vault / SETTINGS_NOTE
    if not p.is_file():
        return None
    try:
        meta = notes.read(p).meta
    except (OSError, ValueError):
        return None
    return meta if _valid(meta.get("statuses")) else None


def _from_dotpm(vault: Path) -> dict | None:
    try:
        data = json.loads((vault / DOTPM_DATA).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not _valid(data.get("statuses")):
        return None
    return {"statuses": data["statuses"], "priorities": data.get("priorities")}


def load(vault: Path) -> dict:
    """{"statuses": [...], "priorities": [...], "source": "note" | "dotpm" | "default"}."""
    vault = Path(vault)
    for source, reader in (("note", _from_note), ("dotpm", _from_dotpm)):
        got = reader(vault)
        if got:
            pri = got.get("priorities")
            return {"statuses": [dict(s) for s in got["statuses"]],
                    "priorities": [dict(p) for p in pri] if _valid(pri) else list(DEFAULT_PRIORITIES),
                    "source": source}
    return {"statuses": [dict(s) for s in DEFAULT_STATUSES],
            "priorities": [dict(p) for p in DEFAULT_PRIORITIES], "source": "default"}


def complete_ids(settings: dict) -> set[str]:
    return {s["id"] for s in settings["statuses"] if s.get("complete")}


def settings_note_text(settings: dict) -> str:
    """The task-settings note (used by `tm migrate dotpm`): the two lists only, no tm envelope."""
    meta = {"statuses": settings["statuses"], "priorities": settings["priorities"]}
    return notes.serialize(meta, "\nTask statuses and priorities for every project (TaskStore). "
                                 "Edit with care: ids are stored in task notes.\n")
