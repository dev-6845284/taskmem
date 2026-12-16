"""B13: memory backups — create, verify (corruption, tampering, trial restore), restore, rotation, status."""
from __future__ import annotations

import gzip
import io
import json
import tarfile
from datetime import datetime, timedelta, timezone

import pytest

from taskmem.core.errors import TmError
from taskmem.core.ops import backup as bk
from taskmem.core.store import Store

NOW = datetime(2026, 11, 20, 1, 0, tzinfo=timezone.utc)


@pytest.fixture
def setup(vault, tmp_path):
    (vault / "Projects/Core").mkdir(parents=True, exist_ok=True)
    (vault / "Projects/Core/Core.md").write_text("---\npm-project: true\n---\n# Core\n", encoding="utf-8")
    return Store(vault), tmp_path / "backups"


def _members(archive):
    with tarfile.open(archive, "r:gz") as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}


def _rewrite(archive, members: dict, resign: bool = True):
    """Rebuild the archive with `members` (simulates tampering); re-sign the sidecar so only the manifest catches it."""
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    if resign:
        side = archive.with_name(archive.name + ".sha256")
        side.write_text(f"{bk._file_sha(archive)}  {archive.name}\n", encoding="utf-8")


def test_create_verify_restore(setup, tmp_path):
    store, dest = setup
    res = bk.backup_create(store, dest, now=NOW)
    arc = dest / "taskmem-20261120T010000Z.tar.gz"
    assert res["archive"] == str(arc) and res["verify"]["ok"]
    names = set(_members(arc))
    assert bk.MANIFEST in names and "Projects/Core/Core.md" in names
    assert "TaskMem/.tm/lock" not in names
    assert res["verify"]["restored_validate"]["errors"] == res["validate"]["errors"] == 0
    out = bk.backup_restore(arc, tmp_path / "restored")
    assert (tmp_path / "restored/Projects/Core/Core.md").read_text(encoding="utf-8").startswith("---\npm-project")
    assert not (tmp_path / "restored" / bk.MANIFEST).exists() and out["files"] == res["files"]
    with pytest.raises(TmError) as e:
        bk.backup_restore(arc, tmp_path / "restored")
    assert e.value.code == "E_STATE"
    with pytest.raises(TmError) as e:
        bk.backup_create(store, dest, now=NOW)
    assert e.value.code == "E_CONFLICT"


def test_detects_corruption(setup):
    store, dest = setup
    arc = dest / "taskmem-20261120T010000Z.tar.gz"
    bk.backup_create(store, dest, now=NOW)
    raw = bytearray(arc.read_bytes())
    raw[len(raw) // 2] ^= 0xFF                         # a flipped byte
    arc.write_bytes(bytes(raw))
    r = bk.backup_verify(arc)
    assert not r["ok"] and any("sidecar" in p for p in r["problems"])
    arc.write_bytes(bytes(raw[: len(raw) // 3]))       # a truncated file
    assert not bk.backup_verify(arc)["ok"]
    res = bk.backup_verify_all(dest)
    assert res["checked"] == 1 and len(res["bad"]) == 1
    assert not arc.exists() and arc.with_name(arc.name + ".bad").exists()   # quarantined
    assert bk.backup_status(dest, now=NOW)["bad"] == [arc.name + ".bad"]
    with pytest.raises(TmError) as e:
        bk.backup_restore(arc.with_name(arc.name + ".bad"), dest / "x")
    assert e.value.code == "E_BACKUP"


def test_detects_tampering(setup):
    store, dest = setup
    arc = dest / "taskmem-20261120T010000Z.tar.gz"
    bk.backup_create(store, dest, now=NOW)
    good = _members(arc)
    victim = next(n for n in good if n.startswith("TaskMem/") and n.endswith(".md"))
    _rewrite(arc, {**good, victim: good[victim] + b"\nedited\n"})
    assert any("hash mismatch" in p for p in bk.backup_verify(arc)["problems"])
    _rewrite(arc, {k: v for k, v in good.items() if k != victim})
    assert any(p == f"missing {victim}" for p in bk.backup_verify(arc)["problems"])
    _rewrite(arc, {**good, "../evil.md": b"x"})
    assert any("unsafe member" in p for p in bk.backup_verify(arc)["problems"])
    _rewrite(arc, {k: v for k, v in good.items() if k != bk.MANIFEST})
    assert any("manifest" in p for p in bk.backup_verify(arc)["problems"])
    arc.with_name(arc.name + ".sha256").unlink()
    assert "sidecar .sha256 missing" in bk.backup_verify(arc)["problems"]


def test_trial_restore_catches_broken_notes(setup):
    store, dest = setup
    arc = dest / "taskmem-20261120T010000Z.tar.gz"
    bk.backup_create(store, dest, now=NOW)
    good = _members(arc)
    victim = next(n for n in good if n.startswith("TaskMem/") and "/Memory/" not in n and n.endswith(".md")
                  and good[n].startswith(b"---"))
    broken = b"---\n: : not yaml [\n---\n"
    manifest = json.loads(good[bk.MANIFEST])
    for f in manifest["files"]:
        if f["path"] == victim:
            f["sha256"], f["size"] = bk._sha(broken), len(broken)
    _rewrite(arc, {**good, bk.MANIFEST: json.dumps(manifest).encode(), victim: broken})
    r = bk.backup_verify(arc)
    assert not r["ok"] and any("validate errors" in p for p in r["problems"])
    assert bk.backup_verify(arc, restore=False)["ok"]   # hashes alone cannot see it


def test_retention_bounds():
    start = datetime(2026, 1, 1, 2, 0, tzinfo=timezone.utc)
    stamps = [start + timedelta(days=i) for i in range(400)]       # 400 nightly backups
    kept = bk.retention(stamps)
    assert max(stamps) in kept
    assert len(kept) <= sum(bk.KEEP.values())
    newest = sorted(kept, reverse=True)
    assert newest[:7] == sorted(stamps, reverse=True)[:7]          # last 7 days, all kept
    months = {(s.year, s.month) for s in kept}
    assert len(months) >= 6
    assert bk.retention([]) == set()


def test_prune_and_status(setup):
    store, dest = setup
    for i in range(12):
        bk.backup_create(store, dest, now=NOW - timedelta(days=i), restore_check=False)
    dry = bk.backup_prune(dest, apply=False)
    assert dry["deleted"] and len(list(dest.glob("*.tar.gz"))) == 12
    res = bk.backup_prune(dest)
    left = sorted(p.name for p in dest.glob("*.tar.gz"))
    assert len(left) == len(res["kept"]) < 12 and "taskmem-20261120T010000Z.tar.gz" in left
    assert len(list(dest.glob("*.sha256"))) == len(left)
    st = bk.backup_status(dest, now=NOW + timedelta(hours=3))
    assert st["fresh"] and st["count"] == len(left) and st["latest"] == "taskmem-20261120T010000Z.tar.gz"
    assert not bk.backup_status(dest, now=NOW + timedelta(hours=30))["fresh"]
    assert not bk.backup_status(dest / "none")["fresh"]
    log = [json.loads(ln) for ln in (dest / "backup.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {e["event"] for e in log} == {"create", "prune"}


def test_run_and_cli(setup, capsys):
    from taskmem.cli import main
    store, dest = setup
    res = bk.backup_run(store, dest, now=NOW)
    assert res["verified"] == 1 and not res["bad"]
    assert main(["--vault", str(store.vault), "backup", "status", "--dest", str(dest), "--require-fresh", "1e6"]) == 0
    assert main(["--vault", str(store.vault), "backup", "verify", "--dest", str(dest)]) == 0
    (dest / "taskmem-20261120T010000Z.tar.gz").write_bytes(gzip.compress(b"junk"))
    assert main(["--vault", str(store.vault), "backup", "verify", "--dest", str(dest)]) == 9
    assert main(["--vault", str(store.vault), "backup", "status", "--dest", str(dest), "--require-fresh", "1"]) == 1
    capsys.readouterr()


def test_refuses_wrong_or_empty_vault(tmp_path):
    """A wrong vault path (e.g. a systemd Environment= split at a space) must fail, not save an empty backup."""
    with pytest.raises(TmError) as e:
        bk.backup_create(Store(tmp_path / "Obsidian"), tmp_path / "b", now=NOW)
    assert e.value.code == "E_NOT_FOUND" and not (tmp_path / "Obsidian").exists()
    (tmp_path / "empty/TaskMem").mkdir(parents=True)
    with pytest.raises(TmError) as e:
        bk.backup_create(Store(tmp_path / "empty"), tmp_path / "b", now=NOW)
    assert e.value.code == "E_STATE" and not list((tmp_path / "b").glob("*.tar.gz"))
