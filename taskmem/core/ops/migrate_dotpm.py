"""`tm migrate dotpm`: give every dotpm note under Projects/ the tm envelope.

The migration is a textual insert of three lines (`tmv: 1`, `kind: "<kind>"`, `rev: 1`) before the closing
`---` of each project, wave and task note; every other byte stays. It also writes
`TaskMem/_meta/task-settings.md` (statuses and priorities from the plugin's data.json, never its token).
`plan` writes nothing; `apply` re-checks each note under the Store lock and is idempotent; `revert`
removes the envelope lines and the settings note. `snapshot` is the read-only dump of the dotpm API
that `--against` compares with (the one place besides the B4 tests that uses DotpmClient).

The guard refuses to write while `.tm/journal.json` is pending or while dotpm may still be running for
this vault (`migrate_guard`): the plugin could rewrite notes under the migration.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from .. import notes, tasksettings
from ..clock import now_iso
from ..dotpm import DotpmClient
from ..errors import TmError
from ..store import Store
from ..taskfront import emit_line, key_blocks
from ..tasknotes import ENVELOPE, PROJECTS_DIR, kind_of
from ..taskstore import TaskStore
from ..vault import CONFLICT_RE
from . import migrate_guard
from . import migrate_verify as mv

SETTINGS_NOTE = tasksettings.SETTINGS_NOTE


# ---- text --------------------------------------------------------------------------------------
def _fence_end(text: str) -> int:
    """Offset of the closing `---` line of the frontmatter (FrontmatterError when there is none)."""
    fm, _ = notes.split(text)
    if fm is None:
        raise notes.FrontmatterError("no frontmatter")
    return len(text.split("\n", 1)[0]) + 1 + len(fm)


def insert_envelope(text: str, kind: str) -> str:
    end = _fence_end(text)
    nl = "\r\n" if text.startswith("---\r\n") else "\n"
    lines = "".join(emit_line(k, v) for k, v in (("tmv", 1), ("kind", kind), ("rev", 1)))
    lead = "" if end == 0 or text[end - 1] == "\n" else nl
    return text[:end] + lead + lines.replace("\n", nl) + text[end:]


def strip_envelope(text: str) -> str | None:
    """The note without its top-level tmv/kind/rev lines; None when it has none."""
    fm, _ = notes.split(text)
    if fm is None:
        return None
    blocks = key_blocks(fm)
    drop = [blocks[k] for k in ENVELOPE if k in blocks]
    if not drop:
        return None
    start = len(text.split("\n", 1)[0]) + 1
    new_fm = fm
    for block in drop:
        new_fm = new_fm.replace(block, "", 1)
    return text[:start] + new_fm + text[start + len(fm):]


def _read(path: Path) -> str:
    """The note's exact text: CRLF stays CRLF (Path.read_text would turn it into LF, so the rewrite and
    the revert would not keep every byte)."""
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


# ---- plan ----------------------------------------------------------------------------------------
def _task_files(vault: Path):
    root = vault / PROJECTS_DIR
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for f in sorted(filenames):
            if f.endswith(".md") and not CONFLICT_RE.search(f):
                yield Path(dirpath) / f


def _plan_note(vault: Path, path: Path) -> dict | None:
    """One note's step: {"rel", "kind", "action": migrate|skip, "old", "new", "problems"}; None if not dotpm."""
    rel = path.relative_to(vault).as_posix()
    try:
        old = _read(path)
        meta = notes.parse(old, path).meta
    except (OSError, UnicodeDecodeError, notes.FrontmatterError):
        return None
    kind = kind_of(meta)
    if kind is None:
        return None
    have = [k for k in ENVELOPE if k in meta]
    if len(have) == len(ENVELOPE):
        return {"rel": rel, "kind": kind, "action": "skip", "old": old, "new": old, "problems": []}
    if have:
        return {"rel": rel, "kind": kind, "action": "skip", "old": old, "new": old,
                "problems": [f"partial envelope ({', '.join(have)})"]}
    new = insert_envelope(old, kind)
    return {"rel": rel, "kind": kind, "action": "migrate", "old": old, "new": new,
            "problems": note_diff(old, new, kind)}


def note_diff(old: str, new: str, kind: str) -> list[str]:
    """§5.3 item 2 for one note: frontmatter minus the envelope and the body are unchanged."""
    a, b = notes.parse(old), notes.parse(new)
    problems = []
    if {k: v for k, v in b.meta.items() if k not in ENVELOPE} != a.meta:
        problems.append("frontmatter values changed")
    if a.body != b.body:
        problems.append("body changed")
    if (b.meta.get("tmv"), b.meta.get("kind"), b.meta.get("rev")) != (1, kind, 1):
        problems.append("envelope not read back")
    return problems


def plan(vault: Path) -> dict:
    vault = Path(vault)
    steps = [s for s in (_plan_note(vault, p) for p in _task_files(vault)) if s is not None]
    settings = tasksettings.load(vault)
    settings_action = "exists" if (vault / SETTINGS_NOTE).is_file() else "create"
    return {"vault": str(vault), "steps": steps, "settings": settings, "settings_action": settings_action,
            "settings_source": settings["source"]}


def plan_summary(p: dict) -> dict:
    steps = p["steps"]
    return {"notes": len(steps), "migrate": sum(s["action"] == "migrate" for s in steps),
            "already": sum(s["action"] == "skip" for s in steps),
            "problems": [{"path": s["rel"], "problems": s["problems"]} for s in steps if s["problems"]],
            "settings_note": p["settings_action"], "settings_source": p["settings_source"]}


# ---- writes ----------------------------------------------------------------------------------------
def _write(path: Path, text: str):
    mode = path.stat().st_mode & 0o777 if path.exists() else None
    Store.atomic_write(path, text)
    if mode is not None:
        os.chmod(path, mode)


def _replace_all(store: Store, pairs: list[tuple[str, str, str]]) -> int:
    """(rel, expected old text, new text): every note re-read under the lock; a changed note → E_CONFLICT
    before anything is written."""
    for rel, old, _ in pairs:
        if _read(store.vault / rel) != old:
            raise TmError("E_CONFLICT", f"{rel} changed since the plan; run the migration again")
    for rel, _, new in pairs:
        _write(store.vault / rel, new)
    return len(pairs)


def apply(store: Store, p: dict, env: dict | None = None) -> dict:
    """Write the plan under the Store lock. Refuses on plan problems, a pending journal or live dotpm."""
    if plan_summary(p)["problems"]:
        raise TmError("E_STATE", "the dry run has problems; fix them first", problems=plan_summary(p)["problems"])
    guard = migrate_guard.check(store, env)
    with store.lock():
        t0 = time.monotonic()
        migrate_guard.check_journal(store)
        pairs = [(s["rel"], s["old"], s["new"]) for s in p["steps"] if s["action"] == "migrate"]
        written = _replace_all(store, pairs)
        settings = store.vault / SETTINGS_NOTE
        created = not settings.exists()
        if created:
            _write(settings, tasksettings.settings_note_text(p["settings"]))
        held_ms = round((time.monotonic() - t0) * 1000)
    return {"migrated": written, "settings_note_created": created, "lock_held_ms": held_ms, "guard": guard,
            "at": now_iso()}


def revert(store: Store, env: dict | None = None) -> dict:
    """Remove the envelope lines from every task-family note and delete task-settings.md."""
    guard = migrate_guard.check(store, env)
    with store.lock():
        migrate_guard.check_journal(store)
        pairs, touched = [], 0
        for path in _task_files(store.vault):
            text = _read(path)
            new = strip_envelope(text)
            if new is not None and kind_of(notes.parse(new).meta):
                pairs.append((path.relative_to(store.vault).as_posix(), text, new))
                touched += (notes.parse(text).meta.get("rev") or 1) > 1
        written = _replace_all(store, pairs)
        settings = store.vault / SETTINGS_NOTE
        removed = settings.exists()
        if removed:
            settings.unlink()
    return {"reverted": written, "written_since_migration": touched, "settings_note_removed": removed,
            "guard": guard}


# ---- the snapshot of the dotpm API ---------------------------------------------------------------------
def snapshot(vault: Path, client: DotpmClient | None = None) -> dict:
    """Every project (list and full record) and every project's tasks, archived included, read from the
    running dotpm API with GETs only."""
    c = client or DotpmClient(Path(vault), cli_fallback=False, timeout=10)
    projects = c.list_projects(include_archived=True)
    details = {p["id"]: c.get_project(p["id"]) for p in projects}
    tasks = {p["id"]: c.list_tasks(p["id"], include_archived=True) for p in projects}
    return {"taken": now_iso(), "projects": projects, "project_details": details, "tasks": tasks}


# ---- the report (§5.3) -----------------------------------------------------------------------------------
def _problems(rep: dict) -> list[str]:
    out = [f"{len(rep['plan']['problems'])} note(s) with plan problems"] if rep["plan"]["problems"] else []
    if rep["counts"]["before"] != rep["counts"]["after"]:
        out.append("counts differ before/after")
    if rep["links"]["after"]["unresolved"] > rep["links"]["before"]["unresolved"]:
        out.append("new unresolved wikilinks")
    if rep["validate"]["errors"]:
        out.append(f"tm validate: {rep['validate']['errors']} error(s)")
    if rep.get("parity") and rep["parity"]["diffs"]:
        out.append(f"API parity: {len(rep['parity']['diffs'])} diff(s)")
    return out


def dry_run(vault: Path) -> tuple[dict, dict]:
    """(plan, report): what --apply would write, verified on the planned texts; writes nothing."""
    p = plan(vault)
    texts = {rel: text for rel, text in mv.link_texts(vault)}
    planned = {**texts, **{s["rel"]: s["new"] for s in p["steps"]}}
    rep = {"mode": "dry-run", "plan": plan_summary(p),
           "counts": {"before": mv.counts(mv.vault_metas(vault)), "after": mv.counts(mv.planned_metas(p["steps"]))},
           "links": {"before": mv.links(vault, texts.items()), "after": mv.links(vault, planned.items())},
           "validate": mv.validation(vault)}
    return p, rep


def after_apply(vault: Path, before: dict, applied: dict) -> dict:
    """The report after --apply: the files on disk, plus a fresh plan that must find nothing to do."""
    again = plan_summary(plan(vault))
    rep = {"mode": "apply", "applied": applied, "plan": again,
           "counts": {"before": before["counts"]["before"], "after": mv.counts(mv.vault_metas(vault))},
           "links": {"before": before["links"]["before"], "after": mv.links(vault)},
           "validate": mv.validation(vault)}
    if again["migrate"]:
        rep.setdefault("extra_problems", []).append(f"{again['migrate']} note(s) still without the envelope")
    return rep


def finish(rep: dict, store: Store, snap: dict | None) -> dict:
    """Add --against parity (a TaskStore without the disk cache) and the problem list."""
    if snap is not None:
        rep["parity"] = mv.parity(TaskStore(store, cache=False), snap)
    rep["problems"] = _problems(rep) + rep.pop("extra_problems", [])
    rep["clean"] = not rep["problems"]
    return rep
