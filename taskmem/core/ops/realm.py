"""Realm discovery and bootstrap (Design.md §1, §14.1/§15.1, §15.3).

A working directory maps to a realm by, in order:
1. the realm map `TaskMem/_meta/realms.md` (frontmatter `realms: {<path prefix>: <realm>}`,
   longest prefix wins; `realm_titles: {<realm>: <title>}` names the realm note);
2. the slugged name of the enclosing git root;
3. `global`.
`ensure_realm` creates the minimal realm + memory-core pair a session needs for its `up` link;
B2 adds the memory tree under the core.
"""
from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

from .. import links, notes
from ..errors import TmError
from ..ids import make_basename, new_id, slugify, title_problems
from ..store import Store
from ..vault import TM_DIR

GLOBAL = "global"
REALM_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
REALM_MAP = "_meta/realms.md"
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def cwd_name(cwd: str) -> str:
    """The last folder of a working directory, read as a Windows or a POSIX path whatever this machine is:
    a router sends a Windows cwd to a Linux vault. A drive root gives its letter, `/` gives ''."""
    win = bool(WINDOWS_DRIVE_RE.match(cwd)) or "\\" in cwd
    p = PureWindowsPath(cwd) if win else PurePosixPath(cwd)
    return p.name or (p.drive.rstrip(":") if win else "")


def load_realm_map(vault: Path | None) -> tuple[dict[str, str], dict[str, str]]:
    """(path prefix -> realm, realm -> title) from TaskMem/_meta/realms.md; empty if absent/broken."""
    if vault is None:
        return {}, {}
    p = Path(vault) / TM_DIR / REALM_MAP
    try:
        meta = notes.read(p).meta
    except Exception:  # noqa: BLE001 - a missing or broken map falls back to git roots
        return {}, {}
    prefixes = {}
    for prefix, realm in (meta.get("realms") or {}).items():
        if isinstance(prefix, str) and isinstance(realm, str) and REALM_RE.match(realm):
            prefixes[str(Path(prefix).expanduser().resolve())] = realm
    titles = {k: v for k, v in (meta.get("realm_titles") or {}).items()
              if isinstance(k, str) and isinstance(v, str) and not title_problems(v)}
    return prefixes, titles


def is_git_root(d: Path) -> bool:
    """A real repository root: `.git` is a folder holding `HEAD`, or a worktree's/submodule's `gitdir:` file.
    A stray empty `.git` folder (one sat in /tmp and turned every session there into realm `tmp`) is not."""
    g = d / ".git"
    try:
        if g.is_dir():
            return (g / "HEAD").is_file()
        if g.is_file():
            return g.read_text(encoding="utf-8", errors="replace")[:200].startswith("gitdir:")
    except OSError:
        return False
    return False


def realm_for_cwd(cwd: str | None, vault: Path | None = None) -> str:
    """TASKMEM_REALM (set by tm-route for a session on another machine), else the realm map (longest
    prefix), else the git root's slugged folder name, else `global`."""
    forced = os.environ.get("TASKMEM_REALM", "")
    if REALM_RE.match(forced):
        return forced
    if not cwd:
        return GLOBAL
    p = Path(cwd).expanduser()
    prefixes, _ = load_realm_map(vault)
    rp = p.resolve()
    best = max((pre for pre in prefixes if rp == Path(pre) or Path(pre) in rp.parents),
               key=len, default=None)
    if best:
        return prefixes[best]
    for d in (rp, *rp.parents):   # resolved: a relative cwd once gave Path('.') and realm 'x'
        if is_git_root(d):
            name = slugify(d.name)
            return name if REALM_RE.match(name) else GLOBAL
    return GLOBAL


def taken_ids(store: Store) -> set[str]:
    """Ids used by tm notes (last 6 chars of every basename under TaskMem/)."""
    if not store.tm_root.is_dir():
        return set()
    return {p.stem[-6:] for p in store.tm_root.rglob("*.md")}


def find_realm(store: Store, realm: str) -> Path | None:
    folder = store.tm_root / realm
    for p in sorted(folder.glob("realm-*.md")) if folder.is_dir() else ():
        try:
            meta = notes.read(p).meta
        except Exception:  # noqa: BLE001 - a broken note is the validator's business
            continue
        if meta.get("kind") == "realm" and meta.get("realm") == realm:
            return p
    return None


def ensure_realm(store: Store, realm: str) -> str:
    """Basename of the realm note, creating realm + memory core if missing (idempotent, locked)."""
    if not REALM_RE.match(realm):
        realm = GLOBAL
    with store.lock():
        found = find_realm(store, realm)
        if found:
            return found.stem
        taken = taken_ids(store)
        rid = new_id(taken)
        cid = new_id(taken | {rid})
        realm_bn = make_basename("realm", realm, rid)
        core_bn = make_basename("core", f"memory {realm}", cid)
        base = {"tmv": 1, "realm": realm}
        core_title = f"Memory {realm}"
        realm_title = load_realm_map(store.vault)[1].get(realm) or f"Realm {realm}"
        # core first: the realm's memory_core link must resolve once the realm exists
        store.write(f"{TM_DIR}/{realm}/Memory/{core_bn}.md",
                    {**base, "id": cid, "kind": "core", "state": "active", "title": core_title,
                     "aliases": [core_title], "up": links.render(realm_bn), "scope": "memory"},
                    f"Memory core of realm {realm}.\n", create=True)
        store.write(f"{TM_DIR}/{realm}/{realm_bn}.md",
                    {**base, "id": rid, "kind": "realm", "state": "active", "title": realm_title,
                     "aliases": list(dict.fromkeys([realm_title, realm])), "up": None,
                     "memory_core": links.render(core_bn),
                     "task_cores": []},
                    f"Realm {realm}.\n", create=True)
        return realm_bn


# ---- task cores ------------------------------------------------------------------------------
# A task core is listed by exactly one note of its realm (B19): the realm note, or the memory trunk of its
# subject. Listed under a trunk, the core hangs off that trunk in the graph (realm → memory core → trunk →
# task core → waves), so the trunk's memory branches and the core's waves share one parent; the realm then
# does not list it too, which would close a loop.
def _listing_notes(store: Store, realm: str | None = None):
    """(meta, path) of every realm note and active trunk note (of `realm`) that may list task cores."""
    if not store.tm_root.is_dir():
        return
    folders = [store.tm_root / realm] if realm else sorted(p for p in store.tm_root.iterdir() if p.is_dir())
    for folder in folders:
        paths = sorted(folder.glob("realm-*.md")) + sorted(folder.glob("Memory/trunk-*.md")) + \
            sorted(folder.glob("Memory/branch-*.md"))          # a promoted branch keeps its prefix
        for p in paths:
            try:
                meta = notes.read(p).meta
            except Exception:  # noqa: BLE001 - broken notes are the validator's business
                continue
            if meta.get("kind") == "realm" or (meta.get("kind") == "trunk" and meta.get("state") == "active"):
                yield meta, p


def core_listings(store: Store, realm: str | None = None) -> list[tuple[str, str, Path]]:
    """(realm, task core basename, path of the note that lists it) for every listed task core."""
    out = []
    for meta, p in _listing_notes(store, realm):
        out += [(meta.get("realm"), links.target(x), p) for x in meta.get("task_cores") or [] if links.target(x)]
    return out


def realm_for_core(store: Store, core_basename: str) -> str | None:
    """The realm whose realm note or memory trunk lists this task core (dotpm project basename)."""
    return next((r for r, c, _ in core_listings(store) if c == core_basename), None)


def _set_cores(store: Store, p: Path, change) -> bool:
    note = store.read(p)
    cores = list(note.meta.get("task_cores") or [])
    new = change(cores)
    if new == cores:
        return False
    store.write(p, {**note.meta, "task_cores": new}, note.body, expected_rev=note.meta.get("rev"))
    return True


def _add(core_basename: str):
    return lambda cores: cores if core_basename in {links.target(x) for x in cores} \
        else cores + [links.render(core_basename)]


def _drop(core_basename: str):
    return lambda cores: [x for x in cores if links.target(x) != core_basename]


def link_core_to_realm(store: Store, realm: str, core_basename: str) -> bool:
    """List the core in the realm note's `task_cores` (downward link), unless a note of the realm already
    lists it (a memory trunk owns it). True if changed."""
    with store.lock():
        p = find_realm(store, realm)
        if p is None:
            raise TmError("E_NOT_FOUND", f"realm {realm!r} has no realm note")
        if any(c == core_basename for _, c, _ in core_listings(store, realm)):
            return False
        return _set_cores(store, p, _add(core_basename))


def _trunk_path(store: Store, realm: str, trunk: str) -> Path:
    for meta, p in _listing_notes(store, realm):
        if meta.get("kind") == "trunk" and trunk in (p.stem, meta.get("id"), meta.get("title")):
            return p
    raise TmError("E_NOT_FOUND", f"no active trunk {trunk!r} in realm {realm!r}")


def place_core(store: Store, core_basename: str, trunk: str | None = None, realm: str | None = None) -> dict:
    """Move a task core's listing to a memory trunk (`trunk`: id, basename or title) or back to its realm
    note (trunk=None). The core keeps its realm; one note lists it afterwards."""
    with store.lock():
        realm = realm_for_core(store, core_basename) or realm
        if not realm or find_realm(store, realm) is None:
            raise TmError("E_NOT_FOUND", f"task core {core_basename!r} is in no realm; pass realm=")
        target = _trunk_path(store, realm, trunk) if trunk else find_realm(store, realm)
        changed = False
        for _, c, p in core_listings(store, realm):
            if c == core_basename and p != target:
                changed |= _set_cores(store, p, _drop(core_basename))
        changed |= _set_cores(store, target, _add(core_basename))
        return {"core": core_basename, "realm": realm, "listed_by": target.stem, "changed": changed}
