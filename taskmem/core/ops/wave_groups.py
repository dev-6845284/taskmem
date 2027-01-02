"""Wave groups: the pure rules that turn each wave's kind of work into groups of at most LIMIT waves.

A project with more than LIMIT waves (archived ones included) is grouped by kind, in number order. A kind
with more than LIMIT waves is cut into numbered runs (`Cases 1`, `Cases 2`), which is why a kind name may
not end in a number. Waves without a kind are grouped under UNSORTED.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from ..errors import TmError

LIMIT = 12                    # waves in one group; a project with no more waves than this is not grouped
MAX_KINDS = 12
UNSORTED = "Not sorted yet"
_MAX_LEN = 40
_NUMBERED = re.compile(r" \d+$")


def clean_kind(text: str | None) -> str | None:
    """Collapse whitespace; empty means no kind. E_SCHEMA for a name that cannot be used as a group."""
    kind = " ".join((text or "").split())
    if not kind:
        return None
    if len(kind) > _MAX_LEN:
        raise TmError("E_SCHEMA", f"kind {kind!r} is longer than {_MAX_LEN} characters")
    if kind.casefold() == UNSORTED.casefold():
        raise TmError("E_SCHEMA", f"kind {kind!r} is reserved for waves without a kind")
    if _NUMBERED.search(kind):
        raise TmError("E_SCHEMA", f"kind {kind!r} ends in a number, which is how numbered groups are named")
    return kind


def stored_kind(value: object) -> str | None:
    """A kind read back from a note: cleaned, or None when it is not text or clean_kind refuses it (a hand
    edit), so that such a wave counts as unsorted."""
    if not isinstance(value, str):
        return None
    try:
        return clean_kind(value)
    except TmError:
        return None


def match_kind(kind: str, existing: Iterable[str]) -> str:
    """The existing spelling of `kind` (ignoring case), else `kind` itself."""
    folded = kind.casefold()
    return next((k for k in existing if k.casefold() == folded), kind)


def kind_counts(kinds: Iterable[object]) -> dict[str, int]:
    """Stored values -> {first spelling seen: number of waves}; waves without a usable kind are left out."""
    counts: dict[str, int] = {}
    for kind in map(stored_kind, kinds):
        if kind is not None:
            name = match_kind(kind, counts)
            counts[name] = counts.get(name, 0) + 1
    return counts


def kind_warnings(kind: str | None, before: dict[str, int], n_waves: int) -> list[str]:
    """W_WORK_KIND advice for one wave: `before` = kind_counts of the project's other waves, `n_waves` =
    all its waves, this one included."""
    names = ", ".join(before) or "none"
    if kind is None:
        if n_waves <= LIMIT and not before:
            return []
        return ["W_WORK_KIND this wave has no kind of work; set one with wave_kind(wave_id, work_kind). "
                f"Kinds in use: {names}"]
    if match_kind(kind, before) in before or len(before) < MAX_KINDS:
        return []
    return [f"W_WORK_KIND {kind} is kind number {len(before) + 1} of this project; reuse one if it fits: {names}"]


def group_waves(waves: Sequence[tuple[str, str | None]]) -> dict[str, str]:
    """`(wave id, kind)` in number order -> {wave id: group name}; {} for LIMIT waves or fewer."""
    if len(waves) <= LIMIT:
        return {}
    members: dict[str, list[str]] = {}
    for wave_id, kind in waves:
        members.setdefault(match_kind(stored_kind(kind) or UNSORTED, members), []).append(wave_id)
    groups: dict[str, str] = {}
    for name, ids in members.items():
        for i, wave_id in enumerate(ids):
            groups[wave_id] = f"{name} {i // LIMIT + 1}" if len(ids) > LIMIT else name
    return groups
