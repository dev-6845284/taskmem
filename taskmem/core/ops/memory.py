"""Memory tree ops (Design.md §3.3, §4, §8 "Memory fact", §9.3 memory_* / branch_create).

Tree: realm → core → trunk (≤ 3 deep) → branch → fact. Links point upward only (`up`).
Routing is never guessed: `memory_add` without a branch returns E_NEED_BRANCH with the top-3
candidates; the caller picks one or creates a branch. Fan-out caps (I3) refuse an add at the
hard cap and warn above the soft cap. Recall reads the realm plus `global` (realm isolation).
"""
from __future__ import annotations

import re
from datetime import datetime

from .. import links, notes, vaultmeta
from ..clock import local_today as today
from ..errors import TmError
from ..ids import ascii_fold, make_basename, new_id
from ..invariants import CAPS
from ..notes import Note
from ..store import Store
from ..summaries import matching_bullets
from ..vault import TM_DIR
from .claim import fence
from .realm import GLOBAL, REALM_RE, ensure_realm, taken_ids

FACT_TYPES = ("feedback", "project", "reference", "user")
MAX_TRUNK_DEPTH = 3
MEMORY_KINDS = ("core", "trunk", "branch", "fact", "summary")
_STOP = set("""the and for with from that this not are was were but you your into only when then than
have has had any all its our out per via use used using can will just more most also very each
ir kad su is i be per ar o del jei kai tai""".split())
_FORBIDDEN = re.compile(r'[#^\[\]|\\/:*?"<>%]')


# ---- helpers -------------------------------------------------------------------------------
def clean_title(text: str) -> str:
    """Make a human title safe for basenames and wikilinks (forbidden chars → space)."""
    t = " ".join(_FORBIDDEN.sub(" ", text or "").split()).strip(". ")
    return t[:120].rstrip(". ") or "untitled"


def tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", ascii_fold(text or "").lower())
    return {w for w in words if len(w) >= 3 and w not in _STOP}


def iter_memory(store: Store, realm: str | None = None, include_archive: bool = True):
    """Memory notes (core/trunk/branch/fact/summary) of one realm, or all realms."""
    roots = [store.tm_root / realm / "Memory"] if realm else sorted(store.tm_root.glob("*/Memory"))
    for root in roots:
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*.md")):
            if not include_archive and "Archive" in p.relative_to(root).parts[:-1]:
                continue
            try:
                note = notes.read(p)
            except Exception:  # noqa: BLE001 - validator reports broken notes
                continue
            if note.meta.get("kind") in MEMORY_KINDS:
                yield note


def find_memory(store: Store, ref: str, kinds=MEMORY_KINDS) -> Note:
    """By basename, wikilink or 6-char id, in any realm. E_NOT_FOUND otherwise."""
    key = links.target(ref) or str(ref).strip()
    key = key[:-3] if key.endswith(".md") else key
    for note in iter_memory(store):
        if (note.basename == key or note.meta.get("id") == key) and note.meta.get("kind") in kinds:
            return note
    raise TmError("E_NOT_FOUND", f"no {'/'.join(kinds)} note {ref!r}")


def find_core(store: Store, realm: str) -> Note:
    ensure_realm(store, realm)
    for note in iter_memory(store, realm):
        if note.meta.get("kind") == "core":
            return note
    raise TmError("E_NOT_FOUND", f"realm {realm} has no memory core")


def summary(note: Note, store: Store, **extra) -> dict:
    m = note.meta
    out = {"node": note.basename, "id": m.get("id"), "kind": m.get("kind"), "state": m.get("state"),
           "realm": m.get("realm"), "title": m.get("title"), "up": links.target(m.get("up")),
           "path": note.path.relative_to(store.vault).as_posix(), "rev": m.get("rev")}
    out.update(extra)
    return out


def children(store: Store, realm: str, basename: str, kind: str, active_only=True) -> list[Note]:
    return [n for n in iter_memory(store, realm)
            if n.meta.get("kind") == kind and links.target(n.meta.get("up")) == basename
            and (not active_only or n.meta.get("state") == "active")]


def cap_check(store: Store, parent: Note, child_kind: str) -> list[str]:
    """E_CAP at the hard cap; a warning string when the add crosses the soft cap."""
    caps = CAPS.get((parent.meta.get("kind"), child_kind))
    if not caps:
        return []
    soft, hard = caps
    n = len(children(store, parent.meta["realm"], parent.basename, child_kind))
    if n >= hard:
        raise TmError("E_CAP", f"{parent.basename} has {n} active {child_kind} children (hard cap {hard}); "
                               "grow the tree first (sub-trunk / promote / summarise)",
                      count=n, hard_cap=hard)
    if n + 1 > soft:
        return [f"{parent.basename}: {n + 1} active {child_kind} children > soft cap {soft}"]
    return []


def _trunk_depth(store: Store, note: Note) -> int:
    depth, cur = 0, note
    while cur is not None and cur.meta.get("kind") == "trunk":
        depth += 1
        try:
            cur = find_memory(store, cur.meta.get("up") or "")
        except TmError:
            break
    return depth


def refresh_active_leaves(store: Store, branch: Note):
    n = len(children(store, branch.meta["realm"], branch.basename, "fact"))
    if branch.meta.get("active_leaves") != n:
        fresh = notes.read(branch.path)
        store.write(fresh.path, {**fresh.meta, "active_leaves": n}, fresh.body, expected_rev=fresh.meta["rev"])


# ---- trunk / branch -----------------------------------------------------------------------------
def branch_create(store: Store, up: str, title: str, purpose: str, keywords: list[str] | None = None,
                  kind: str = "branch") -> dict:
    """A branch under a trunk, or (kind="trunk") a trunk under the core or a trunk (≤ 3 deep)."""
    if kind not in ("branch", "trunk"):
        raise TmError("E_SCHEMA", "kind must be branch or trunk")
    allowed = {"branch": ("trunk",), "trunk": ("core", "trunk")}[kind]
    with store.lock():
        parent = find_memory(store, up, kinds=allowed)
        if parent.meta.get("state") != "active":
            raise TmError("E_STATE", f"{parent.basename} is {parent.meta.get('state')}")
        if kind == "trunk" and _trunk_depth(store, parent) >= MAX_TRUNK_DEPTH:
            raise TmError("E_INVARIANT", f"trunks nest at most {MAX_TRUNK_DEPTH} deep")
        warnings = cap_check(store, parent, kind)
        realm = parent.meta["realm"]
        title = clean_title(title)
        dupe = [n for n in children(store, realm, parent.basename, kind) if n.meta.get("title") == title]
        if dupe:
            return summary(dupe[0], store, created=False, warnings=warnings)
        id_ = new_id(taken_ids(store))
        bn = make_basename(kind, title, id_)
        meta = {"tmv": 1, "id": id_, "kind": kind, "state": "active", "realm": realm, "title": title,
                "aliases": [title], "up": links.render(parent.basename), "purpose": purpose or title,
                "keywords": sorted({k.strip().lower() for k in keywords or [] if k.strip()})}
        if kind == "branch":
            meta["active_leaves"] = 0
        note = store.write(f"{TM_DIR}/{realm}/Memory/{bn}.md", meta, f"{purpose or title}\n", create=True)
        return summary(note, store, created=True, warnings=warnings)


def trunk_create(store: Store, realm: str, title: str, purpose: str, keywords=None, up: str | None = None) -> dict:
    """Convenience: a trunk under the realm's core (or under `up`)."""
    parent = up or find_core(store, realm).basename
    return branch_create(store, parent, title, purpose, keywords, kind="trunk")


# ---- routing ------------------------------------------------------------------------------------
def branch_candidates(store: Store, realm: str, text: str, k: int = 3, min_score: int = 0) -> list[dict]:
    """Active branches of the realm scored by keyword/title/purpose overlap with `text`.

    `min_score` drops weaker branches before the top `k` are taken. The default 0 keeps every branch
    (memory_add's E_NEED_BRANCH list relies on it); `tm import` passes 1 so a branch that shares no word
    with the fact is never offered as if it matched."""
    want = tokens(text)
    out = []
    for n in iter_memory(store, realm, include_archive=False):
        if n.meta.get("kind") != "branch" or n.meta.get("state") != "active":
            continue
        kw = tokens(" ".join(n.meta.get("keywords") or []))
        other = tokens(f"{n.meta.get('title')} {n.meta.get('purpose')}")
        try:
            trunk = find_memory(store, n.meta.get("up") or "", kinds=("trunk",))
            other |= tokens(f"{trunk.meta.get('title')} {' '.join(trunk.meta.get('keywords') or [])}")
        except TmError:
            pass
        score = 2 * len(want & kw) + len(want & (other - kw))
        if score < min_score:
            continue
        out.append({"branch": n.basename, "title": n.meta.get("title"), "score": score,
                    "active_leaves": n.meta.get("active_leaves", 0)})
    out.sort(key=lambda c: (-c["score"], c["branch"]))
    return out[:k]


# ---- facts --------------------------------------------------------------------------------------
def _superseded(store: Store, ref: str, realm: str) -> Note:
    old = find_memory(store, ref, kinds=("fact",))
    if old.meta.get("state") != "active" or old.meta.get("realm") != realm:
        raise TmError("E_STATE", f"{old.basename} is {old.meta.get('state')} in realm {old.meta.get('realm')}; "
                                 "only an active fact of this realm can be superseded")
    return old


def memory_add(store: Store, realm: str, title: str, body: str, type: str, branch: str | None = None,
               supersedes: str | None = None, source: str | None = None, now: datetime | None = None,
               _basename: str | None = None, tags: list[str] | None = None, node: str | None = None) -> dict:
    """`node`: the writing node, fenced (claim.fence) against its current task claim."""
    if type not in FACT_TYPES:
        raise TmError("E_SCHEMA", f"type must be one of {', '.join(FACT_TYPES)}")
    if not REALM_RE.match(realm or ""):
        raise TmError("E_SCHEMA", f"bad realm {realm!r}")
    title = clean_title(title)
    fence(store, node, now=now)
    with store.lock():
        if branch is None:
            raise TmError("E_NEED_BRANCH", "pick a branch (or create one with branch_create) and retry",
                          candidates=branch_candidates(store, realm, f"{title}\n{body}"))
        br = find_memory(store, branch, kinds=("branch",))
        if br.meta.get("realm") != realm:
            raise TmError("E_INVARIANT", f"branch {br.basename} is in realm {br.meta.get('realm')}, not {realm} "
                                         "(realms are isolated)")
        if br.meta.get("state") != "active":
            raise TmError("E_STATE", f"branch {br.basename} is {br.meta.get('state')}")
        warnings = cap_check(store, br, "fact")
        old = _superseded(store, supersedes, realm) if supersedes else None
        if _basename:
            bn, id_ = _basename, _basename[-6:]
        else:
            id_ = new_id(taken_ids(store))
            bn = make_basename("fact", title, id_)
        meta = {"tmv": 1, "id": id_, "kind": "fact", "state": "active", "realm": realm, "title": title,
                "aliases": [title], "up": links.render(br.basename), "type": type,
                "source": source or "manual", "supersedes": links.render(old.basename) if old else None,
                "superseded_by": None, "last_used": today(now), "summary": None}
        if tags:
            meta["tags"] = sorted(set(tags))
        body = body if body.endswith("\n") else body + "\n"
        note = store.write(f"{TM_DIR}/{realm}/Memory/{bn}.md", meta, body, create=True)
        if old is not None:
            fresh = notes.read(old.path)
            store.write(old.path, {**fresh.meta, "state": "superseded", "superseded_by": links.render(bn)},
                        fresh.body, expected_rev=fresh.meta["rev"])
        refresh_active_leaves(store, br)
        if old is not None and links.target(old.meta.get("up")) != br.basename:
            try:
                refresh_active_leaves(store, find_memory(store, old.meta["up"], kinds=("branch",)))
            except TmError:
                pass
        return summary(note, store, created=True, warnings=warnings)


def memory_get(store: Store, ref: str, now: datetime | None = None, touch: bool = True) -> dict:
    """The note (meta + body). Bumps a fact's `last_used` (drives archiving) unless touch=False: upkeep
    and summarize reads use touch=False so reviewing a fact does not reset its idle age. A vault newer than
    this tool is read but never written (vault-upgrade design §3)."""
    touch = touch and vaultmeta.writable(store.vault)
    with store.lock(guard=touch):
        note = find_memory(store, ref)
        if touch and note.meta.get("kind") == "fact" and note.meta.get("last_used") != today(now):
            note = store.write(note.path, {**note.meta, "last_used": today(now)}, note.body,
                               expected_rev=note.meta["rev"])
        return summary(note, store, meta=note.meta, body=note.body)


def memory_update(store: Store, ref: str, body: str, rev: int, title: str | None = None,
                  node: str | None = None) -> dict:
    """Replace a fact's body (and optionally title) — CAS on `rev` (E_CONFLICT if it moved). `node`: fenced."""
    fence(store, node)
    with store.lock():
        note = find_memory(store, ref, kinds=("fact",))
        meta = dict(note.meta)
        if title:
            meta["title"] = clean_title(title)
            meta["aliases"] = list(dict.fromkeys([meta["title"], *meta.get("aliases", [])]))
        body = body if body.endswith("\n") else body + "\n"
        return summary(store.write(note.path, meta, body, expected_rev=rev), store)


def memory_recall(store: Store, realm: str, query: str, expand: bool = False, k: int = 10) -> list[dict]:
    """Ranked hits from the realm and `global`: summaries first, then facts. Archive/ only with expand."""
    want = tokens(query)
    if not want:
        return []
    hits = []
    for r in dict.fromkeys([realm, GLOBAL]):
        for n in iter_memory(store, r, include_archive=expand):
            kind, state = n.meta.get("kind"), n.meta.get("state")
            if kind not in ("fact", "summary"):
                continue
            if not expand and state != "active":
                continue
            title_t = tokens(" ".join([n.meta.get("title") or "", *(n.meta.get("aliases") or [])]))
            body_t = tokens(n.body)
            score = 3 * len(want & title_t) + len(want & (body_t - title_t))
            if score <= 0:
                continue
            first = next((ln.strip() for ln in n.body.splitlines() if ln.strip()), "")
            hit = {"node": n.basename, "kind": kind, "state": state, "realm": r,
                   "title": n.meta.get("title"), "score": score, "first_line": first[:200],
                   "type": n.meta.get("type")}
            if kind == "summary":  # §5: a summary hit returns its matching bullets with citations
                hit["bullets"] = matching_bullets(n.body, want, tokens)
            elif state == "archived":
                hit["summary"] = links.target(n.meta.get("summary"))
            hits.append(hit)
    # summary-first: active summaries, active facts, then (expand only) archived summaries and facts
    hits.sort(key=lambda h: (h["state"] == "archived", h["kind"] != "summary", -h["score"], h["node"]))
    return hits[:k]


def memory_tree(store: Store, realm: str) -> list[dict]:
    """Flat listing of a realm's memory nodes with depth (for humans and planning)."""
    by_up: dict[str | None, list[Note]] = {}
    for n in iter_memory(store, realm):
        by_up.setdefault(links.target(n.meta.get("up")), []).append(n)
    out = []

    def walk(bn, depth):
        for n in sorted(by_up.get(bn, []), key=lambda x: (x.meta.get("kind"), x.basename)):
            out.append({"depth": depth, "node": n.basename, "kind": n.meta.get("kind"),
                        "state": n.meta.get("state"), "title": n.meta.get("title")})
            walk(n.basename, depth + 1)
    for core in [n for n in iter_memory(store, realm) if n.meta.get("kind") == "core"]:
        out.append({"depth": 0, "node": core.basename, "kind": "core", "state": core.meta.get("state"),
                    "title": core.meta.get("title")})
        walk(core.basename, 1)
    return out
