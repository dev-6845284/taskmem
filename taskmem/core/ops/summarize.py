"""B3: memory summaries and the memory Archive (Design.md §5, §8 "Memory fact" / "Summary").

memory_summarize is two-phase:
  plan   (deterministic) — pick candidates oldest-first (≤ 25) and return a packet for the LLM;
  commit (deterministic) — check the LLM's bullets (E_SUMMARY), then in one journaled commit write
         `sum-…` with `covers`, and move every covered note to Memory/Archive/ with
         state=archived, up=[[sum-…]] (facts also summary=[[sum-…]]), origin=<old parent>.
A branch target summarises its facts; a trunk target rolls up the active summaries hanging from
the trunk or from its direct branches (the summaries become archived).

memory_restore reverses one note: back to `origin` (or a given branch), out of Archive/, removed
from the summary's covers and citations. The summary keeps its old source_hash, so validate flags
it W_SUMMARY_STALE. A summary left with no covered notes is deleted (its notes are all back).
"""
from __future__ import annotations

from datetime import datetime

from .. import journal, links, notes
from ..clock import local_days_ago, local_today, utc_now
from ..errors import TmError
from ..ids import make_basename, new_id
from ..notes import Note
from ..store import Store
from ..summaries import MAX_BULLET_CHARS, MAX_BULLETS, MAX_COVERS, SINGLE_MAX_BULLETS, check_bullets, source_hash
from ..vault import TM_DIR
from .memory import cap_check, children, clean_title, find_memory, iter_memory, refresh_active_leaves, summary
from .realm import taken_ids

FACT_IDLE_DAYS = 14        # active fact with last_used older than this is a candidate
SUPERSEDED_DAYS = 7        # superseded fact older than this is a candidate (and a trigger)
BRANCH_TRIGGER = 20        # branch ≥ 20 active facts …
BRANCH_IDLE_TRIGGER = 10   # … of which ≥ 10 idle → due
ROLLUP_TRIGGER = 10        # ≥ 10 active summaries under one trunk → roll-up due
OLD_FACT_DAYS = 30         # B11 old-node trigger: a branch with ≥ OLD_MIN facts idle this long is due
OLD_MIN = 3
PACKET_LINES = 5


def _date(value) -> str:
    return str(value or "")[:10]


def _target(store: Store, ref: str) -> Note:
    t = find_memory(store, ref, kinds=("branch", "trunk"))
    if t.meta.get("state") != "active":
        raise TmError("E_STATE", f"{t.basename} is {t.meta.get('state')}")
    return t


def _pool(store: Store, target: Note) -> list[Note]:
    """Everything that may be summarised under the target, regardless of age."""
    realm, bn = target.meta["realm"], target.basename
    if target.meta.get("kind") == "branch":
        return [n for n in iter_memory(store, realm, include_archive=False)
                if n.meta.get("kind") == "fact" and n.meta.get("state") in ("active", "superseded")
                and links.target(n.meta.get("up")) == bn]
    parents = {bn} | {b.basename for b in children(store, realm, bn, "branch")}
    return [n for n in iter_memory(store, realm, include_archive=False)
            if n.meta.get("kind") == "summary" and n.meta.get("state") == "active"
            and links.target(n.meta.get("up")) in parents]


def _eligible(note: Note, now: datetime) -> bool:
    if note.meta.get("kind") == "summary":
        return True
    if note.meta.get("state") == "superseded":
        return _date(note.meta.get("updated")) <= local_days_ago(now, SUPERSEDED_DAYS)
    return _date(note.meta.get("last_used")) <= local_days_ago(now, FACT_IDLE_DAYS)


def _order(note: Note):
    m = note.meta
    return (m.get("state") != "superseded", _date(m.get("last_used") or m.get("created")),
            m.get("created") or "", note.basename)


def select(store: Store, target: Note, force: bool = False, now: datetime | None = None) -> list[Note]:
    """Candidates oldest-first, ≤ 25. force=True ignores the idle-age rule (manual summaries)."""
    now = utc_now(now)
    pool = [n for n in _pool(store, target) if force or _eligible(n, now)]
    return sorted(pool, key=_order)[:MAX_COVERS]


def _packet_item(n: Note) -> dict:
    lines = [ln.rstrip() for ln in n.body.splitlines() if ln.strip()][:PACKET_LINES]
    m = n.meta
    return {"node": n.basename, "id": m.get("id"), "kind": m.get("kind"), "title": m.get("title"),
            "type": m.get("type"), "state": m.get("state"), "last_used": m.get("last_used"),
            "created": m.get("created"), "lines": lines}


def _plan(store: Store, target: Note, force: bool, now: datetime) -> dict:
    cands = select(store, target, force=force, now=now)
    if not cands:
        what = "facts idle ≥ 14 days or superseded ≥ 7 days" if target.meta["kind"] == "branch" \
            else "active summaries"
        raise TmError("E_STATE", f"nothing to summarise under {target.basename} (no {what}; "
                                 "force=true ignores the age rule)")
    covers = [n.basename for n in cands]
    return {
        "mode": "plan", "target": target.basename, "target_kind": target.meta["kind"],
        "realm": target.meta["realm"], "count": len(covers), "covers": covers,
        "candidates": [_packet_item(n) for n in cands],
        "constraints": {"max_bullets": SINGLE_MAX_BULLETS if len(covers) == 1 else MAX_BULLETS,
                        "max_bullet_chars": MAX_BULLET_CHARS,
                        "chars_exclude_links": True, "cite_each_exactly_once": len(covers) != 1,
                        "every_bullet_cites": True, "citations_at_end": True},
        "template": "- <one condensed point, ≤ 200 chars> [[<node>]] [[<node>]]",
        "instructions": ("Write ≤ 15 '- ' bullets that condense the candidates. End each bullet with the "
                         "[[node]] link(s) it condenses; cite every node in `covers` exactly once; add "
                         "nothing the candidates do not say. With a single candidate, write up to 3 bullets, each "
                         "ending with its link. Read a candidate in full with memory_get(id, "
                         "touch=false), which leaves its last_used alone. Then call memory_summarize(target, "
                         "mode='commit', bullets_md=…, covers=<this covers list>)."),
    }


def memory_summarize(store: Store, target: str, mode: str = "plan", bullets_md: str | None = None,
                     covers: list[str] | None = None, title: str | None = None, force: bool = False,
                     now: datetime | None = None) -> dict:
    now = utc_now(now)
    if mode not in ("plan", "commit"):
        raise TmError("E_SCHEMA", "mode must be plan or commit")
    with store.lock():
        journal.roll_forward(store)
        tgt = _target(store, target)
        if mode == "plan":
            return _plan(store, tgt, force, now)
        return _commit(store, tgt, bullets_md or "", covers, title, force, now)


def _chosen_covers(store: Store, tgt: Note, covers: list[str], pool: dict[str, Note]) -> list[Note]:
    """The notes an explicit `covers` list names (basenames, links or ids), all from the pool."""
    by_id = {n.meta.get("id"): n for n in pool.values()}
    chosen, bad = [], []
    for k in (links.target(c) or str(c).strip() for c in covers):
        n = pool.get(k) or by_id.get(k)
        (chosen if n else bad).append(n or k)
    if bad:
        raise TmError("E_SUMMARY", f"not summarisable under {tgt.basename} (not an active/superseded "
                                   f"child, or already archived): {bad}", problems=[f"bad cover {b}" for b in bad])
    if len({n.basename for n in chosen}) != len(chosen):
        raise TmError("E_SUMMARY", "covers lists a note more than once")
    return chosen


def _commit_steps(store: Store, tgt: Note, chosen: list[Note], bullets: list[str], title: str | None,
                  now: datetime) -> tuple[list[dict], str]:
    """Journal steps: create the summary, then move every covered note to Archive/. Returns (steps, period)."""
    realm = tgt.meta["realm"]
    stitle = clean_title(title or f"{tgt.meta.get('title')} summary {local_today(now)}")
    sid = new_id(taken_ids(store))
    sbn = make_basename("summary", stitle, sid)
    starts = sorted(_date(n.meta.get("created")) for n in chosen)
    ends = sorted(max(_date(n.meta.get("last_used")), _date(n.meta.get("updated"))) for n in chosen)
    period = f"{starts[0]}..{max(ends[-1], starts[0])}"
    smeta = {"tmv": 1, "id": sid, "kind": "summary", "state": "active", "realm": realm, "title": stitle,
             "aliases": [stitle], "up": links.render(tgt.basename),
             "covers": [links.render(n.basename) for n in chosen], "period": period,
             "source_hash": source_hash(chosen)}
    mem_dir = f"{TM_DIR}/{realm}/Memory"
    steps = [{"op": "create", "path": f"{mem_dir}/{sbn}.md", "meta": smeta, "body": "\n".join(bullets) + "\n"}]
    for n in chosen:
        meta = {**n.meta, "state": "archived", "up": links.render(sbn), "origin": links.target(n.meta.get("up"))}
        if n.meta.get("kind") == "fact":
            meta["summary"] = links.render(sbn)
        src = n.path.relative_to(store.vault).as_posix()
        steps.append({"op": "move_write", "src": src, "dst": f"{mem_dir}/Archive/{n.path.name}",
                      "expected_rev": n.meta["rev"], "meta": meta, "body": n.body})
    return steps, period


def _commit(store: Store, tgt: Note, bullets_md: str, covers: list[str] | None, title: str | None,
            force: bool, now: datetime) -> dict:
    if covers is None:
        chosen = select(store, tgt, force=force, now=now)
    else:
        chosen = _chosen_covers(store, tgt, covers, {n.basename: n for n in _pool(store, tgt)})
    if not chosen:
        raise TmError("E_STATE", f"nothing to summarise under {tgt.basename}")
    if len(chosen) > MAX_COVERS:
        raise TmError("E_SUMMARY", f"{len(chosen)} covered notes (max {MAX_COVERS} per summary)")
    cover_bns = [n.basename for n in chosen]
    bullets, problems = check_bullets(bullets_md, cover_bns)
    if problems:
        raise TmError("E_SUMMARY", "; ".join(problems[:6]), problems=problems, covers=cover_bns)
    steps, period = _commit_steps(store, tgt, chosen, bullets, title, now)
    journal.run(store, "memory_summarize", steps)
    if tgt.meta.get("kind") == "branch":
        refresh_active_leaves(store, notes.read(tgt.path))
    note = notes.read(store.vault / steps[0]["path"])
    return summary(note, store, created=True, covers=cover_bns, bullets=len(bullets), period=period)


# ---- restore ------------------------------------------------------------------------------------
def _uncover(store: Store, sumnote: Note, child_bn: str, child_title: str, steps: list[dict]):
    """Steps that drop `child_bn` from a summary's covers and citations (recursive when the
    summary empties: it is deleted and dropped from its own roll-up)."""
    covers = [c for c in sumnote.meta.get("covers") or [] if links.target(c) != child_bn]
    rel = sumnote.path.relative_to(store.vault).as_posix()
    if covers:
        body = sumnote.body
        for m in list(links.INLINE_LINK_RE.finditer(body)):
            if m.group(1).strip().rsplit("/", 1)[-1] == child_bn:
                body = body.replace(m.group(0), f"(restored: {child_title})")
        steps.append({"op": "update", "path": rel, "expected_rev": sumnote.meta["rev"],
                      "meta": {**sumnote.meta, "covers": covers}, "body": body})
        return
    steps.append({"op": "delete", "path": rel, "expected_rev": sumnote.meta["rev"]})
    if sumnote.meta.get("state") == "archived":
        parent = find_memory(store, sumnote.meta.get("up") or "", kinds=("summary",))
        _uncover(store, parent, sumnote.basename, sumnote.meta.get("title") or sumnote.basename, steps)


def memory_restore(store: Store, ref: str, branch: str | None = None, now: datetime | None = None) -> dict:
    """archived → active (fact: superseded again if it has superseded_by)."""
    now = utc_now(now)
    with store.lock():
        journal.roll_forward(store)
        note = find_memory(store, ref, kinds=("fact", "summary"))
        if note.meta.get("state") != "archived":
            raise TmError("E_STATE", f"{note.basename} is {note.meta.get('state')}, not archived")
        kind = note.meta["kind"]
        sumnote = find_memory(store, note.meta.get("up") or "", kinds=("summary",))
        dest_ref = branch or note.meta.get("origin") or (sumnote.meta.get("up") if kind == "fact" else None)
        if not dest_ref:
            raise TmError("E_STATE", f"{note.basename} has no origin; pass branch=")
        dest = find_memory(store, dest_ref, kinds=("branch",) if kind == "fact" else ("branch", "trunk"))
        if dest.meta.get("state") != "active":
            raise TmError("E_STATE", f"{dest.basename} is {dest.meta.get('state')}; pass another branch=")
        if dest.meta.get("realm") != note.meta.get("realm"):
            raise TmError("E_INVARIANT", "restore stays inside the note's realm")
        warnings = cap_check(store, dest, "fact") if kind == "fact" else []
        meta = {k: v for k, v in note.meta.items() if k != "origin"}
        meta["up"] = links.render(dest.basename)
        if kind == "fact":
            meta["state"] = "superseded" if meta.get("superseded_by") else "active"
            meta["summary"] = None
            meta["last_used"] = local_today(now)
        else:
            meta["state"] = "active"
        src = note.path.relative_to(store.vault).as_posix()
        dst = f"{TM_DIR}/{note.meta['realm']}/Memory/{note.path.name}"
        steps = [{"op": "move_write", "src": src, "dst": dst, "expected_rev": note.meta["rev"],
                  "meta": meta, "body": note.body}]
        _uncover(store, sumnote, note.basename, note.meta.get("title") or note.basename, steps)
        journal.run(store, "memory_restore", steps)
        if dest.meta.get("kind") == "branch":
            refresh_active_leaves(store, notes.read(dest.path))
        deleted = [s["path"].rsplit("/", 1)[-1][:-3] for s in steps if s["op"] == "delete"]
        restored = notes.read(store.vault / dst)
        return summary(restored, store, summary_note=sumnote.basename, summary_deleted=deleted,
                       warnings=warnings)


# ---- triggers (doctor --plan-archive) -----------------------------------------------------------
def archive_plan(store: Store, realm: str | None = None, now: datetime | None = None) -> list[dict]:
    """Branches and trunks whose §5 trigger fires (read-only)."""
    now = utc_now(now)
    idle_cut, sup_cut = local_days_ago(now, FACT_IDLE_DAYS), local_days_ago(now, SUPERSEDED_DAYS)
    old_cut = local_days_ago(now, OLD_FACT_DAYS)
    out = []
    for n in iter_memory(store, realm, include_archive=False):
        kind = n.meta.get("kind")
        if n.meta.get("state") != "active" or kind not in ("branch", "trunk"):
            continue
        if kind == "branch":
            facts = _pool(store, n)
            active = [f for f in facts if f.meta.get("state") == "active"]
            idle = [f for f in active if _date(f.meta.get("last_used")) <= idle_cut]
            old_sup = [f for f in facts if f.meta.get("state") == "superseded"
                       and _date(f.meta.get("updated")) <= sup_cut]
            reasons = []
            if len(active) >= BRANCH_TRIGGER and len(idle) >= BRANCH_IDLE_TRIGGER:
                reasons.append(f"{len(active)} active facts, {len(idle)} idle ≥ {FACT_IDLE_DAYS} d")
            old = [f for f in active if _date(f.meta.get("last_used")) <= old_cut]
            if len(old) >= OLD_MIN and not reasons:
                reasons.append(f"{len(old)} facts idle ≥ {OLD_FACT_DAYS} d")
            if old_sup:
                reasons.append(f"{len(old_sup)} superseded ≥ {SUPERSEDED_DAYS} d")
            if reasons:
                out.append({"target": n.basename, "kind": "branch", "realm": n.meta["realm"],
                            "title": n.meta.get("title"), "reason": "; ".join(reasons),
                            "candidates": min(len(idle) + len(old_sup), MAX_COVERS)})
        else:
            sums = _pool(store, n)
            if len(sums) >= ROLLUP_TRIGGER:
                out.append({"target": n.basename, "kind": "trunk", "realm": n.meta["realm"],
                            "title": n.meta.get("title"), "reason": f"{len(sums)} active summaries → roll-up",
                            "candidates": min(len(sums), MAX_COVERS)})
    return out
