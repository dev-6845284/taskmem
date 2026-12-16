"""Frozen reference copy of taskmem/core/ops/memory_import.py at 389df66 (before MEMORY IMPORT B2), kept
only for the parity test in tests/test_import_claude.py. Do not use it elsewhere.

One-way import of Claude Code auto-memory (`~/.claude/projects/<p>/memory/*.md`) into a realm
(Design.md §11 P1, §15 item 5). The source directory is only read; MEMORY.md stays the source of
truth. Each file becomes a fact with `source: claude-memory:<project dir>/<file>`; re-running the
import updates facts whose source body changed and skips the rest.

Routing is explicit: without a plan entry a new file is reported `need_branch` with the top-3
branch candidates. `[[name]]` links between memory files become plain `fact-…` ids (no graph edge);
links to anything outside the batch become plain `code` text so no unresolved link is created.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path

from taskmem.core import links, notes
from taskmem.core.errors import TmError
from taskmem.core.ids import make_basename, new_id
from taskmem.core.ops import memory as mem
from taskmem.core.ops.realm import ensure_realm, taken_ids
from taskmem.core.store import Store

_INDEX_RE = re.compile(r"^\s*-\s*\[(?P<title>[^\]]+)\]\((?P<file>[^)]+\.md)\)")
_LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")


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


def read_source(src: Path) -> list[dict]:
    """Parsed memory files (MEMORY.md excluded), sorted by file name."""
    titles = _index_titles(src)
    out = []
    for p in sorted(src.glob("*.md")):
        if p.name == "MEMORY.md":
            continue
        note = notes.read(p)
        m = note.meta
        name = str(m.get("name") or p.stem)
        typ = (m.get("metadata") or {}).get("type") or m.get("type") or name.split("-", 1)[0]
        typ = typ if typ in mem.FACT_TYPES else "project"
        title = titles.get(p.name) or name.replace("-", " ").capitalize()
        out.append({"file": p.name, "name": name, "title": mem.clean_title(title), "type": typ,
                    "description": str(m.get("description") or "").strip(), "body": note.body.strip("\n")})
    return out


def _render_body(item: dict, name_to_bn: dict[str, str]) -> str:
    def sub(m):
        target, alias = m.group(1).strip(), m.group(2)
        bn = name_to_bn.get(target) or name_to_bn.get(target.removesuffix(".md"))
        if bn:
            return links.plain_ref(bn, alias)  # B12: no fact-to-fact graph edges
        return f"`{alias or target}`"
    body = _LINK_RE.sub(sub, item["body"])
    lead = f"> {item['description']}\n\n" if item["description"] else ""
    return f"{lead}{body}\n"


def _plan_row(store: Store, realm: str, project: str, it: dict, old, plan: dict, taken: set) -> dict:
    """Where one source file goes: its existing fact, a new fact under the planned branch, or
    need_branch with candidates."""
    source = f"claude-memory:{project}/{it['file']}"
    row = {"file": it["file"], "title": it["title"], "type": it["type"], "source": source}
    if old is not None:
        if old.meta.get("realm") != realm:
            raise TmError("E_INVARIANT", f"{source} is already imported into realm {old.meta.get('realm')}")
        return {**row, "fact": old.basename, "branch": links.target(old.meta.get("up"))}
    branch = plan.get(it["file"])
    if not branch:
        return {**row, "status": "need_branch", "candidates": mem.branch_candidates(
            store, realm, f"{it['title']}\n{it['description']}\n{it['body']}")}
    br = mem.find_memory(store, branch, kinds=("branch",))
    id_ = new_id(taken)
    taken.add(id_)
    return {**row, "fact": make_basename("fact", it["title"], id_), "branch": br.basename}


def _apply_row(store: Store, realm: str, row: dict, it: dict, old, body: str, apply: bool) -> str:
    """Status of one planned row (new / update / unchanged); writes it when `apply`."""
    if old is None:
        if apply:
            mem.memory_add(store, realm, it["title"], body, it["type"], branch=row["branch"],
                           source=row["source"], _basename=row["fact"])
        return "new"
    if old.body == body and old.meta.get("title") == it["title"]:
        return "unchanged"
    if apply:
        mem.memory_update(store, old.basename, body, old.meta["rev"], title=it["title"])
    return "update"


def memory_import(store: Store, src: str | Path, realm: str, plan: dict[str, str] | None = None,
                  apply: bool = False) -> dict:
    """Dry run (default) or apply. `plan` maps source file name → branch (basename or id)."""
    src = Path(src).expanduser()
    if not src.is_dir():
        raise TmError("E_NOT_FOUND", f"no memory directory {src}")
    before = dir_hash(src)
    items = read_source(src)
    if apply:
        ensure_realm(store, realm)
    with store.lock():
        existing = {n.meta.get("source"): n for n in mem.iter_memory(store)
                    if n.meta.get("kind") == "fact" and str(n.meta.get("source", "")).startswith("claude-memory:")}
        taken = taken_ids(store)
        planned = []
        for it in items:
            old = existing.get(f"claude-memory:{src.parent.name}/{it['file']}")
            planned.append((it, old, _plan_row(store, realm, src.parent.name, it, old, plan or {}, taken)))
        name_to_bn = {it["name"]: row["fact"] for it, _, row in planned if row.get("fact")}
        for it, old, row in planned:
            if row.get("status") != "need_branch":
                row["status"] = _apply_row(store, realm, row, it, old, _render_body(it, name_to_bn), apply)
    if dir_hash(src) != before:  # never expected: the import only reads
        raise TmError("E_INVARIANT", f"source directory {src} changed during import")
    rows = [row for _, _, row in planned]
    counts = dict(Counter(r["status"] for r in rows))
    return {"source": str(src), "realm": realm, "applied": apply, "source_sha1": before,
            "counts": counts, "files": rows}
