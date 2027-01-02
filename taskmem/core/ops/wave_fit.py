"""Wave fit (WAVE SPLIT): does a new task belong in this wave, or should the work open a new one?

Agents used to put every new task in the wave they already knew (the newest one, or the one the brief
named), so one wave grew into a star: the graph draws a beam to the wave from every task in it, subtasks
included (each task's `projectId` is an `up` link). The hard caps count only branch tasks and sit high
(task.WAVE_CAPS 12/20). These checks give advice on top of the caps. They are plain rules (no LLM), and
each warning names the wave_open call to make instead (with a full wave's kind, if the task fits it):

  W_WAVE_FULL  the wave already holds ADVISE_BRANCH branch tasks, or ADVISE_TOTAL tasks counting
               subtasks (the beams in the graph)
  W_WAVE_FIT   the new task's codename family is new to a wave that has MIN_THEMED branch tasks or more
               and is not named in the wave's label: a new kind of work
  W_WAVE_DONE  every branch task of the wave is finished (MIN_THEMED or more): its goal is done, so new
               work starts a new wave

Codename family: the capitals before ` - ` in a title (`TRAM THEMES - …`), without version tokens
(`V2`, `v3`, `FIX`, plain numbers), so `TRAM V5` and `TRAM V1 FIX` are family `TRAM`. A title with no
capitals codename has no family, and the fit check skips it.
"""
from __future__ import annotations

import re

from .chain import api_core
from .task_records import is_finished
from .wave_groups import stored_kind

ADVISE_BRANCH = 8     # branch tasks: past this a wave reads as crowded (rebalance only acts above 12)
ADVISE_TOTAL = 24     # all tasks of the wave, subtasks included (the wave's beams in the graph)
MIN_THEMED = 2        # a wave with fewer branch tasks is still forming its theme
_VERSION = re.compile(r"^(?:[Vv]\d+(?:\.\d+)*|\d+|FIX|FIXES)$")
_WORD = re.compile(r"[^\W_]+")


def family(title: str) -> str | None:
    """The codename family of a task title, or None when the title has no capitals codename."""
    head, sep, _ = (title or "").partition(" - ")
    if not sep:
        return None
    words = [w for w in head.split() if not _VERSION.match(w)]
    if not words or not any(c.isalpha() for c in "".join(words)) or " ".join(words) != " ".join(words).upper():
        return None
    return " ".join(words)


def _in_label(fam: str, wave_title: str) -> bool:
    label = {w.lower() for w in _WORD.findall(wave_title or "")}
    return all(w.lower() in label for w in _WORD.findall(fam))


def _open_hint(core: dict, label: str, kind: str | None = None) -> str:
    work = f", work_kind={kind!r}" if kind else ""
    return f"open a wave for it: wave_open(core_project_id={core['id']!r}, label={label!r}, realm=…{work})"


def _full(wave: dict, n_branch: int, n_total: int, hint: str) -> list[str]:
    if n_branch >= ADVISE_BRANCH or n_total >= ADVISE_TOTAL:
        return [f"W_WAVE_FULL wave {wave.get('title')!r} already holds {n_branch} branch tasks and "
                f"{n_total} tasks with subtasks (advice: ≤ {ADVISE_BRANCH} and ≤ {ADVISE_TOTAL}); {hint}"]
    return []


def _fit(wave: dict, fam: str | None, families: set[str], hint: str) -> list[str]:
    if fam is None or fam in families or _in_label(fam, wave.get("title") or ""):
        return []
    known = ", ".join(sorted(families)) or "none"
    return [f"W_WAVE_FIT codename {fam!r} is new to wave {wave.get('title')!r} (its codenames: {known}); "
            f"if this is a new kind of work, {hint}"]


def wave_advice(client, wave: dict, title: str) -> dict:
    """{warnings, suggest} for a new branch task `title` in `wave` (a wave project record)."""
    tasks = [t for t in client.list_tasks(wave["id"]) or [] if not t.get("archived")]
    branch = [t for t in tasks if t.get("parentId") is None]
    fam = family(title)
    core = api_core(client, wave)
    label = fam or " ".join(title.partition(" - ")[0].split()[:5])
    hint, themed = _open_hint(core, label), len(branch) >= MIN_THEMED
    families = {f for f in (family(t.get("title") or "") for t in branch) if f}
    fit = _fit(wave, fam, families, hint) if themed else []
    kind = None if fit else stored_kind(wave.get("work_kind"))    # a kind, once set, is never changed by wave_open
    full = _full(wave, len(branch), len(tasks), _open_hint(core, label, kind))
    warnings = full + fit
    if themed:
        cache: dict = {}
        if all(is_finished(client, t, cache) for t in branch):
            warnings.append(f"W_WAVE_DONE every branch task of wave {wave.get('title')!r} is finished; "
                            f"new work belongs in a new wave: {hint}")
    suggest = {"tool": "wave_open", "core_project_id": core["id"], "label": label} if warnings else None
    if full and kind:       # a full wave overflows into more of the same work
        suggest["work_kind"] = kind
    return {"warnings": warnings, "suggest": suggest}


def crowded_after(client, wave_id: str, n_new: int) -> list[str]:
    """W_WAVE_FULL when adding n_new subtasks takes the wave past ADVISE_TOTAL tasks (task_split, leaves)."""
    n = len([t for t in client.list_tasks(wave_id) or [] if not t.get("archived")])
    if n < ADVISE_TOTAL <= n + n_new:
        return [f"W_WAVE_FULL the wave now holds {n + n_new} tasks with subtasks (advice: ≤ {ADVISE_TOTAL}); "
                "put the next new piece of work in a new wave (wave_open)"]
    return []
