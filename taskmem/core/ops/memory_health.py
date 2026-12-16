"""`tm memory health`: active memory facts with problems the user may want to fix or archive. Read-only, pure.

Problem codes (severity):
- `dead_link` (warning): a `[[wikilink]]` in the body (outside code) or a frontmatter link field resolves to no
  note in the vault, or a cited memory id (`` `fact-…-abc123` ``, memory_delink's plain form) does not exist.
- `missing_path` (warning): a local absolute path quoted in the body does not exist on this machine
  (health_paths.py; paths of another host's form or anchor are only counted as `unchecked_paths`).
- `superseded_ref` (warning): the body cites a fact that is superseded (the fact that replaced it excepted).
- `duplicate` (warning): another active fact of the same realm has the same title or the same body.
- `closed_target` (info): the body links to a task, wave or project that is done, cancelled or archived, or
  to an archived memory note. Often fine (a fact about finished work); listed for review.

Only facts in state `active` outside an archive folder are checked. Link targets match Obsidian's way:
by file name, case-insensitive, `#heading` / `|alias` / folders / `.md` dropped; targets with another file
extension (attachments) are not checked.
"""
from __future__ import annotations

import re
import socket
from collections import defaultdict
from pathlib import Path

from ..links import target as link_target
from ..notes import Note
from ..schema import link_fields
from ..vault import VaultIndex
from .health_paths import body_paths

SEVERITY = {"dead_link": "warning", "missing_path": "warning", "superseded_ref": "warning",
            "duplicate": "warning", "closed_target": "info"}
CODES = tuple(SEVERITY)
FENCE_RE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.M | re.S)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
WIKI_RE = re.compile(r"!?\[\[([^\]|#]*)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
MEMORY_REF_RE = re.compile(r"`((?:fact|sum|branch|trunk)-[a-z0-9]+(?:-[a-z0-9]+)*-[a-z2-7]{6})`")
FIELD_SKIP = {"up", "summary"}   # structural links: validate (I10) owns them; dead ones are still reported
NORM_RE = re.compile(r"[\W_]+")
MIN_DUP_BODY = 40


def problem(code: str, target: str, detail: str) -> dict:
    return {"code": code, "severity": SEVERITY[code], "target": target, "detail": detail}


def _prose(body: str) -> str:
    """The body without fenced blocks and inline code: wikilinks there are examples, not links."""
    return INLINE_CODE_RE.sub("", FENCE_RE.sub("", body))


def _wiki_targets(body: str) -> list[str]:
    out = []
    for m in WIKI_RE.finditer(_prose(body)):
        t = m.group(1).strip().replace("\\", "/").rsplit("/", 1)[-1]
        if t.lower().endswith(".md"):
            t = t[:-3]
        elif "." in t and re.search(r"\.[A-Za-z0-9]{1,5}$", t):
            continue   # an attachment (`x.png`, `y.canvas`): not a note
        if t and t not in out:
            out.append(t)
    return out


class _Names:
    """Basename lookup over every note of the index, case-insensitive (Obsidian resolves links that way)."""

    def __init__(self, idx: VaultIndex):
        self.idx = idx
        self.fold: dict[str, str] = {}
        for name in [*idx.tm, *idx.task_items, *idx.other_basenames]:
            self.fold.setdefault(name.casefold(), name)

    def find(self, name: str) -> str | None:
        return name if self.idx.resolves(name) else self.fold.get(name.casefold())


def _closed(idx: VaultIndex, name: str) -> str | None:
    """Why a link target is closed (done/cancelled/archived task, archived memory note), else None."""
    item = idx.task_items.get(name)
    if item is not None and item.kind != "file":
        what = item.tm_kind or item.kind
        if item.archived:
            return f"{what} {item.title!r}, which is archived"
        if item.status and item.status in idx.complete_statuses:
            return f"{what} {item.title!r}, which is {item.status}"
        return None
    note = idx.tm.get(name)
    if note is not None and (note.meta.get("state") == "archived" or "Archive" in note.path.parts[:-1]):
        return f"memory note {note.meta.get('title') or name!r}, which is archived"
    return None


def _superseded(note: Note | None) -> str | None:
    """The fact that replaced `note` ('' if unknown), or None when `note` is not a superseded fact."""
    if note is None or note.meta.get("kind") != "fact":
        return None
    by = link_target(note.meta.get("superseded_by"))
    if note.meta.get("state") == "superseded" or by:
        return by or ""
    return None


def _cited(idx: VaultIndex, names: _Names, fact: Note, ref: str, how: str) -> list[dict]:
    """Problems of one cited note: dead, superseded or closed."""
    found = names.find(ref)
    if found is None:
        return [problem("dead_link", ref, f"{how} {ref}, which is no note in the vault")]
    by = _superseded(idx.tm.get(found))
    if by is not None and by != fact.basename:
        newer = f"; use {by}" if by else ""
        return [problem("superseded_ref", found, f"cites {found}, which is superseded{newer}")]
    why = _closed(idx, found)
    return [problem("closed_target", found, f"links to {why}")] if why else []


def _field_links(names: _Names, fact: Note) -> list[dict]:
    out = []
    for field in link_fields("fact"):
        value = fact.meta.get(field)
        for v in value if isinstance(value, list) else [value]:
            t = link_target(v)
            if t and names.find(t) is None:
                out.append(problem("dead_link", t, f"frontmatter {field} → {t}, which is no note in the vault"))
    return out


def _link_problems(idx: VaultIndex, names: _Names, fact: Note) -> list[dict]:
    out = _field_links(names, fact)
    body = fact.body or ""
    seen: set[str] = set()
    for t in _wiki_targets(body):
        seen.add(t.casefold())
        out.extend(_cited(idx, names, fact, t, "links to"))
    for ref in dict.fromkeys(m.group(1) for m in MEMORY_REF_RE.finditer(body)):
        if ref.casefold() not in seen and ref != fact.basename:
            out.extend(_cited(idx, names, fact, ref, "cites"))
    return out


def _norm(text: str) -> str:
    return NORM_RE.sub(" ", text.casefold()).strip()


def _duplicates(facts: list[Note]) -> dict[str, list[dict]]:
    """Facts of one realm with the same normalised title or body: each lists the others."""
    groups: dict[tuple, list[str]] = defaultdict(list)
    for f in facts:
        realm = f.meta.get("realm")
        groups[(realm, "title", _norm(str(f.meta.get("title") or "")))].append(f.basename)
        body = _norm(f.body or "")
        if len(body) >= MIN_DUP_BODY:
            groups[(realm, "body", body)].append(f.basename)
    out: dict[str, list[dict]] = defaultdict(list)
    for (_, what, text), keys in groups.items():
        if len(keys) < 2 or not text:
            continue
        for k in keys:
            for other in keys:
                if other != k:
                    out[k].append(problem("duplicate", other, f"same {what} as {other}"))
    return out


def checked_facts(idx: VaultIndex, realms: list[str] | None = None) -> list[Note]:
    want = set(realms) if realms is not None else None
    return [n for n in idx.tm.values()
            if n.meta.get("kind") == "fact" and n.meta.get("state") == "active"
            and "Archive" not in Path(idx.rel(n.path)).parts[:-1]
            and (want is None or n.meta.get("realm") in want)]


def check(idx: VaultIndex, realms: list[str] | None = None) -> tuple[dict[str, list[dict]], dict]:
    """(fact basename -> problems, stats). Stats: facts checked, problems, by_code, unchecked_paths."""
    names = _Names(idx)
    facts = checked_facts(idx, realms)
    dups = _duplicates(facts)
    found: dict[str, list[dict]] = {}
    unchecked = 0
    for fact in facts:
        probs = _link_problems(idx, names, fact)
        missing, other_host = body_paths(fact.body or "")
        unchecked += len(other_host)
        probs += [problem("missing_path", p, f"path {p} does not exist on this machine") for p in missing]
        probs += dups.get(fact.basename, [])
        if probs:
            found[fact.basename] = probs
    by_code = {c: sum(1 for ps in found.values() for p in ps if p["code"] == c) for c in CODES}
    return found, {"facts": len(facts), "flagged": len(found), "problems": sum(by_code.values()),
                   "by_code": by_code, "unchecked_paths": unchecked}


def memory_health(idx: VaultIndex, realms: list[str] | None = None, *, counts_only: bool = False) -> dict:
    """The `tm memory health` result: stats and, unless counts_only, each flagged fact with its problems."""
    found, stats = check(idx, realms)
    res = {"vault": str(idx.root), "host": socket.gethostname(), "scope": {"realms": realms}, **stats}
    if not counts_only:
        res["items"] = [{"node": k, "realm": idx.tm[k].meta.get("realm"), "title": idx.tm[k].meta.get("title"),
                         "path": idx.rel(idx.tm[k].path), "problems": ps} for k, ps in sorted(found.items())]
    return res
