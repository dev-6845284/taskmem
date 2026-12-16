"""`tm upgrade`: bring a vault to the shape this tool writes (vault-upgrade design §5.2).

  plan    (default) writes nothing: recorded and inferred version, the pending steps with their plans, the
          record action, problems.
  apply   refuses on problems or a pending journal, runs the step guards, takes a verified backup
          (`tm backup create`, trial restore on), then per step under the lock: re-plan, apply, verify
          (task counts, tm note counts, unresolved links, validate errors, a fresh plan finds nothing left);
          a step that fails verification is reverted when it can be and nothing is recorded. The record is
          written last, so a crash leaves the step to be redone (steps are idempotent). A second apply finds
          nothing pending and writes nothing.
  revert  undoes the last recorded step (dry run unless apply=True), backup first; the record loses that
          entry and is removed when none is left, so a full revert is byte-identical.
"""
from __future__ import annotations

import time
from collections import Counter
from pathlib import Path

from ... import __version__
from ..clock import now_iso
from ..errors import TmError
from ..store import Store
from ..vault import load
from ..vaultmeta import VAULT_VERSION, infer, read_record, versions, write_record
from . import backup as bk
from . import migrate_guard
from . import migrate_verify as mv
from . import upgrade_steps as us

STAMP = "stamp"   # the record-only entry for a vault already at the current shape


def _current(vault: Path, target: int) -> dict:
    rec = read_record(vault)
    found = infer(vault)
    current = rec["vault_version"] if rec else found["version"]
    problems = []
    if found["newer_tmv"]:
        problems.append(f"{len(found['newer_tmv'])} note(s) carry a tmv newer than this tool: {found['newer_tmv'][:3]}")
    if rec and found["version"] < min(rec["vault_version"], 1):
        problems.append(f"the record says {rec['vault_version']} but {found['bare']} task note(s) have no envelope")
    if found["partial"]:
        problems.append(f"{len(found['partial'])} task note(s) with a partial envelope: {found['partial'][:3]}")
    if current > target or found["newer_tmv"]:
        raise TmError("E_CONTRACT_VERSION", f"vault version {current} is newer than this tool ({target}): "
                      "update TaskMem", **versions(vault))
    return {"record": rec, "inferred": found, "current": current, "problems": problems}


def plan(vault: Path, registry=us.REGISTRY, target: int = VAULT_VERSION) -> dict:
    vault = Path(vault)
    cur = _current(vault, target)
    steps = us.pending(registry, cur["current"], target)
    reached = steps[-1].to_version if steps else cur["current"]
    if reached != target:
        raise TmError("E_INTERNAL", f"no upgrade path from vault version {cur['current']} to {target}")
    planned = []
    for step in steps:
        sp = step.plan(vault)
        planned.append({"id": step.id, "from": step.from_version, "to": step.to_version, "title": step.title,
                        "changes": sp["changes"], "problems": sp["problems"], "detail": sp.get("detail")})
    action = "update" if steps else "create" if cur["record"] is None else "none"
    problems = cur["problems"] + [f"{s['id']}: {p}" for s in planned for p in s["problems"]]
    return {"vault": str(vault), "tool": versions(), "recorded": (cur["record"] or {}).get("vault_version"),
            "inferred": cur["inferred"]["version"], "current": cur["current"], "target": target,
            "steps": planned, "record_action": action, "pending": action != "none", "problems": problems,
            "clean": not problems}


# ---- verification ---------------------------------------------------------------------------------------
def snapshot(vault: Path) -> dict:
    """What an upgrade step must not lose: task-family counts, tm note counts by kind, links, validate."""
    idx = load(vault, other_notes=False)
    return {"tasks": mv.counts(mv.vault_metas(vault)),
            "tm": dict(sorted(Counter(n.meta.get("kind") for n in idx.tm.values()).items())),
            "links": mv.links(vault), "validate": mv.validation(vault)}


def compare(before: dict, after: dict) -> list[str]:
    out = []
    for key in ("tasks", "tm"):
        if before[key] != after[key]:
            out.append(f"{key} counts changed: {before[key]} -> {after[key]}")
    if after["links"]["unresolved"] > before["links"]["unresolved"]:
        out.append(f"unresolved links {before['links']['unresolved']} -> {after['links']['unresolved']}")
    if after["validate"]["errors"] > before["validate"]["errors"]:
        out.append(f"validate errors {before['validate']['errors']} -> {after['validate']['errors']}")
    return out


def _backup(store: Store, dest) -> str:
    """A verified backup; archives are named by the second, so a second one in the same second waits."""
    for attempt in range(3):
        try:
            return bk.backup_create(store, dest)["archive"]
        except TmError as exc:
            if exc.code != "E_CONFLICT" or attempt == 2:
                raise
            time.sleep(1.0)
    raise AssertionError("unreachable")


# ---- apply ----------------------------------------------------------------------------------------------
def _entry(step_id: str, from_v: int, to_v: int) -> dict:
    return {"id": step_id, "from": from_v, "to": to_v, "date": now_iso(), "tool": __version__}


def _run_step(store: Store, step: us.Step, rec: dict) -> dict:
    with store.lock():
        before = snapshot(store.vault)
        sp = step.plan(store.vault)
        if sp["problems"]:
            raise TmError("E_STATE", f"{step.id}: the plan has problems; nothing written", problems=sp["problems"])
        result = step.apply(store, sp)
        problems = compare(before, snapshot(store.vault))
        left = step.plan(store.vault)["changes"]
        if left:
            problems.append(f"{left} change(s) still pending after apply")
        if problems:
            reverted = step.revert(store) if step.revert else None
            raise TmError("E_STATE", f"{step.id}: verification failed; "
                          + ("the step was reverted" if reverted is not None else "restore the backup"),
                          problems=problems)
        rec["applied"].append(_entry(step.id, step.from_version, step.to_version))
        rec["vault_version"] = step.to_version
        write_record(store, rec["vault_version"], rec["applied"])
    return {"id": step.id, "changes": sp["changes"], "result": _brief(result)}


def _brief(result) -> dict:
    return {k: v for k, v in (result or {}).items() if isinstance(v, (int, str, bool, float))}


def apply(store: Store, registry=us.REGISTRY, target: int = VAULT_VERSION, backup_dest=None) -> dict:
    p = plan(store.vault, registry, target)
    if p["problems"]:
        raise TmError("E_STATE", "the dry run has problems; nothing was written", problems=p["problems"])
    if not p["pending"]:
        return {**p, "mode": "apply", "backup": None, "applied": [], "changed": False}
    migrate_guard.check_journal(store)
    steps = us.pending(registry, p["current"], target)
    for step in steps:
        if step.guard:
            step.guard(store)
    backup = _backup(store, backup_dest)
    rec = read_record(store.vault) or {"vault_version": p["current"], "applied": []}
    rec = {"vault_version": rec["vault_version"], "applied": list(rec["applied"])}
    done = []
    try:
        for step in steps:
            done.append(_run_step(store, step, rec))
        if not steps:
            with store.lock():
                rec["applied"].append(_entry(STAMP, p["current"], p["current"]))
                write_record(store, p["current"], rec["applied"])
    except TmError as exc:
        exc.data["backup"] = backup
        raise
    after = plan(store.vault, registry, target)
    return {**after, "mode": "apply", "backup": backup, "applied": done, "changed": True}


# ---- revert ---------------------------------------------------------------------------------------------
def revert(store: Store, registry=us.REGISTRY, *, apply: bool = False, backup_dest=None) -> dict:
    rec = read_record(store.vault)
    if not rec or not rec["applied"]:
        raise TmError("E_STATE", "nothing to revert: the vault has no upgrade record")
    last = rec["applied"][-1]
    step = None if last["id"] == STAMP else us.by_id(registry, last["id"])
    if last["id"] != STAMP and (step is None or step.revert is None):
        raise TmError("E_STATE", f"{last['id']} has no revert: restore the backup taken before it "
                      "(tm backup list; tm backup restore <archive> --to <new folder>)")
    out = {"mode": "revert" if apply else "revert-dry-run", "step": last, "to_version": last["from"]}
    if not apply:
        return out
    migrate_guard.check_journal(store)
    if step and step.guard:
        step.guard(store)
    out["backup"] = _backup(store, backup_dest)
    with store.lock():
        out["result"] = _brief(step.revert(store)) if step else {}
        write_record(store, last["from"], rec["applied"][:-1])
    return out
