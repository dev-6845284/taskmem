"""The only writer of notes: flock on TaskMem/.tm/lock, rev CAS, atomic rename (Design.md §9.5).

Two note families share the lock, the journal and the change log: tm notes under TaskMem/ and the
task family (projects, waves, tasks) under Projects/. Each family has its own
checks and stamps; task notes keep their dotpm keys and are serialised style-preserving.
"""
from __future__ import annotations

import contextlib
import errno
import os
import tempfile
import time
from pathlib import Path, PurePosixPath

from . import CONTRACT_MAJOR, changes, notes, taskfront, vaultmeta
from .clock import now_iso
from .errors import TmError
from .ids import ALLOWED_PREFIX, BASENAME_RE, title_problems
from .notes import Note
from .schema import FORBIDDEN_KEYS
from .schema import check as schema_check
from .tasknotes import PROJECTS_DIR, TASK_KINDS, kind_of, layout_problems, schema_findings
from .vault import TM_DIR, TM_STATE_DIR

try:  # POSIX
    import fcntl

    def _try_lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)
except ImportError:  # Windows: lock the file's first byte; a held lock raises like EACCES
    import msvcrt

    def _try_lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise OSError(errno.EACCES, str(exc)) from None

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

LOCK_TIMEOUT_S = 5.0


class Store:
    def __init__(self, vault: Path, lock_timeout: float = LOCK_TIMEOUT_S):
        self.vault = Path(vault).resolve()
        self.tm_root = self.vault / TM_DIR
        self.projects_root = self.vault / PROJECTS_DIR
        self.state_dir = self.tm_root / TM_STATE_DIR
        self.lock_timeout = lock_timeout
        self._held = 0
        self._lock_fd = None

    # ---- locking -------------------------------------------------------
    @contextlib.contextmanager
    def lock(self, guard: bool = True):
        """Re-entrant within this Store; E_LOCKED after `lock_timeout` seconds. Every write takes it, so the
        vault-version guard runs here: a vault newer than this tool → E_CONTRACT_VERSION before any write
        (`guard=False` only for read-only snapshots such as backups)."""
        if self._held:
            self._held += 1
            try:
                yield
            finally:
                self._held -= 1
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.state_dir / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self.lock_timeout
        while True:
            try:
                _try_lock(fd)
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES):
                    os.close(fd)
                    raise
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise TmError("E_LOCKED", f"lock not obtained in {self.lock_timeout:g} s") from None
                time.sleep(0.05)
        self._held, self._lock_fd = 1, fd
        try:
            if guard:
                vaultmeta.check_writable(self.vault)
            yield
        finally:
            self._held = 0
            _unlock(fd)
            os.close(fd)
            self._lock_fd = None

    # ---- paths ---------------------------------------------------------
    def resolve(self, path: str | os.PathLike) -> Path:
        p = Path(path)
        p = (p if p.is_absolute() else self.vault / p).resolve()
        for root in (self.tm_root, self.projects_root):
            try:
                rel = p.relative_to(root)
            except ValueError:
                continue
            hidden = any(part.startswith(".") for part in rel.parts)
            if not rel.parts or hidden or (root == self.tm_root and rel.parts[0] == TM_STATE_DIR) \
                    or p.suffix != ".md":
                raise TmError("E_SCHEMA", f"{path}: not a writable note path")
            return p
        raise TmError("E_SCHEMA", f"{path}: tm writes only under {TM_DIR}/ and {PROJECTS_DIR}/")

    @staticmethod
    def is_task_family(meta: dict) -> bool:
        return meta.get("kind") in TASK_KINDS

    def read(self, path) -> Note:
        p = self.resolve(path)
        if not p.exists():
            raise TmError("E_NOT_FOUND", f"{path} does not exist")
        note = notes.read(p)
        tmv = note.meta.get("tmv")
        if isinstance(tmv, int) and tmv > CONTRACT_MAJOR:
            raise TmError("E_CONTRACT_VERSION", f"{path}: tmv {tmv} > {CONTRACT_MAJOR}")
        return note

    # ---- single-note checks before any write ---------------------------
    def _check(self, p: Path, meta: dict):
        if self.is_task_family(meta):
            return self._check_task(p, meta)
        if not p.is_relative_to(self.tm_root):
            raise TmError("E_SCHEMA", f"{p.name}: a {meta.get('kind')} note lives under {TM_DIR}/")
        tmv = meta.get("tmv")
        if isinstance(tmv, int) and tmv > CONTRACT_MAJOR:
            raise TmError("E_CONTRACT_VERSION", f"refusing to write tmv {tmv} (tool knows {CONTRACT_MAJOR})")
        findings = schema_check(meta, str(p))
        if findings:
            raise TmError(findings[0].code, "; ".join(f.message for f in findings),
                          findings=[f.to_dict() for f in findings])
        m = BASENAME_RE.match(p.stem)
        if not m or m.group(3) != meta["id"] or m.group(1) not in ALLOWED_PREFIX[meta["kind"]]:
            raise TmError("E_SCHEMA",
                          f"basename {p.stem!r} must be <prefix>-<slug>-{meta['id']} for kind {meta['kind']}")
        problems = title_problems(meta["title"])
        if problems:
            raise TmError("E_SCHEMA", "title: " + "; ".join(problems))
        for key in FORBIDDEN_KEYS:
            if key in meta:
                raise TmError("E_SCHEMA", f"forbidden key {key!r}")
        in_archive = "Archive" in p.relative_to(self.tm_root).parts[:-1]
        if (meta["state"] == "archived") != in_archive:
            raise TmError("E_INVARIANT", "I7: archived notes live in Archive/, others outside it")

    def _check_task(self, p: Path, meta: dict):
        if not p.is_relative_to(self.projects_root):
            raise TmError("E_SCHEMA", f"{p.name}: a {meta.get('kind')} note lives under {PROJECTS_DIR}/")
        rel = PurePosixPath(p.relative_to(self.vault).as_posix())
        findings = schema_findings(meta, str(rel))
        if findings:
            raise TmError(findings[0].code, "; ".join(f.message for f in findings),
                          findings=[f.to_dict() for f in findings])
        problems = layout_problems(rel, meta)
        if problems:
            raise TmError("E_INVARIANT", f"{rel}: " + "; ".join(problems))

    def _prepare_task(self, p: Path, meta: dict, *, expected_rev: int | None, create: bool,
                      current_path: Path | None = None) -> dict:
        """Task family: rev CAS only. `updatedAt` is the record's If-Match token and belongs to the
        caller (TaskStore); a note without the envelope counts as rev 0."""
        meta, src = dict(meta), current_path or p
        if create:
            if p.exists():
                raise TmError("E_CONFLICT", f"{p.name} already exists")
            meta["rev"] = 1
        else:
            if not src.exists():
                raise TmError("E_NOT_FOUND", f"{src} does not exist")
            current = notes.read(src).meta
            cur_rev = current.get("rev") or 0
            want = expected_rev if expected_rev is not None else (meta.get("rev") or 0)
            if want != cur_rev:
                raise TmError("E_CONFLICT", f"{src.name}: rev is {cur_rev}, expected {want}; re-read and retry",
                              current_rev=cur_rev)
            if current.get("id") != meta.get("id"):
                raise TmError("E_INVARIANT", f"I1: id is immutable ({current.get('id')} → {meta.get('id')})")
            if (current.get("kind") or kind_of(current)) != meta.get("kind"):
                raise TmError("E_STATE", "a task-family note keeps its kind")
            meta["rev"] = int(cur_rev) + 1
        self._check(p, meta)
        return meta

    def _serialize(self, meta: dict, body: str, previous: Path | None = None) -> str:
        if not self.is_task_family(meta):
            return notes.serialize(meta, body)
        prev = previous.read_text(encoding="utf-8") if previous is not None and previous.exists() else None
        return taskfront.serialize(meta, body, prev)

    def _log(self, op: str, meta: dict, p: Path):
        changes.append(self.state_dir, op, meta, p.relative_to(self.vault).as_posix())

    # ---- writes --------------------------------------------------------
    def _prepare(self, p: Path, meta: dict, *, expected_rev: int | None, create: bool,
                 current_path: Path | None = None) -> dict:
        """Final meta for a write (rev, created, updated, g) after CAS/immutability checks."""
        if self.is_task_family(meta):
            return self._prepare_task(p, meta, expected_rev=expected_rev, create=create, current_path=current_path)
        meta = dict(meta)
        stamp = now_iso()
        src = current_path or p
        if create:
            if p.exists():
                raise TmError("E_CONFLICT", f"{p.name} already exists")
            meta.setdefault("created", stamp)
            meta["rev"] = 1
        else:
            if not src.exists():
                raise TmError("E_NOT_FOUND", f"{src} does not exist")
            current = notes.read(src).meta
            cur_rev = current.get("rev")
            want = expected_rev if expected_rev is not None else meta.get("rev")
            if want != cur_rev:
                raise TmError("E_CONFLICT", f"{src.name}: rev is {cur_rev}, expected {want}; re-read and retry",
                              current_rev=cur_rev)
            if current.get("id") != meta.get("id"):
                raise TmError("E_INVARIANT", f"I1: id is immutable ({current.get('id')} → {meta.get('id')})")
            if current.get("kind") != meta.get("kind") and not (
                    current.get("kind") == "branch" and meta.get("kind") == "trunk"):
                raise TmError("E_STATE", "kind may change only by branch → trunk promotion")
            meta["created"] = current.get("created", meta.get("created"))
            meta["rev"] = int(cur_rev) + 1
        meta["updated"] = stamp
        meta["g"] = f"{meta.get('state')}-{meta.get('kind')}"
        self._check(p, meta)
        return meta

    def precheck(self, path, meta: dict):
        """Schema/naming/I7 checks of a planned write without writing. Multi-note ops check every
        step before journaling, so a bad step cannot leave half a commit behind."""
        p = self.resolve(path)
        if self.is_task_family(meta):
            return self._check(p, {**meta, "rev": meta.get("rev") or 1})
        stamp = now_iso()
        self._check(p, {**meta, "rev": meta.get("rev") or 1, "created": meta.get("created") or stamp,
                        "updated": stamp, "g": f"{meta.get('state')}-{meta.get('kind')}"})

    def write(self, path, meta: dict, body: str, *, expected_rev: int | None = None,
              create: bool = False) -> Note:
        """Create (rev=1) or update (rev+1, CAS on expected_rev). Sets g and updated."""
        p = self.resolve(path)
        with self.lock():
            meta = self._prepare(p, meta, expected_rev=expected_rev, create=create)
            self.atomic_write(p, self._serialize(meta, body, None if create else p))
            self._log("write", meta, p)
            return notes.read(p)

    def write_to(self, path, new_path, meta: dict, body: str, *, expected_rev: int) -> Note:
        """Update a note and move it (same basename) in one step, for Archive/ moves where I7
        forbids the intermediate states. The new file is written first, then the old one removed;
        a crash in between leaves a duplicate that journal roll-forward resolves."""
        src, dst = self.resolve(path), self.resolve(new_path)
        if src.name != dst.name:
            raise TmError("E_INVARIANT", "moves keep the basename")
        if src == dst:
            return self.write(src, meta, body, expected_rev=expected_rev)
        with self.lock():
            meta = self._prepare(dst, meta, expected_rev=expected_rev, create=False, current_path=src)
            if dst.exists():
                raise TmError("E_CONFLICT", f"{new_path} already exists")
            self.atomic_write(dst, self._serialize(meta, body, src))
            src.unlink()
            self._log("move", meta, dst)
            return notes.read(dst)

    def delete(self, path, *, expected_rev: int | None = None):
        p = self.resolve(path)
        with self.lock():
            if not p.exists():
                return
            meta = notes.read(p).meta
            if expected_rev is not None and meta.get("rev") != expected_rev:
                raise TmError("E_CONFLICT", f"{path}: rev changed; re-read")
            p.unlink()
            self._log("delete", meta, p)

    def move(self, path, new_path, *, expected_rev: int | None = None) -> Path:
        """Rename keeping the basename (used for Archive/ moves)."""
        src, dst = self.resolve(path), self.resolve(new_path)
        if src.name != dst.name:
            raise TmError("E_INVARIANT", "moves keep the basename")
        with self.lock():
            if expected_rev is not None and notes.read(src).meta.get("rev") != expected_rev:
                raise TmError("E_CONFLICT", f"{path}: rev changed; re-read")
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dst)
            self._log("move", notes.read(dst).meta, dst)
            return dst

    @staticmethod
    def atomic_write(p: Path, text: str):
        """temp file + fsync + rename in the target folder."""
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, p)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            raise

    _atomic_write = atomic_write   # old private name, kept for callers outside the store
