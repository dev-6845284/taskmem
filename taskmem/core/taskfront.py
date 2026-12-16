"""Frontmatter text of task-family notes: style-preserving, dotpm-style for new values.

The vault holds two frontmatter styles (dotpm's JSON-like `key: "value"` / `["a", "b"]`, and block YAML
from other editors). A write keeps the original text of every key whose value did not change, so an
unchanged note serialises byte for byte and a changed one shows a minimal diff. New or changed values
are written the way dotpm writes them: JSON scalars and flow lists, `null` as an empty value.
"""
from __future__ import annotations

import json
import re

from . import notes

_KEY_LINE = re.compile(r"^([^\s#\-][^:]*):(?:\s|$)")


def emit_value(value) -> str:
    if value is None:
        return ""
    if value is True or value is False:
        return "true" if value else "false"
    return json.dumps(value, ensure_ascii=False)


def emit_line(key: str, value) -> str:
    text = emit_value(value)
    return f"{key}: {text}\n" if text else f"{key}:\n"


def key_blocks(frontmatter: str) -> dict[str, str]:
    """Top-level key -> its text (the key line plus continuation lines, newline-terminated)."""
    blocks: dict[str, str] = {}
    key = None
    for line in frontmatter.splitlines(keepends=True):
        m = _KEY_LINE.match(line)
        if m:
            key = m.group(1)
            blocks[key] = line
        elif key is not None:
            blocks[key] += line
    return {k: (v if v.endswith("\n") else v + "\n") for k, v in blocks.items()}


def _same(a, b) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def _block_value(block: str):
    try:
        loaded = notes.load_yaml(block)
    except ValueError:
        return object()     # unparsable alone: never equal, so the key is re-emitted
    return next(iter(loaded.values())) if isinstance(loaded, dict) and len(loaded) == 1 else object()


def frontmatter_text(meta: dict, previous: str | None = None) -> str:
    """Frontmatter lines for `meta` (no `---` fences), reusing `previous` text for unchanged keys."""
    old = key_blocks(previous) if previous else {}
    out = []
    for key, value in meta.items():
        block = old.get(key)
        out.append(block if block is not None and _same(_block_value(block), value) else emit_line(key, value))
    return "".join(out)


def previous_frontmatter(text: str | None) -> str | None:
    if not text:
        return None
    try:
        fm, _ = notes.split(text)
    except notes.FrontmatterError:
        return None
    return fm


def serialize(meta: dict, body: str, previous_text: str | None = None) -> str:
    return f"---\n{frontmatter_text(meta, previous_frontmatter(previous_text))}---\n{body}"
