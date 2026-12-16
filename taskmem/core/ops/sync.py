"""Sync hardening (Design.md §9.5, §15.10): the Syncthing ignore template and a check of the vault's
`.stignore`. tm never writes `.stignore`; the user adds the missing lines."""
from __future__ import annotations

from pathlib import Path

STIGNORE = """\
// TaskMem / dotpm: Syncthing ignore patterns (Design.md §9.5). Linux is the only writer.
// tm lock, journal, hook logs and throttle stamps: per host, never synced
/TaskMem/.tm
// per-device Obsidian layout: rewritten on every click, a constant source of conflicts
/.obsidian/workspace.json
/.obsidian/workspace-mobile.json
// dotpm Local API port, token and on/off switch: Linux keeps the API on, Windows keeps it off
/.obsidian/plugins/project-manager/data.json
"""


def patterns(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("//")]


def stignore_check(vault: Path) -> dict:
    """The template and which of its patterns the vault's `.stignore` lacks."""
    path = Path(vault) / ".stignore"
    have = set(patterns(path.read_text(encoding="utf-8"))) if path.is_file() else set()
    return {"path": str(path), "exists": path.is_file(), "template": STIGNORE,
            "missing": [p for p in patterns(STIGNORE) if p not in have]}
