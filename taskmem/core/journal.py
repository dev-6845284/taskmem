"""Write-ahead journal for multi-note ops (Design.md §9.5): `.tm/journal.json`.

A multi-note op (summarise commit, restore) computes every step first, prechecks them, writes the
journal, applies the steps, then removes the journal. If the process dies midway, the next
multi-note op (or `tm doctor --roll-forward`) replays the journal; each step is idempotent.

Step types (paths are vault-relative):
  {"op": "create",     "path", "meta", "body"}
  {"op": "move_write", "src", "dst", "expected_rev", "meta", "body"}
  {"op": "update",     "path", "expected_rev", "meta", "body"}
  {"op": "delete",     "path", "expected_rev"}
"""
from __future__ import annotations

import json
import os

from . import notes
from .clock import now_iso
from .errors import TmError
from .store import Store

JOURNAL = "journal.json"


def _path(store: Store):
    return store.state_dir / JOURNAL


def _rev(store: Store, rel: str):
    p = store.vault / rel
    return notes.read(p).meta.get("rev") if p.exists() else None


def _step_create(store: Store, step: dict):
    p = store.vault / step["path"]
    if p.exists():
        if notes.read(p).meta.get("id") != step["meta"]["id"]:
            raise TmError("E_CONFLICT", f"{step['path']} exists with another id")
        return
    store.write(step["path"], step["meta"], step["body"], create=True)


def _finish_move(store: Store, step: dict) -> bool:
    """True when a crash left dst written (rev + 1) but src not yet removed; removes src."""
    if _rev(store, step["dst"]) == step["expected_rev"] + 1:
        (store.vault / step["src"]).unlink()
        return True
    return False


def _step_move_write(store: Store, step: dict):
    src_rev = _rev(store, step["src"])
    if src_rev is None:
        if (store.vault / step["dst"]).exists():
            return  # already moved
        raise TmError("E_NOT_FOUND", f"{step['src']} vanished mid-commit")
    if src_rev != step["expected_rev"]:
        if _finish_move(store, step):
            return
        raise TmError("E_CONFLICT", f"{step['src']}: rev {src_rev}, expected {step['expected_rev']}")
    if (store.vault / step["dst"]).exists():  # crash after writing dst, before unlinking src
        if _finish_move(store, step):
            return
        raise TmError("E_CONFLICT", f"{step['dst']} already exists")
    store.write_to(step["src"], step["dst"], step["meta"], step["body"], expected_rev=step["expected_rev"])


def _step_update(store: Store, step: dict):
    if _rev(store, step["path"]) == step["expected_rev"] + 1:
        return
    store.write(step["path"], step["meta"], step["body"], expected_rev=step["expected_rev"])


def _step_delete(store: Store, step: dict):
    if (store.vault / step["path"]).exists():
        store.delete(step["path"])


STEPS = {"create": _step_create, "move_write": _step_move_write, "update": _step_update, "delete": _step_delete}


def apply_step(store: Store, step: dict):
    """Apply one step idempotently: a step already applied (by a run that crashed) is a no-op."""
    if step["op"] not in STEPS:
        raise ValueError(f"unknown journal op {step['op']!r}")
    STEPS[step["op"]](store, step)


def precheck(store: Store, steps: list[dict]):
    for s in steps:
        if s["op"] in ("create", "update"):
            store.precheck(s["path"], s["meta"])
        elif s["op"] == "move_write":
            store.precheck(s["dst"], s["meta"])


def run(store: Store, name: str, steps: list[dict]):
    """Precheck, journal, apply, clear. Caller holds the store lock."""
    roll_forward(store)
    precheck(store, steps)
    store.state_dir.mkdir(parents=True, exist_ok=True)
    jp = _path(store)
    tmp = jp.with_suffix(".tmp")
    tmp.write_text(json.dumps({"op": name, "started": now_iso(), "steps": steps}, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, jp)
    for s in steps:
        apply_step(store, s)
    jp.unlink()


def roll_forward(store: Store) -> dict | None:
    """Replay an unfinished journal (idempotent). Returns what was replayed, or None."""
    jp = _path(store)
    if not jp.exists():
        return None
    with store.lock():
        data = json.loads(jp.read_text(encoding="utf-8"))
        for s in data.get("steps", []):
            apply_step(store, s)
        jp.unlink()
        return {"op": data.get("op"), "started": data.get("started"), "steps": len(data.get("steps", []))}
