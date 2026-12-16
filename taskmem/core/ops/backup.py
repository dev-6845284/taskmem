"""B13: memory backups — snapshot, verify (corruption + trial restore), restore, rotate.

What is saved: the whole memory and task state of the vault — TaskMem/ (memory trees, sessions, summaries,
realms, Design, .tm state except the lock) and Projects/ (dotpm projects, waves, tasks), plus the dotpm
plugin settings (.obsidian/plugins/project-manager/data.json).

Archive: <dest>/taskmem-<UTC stamp>.tar.gz with MANIFEST.json as its first member (every file's path,
size and sha256, plus the live vault's validate counts at backup time), and a sidecar
<archive>.sha256 in `sha256sum` format, so `sha256sum -c` checks it without taskmem.
The snapshot is taken under the store lock, so no tm write lands half-way through it.

verify() checks, in order: the sidecar hash of the whole file; that every tar member is a plain file with
a safe relative path; that the members are exactly the manifest's and each hashes to its manifest value;
then (restore=True) a trial restore into a temp dir, re-hashed on disk and validated: it must give the
same number of validate errors the live vault had when the backup was made (0 normally).
A failed archive is renamed *.bad (kept for inspection, out of rotation; at most KEEP_BAD stay).

Rotation (prune): grandfather-father-son over the good archives — newest per day for KEEP["daily"] days,
newest per ISO week for KEEP["weekly"] weeks, newest per month for KEEP["monthly"] months; the newest
archive is always kept. Bound: daily + weekly + monthly archives (17 by default).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import tempfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

from ... import __version__
from ..clock import iso_z, parse_dt, utc_now
from ..errors import TmError
from ..store import Store
from .validate import validate

SOURCES = ("TaskMem", "Projects", ".obsidian/plugins/project-manager/data.json")
SKIP = {"TaskMem/.tm/lock", "TaskMem/.tm/nightly/.lock", "TaskMem/.tm/taskindex.json"}  # lock files, the index cache
MANIFEST = "MANIFEST.json"
PREFIX, SUFFIX = "taskmem-", ".tar.gz"
KEEP = {"daily": 7, "weekly": 4, "monthly": 6}
KEEP_BAD = 3
FRESH_HOURS = 26
FORMAT = 1


def backup_dir(dest: str | os.PathLike | None = None) -> Path:
    """Where archives live: dest, else TASKMEM_BACKUP_DIR, else ~/.local/share/taskmem/backups."""
    raw = dest or os.environ.get("TASKMEM_BACKUP_DIR") or Path.home() / ".local/share/taskmem/backups"
    return Path(raw).expanduser()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _collect(vault: Path) -> list[tuple[str, Path]]:
    out = []
    for src in SOURCES:
        root = vault / src
        paths = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file()) if root.is_dir() else []
        for p in paths:
            rel = p.relative_to(vault).as_posix()
            if rel not in SKIP and not p.is_symlink():
                out.append((rel, p))
    return out


def _empty_dirs(vault: Path) -> list[str]:
    return sorted(d.relative_to(vault).as_posix() for src in SOURCES[:2] if (vault / src).is_dir()
                  for d in [vault / src, *(vault / src).rglob("*")] if d.is_dir() and not any(d.iterdir()))


def _counts(res: dict) -> dict:
    return {"errors": len(res["errors"]), "warnings": len(res["warnings"])}


def _add(tar: tarfile.TarFile, name: str, data: bytes, mtime: float):
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = len(data), int(mtime), 0o644
    tar.addfile(info, io.BytesIO(data))


def _write_archive(store: Store, out: Path, stamp: datetime) -> dict:
    """Snapshot under the store lock into `out` (a temp path); returns the manifest."""
    if not (store.vault / "TaskMem").is_dir():
        raise TmError("E_NOT_FOUND", f"{store.vault} has no TaskMem/ folder: wrong vault path?")
    with store.lock(guard=False):    # read-only: a newer vault is still backed up
        files = [(rel, p.read_bytes(), p.stat().st_mtime) for rel, p in _collect(store.vault)]
        live = _counts(validate(store.vault, include_dotpm=False, now=stamp))
        dirs = _empty_dirs(store.vault)
    if not any(rel.startswith("TaskMem/") and rel.endswith(".md") for rel, _, _ in files):
        raise TmError("E_STATE", f"nothing to back up in {store.vault}/TaskMem")
    manifest = {"format": FORMAT, "created": iso_z(stamp), "tool_version": __version__,
                "vault": str(store.vault), "sources": list(SOURCES), "validate": live,
                "dirs": dirs, "files": [{"path": rel, "size": len(b), "sha256": _sha(b)} for rel, b, _ in files]}
    with tarfile.open(out, "w:gz") as tar:
        _add(tar, MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1).encode(), stamp.timestamp())
        for rel, data, mtime in files:
            _add(tar, rel, data, mtime)
    with open(out, "r+b") as f:     # Windows refuses fsync on a read-only handle (EBADF)
        os.fsync(f.fileno())
    return manifest


def _log(dest: Path, event: dict):
    with open(dest / "backup.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": iso_z(utc_now()), **event}, ensure_ascii=False) + "\n")


def backup_create(store: Store, dest=None, now: datetime | None = None, restore_check: bool = True) -> dict:
    """Snapshot → verify (with a trial restore) → keep, or quarantine as *.bad and raise E_BACKUP."""
    dest = backup_dir(dest)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = utc_now(now).replace(microsecond=0)
    final = dest / f"{PREFIX}{stamp.strftime('%Y%m%dT%H%M%SZ')}{SUFFIX}"
    if final.exists():
        raise TmError("E_CONFLICT", f"{final.name} already exists")
    fd, tmp = tempfile.mkstemp(dir=dest, prefix=".partial-", suffix=SUFFIX)
    os.close(fd)
    try:
        manifest = _write_archive(store, Path(tmp), stamp)
        os.replace(tmp, final)
    finally:
        Path(tmp).unlink(missing_ok=True)
    final.with_name(final.name + ".sha256").write_text(f"{_file_sha(final)}  {final.name}\n", encoding="utf-8")
    res = backup_verify(final, restore=restore_check)
    _log(dest, {"event": "create", "archive": final.name, "ok": res["ok"], "files": len(manifest["files"])})
    if not res["ok"]:
        _quarantine(final)
        raise TmError("E_BACKUP", f"new backup failed verification: {res['problems']}", archive=res["archive"])
    return {"archive": str(final), "files": len(manifest["files"]), "bytes": final.stat().st_size,
            "validate": manifest["validate"], "verify": res}


def _read_members(tar: tarfile.TarFile, problems: list) -> dict[str, bytes]:
    data = {}
    for m in tar.getmembers():
        name = m.name
        if not m.isfile() or name.startswith("/") or ".." in Path(name).parts or "\\" in name:
            problems.append(f"unsafe member {name!r}")
            continue
        if name in data:
            problems.append(f"duplicate member {name}")
        data[name] = tar.extractfile(m).read()
    return data


def _check_members(data: dict[str, bytes], problems: list) -> dict | None:
    try:
        manifest = json.loads(data.pop(MANIFEST))
    except (KeyError, ValueError) as e:
        problems.append(f"manifest unreadable: {e}")
        return None
    want = {f["path"]: f["sha256"] for f in manifest.get("files", [])}
    missing, extra = set(want) - set(data), set(data) - set(want)
    problems += [f"missing {p}" for p in sorted(missing)] + [f"unexpected {p}" for p in sorted(extra)]
    problems += [f"hash mismatch {p}" for p in sorted(set(want) & set(data)) if _sha(data[p]) != want[p]]
    return manifest


def _trial_restore(archive: Path, manifest: dict, problems: list) -> dict:
    with tempfile.TemporaryDirectory(prefix="tm-restore-") as tmp:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(tmp, filter="data")
        root = Path(tmp)
        bad = [f["path"] for f in manifest["files"]
               if not (root / f["path"]).is_file() or _file_sha(root / f["path"]) != f["sha256"]]
        problems += [f"restored file differs {p}" for p in bad]
        got = _counts(validate(root, include_dotpm=False, now=parse_dt(manifest["created"])))
    if got["errors"] > manifest.get("validate", {}).get("errors", 0):
        problems.append(f"restored vault has {got['errors']} validate errors "
                        f"(live vault had {manifest['validate']['errors']} at backup time)")
    return got


def backup_verify(archive, restore: bool = True) -> dict:
    """Integrity (+ trial restore). Never raises on a bad archive: returns ok=False with the problems."""
    archive = Path(archive)
    problems: list[str] = []
    side = archive.with_name(archive.name + ".sha256")
    if not side.is_file():
        problems.append("sidecar .sha256 missing")
    elif side.read_text(encoding="utf-8").split()[0] != _file_sha(archive):
        problems.append("archive sha256 differs from its sidecar (file changed or corrupted)")
    manifest, restored = None, None
    try:
        with tarfile.open(archive, "r:gz") as tar:
            manifest = _check_members(_read_members(tar, problems), problems)
        if manifest and restore and not problems:
            restored = _trial_restore(archive, manifest, problems)
    except (tarfile.TarError, OSError, EOFError, ValueError, zlib.error) as e:
        problems.append(f"unreadable archive: {type(e).__name__}: {e}")
    return {"archive": str(archive), "ok": not problems, "problems": problems[:20],
            "files": len(manifest["files"]) if manifest else None,
            "created": manifest.get("created") if manifest else None, "restored_validate": restored}


def _quarantine(archive: Path):
    for p in (archive, archive.with_name(archive.name + ".sha256")):
        if p.exists():
            p.rename(p.with_name(p.name + ".bad"))


def archives(dest: Path) -> list[Path]:
    return sorted(dest.glob(f"{PREFIX}*{SUFFIX}"), reverse=True)  # newest first (stamp sorts)


def _stamp(p: Path) -> datetime:
    return datetime.strptime(p.name[len(PREFIX):-len(SUFFIX)], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def backup_verify_all(dest=None, restore: bool = True) -> dict:
    """Verify every kept archive; quarantine the bad ones."""
    dest = backup_dir(dest)
    results = [backup_verify(a, restore=restore) for a in archives(dest)] if dest.is_dir() else []
    for r in results:
        if not r["ok"]:
            _quarantine(Path(r["archive"]))
            _log(dest, {"event": "quarantine", "archive": Path(r["archive"]).name, "problems": r["problems"]})
    return {"checked": len(results), "bad": [r for r in results if not r["ok"]],
            "ok": sum(r["ok"] for r in results)}


def retention(stamps: list[datetime], keep: dict | None = None) -> set[datetime]:
    """GFS: which of `stamps` (any order) to keep."""
    keep = {**KEEP, **(keep or {})}
    kept: set[datetime] = set()
    ordered = sorted(stamps, reverse=True)
    for key, n in (("daily", keep["daily"]), ("weekly", keep["weekly"]), ("monthly", keep["monthly"])):
        seen: list = []
        for s in ordered:
            local = s.astimezone()
            bucket = (local.date() if key == "daily" else local.isocalendar()[:2] if key == "weekly"
                      else (local.year, local.month))
            if bucket not in seen and len(seen) < n:
                seen.append(bucket)
                kept.add(s)
    if ordered:
        kept.add(ordered[0])
    return kept


def backup_prune(dest=None, keep: dict | None = None, apply: bool = True) -> dict:
    """Delete archives outside the GFS set and all but the KEEP_BAD newest quarantined ones."""
    dest = backup_dir(dest)
    arch = archives(dest) if dest.is_dir() else []
    kept = retention([_stamp(a) for a in arch], keep)
    drop = [a for a in arch if _stamp(a) not in kept]
    bad = sorted(dest.glob(f"{PREFIX}*{SUFFIX}.bad"), reverse=True)[KEEP_BAD:] if dest.is_dir() else []
    if apply:
        for a in drop:
            a.unlink()
            a.with_name(a.name + ".sha256").unlink(missing_ok=True)
        for b in bad:
            b.unlink()
            Path(str(b).replace(f"{SUFFIX}.bad", f"{SUFFIX}.sha256.bad")).unlink(missing_ok=True)
        if drop or bad:
            _log(dest, {"event": "prune", "deleted": [a.name for a in drop + bad]})
    return {"kept": [a.name for a in arch if _stamp(a) in kept], "deleted": [a.name for a in drop + bad],
            "applied": apply}


def backup_status(dest=None, now: datetime | None = None) -> dict:
    dest = backup_dir(dest)
    arch = archives(dest) if dest.is_dir() else []
    latest = arch[0] if arch else None
    age = (utc_now(now) - _stamp(latest)).total_seconds() / 3600 if latest else None
    return {"dir": str(dest), "count": len(arch), "bytes": sum(a.stat().st_size for a in arch),
            "latest": latest.name if latest else None, "age_hours": round(age, 1) if age is not None else None,
            "fresh": age is not None and age <= FRESH_HOURS,
            "bad": [b.name for b in dest.glob(f"{PREFIX}*{SUFFIX}.bad")] if dest.is_dir() else []}


def backup_restore(archive, to) -> dict:
    """Verify, then extract into `to` (must be missing or empty). Never writes into the live vault."""
    archive, to = Path(archive), Path(to).expanduser()
    if to.exists() and any(to.iterdir()):
        raise TmError("E_STATE", f"{to} is not empty; restore into a new folder, then swap folders by hand")
    res = backup_verify(archive, restore=True)
    if not res["ok"]:
        raise TmError("E_BACKUP", f"archive failed verification: {res['problems']}", archive=str(archive))
    to.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(to, filter="data")
    manifest = json.loads((to / MANIFEST).read_text(encoding="utf-8"))
    for d in manifest.get("dirs", []):
        if ".." not in Path(d).parts and not Path(d).is_absolute():
            (to / d).mkdir(parents=True, exist_ok=True)
    (to / MANIFEST).unlink()
    return {"restored_to": str(to), "files": res["files"], "created": res["created"],
            "validate": res["restored_validate"]}


def backup_run(store: Store, dest=None, now: datetime | None = None) -> dict:
    """The scheduled job: create (verified) → re-verify every kept archive → prune."""
    created = backup_create(store, dest, now)
    checked = backup_verify_all(dest)
    pruned = backup_prune(dest)
    return {"created": created["archive"], "files": created["files"], "verified": checked["ok"],
            "bad": [b["archive"] for b in checked["bad"]], "deleted": pruned["deleted"], "kept": len(pruned["kept"])}
