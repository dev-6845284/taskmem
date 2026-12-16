"""Synthetic vaults of every past shape for `tm upgrade` (vault-upgrade design §1.3). Invented text only.

  v0: the dotpm era - tm notes (tmv 1, every memory and session kind, from conftest.base_spec) next to
      the real dotpm note shapes of taskworld.py without the tm envelope, statuses in dotpm's data.json;
  v1: the native task store - v0 after `tm migrate dotpm` (the code that made the live vault), no record.
"""
from __future__ import annotations

import json
from pathlib import Path

import conftest
import taskworld as tw

from taskmem.core import notes
from taskmem.core.ops import migrate_dotpm as md
from taskmem.core.ops import migrate_guard
from taskmem.core.store import Store

STATUSES = [{"id": "todo", "label": "To Do", "color": "#111111", "icon": "", "complete": False},
            {"id": "in-progress", "label": "Doing", "color": "#222222", "icon": "", "complete": False},
            {"id": "done", "label": "Done", "color": "#333333", "icon": "", "complete": True},
            {"id": "cancelled", "label": "Dropped", "color": "#444444", "icon": "", "complete": True}]
# conftest's tm notes point at its own tiny dotpm notes; point them at the taskworld shapes instead
RELINK = {"[[Core]]": f"[[{tw.CORE}]]", "[[W01 wave]]": f"[[{tw.W2}]]",
          "[[open-task]]": f"[[{tw.basename_of('empty')}]]", "[[done-task]]": f"[[{tw.basename_of('old')}]]",
          "t2done": tw.IDS["old"],
          "t1open": tw.IDS["empty"]}


def _relink(text: str) -> str:
    for old, new in RELINK.items():
        text = text.replace(old, new)
    return text


def v0(root: Path, port: int) -> Path:
    tw.build(root)
    (root / "TaskMem/.tm").mkdir(parents=True)
    (root / "TaskMem/.tm/lock").touch()
    (root / "TaskMem/Design.md").write_text("# Design (no tm frontmatter)\n", encoding="utf-8")
    for basename, (folder, meta, body) in conftest.base_spec().items():
        p = root / folder / f"{basename}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(_relink(notes.serialize(meta, body)), encoding="utf-8")
    data = root / migrate_guard.DATA
    data.parent.mkdir(parents=True, exist_ok=True)
    data.write_text(json.dumps({"localApiEnabled": True, "localApiPort": port, "localApiToken": "synthetic",
                                "statuses": STATUSES}), encoding="utf-8")
    return root


def v1(root: Path, port: int) -> Path:
    v0(root, port)
    p, _ = md.dry_run(root)
    md.apply(Store(root), p, env={})
    return root
