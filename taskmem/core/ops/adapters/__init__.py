"""MEMORY IMPORT adapters: each reads one memory system (read-only) and emits a taskmem.import/1 document
(`to_document(src, config=None) -> dict`); `import_run.import_document` writes it. See
docs/memory-import-design.md §5.

Reference adapters: `claude_memory` (Claude Code auto-memory), `markdown_folder` (a Markdown/Obsidian
folder), `json_export` (a JSON/JSONL export with a configurable field mapping). `tm import <src> --adapter
NAME` runs one of them in memory; each module also runs as `python -m taskmem.core.ops.adapters.<name>
<src> [--config C] [--out doc.json]` to write the document for review.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote

from ...errors import TmError

ADAPTERS = {"claude-memory": "claude_memory", "markdown": "markdown_folder", "json-export": "json_export"}
_UNSAFE_RE = re.compile(r"[\s\[\]|%]")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s")


def get(name: str):
    """The adapter module for a CLI name (claude-memory, markdown, json-export)."""
    if name not in ADAPTERS:
        raise TmError("E_SCHEMA", f"unknown adapter {name!r}; known: {', '.join(sorted(ADAPTERS))}")
    return importlib.import_module(f"{__name__}.{ADAPTERS[name]}")


def safe_id(value) -> str:
    """A source_id / topic id the schema accepts (no whitespace, [ ] |): percent-encodes only those,
    so ids stay readable, unique and stable between exports."""
    return _UNSAFE_RE.sub(lambda m: quote(m.group(), safe=""), str(value).strip()) or "_"


def source_hash(path: str | Path) -> str:
    """sha256 over a file, or over (relative path, bytes) of every file under a directory: proves an
    adapter left its source untouched."""
    path = Path(path)
    h = hashlib.sha256()
    if path.is_file():
        h.update(path.read_bytes())
        return h.hexdigest()
    for p in sorted(path.rglob("*")):
        if p.is_file() and not p.is_symlink():
            h.update(p.relative_to(path).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def first_sentence(text: str, limit: int = 80) -> str:
    """Title from free text: the first line's first sentence, cut at a word boundary to `limit` chars."""
    line = next((x.strip(" #>-*\t") for x in text.splitlines() if x.strip(" #>-*\t")), "")
    s = _SENTENCE_RE.split(line, maxsplit=1)[0].rstrip(".")
    if len(s) > limit:
        s = s[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return s or "Untitled"


def load_config(path: str | None) -> dict | None:
    return json.loads(Path(path).expanduser().read_text(encoding="utf-8")) if path else None


def run_main(to_document, argv=None) -> int:
    """`python -m …adapters.<name> SRC [--config C] [--out F]`: print or write the document."""
    ap = argparse.ArgumentParser(description="emit a taskmem.import/1 document (the source is only read)")
    ap.add_argument("src")
    ap.add_argument("--config", help="adapter config JSON")
    ap.add_argument("--out", help="write the document here instead of stdout")
    a = ap.parse_args(argv)
    text = json.dumps(to_document(a.src, load_config(a.config)), ensure_ascii=False, indent=1) + "\n"
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0
