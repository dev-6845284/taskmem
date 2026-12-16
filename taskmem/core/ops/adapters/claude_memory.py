"""Claude Code auto-memory (`~/.claude/projects/<p>/memory/*.md`) as a taskmem.import/1 document.

The directory is only read; MEMORY.md is the index (titles), not an item. Each other file is a fact:
source_id = file name, alias = frontmatter `name`, so `[[name]]` links between files resolve. The source
tag is `claude-memory:<project dir>/<file>`, the same as the pre-adapter importer wrote.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ... import notes
from .. import memory as mem
from . import run_main

SYSTEM = "claude-memory"
ADAPTER = "claude_memory@1"
_INDEX_RE = re.compile(r"^\s*-\s*\[(?P<title>[^\]]+)\]\((?P<file>[^)]+\.md)\)")


def dir_hash(src: Path) -> str:
    """sha1 over (name, bytes) of every file in the directory — proves the source is untouched."""
    h = hashlib.sha1()
    for p in sorted(Path(src).iterdir()):
        if p.is_file():
            h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def _index_titles(src: Path) -> dict[str, str]:
    idx = src / "MEMORY.md"
    if not idx.is_file():
        return {}
    out = {}
    for line in idx.read_text(encoding="utf-8").splitlines():
        m = _INDEX_RE.match(line)
        if m:
            out[Path(m.group("file")).name] = m.group("title").strip()
    return out


def _fact(p: Path, titles: dict[str, str]) -> dict:
    note = notes.read(p)
    m = note.meta
    name = str(m.get("name") or p.stem)
    typ = (m.get("metadata") or {}).get("type") or m.get("type") or name.split("-", 1)[0]
    title = titles.get(p.name) or name.replace("-", " ").capitalize()
    fact = {"source_id": p.name, "title": mem.clean_title(title), "type": typ if typ in mem.FACT_TYPES else "project",
            "body": note.body.strip("\n"), "aliases": [name], "provenance": {"path": p.name}}
    desc = str(m.get("description") or "").strip()
    if desc:
        fact["description"] = desc
    return fact


def to_document(src: str | Path, config: dict | None = None) -> dict:
    """One fact per memory file (MEMORY.md excluded), sorted by file name. `config` is unused."""
    src = Path(src).expanduser()
    titles = _index_titles(src)
    facts = [_fact(p, titles) for p in sorted(src.glob("*.md")) if p.name != "MEMORY.md"]
    return {"format": "taskmem.import/1",
            "source": {"system": SYSTEM, "id": src.parent.name, "adapter": ADAPTER, "location": str(src)},
            "facts": facts}


if __name__ == "__main__":
    raise SystemExit(run_main(to_document))
