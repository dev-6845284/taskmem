"""Kinds of work after a wave was opened (wave_groups): set one wave's kind, set many at once, and list the
waves that still have none (the `wave_kind` upkeep job).

A batch (`set_kinds`) is checked as a whole before the first write. Without `commit` it only reports what
would change. Archived waves can be given a kind: they count towards the groups.
"""
from __future__ import annotations

from collections import Counter

from ..errors import TmError
from ..store import Store
from .chain import NUMBER_RE, api_core, api_waves
from .task_records import basename
from .upkeep import realm_cores
from .wave import _core_waves
from .wave_groups import LIMIT, clean_kind, group_waves, kind_counts, kind_warnings, match_kind, stored_kind
from .wave_list import match_core


def _not_a_wave(project: dict) -> TmError:
    return TmError("E_STATE", f"{project.get('title')!r} is not a wave (<CODE>-W<nn> sub-project of a task core)")


def wave_kind(client, wave_id: str, work_kind: str | None) -> dict:
    """Set, change or (empty) clear the kind of one wave, in the spelling the core's other waves use."""
    kind = clean_kind(work_kind)
    wave = client.get_project(wave_id)
    if not wave.get("parentId"):
        raise _not_a_wave(wave)
    waves = [w for _, _, w in _core_waves(client, api_core(client, wave))]
    if all(w["id"] != wave_id for w in waves):
        raise _not_a_wave(wave)
    others = [w.get("work_kind") for w in waves if w["id"] != wave_id]
    before = kind_counts(others)
    if kind:
        kind = match_kind(kind, before)
    if kind is None or wave.get("work_kind") != kind:    # a clear always writes: a record hides an emptied key
        client.update_project(wave_id, {"work_kind": kind})
    return {"wave": wave["title"], "wave_id": wave_id, "work_kind": kind, "kinds": kind_counts([*others, kind]),
            "warnings": kind_warnings(kind, before, len(waves))}


def _clean_wanted(wanted: dict) -> dict[str, str | None]:
    if not isinstance(wanted, dict):
        raise TmError("E_SCHEMA", "kinds must be an object: {wave id or code: kind of work}")
    out = {}
    for key, kind in wanted.items():
        if kind is not None and not isinstance(kind, str):
            raise TmError("E_SCHEMA", f"{key}: a kind of work is text")
        try:
            out[key] = clean_kind(kind)
        except TmError as exc:
            raise TmError(exc.code, f"{key}: {exc.message}") from None
    return out


def _resolve(waves: list[dict], wanted: dict[str, str | None]) -> tuple[dict[str, str | None], list[str]]:
    """({wave id: kind}, keys naming no wave). A key is a wave id, the title's first word or its wave number
    (`W01` of `W01. foo`); a code that two waves share names neither."""
    codes: dict[str, list[str]] = {}
    for w in waves:
        for code in {w["title"].split()[0], NUMBER_RE.match(w["title"]).group()}:
            codes.setdefault(code, []).append(w["id"])
    ids = {w["id"] for w in waves}
    found, unknown = {}, []
    for key, kind in wanted.items():
        hits = [key] if key in ids else codes.get(key, [])
        if len(hits) != 1:
            unknown.append(key)
            continue
        if hits[0] in found and (found[hits[0]] or "").casefold() != (kind or "").casefold():
            raise TmError("E_SCHEMA", f"{key}: this wave is named twice, with different kinds")
        found[hits[0]] = kind
    return found, unknown


def _spelled(waves: list[dict], targets: dict[str, str | None]) -> dict[str, str | None]:
    """`targets` in one spelling per kind: the one any wave of the core holds before the batch (named in it
    or not), else the batch's first in number order."""
    seen = kind_counts(w.get("work_kind") for w in waves)
    out = {}
    for wave_id in (w["id"] for w in waves if w["id"] in targets):
        kind = targets[wave_id]
        if kind:
            kind = match_kind(kind, seen)
            seen.setdefault(kind, 0)
        out[wave_id] = kind
    return out


def _find_core(client, core: str) -> dict:
    for p in client.list_projects(include_archived=True) or []:
        if not p.get("parentId") and match_core(p, core):
            return p
    raise TmError("E_NOT_FOUND", f"no task core {core!r} (a top-level project)")


def _write(client, changes: list[tuple[str, str | None]]) -> None:
    for done, (wave_id, kind) in enumerate(changes):
        try:
            client.update_project(wave_id, {"work_kind": kind})
        except TmError as exc:
            raise TmError(exc.code, f"{exc.message}; {done} of {len(changes)} changes were written, "
                                    "run the same batch again to write the rest", **exc.data) from exc


def set_kinds(client, core: str, wanted: dict[str, str], commit: bool = False) -> dict:
    """Set the kinds of many waves of one core. `changes`, `unsorted` and `groups` describe the result
    of the batch, whether or not it is written (`commit`)."""
    cleaned = _clean_wanted(wanted)
    top = _find_core(client, core)
    waves = [w for _, _, w in _core_waves(client, top)]
    targets, unknown = _resolve(waves, cleaned)
    if commit and unknown:
        raise TmError("E_SCHEMA", f"no wave {', '.join(unknown)} in {top['title']!r}; nothing written")
    new = _spelled(waves, targets)
    changed = [w for w in waves if w["id"] in new and (w.get("work_kind") or None) != new[w["id"]]]
    changes = [{"wave": w["title"], "from": w.get("work_kind"), "to": new[w["id"]]} for w in changed]
    after = [(w["id"], new.get(w["id"], w.get("work_kind"))) for w in waves]
    if commit:
        _write(client, [(w["id"], new[w["id"]]) for w in changed])
    unsorted = [w["title"] for w, (_, kind) in zip(waves, after, strict=True) if stored_kind(kind) is None]
    return {"core": basename(top), "committed": commit, "changes": changes, "unchanged": len(new) - len(changed),
            "unknown": unknown, "unsorted": unsorted,
            "groups": dict(Counter(group_waves(after).values()))}


def unsorted_waves(store: Store, client, realm: str | None = None) -> list[dict]:
    """Waves without a kind in the realm-listed cores that are grouped (more than LIMIT waves) and not
    archived themselves."""
    pairs = realm_cores(store, realm)
    if not pairs:
        return []
    projects = client.list_projects(include_archived=True) or []
    tops = {basename(p): p for p in projects if not p.get("parentId") and not p.get("archived")}
    out = []
    for r, core in pairs:
        waves = [w for _, _, w in api_waves(projects, tops[core]["id"])] if core in tops else []
        if len(waves) <= LIMIT:
            continue
        kinds = list(kind_counts(w.get("work_kind") for w in waves))
        out += [{"wave": w["title"], "wave_id": w["id"], "realm": r, "core": core, "kinds": kinds}
                for w in waves if stored_kind(w.get("work_kind")) is None]
    return out
