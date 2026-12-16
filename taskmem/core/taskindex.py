"""In-memory index of the task-family notes under Projects/.

`refresh()` walks Projects/, stats every note and re-parses only the files whose mtime or size changed,
so a long-lived process (the MCP server) pays one stat walk per call. With a `cache` path, a new process
starts from the parsed notes of `.tm/taskindex.json` (indexcache) and saves it again when a note changed.
Sync-conflict copies, hidden folders and notes without dotpm markers are skipped (validate reports them).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import indexcache, notes
from .links import LINK_RE
from .tasknotes import ARCHIVE_DIR, PROJECTS_DIR, kind_of
from .vault import CONFLICT_RE


@dataclass
class Item:
    path: Path          # absolute
    rel: str            # vault-relative, posix
    meta: dict
    body: str
    stamp: tuple[int, int]

    @property
    def kind(self) -> str | None:
        return kind_of(self.meta)

    @property
    def id(self) -> str:
        return str(self.meta.get("id") or "")

    @property
    def basename(self) -> str:
        return self.path.stem

    @property
    def title(self) -> str:
        return str(self.meta.get("title") or "")

    @property
    def in_archive(self) -> bool:
        return ARCHIVE_DIR in Path(self.rel).parts[:-1]


class TaskIndex:
    def __init__(self, vault: Path, cache: Path | None = None):
        self.vault = Path(vault)
        self.root = self.vault / PROJECTS_DIR
        self._cache: dict[str, Item] = {}
        self._disk = cache          # the persistent cache, read on the first refresh
        self._loaded = cache is None
        self.errors: list[tuple[str, str]] = []
        self.by_id: dict[str, Item] = {}
        self.by_basename: dict[str, Item] = {}
        self.by_relstem: dict[str, Item] = {}
        self._by_project: dict[str, list[Item]] | None = None

    def _files(self):
        if not self.root.is_dir():
            return
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for f in filenames:
                if f.endswith(".md") and not CONFLICT_RE.search(f):
                    yield Path(dirpath) / f

    def _load(self, path: Path, stamp: tuple[int, int]) -> Item | None:
        rel = path.relative_to(self.vault).as_posix()
        try:
            note = notes.read(path)
        except (notes.FrontmatterError, UnicodeDecodeError, OSError) as exc:
            self.errors.append((rel, str(exc)))
            return None
        return Item(path, rel, note.meta, note.body, stamp)

    def _from_disk(self) -> None:
        self._loaded = True
        for rel, (stamp, meta, body) in indexcache.load(self._disk).items():
            path = self.vault / rel
            self._cache[str(path)] = Item(path, rel, meta, body, stamp)

    def refresh(self) -> TaskIndex:
        if not self._loaded:
            self._from_disk()
        fresh: dict[str, Item] = {}
        self.errors = []
        parsed = 0
        for path in self._files():
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            stamp, key = (st.st_mtime_ns, st.st_size), str(path)
            old = self._cache.get(key)
            item = old if old is not None and old.stamp == stamp else self._load(path, stamp)
            parsed += item is not old
            if item is not None:
                fresh[key] = item
        changed = parsed or len(fresh) != len(self._cache)
        self._cache = fresh
        if changed and self._disk is not None:
            indexcache.save(self._disk, fresh.values())
        items = [i for i in fresh.values() if i.kind]
        self.by_id = {i.id: i for i in items if i.id}
        self.by_basename = {i.basename: i for i in items}
        self.by_relstem = {i.rel[:-3]: i for i in items}
        self._by_project = None
        return self

    def tasks_of(self, project_id: str) -> list[Item]:
        """Tasks whose projectId resolves to `project_id` (computed once per refresh)."""
        if self._by_project is None:
            groups: dict[str, list[Item]] = {}
            for t in self.tasks():
                owner = self.resolve(t.meta.get("projectId"))
                if owner is not None:
                    groups.setdefault(owner.id, []).append(t)
            self._by_project = groups
        return list(self._by_project.get(project_id, []))

    def projects(self) -> list[Item]:
        """Projects and waves."""
        return [i for i in self.by_id.values() if i.kind in ("project", "wave")]

    def tasks(self) -> list[Item]:
        return [i for i in self.by_id.values() if i.kind == "task"]

    def resolve(self, link) -> Item | None:
        """The note a wikilink value points at: a path form `[[Projects/…/X]]`, a basename, then the
        basename without a trailing `.md` (titles ending in `.md` give `x.md.md` files)."""
        if not isinstance(link, str):
            return None
        m = LINK_RE.match(link.strip())
        if not m:
            return None
        raw = m.group(1).strip()
        for key in (raw, raw[:-3] if raw.endswith(".md") else None):
            if key is None:
                continue
            hit = self.by_relstem.get(key) or self.by_basename.get(key.rsplit("/", 1)[-1])
            if hit is not None:
                return hit
        return None

    def link_alias(self, link) -> str | None:
        m = LINK_RE.match(link.strip()) if isinstance(link, str) else None
        return m.group(2) if m else None
