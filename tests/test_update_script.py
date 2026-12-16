"""The install/update scripts run `tm upgrade` as a dry run only (docs/upgrade.md): scripts/update.sh on a
synthetic v1 vault reports the pending record and writes nothing; setup.ps1 never passes --apply."""
from __future__ import annotations

import hashlib
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import upgradeworld as uw

from taskmem.core import vaultmeta
from taskmem.core.store import Store

ROOT = Path(__file__).resolve().parents[1]


def _dead_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _digest(vault: Path) -> dict[str, str]:
    return {p.relative_to(vault).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(vault.rglob("*")) if p.is_file() and p.name not in ("lock", "taskindex.json")}


def _run(tmp_path: Path, vault: Path) -> subprocess.CompletedProcess:
    tm = tmp_path / "tm"     # this checkout's code, whatever venv runs the tests
    tm.write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -P -m taskmem.cli "$@"\n', encoding="utf-8")
    tm.chmod(0o755)
    env = {**os.environ, "TASKMEM_VAULT": str(vault), "TM": str(tm), "TASKMEM_BACKUP_DIR": str(tmp_path / "b")}
    return subprocess.run(["bash", str(ROOT / "scripts/update.sh")], env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=120)


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Linux operator script (bash, systemd); Windows installs use scripts/windows/setup.ps1")
@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_update_script_is_a_dry_run(tmp_path):
    vault = uw.v1(tmp_path / "v", _dead_port())
    before = _digest(vault)
    res = _run(tmp_path, vault)
    assert res.returncode == 1, res.stderr
    assert '"contract": "taskmem.contract/1.4"' in res.stdout and "record: create" in res.stdout
    assert "Nothing was changed" in res.stdout and _digest(vault) == before
    assert not (tmp_path / "b").exists()
    vaultmeta.write_record(Store(vault), 1, [{"id": "stamp", "from": 1, "to": 1}])
    res = _run(tmp_path, vault)
    assert res.returncode == 0 and "Vault is current" in res.stdout


def test_setup_ps1_runs_only_the_dry_run():
    text = (ROOT / "scripts/windows/setup.ps1").read_text(encoding="utf-8")
    calls = [line for line in text.splitlines() if "taskmem.cli" in line and "upgrade" in line]
    assert calls and not any("--apply" in line or "--revert" in line for line in calls)
