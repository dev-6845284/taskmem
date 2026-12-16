"""`tm upgrade` (vault-upgrade design §5) on synthetic vaults of every past shape (tests/upgradeworld.py):
the dry run writes nothing, apply takes a verified backup first and loses no fact, task, link or session,
a second apply changes nothing, revert is byte-identical, a newer vault is refused, a failed step is undone."""
from __future__ import annotations

import hashlib
import json
import socket
from pathlib import Path

import pytest
import upgradeworld as uw

from taskmem import cli
from taskmem.core import notes, vaultmeta
from taskmem.core.errors import TmError
from taskmem.core.ops import backup as bk
from taskmem.core.ops import migrate_guard
from taskmem.core.ops import upgrade as up
from taskmem.core.ops import upgrade_steps as us
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

MARK = Path("TaskMem/_meta/marker.md")


def _dead_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(migrate_guard, "OBSIDIAN_CONFIG", tmp_path / "no-obsidian.json")
    monkeypatch.delenv("DOTPM_URL", raising=False)
    monkeypatch.delenv("TASKMEM_VAULT", raising=False)
    monkeypatch.setenv("TASKMEM_BACKUP_DIR", str(tmp_path / "backups"))


@pytest.fixture
def v0(tmp_path):
    return uw.v0(tmp_path / "v0", _dead_port())


@pytest.fixture
def v1(tmp_path):
    return uw.v1(tmp_path / "v1", _dead_port())


def _digest(vault: Path) -> dict[str, str]:
    return {p.relative_to(vault).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(vault.rglob("*")) if p.is_file()}


def _tm(vault: Path, *argv) -> int:
    return cli.main(["--vault", str(vault), "--json", "upgrade", *argv])


def _out(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def test_dry_run_of_a_v0_vault_plans_m001_and_writes_nothing(v0, capsys):
    before = _digest(v0)
    assert _tm(v0) == 1
    p = _out(capsys)
    assert (p["recorded"], p["inferred"], p["current"], p["target"]) == (None, 0, 0, 1)
    assert [s["id"] for s in p["steps"]] == ["m001-dotpm-envelope"] and p["steps"][0]["changes"] == 15
    assert p["record_action"] == "update" and p["clean"] and p["tool"]["contract"] == "taskmem.contract/1.4"
    assert _digest(v0) == before


def test_apply_upgrades_v0_with_a_verified_backup_and_loses_nothing(v0, tmp_path, capsys):
    before = up.snapshot(v0)
    assert _tm(v0, "--apply") == 0
    res = _out(capsys)
    assert res["changed"] and [a["id"] for a in res["applied"]] == ["m001-dotpm-envelope"]
    assert Path(res["backup"]).parent == tmp_path / "backups" and bk.backup_verify(res["backup"])["ok"]
    after = up.snapshot(v0)
    assert up.compare(before, after) == [] and after["tm"]["fact"] == before["tm"]["fact"] >= 2
    assert after["tm"]["session"] == before["tm"]["session"] >= 1
    assert after["links"] == before["links"] and validate(v0)["errors"] == []
    rec = vaultmeta.read_record(v0)
    assert rec["vault_version"] == 1 and rec["applied"][0]["from"] == 0 and rec["applied"][0]["to"] == 1
    assert (res["current"], res["pending"], res["recorded"]) == (1, False, 1)


def test_second_apply_changes_nothing(v0, tmp_path, capsys):
    assert _tm(v0, "--apply") == 0
    capsys.readouterr()
    snap, backups = _digest(v0), sorted((tmp_path / "backups").glob("*.tar.gz"))
    assert _tm(v0, "--apply") == 0
    res = _out(capsys)
    assert not res["changed"] and res["backup"] is None and res["applied"] == []
    assert _digest(v0) == snap and sorted((tmp_path / "backups").glob("*.tar.gz")) == backups
    assert _tm(v0) == 0 and _out(capsys)["record_action"] == "none"


def test_revert_of_m001_is_byte_identical(v0, capsys):
    original = _digest(v0)
    assert _tm(v0, "--apply") == 0
    capsys.readouterr()
    assert _tm(v0, "--revert") == 0
    dry = _out(capsys)
    assert dry["mode"] == "revert-dry-run" and dry["step"]["id"] == "m001-dotpm-envelope"
    assert vaultmeta.read_record(v0)["vault_version"] == 1
    assert _tm(v0, "--revert", "--apply") == 0
    assert _out(capsys)["to_version"] == 0
    assert _digest(v0) == original


def test_v1_without_a_record_only_gets_the_record_and_reverts_cleanly(v1, capsys):
    original = _digest(v1)
    assert _tm(v1) == 1
    p = _out(capsys)
    assert (p["inferred"], p["current"], p["steps"], p["record_action"]) == (1, 1, [], "create")
    assert _tm(v1, "--apply") == 0
    res = _out(capsys)
    assert res["changed"] and res["applied"] == [] and res["backup"]
    rec = vaultmeta.read_record(v1)
    assert rec["vault_version"] == 1 and [a["id"] for a in rec["applied"]] == [up.STAMP]
    assert set(_digest(v1)) - set(original) == {vaultmeta.RECORD.as_posix()}
    assert validate(v1)["errors"] == []
    assert _tm(v1, "--revert", "--apply") == 0
    assert _digest(v1) == original


def test_a_newer_vault_is_refused(v1, capsys):
    store = Store(v1)
    vaultmeta.write_record(store, 2, [{"id": "m002-future", "from": 1, "to": 2}])
    before = _digest(v1)
    with pytest.raises(TmError) as e:
        up.plan(v1)
    assert e.value.code == "E_CONTRACT_VERSION" and e.value.data["vault_recorded"] == 2
    assert _tm(v1, "--apply") == 7 and _digest(v1) == before


def test_a_record_that_contradicts_the_notes_is_a_problem(v0, capsys):
    vaultmeta.write_record(Store(v0), 1, [{"id": up.STAMP, "from": 1, "to": 1}])
    assert _tm(v0) == 1
    assert any("no envelope" in prob for prob in _out(capsys)["problems"])
    before = _digest(v0)
    assert _tm(v0, "--apply") == 2 and _digest(v0) == before


# ---- the registry with a synthetic step 1 -> 2 (tests only) ---------------------------------------------
def _mark_plan(vault: Path) -> dict:
    return {"changes": 0 if (vault / MARK).exists() else 1, "problems": [], "detail": {}}


def _mark_apply(store: Store, plan: dict) -> dict:
    store.atomic_write(store.vault / MARK, "---\nmarker: 1\n---\n")
    return {"written": 1}


def _mark_revert(store: Store) -> dict:
    (store.vault / MARK).unlink(missing_ok=True)
    return {"removed": 1}


M002 = us.Step("m002-test-marker", 1, 2, "test marker", _mark_plan, _mark_apply, _mark_revert)


def _drop_fact_apply(store: Store, plan: dict) -> dict:
    fact = next(p for p in (store.vault / "TaskMem").rglob("fact-*.md"))
    (store.vault / "lost.md").write_bytes(fact.read_bytes())
    fact.unlink()
    return {}


def _drop_fact_revert(store: Store) -> dict:
    lost = store.vault / "lost.md"
    meta = notes.parse(lost.read_text(encoding="utf-8")).meta
    folder = "Archive/" if meta["state"] == "archived" else ""
    (store.vault / f"TaskMem/r1/Memory/{folder}fact-x.md").write_bytes(lost.read_bytes())
    lost.unlink()
    return {}


def test_chain_runs_every_pending_step_in_order(v0, monkeypatch):
    monkeypatch.setattr(vaultmeta, "VAULT_VERSION", 2)    # a tool that ships m002
    reg = (*us.REGISTRY, M002)
    p = up.plan(v0, reg, target=2)
    assert [s["id"] for s in p["steps"]] == ["m001-dotpm-envelope", "m002-test-marker"]
    res = up.apply(Store(v0), reg, target=2)
    assert [a["id"] for a in res["applied"]] == ["m001-dotpm-envelope", "m002-test-marker"]
    rec = vaultmeta.read_record(v0)
    assert rec["vault_version"] == 2 and [a["to"] for a in rec["applied"]] == [1, 2]
    assert not up.apply(Store(v0), reg, target=2)["changed"]
    monkeypatch.setattr(vaultmeta, "VAULT_VERSION", 1)
    with pytest.raises(TmError) as e:      # the shipped tool (1) refuses the upgraded vault
        up.plan(v0)
    assert e.value.code == "E_CONTRACT_VERSION"
    monkeypatch.setattr(vaultmeta, "VAULT_VERSION", 2)
    up.revert(Store(v0), reg, apply=True)
    assert not (v0 / MARK).exists() and vaultmeta.read_record(v0)["vault_version"] == 1


def test_a_step_that_loses_a_fact_is_undone_and_not_recorded(v1):
    bad = us.Step("m002-bad", 1, 2, "loses a fact", _mark_plan, _drop_fact_apply, _drop_fact_revert)
    with pytest.raises(TmError) as e:
        up.apply(Store(v1), (*us.REGISTRY, bad), target=2)
    assert e.value.code == "E_STATE" and "reverted" in e.value.message and e.value.data["backup"]
    assert any("tm counts changed" in prob for prob in e.value.data["problems"])
    assert vaultmeta.read_record(v1) is None and not (v1 / "lost.md").exists()


def test_a_step_without_revert_points_at_the_backup(v1, monkeypatch):
    monkeypatch.setattr(vaultmeta, "VAULT_VERSION", 2)
    plain = us.Step("m002-plain", 1, 2, "no revert", _mark_plan, _mark_apply, None)
    reg = (*us.REGISTRY, plain)
    up.apply(Store(v1), reg, target=2)
    with pytest.raises(TmError) as e:
        up.revert(Store(v1), reg, apply=True)
    assert e.value.code == "E_STATE" and "tm backup restore" in e.value.message
