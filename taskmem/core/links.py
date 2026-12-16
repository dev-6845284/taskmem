"""Wikilink parsing and rendering."""
from __future__ import annotations

import re

LINK_RE = re.compile(r"^\[\[([^#|\]]+)(?:\|([^\]]+))?\]\]$")
INLINE_LINK_RE = re.compile(r"\[\[([^#|\]]+)(?:#[^|\]]*)?(?:\|[^\]]+)?\]\]")


def is_link(value) -> bool:
    return isinstance(value, str) and bool(LINK_RE.match(value))


def target(value) -> str | None:
    """Link target as a basename (folder part dropped, `.md` dropped); None if not a link."""
    if not isinstance(value, str):
        return None
    m = LINK_RE.match(value.strip())
    if not m:
        return None
    t = m.group(1).strip()
    t = t.rsplit("/", 1)[-1]
    if t.endswith(".md"):
        t = t[:-3]
    return t


def render(basename: str, alias: str | None = None) -> str:
    return f"[[{basename}|{alias}]]" if alias else f"[[{basename}]]"


def body_links(body: str) -> list[str]:
    """Targets of every wikilink in a Markdown body, in order (duplicates kept)."""
    return [m.group(1).strip().rsplit("/", 1)[-1] for m in INLINE_LINK_RE.finditer(body)]


FACT_LINK_RE = re.compile(r"\[\[((?:fact|sum)-[a-z0-9-]+)(?:#[^|\]]*)?(?:\|([^\]]+))?\]\]")


def plain_ref(basename: str, alias: str | None = None) -> str:
    """A memory reference that draws no graph edge: `fact-…` (with its alias in front when given)."""
    return f"{alias} (`{basename}`)" if alias else f"`{basename}`"


def delink_memory(body: str) -> tuple[str, int]:
    """Turn every [[fact-…]] / [[sum-…]] wikilink in a body into a plain_ref; returns (body, count)."""
    return FACT_LINK_RE.subn(lambda m: plain_ref(m.group(1), m.group(2)), body)
