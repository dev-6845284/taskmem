"""Task waves (Design.md §3.4, §4, §5 "Task waves"): wave_open and wave_archive.

wave_open opens the next wave `<CODE>-W<nn> <label>` as a dotpm sub-project of a task core.

wave_archive is two-phase, like memory_summarize:
  plan   (deterministic) — check the wave is closed (every task finished; the last `completed`
         ≥ 7 days ago unless force) and return a packet: each task's title, status, deliverable
         and the first lines of its latest `## Summary` / `## Findings`.
  commit (deterministic) — check the agent's bullets (E_SUMMARY), write `Summaries/tsum-…`
         (up = core project, wave = the wave, covers = every task basename, covers_ids = dotpm ids),
         **then** `archive_project(wave)`. dotpm archiving moves no files (F15), so the links hold.
Commit is idempotent per wave: a re-run after a failed archive call finds the tsummary by its
`wave` link and only archives.
"""
from __future__ import annotations

import re
from datetime import datetime

from .. import links, notes
from ..clock import local_days_ago, utc_now
from ..errors import TmError
from ..ids import ascii_fold, check_title, make_basename, new_id
from ..notes import Note
from ..store import Store
from ..summaries import MAX_BULLET_CHARS, TS_MAX_BULLETS, check_tbullets
from ..vault import TM_DIR
from .chain import WAVE_RE, api_core, api_waves, relink_live
from .memory import clean_title, summary
from .realm import find_realm, link_core_to_realm, realm_for_core, taken_ids
from .task_records import basename, field, is_finished, proj_ref, sections
from .wave_groups import clean_kind, kind_counts, kind_warnings, match_kind, stored_kind

CLOSED_DAYS = 7      # §4/§5: a wave is archived 7 days after its last task finished
PACKET_LINES = 6
_CODE_RE = re.compile(r"^[A-Z][A-Z0-9]{0,5}$")


# ---- wave_open -------------------------------------------------------------------------------
def core_code(title: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z0-9]+", ascii_fold(title)) if len(w) >= 2]
    code = "".join(w[0] for w in words[:2]).upper() or "W"
    return code if code[0].isalpha() else "C" + code


def _open_core(client, core_project_id: str) -> dict:
    core = client.get_project(core_project_id)
    if core.get("parentId"):
        raise TmError("E_STATE", f"{core['title']!r} is a sub-project; waves open under a task core (top level)")
    if core.get("archived"):
        raise TmError("E_STATE", f"task core {core['title']!r} is archived")
    return core


def _core_waves(client, core: dict) -> list[tuple[int, str | None, dict]]:
    """(number, code or None, project) of every wave of the core (chained, any depth), archived too."""
    return api_waves(client.list_projects(include_archived=True) or [], core["id"])


def _numbered_waves(client, core: dict) -> list[tuple[int, str, dict]]:
    """The `<CODE>-W<nn>` waves of `_core_waves`."""
    return [w for w in _core_waves(client, core) if w[1]]


def _same_open_wave(numbered: list[tuple[int, str, dict]], label: str, code: str) -> dict | None:
    for n, c, w in numbered:
        rest = (w.get("title") or "")[len(f"{c}-W{n:02d}"):].strip()
        if not w.get("archived") and rest == label and c == code:
            return w
    return None


def _kind_result(waves: list[dict], wave: dict | None, kind: str | None) -> dict:
    """work_kind / kinds / warnings of the opened wave. `waves` = the core's waves before this call,
    `wave` = the one of them being reopened (None for a new wave), `kind` = the kind it has now."""
    others = [w.get("work_kind") for w in waves if wave is None or w["id"] != wave["id"]]
    return {"work_kind": kind, "kinds": kind_counts([*others, kind]),
            "warnings": kind_warnings(kind, kind_counts(others), len(others) + 1)}


def _reopen(client, waves: list[dict], wave: dict, kind: str | None) -> dict:
    """An open wave with this label exists: fill a missing (or unusable) kind, never overwrite one."""
    have = stored_kind(wave.get("work_kind"))
    if kind and not have:
        client.update_project(wave["id"], {"work_kind": kind})
    return {"project": proj_ref(wave), "prev": None, "existing": True, **_kind_result(waves, wave, have or kind)}


def wave_open(store: Store, client, core_project_id: str, label: str, code: str | None = None,
              realm: str | None = None, description: str | None = None, work_kind: str | None = None) -> dict:
    """§3.4/§4: open the next wave `<CODE>-W<nn> <label>` as a sub-project of a task core, with
    `prev: [[<previous wave>]]` in its description. Idempotent by label among open waves.
    With `realm`, the core is also listed in that realm's `task_cores`. `work_kind` takes the spelling
    already used in the core."""
    label = " ".join((label or "").split())
    if not label:
        raise TmError("E_SCHEMA", "label is required")
    kind = clean_kind(work_kind)
    core = _open_core(client, core_project_id)
    every = _core_waves(client, core)
    waves, numbered = [w for _, _, w in every], [w for w in every if w[1]]
    if kind:
        kind = match_kind(kind, kind_counts(w.get("work_kind") for w in waves))
    newest = max(numbered, key=lambda x: x[0]) if numbered else None
    if code is None:  # keep the code of the newest wave, else derive one from the core title
        code = newest[1] if newest else core_code(core["title"])
    if not _CODE_RE.match(code):
        raise TmError("E_SCHEMA", f"wave code {code!r}: 1–6 chars, A–Z/0–9, starting with a letter")

    def link() -> bool:
        return link_core_to_realm(store, realm, basename(core)) if realm else False

    same = _same_open_wave(numbered, label, code)
    if same is not None:
        return {**_reopen(client, waves, same, kind), "realm_linked": link()}
    title = check_title(f"{code}-W{(newest[0] if newest else 0) + 1:02d} {label}")
    prev = newest[2] if newest else None
    parts = [f"prev: {links.render(basename(prev))}"] if prev is not None else []
    if description and description.strip():
        parts.append(description.strip())
    proj = client.create_project({"title": title, "parentId": core["id"], **({"work_kind": kind} if kind else {}),
                                  **({"description": "\n\n".join(parts) + "\n"} if parts else {})})
    chained = relink_live(client, core["id"])   # the folder stays under the core; the parent chains
    return {"project": proj_ref(proj), "prev": basename(prev) if prev else None, "existing": False,
            "realm_linked": link(), "chain": chained, **_kind_result(waves, None, kind)}


# ---- tsummary lookup ---------------------------------------------------------------------------
def iter_tsummaries(store: Store, realm: str, include_archive: bool = False):
    folder = store.tm_root / realm / "Summaries"
    if not folder.is_dir():
        return
    for p in sorted(folder.rglob("*.md")):
        if not include_archive and "Archive" in p.relative_to(folder).parts[:-1]:
            continue
        try:
            n = notes.read(p)
        except Exception:  # noqa: BLE001 - broken notes are the validator's business
            continue
        if n.meta.get("kind") == "tsummary":
            yield n


def find_tsummary(store: Store, realm: str, wave_basename: str) -> Note | None:
    for n in iter_tsummaries(store, realm, include_archive=True):
        if links.target(n.meta.get("wave")) == wave_basename:
            return n
    return None


# ---- wave_archive ------------------------------------------------------------------------------
def _clip_lines(text: str, n: int = PACKET_LINES) -> list[str]:
    return [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()][:n]


def _done_date(task: dict) -> str:
    return str(task.get("completed") or task.get("updatedAt") or "")[:10]


def _wave_and_core(client, wave_id: str) -> tuple[dict, dict]:
    wave = client.get_project(wave_id)
    if not wave.get("parentId"):
        raise TmError("E_STATE", f"{wave.get('title')!r} is a top-level project (task core), not a wave")
    return wave, api_core(client, wave)


def _realm(store: Store, core: dict, realm: str | None) -> str:
    found = realm_for_core(store, basename(core))
    if realm and found and realm != found:
        raise TmError("E_INVARIANT", f"core {core['title']!r} belongs to realm {found!r}, not {realm!r}")
    realm = realm or found
    if not realm:
        raise TmError("E_NOT_FOUND", f"no realm lists task core {core['title']!r} in task_cores; pass realm= "
                                     "(wave_open(realm=…) links it)")
    if find_realm(store, realm) is None:
        raise TmError("E_NOT_FOUND", f"realm {realm!r} has no realm note")
    return realm


def wave_tasks(client, wave: dict) -> list[dict]:
    """Every task in the wave, archived ones too (they are covered as well), parents first."""
    tasks = client.list_tasks(wave["id"], include_archived=True) or []
    return sorted(tasks, key=lambda t: (t.get("parentId") is not None, t.get("position") or 0, t.get("title") or ""))


def closed_status(client, tasks: list[dict]) -> tuple[list[dict], str]:
    """(open tasks, date the last task finished) of a wave's tasks."""
    cache: dict = {}
    open_ = [t for t in tasks if not t.get("archived") and not is_finished(client, t, cache)]
    return open_, max((_done_date(t) for t in tasks), default="")


def _closed_check(client, wave: dict, tasks: list[dict], force: bool, now: datetime) -> str:
    if not tasks:
        raise TmError("E_STATE", f"wave {wave['title']!r} has no tasks; nothing to summarise "
                                 "(archive it directly with dotpm if it is unused)")
    open_, last = closed_status(client, tasks)
    if open_:
        raise TmError("E_STATE", f"wave {wave['title']!r} has {len(open_)} open task(s): "
                                 + ", ".join(f"{t['title']} ({t.get('status')})" for t in open_[:8]),
                      open=[t["id"] for t in open_])
    if not force and last > local_days_ago(now, CLOSED_DAYS):
        raise TmError("E_STATE", f"wave {wave['title']!r} closed on {last}; it is archived {CLOSED_DAYS} days "
                                 "after the last task finished (force=true archives now)", last_completed=last)
    return last


def _packet_item(t: dict) -> dict:
    desc = t.get("description") or ""
    summ, finds = sections(desc, "Summary"), sections(desc, "Findings")
    return {"task": basename(t), "id": t["id"], "title": t.get("title"), "status": t.get("status"),
            "type": t.get("type"), "top_level": t.get("parentId") is None,
            "parent": t.get("parentId"), "completed": t.get("completed") or None,
            "archived": bool(t.get("archived")),
            "deliverable": field(desc, "Deliverable"),
            "summary": _clip_lines(summ[-1]) if summ else [],
            "findings": _clip_lines(finds[-1]) if finds else []}


def _plan(wave: dict, core: dict, realm: str, tasks: list[dict], last: str) -> dict:
    covers = [basename(t) for t in tasks]
    required = [basename(t) for t in tasks if t.get("parentId") is None]
    return {
        "mode": "plan", "wave": basename(wave), "wave_id": wave["id"], "core": basename(core),
        "realm": realm, "last_completed": last, "count": len(covers), "covers": covers,
        "must_cite": required, "tasks": [_packet_item(t) for t in tasks],
        "constraints": {"max_bullets": TS_MAX_BULLETS, "max_bullet_chars": MAX_BULLET_CHARS,
                        "chars_exclude_links": True, "every_bullet_cites": True, "citations_at_end": True,
                        "cite_every_top_level_task": True, "subtasks_optional": True,
                        "headings_allowed": ["## Outcomes", "## Decisions", "## Follow-ups"]},
        "template": ("## Outcomes\n- <what the wave delivered, ≤ 200 chars> [[<task>]]\n"
                     "## Decisions\n- <decision and why> [[<task>]]\n"
                     "## Follow-ups\n- <open item left for a later wave> [[<task>]]"),
        "instructions": ("Write the wave summary as '- ' bullets under the optional headings. End each bullet "
                         "with the [[task]] link(s) it rests on; cite every task in `must_cite` at least once; "
                         "add nothing the tasks do not say. Then call wave_archive(wave_id, mode='commit', "
                         "bullets_md=…). Commit writes the tsummary and archives the wave."),
    }


def _resume(store: Store, client, wave: dict, tasks: list[dict], existing: Note, mode: str,
            now: datetime) -> dict:
    """A tsummary exists but the wave is not archived: commit ran before and the archive call failed."""
    wave_bn = basename(wave)
    have = {links.target(c) for c in existing.meta.get("covers") or []}
    now_set = {basename(t) for t in tasks}
    if have != now_set:
        raise TmError("E_STATE", f"{existing.basename} covers a different task set than the wave now has "
                                 f"(added {sorted(now_set - have)}, gone {sorted(have - now_set)}); "
                                 "fix or delete the tsummary first", tsummary=existing.basename)
    if mode == "plan":
        return {"mode": "plan", "wave": wave_bn, "existing": existing.basename,
                "instructions": "a tsummary exists; wave_archive(mode='commit') archives the wave"}
    _closed_check(client, wave, tasks, True, now)
    core = api_core(client, wave)
    _older_archived(client, wave, core)
    relink_live(client, core["id"], archiving=frozenset({wave["id"]}))
    client.archive_project(wave["id"])
    return {**summary(existing, store), "wave": wave_bn, "archived": True, "existing": True}


def wave_archive(store: Store, client, wave_id: str, mode: str = "plan", bullets_md: str | None = None,
                 title: str | None = None, realm: str | None = None, force: bool = False,
                 now: datetime | None = None) -> dict:
    now = utc_now(now)
    if mode not in ("plan", "commit"):
        raise TmError("E_SCHEMA", "mode must be plan or commit")
    wave, core = _wave_and_core(client, wave_id)
    realm = _realm(store, core, realm)
    existing = find_tsummary(store, realm, basename(wave))
    if wave.get("archived"):
        if existing is None:
            raise TmError("E_STATE", f"wave {wave['title']!r} is already archived and has no tsummary "
                                     "(legacy wave: restore it in dotpm, then archive through tm)")
        return {**summary(existing, store), "wave": basename(wave), "archived": True, "existing": True}
    tasks = wave_tasks(client, wave)
    if existing is not None:
        return _resume(store, client, wave, tasks, existing, mode, now)
    last = _closed_check(client, wave, tasks, force, now)
    _older_archived(client, wave, core)
    if mode == "plan":
        return _plan(wave, core, realm, tasks, last)
    return _commit(store, client, wave, core, realm, tasks, bullets_md or "", title)


def _older_archived(client, wave: dict, core: dict) -> None:
    """Waves are archived in number order, so archived waves always hang behind the open ones (chain.py)."""
    n = int(WAVE_RE.match(wave["title"]).group("n"))
    older = [w["title"] for k, _, w in _numbered_waves(client, core) if k < n and not w.get("archived")]
    if older:
        raise TmError("E_STATE", f"archive the older waves first: {', '.join(older)} (waves archive in order)")


def _period(tasks: list[dict]) -> str:
    starts = sorted(str(t.get("start") or t.get("createdAt") or "")[:10] for t in tasks)
    starts = [s for s in starts if s] or [_done_date(tasks[0])]
    return f"{starts[0]}..{max(_done_date(t) for t in tasks)}"


def _write_tsummary(store: Store, wave: dict, core: dict, realm: str, tasks: list[dict], lines: list[str],
                    title: str | None, period: str) -> Note:
    wave_bn, covers = basename(wave), [basename(t) for t in tasks]
    with store.lock():
        if find_tsummary(store, realm, wave_bn) is not None:
            raise TmError("E_CONFLICT", f"a tsummary for {wave_bn} appeared meanwhile; re-run")
        stitle = clean_title(title or f"{wave.get('title')} summary")
        sid = new_id(taken_ids(store))
        sbn = make_basename("tsummary", stitle, sid)
        meta = {"tmv": 1, "id": sid, "kind": "tsummary", "state": "active", "realm": realm, "title": stitle,
                "aliases": [stitle], "up": links.render(basename(core)), "wave": links.render(wave_bn),
                "covers": [links.render(bn) for bn in covers], "covers_ids": [t["id"] for t in tasks]}
        body = f"Wave {links.render(wave_bn)} · {period} · {len(covers)} tasks\n\n" + "\n".join(lines) + "\n"
        return store.write(f"{TM_DIR}/{realm}/Summaries/{sbn}.md", meta, body, create=True)


def _commit(store: Store, client, wave: dict, core: dict, realm: str, tasks: list[dict], bullets_md: str,
            title: str | None) -> dict:
    covers = [basename(t) for t in tasks]
    if len(set(covers)) != len(covers):
        raise TmError("E_STATE", "two tasks of the wave share a basename; fix the dotpm titles first")
    required = [basename(t) for t in tasks if t.get("parentId") is None]
    lines, problems = check_tbullets(bullets_md, covers, required)
    if problems:
        raise TmError("E_SUMMARY", "; ".join(problems[:6]), problems=problems, covers=covers, must_cite=required)
    period = _period(tasks)
    note = _write_tsummary(store, wave, core, realm, tasks, lines, title, period)
    try:   # first re-chain without this wave (else its child waves would count as archived), then archive
        relink_live(client, core["id"], archiving=frozenset({wave["id"]}))
        client.archive_project(wave["id"])
    except TmError as exc:
        raise TmError(exc.code, f"tsummary {note.basename} written, but archiving the wave failed: {exc}. "
                                "Re-run wave_archive(mode='commit') to archive it.", tsummary=note.basename) from None
    return {**summary(note, store), "wave": basename(wave), "covers": covers, "period": period,
            "bullets": sum(ln.startswith("- ") for ln in lines), "archived": True, "existing": False}
