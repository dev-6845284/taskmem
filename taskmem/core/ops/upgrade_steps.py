"""The ordered registry of vault upgrade steps (vault-upgrade design §5.1).

A step moves the vault from `from_version` to `to_version`. `plan(vault)` writes nothing and returns
{"changes": n, "problems": [...], "detail": {...}, "data": <whatever apply needs>}; `apply(store, plan)` runs
under the store lock and is idempotent per note; `revert(store)` undoes it (None = only the backup can);
`guard(store)` is an extra pre-check run before the backup is taken.

Shipped steps:
  m001-dotpm-envelope (0 → 1): `tm migrate dotpm` - the tm envelope on every task-family note and
  TaskMem/_meta/task-settings.md.
Tests add synthetic steps by passing their own registry; the shipped REGISTRY never holds them.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..store import Store
from . import migrate_dotpm as md
from . import migrate_guard


@dataclass(frozen=True)
class Step:
    id: str
    from_version: int
    to_version: int
    title: str
    plan: Callable[[Path], dict]
    apply: Callable[[Store, dict], dict]
    revert: Callable[[Store], dict] | None = None
    guard: Callable[[Store], object] | None = None


def _m001_plan(vault: Path) -> dict:
    p, rep = md.dry_run(vault)
    summary = md.plan_summary(p)
    problems = md.finish(rep, None, None)["problems"]
    changes = summary["migrate"] + (summary["settings_note"] == "create" and summary["migrate"] > 0)
    return {"changes": changes, "problems": problems, "detail": summary, "data": p}


def _m001_apply(store: Store, plan: dict) -> dict:
    return md.apply(store, plan["data"])


M001 = Step("m001-dotpm-envelope", 0, 1, "task notes get the tm envelope (tmv, kind, rev) and task-settings.md",
            _m001_plan, _m001_apply, md.revert, migrate_guard.check)

REGISTRY: tuple[Step, ...] = (M001,)


def by_id(registry, step_id: str) -> Step | None:
    return next((s for s in registry if s.id == step_id), None)


def pending(registry, current: int, target: int) -> list[Step]:
    """The chain of steps from `current` up to `target`, in order (a gap in the chain is a bug: E_INTERNAL
    is raised by the caller when the chain does not reach `target`)."""
    out, at = [], current
    for step in sorted(registry, key=lambda s: s.from_version):
        if step.from_version == at and step.to_version <= target:
            out.append(step)
            at = step.to_version
    return out
