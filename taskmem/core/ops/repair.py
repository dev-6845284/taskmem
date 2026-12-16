"""`validate --fix` / `tm doctor --fix`: the safe repairs of Design.md §9.4.

Order: roll an unfinished journal forward, sweep this host's stale/ended session nodes, move notes
whose `state` and `Archive/` folder disagree (I7), then one write per note for the field fixes:
  - `g` recomputed (I9; every Store write sets it),
  - a session/sub holding a task it may not hold (not live, task finished/archived/gone) → detach (I5),
  - a session `task` link or tsummary `covers` link to a renamed dotpm task → re-rendered from
    `task_id` / `covers_ids` (F8, I10); tsummary body citations follow,
  - a branch's `active_leaves` cache recomputed.
Every repair is idempotent: a second run finds nothing to do. Everything else is report-only.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .. import journal, links
from ..clock import utc_now
from ..errors import TmError
from ..notes import Note
from ..store import Store
from ..vault import VaultIndex, load
from . import chain
from . import sweep as sw
from .session import detach_meta

InScope = Callable[[str], bool]


def _archive_dst(store: Store, note: Note) -> Path | None:
    """Where the note belongs by I7, or None when it is already there."""
    parts = note.path.relative_to(store.tm_root).parts[:-1]
    if note.meta.get("state") == "archived":
        return None if "Archive" in parts else note.path.parent / "Archive" / note.path.name
    if "Archive" not in parts:
        return None
    return store.tm_root.joinpath(*parts[:parts.index("Archive")]) / note.path.name


def _fix_archive_folders(store: Store, idx: VaultIndex, in_scope: InScope) -> tuple[list[str], list[str]]:
    fixed, not_fixed = [], []
    for note in idx.tm.values():
        rel, dst = idx.rel(note.path), _archive_dst(store, note)
        if dst is None or not in_scope(rel):
            continue
        if dst.exists():
            not_fixed.append(f"{rel}: not moved, {idx.rel(dst)} already exists")
            continue
        store.move(note.path, dst, expected_rev=note.meta.get("rev"))
        fixed.append(f"{rel}: moved to {idx.rel(dst)} (state={note.meta.get('state')})")
    return fixed, not_fixed


# ---- per-note field fixes: (idx, note, meta, body, now) -> (body, [messages]); meta is edited in place
def _fix_g(idx: VaultIndex, note: Note, m: dict, body: str, now: datetime):
    want = f"{m.get('state')}-{m.get('kind')}"
    return body, ([f"g {m.get('g')!r} → {want!r}"] if m.get("g") != want else [])


def _fix_session_task(idx: VaultIndex, note: Note, m: dict, body: str, now: datetime):
    if m.get("kind") not in ("session", "sub") or (m.get("task") is None and m.get("task_id") is None):
        return body, []
    item = idx.task_by_id.get(m.get("task_id") or "")
    usable = item is not None and item.kind == "task" and not item.archived \
        and item.status not in idx.complete_statuses
    if m.get("state") == "live" and usable:
        if links.target(m.get("task")) == item.basename:
            return body, []
        m["task"] = links.render(item.basename)
        return body, [f"task link re-rendered → {item.basename}"]
    why = "node not live" if m.get("state") != "live" else ("task finished" if item else "task not found")
    new, body = detach_meta(Note(note.path, m, body), now, f"(doctor: {why})")
    m.clear()
    m.update(new)
    return body, [f"detached ({why})"]


def relink(body: str, old: str, new: str) -> str:
    """Point every wikilink to `old` (any folder/alias/heading form) at `new`, keeping the rest."""
    pat = re.compile(r"\[\[(?:[^\]|#]*/)?" + re.escape(old) + r"(?:\.md)?((?:#[^|\]]*)?(?:\|[^\]]*)?)\]\]")
    return pat.sub(lambda mm: f"[[{new}{mm.group(1)}]]", body)


def _fix_tsummary_links(idx: VaultIndex, note: Note, m: dict, body: str, now: datetime):
    covers, ids = list(m.get("covers") or []), m.get("covers_ids")
    if m.get("kind") != "tsummary" or not ids or len(ids) != len(covers):
        return body, []
    msgs = []
    for i, tid in enumerate(ids):
        item, old = idx.task_by_id.get(tid), links.target(covers[i])
        if item and item.kind == "task" and old and item.basename != old:
            covers[i] = links.render(item.basename)
            body = relink(body, old, item.basename)
            msgs.append(f"covers {old} → {item.basename} (renamed)")
    if msgs:
        m["covers"] = covers
    return body, msgs


def _leaf_counts(idx: VaultIndex) -> Counter:
    return Counter(links.target(n.meta.get("up")) for n in idx.tm.values()
                   if n.meta.get("kind") == "fact" and n.meta.get("state") == "active")


FIELD_FIXES = (_fix_g, _fix_session_task, _fix_tsummary_links)


def _fix_fields(store: Store, idx: VaultIndex, in_scope: InScope, now: datetime) -> tuple[list[str], list[str]]:
    fixed, not_fixed = [], []
    leaves = _leaf_counts(idx)
    for note in idx.tm.values():
        rel = idx.rel(note.path)
        if not in_scope(rel):
            continue
        m, body, msgs = dict(note.meta), note.body, []
        for fix in FIELD_FIXES:
            body, more = fix(idx, note, m, body, now)
            msgs += more
        if m.get("kind") == "branch" and m.get("state") == "active" \
                and m.get("active_leaves", 0) != leaves[note.basename]:
            msgs.append(f"active_leaves {m.get('active_leaves')!r} → {leaves[note.basename]}")
            m["active_leaves"] = leaves[note.basename]
        if not msgs:
            continue
        try:
            store.write(note.path, m, body, expected_rev=note.meta.get("rev"))
            fixed.append(f"{rel}: " + "; ".join(msgs))
        except TmError as exc:  # another problem in the note blocks the write: report, keep going
            not_fixed.append(f"{rel}: {'; '.join(msgs)} not written ({exc.code}: {exc.message})")
    return fixed, not_fixed


def _vault_wide(store: Store, now: datetime) -> list[str]:
    out = []
    rolled = journal.roll_forward(store)
    if rolled:
        out.append(f"journal rolled forward: {rolled}")
    rep = sw.session_sweep(store, now=now)
    for key in ("staled", "ended", "deleted"):
        out += [f"sweep: {bn} {key}" for bn in rep[key]]
    return out


def run(vault: Path, in_scope: InScope | None = None, now: datetime | None = None,
        vault_wide: bool = True) -> tuple[list[str], list[str]]:
    """Apply the safe repairs; returns (fixed, not_fixed) as human-readable lines."""
    now, store, in_scope = utc_now(now), Store(Path(vault)), in_scope or (lambda _rel: True)
    with store.lock():
        fixed = _vault_wide(store, now) if vault_wide else []
        moved, not_moved = _fix_archive_folders(store, load(store.vault, other_notes=False), in_scope)
        fields, not_written = _fix_fields(store, load(store.vault, other_notes=False), in_scope, now)
        # the one task-note repair: the parent of waves (chain.py, through TaskStore on this store's lock)
        chained, not_chained = chain.relink(store, load(store.vault, other_notes=False)) \
            if vault_wide else ([], [])
    return fixed + moved + fields + chained, not_moved + not_written + not_chained
