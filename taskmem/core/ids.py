"""Ids, slugs, basenames and the title charset (Design.md §2, invariant I8)."""
from __future__ import annotations

import re
import secrets
import unicodedata

from .errors import TmError

ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"  # lowercase base32
ID_RE = re.compile(r"^[a-z2-7]{6}$")
SLUG_MAX = 48
PREFIXES = {
    "realm": "realm", "core": "core", "trunk": "trunk", "branch": "branch", "fact": "fact",
    "summary": "sum", "tsummary": "tsum", "session": "ses", "sub": "sub",
}
KINDS = tuple(PREFIXES)
ALLOWED_PREFIX = {k: {v} for k, v in PREFIXES.items()}
ALLOWED_PREFIX["trunk"] = {"trunk", "branch"}  # branch→trunk promotion keeps the old basename
# basename = <prefix>-<slug>-<id>
BASENAME_RE = re.compile(r"^(realm|core|trunk|branch|fact|sum|tsum|ses|sub)-([a-z0-9]+(?:-[a-z0-9]+)*)-([a-z2-7]{6})$")
FORBIDDEN_TITLE_CHARS = set('#^[]|\\/:*?"<>%')
_FOLD = {"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "ß": "ss", "æ": "ae", "Æ": "AE", "đ": "d", "Đ": "D"}


def new_id(taken: set[str] | None = None) -> str:
    taken = taken or set()
    while True:
        value = "".join(secrets.choice(ID_ALPHABET) for _ in range(6))
        if value not in taken:
            return value


def ascii_fold(text: str) -> str:
    text = "".join(_FOLD.get(c, c) for c in text)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_fold(text).lower()).strip("-")
    slug = slug[:SLUG_MAX].rstrip("-")
    return slug or "x"


def title_problems(title: str) -> list[str]:
    """Reasons a title is unusable for a basename or a dotpm task (empty list = fine)."""
    problems = []
    if not title or not title.strip():
        problems.append("empty title")
        return problems
    bad = sorted({c for c in title if c in FORBIDDEN_TITLE_CHARS})
    if bad:
        problems.append("forbidden characters: " + " ".join(bad))
    if title[0] in ". " or title[-1] in ". ":
        problems.append("leading or trailing dot or space")
    return problems


def check_title(title: str) -> str:
    problems = title_problems(title)
    if problems:
        raise TmError("E_SCHEMA", f"title {title!r}: " + "; ".join(problems), field="title")
    return title


def make_basename(kind: str, title: str, id_: str) -> str:
    if kind not in PREFIXES:
        raise TmError("E_SCHEMA", f"unknown kind {kind!r}")
    if not ID_RE.match(id_):
        raise TmError("E_SCHEMA", f"bad id {id_!r}")
    return f"{PREFIXES[kind]}-{slugify(title)}-{id_}"


def parse_basename(basename: str):
    """(prefix, slug, id) or None."""
    m = BASENAME_RE.match(basename)
    return (m.group(1), m.group(2), m.group(3)) if m else None
