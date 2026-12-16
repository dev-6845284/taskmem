"""scripts/cutover-check.sh (B3): read-only, reports the journal and the live session nodes."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "cutover-check.sh"


def _digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Linux operator script (bash, systemd); Windows installs use scripts/windows/setup.ps1")
@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_cutover_check_is_read_only_and_reports(vault, tmp_path):
    (vault / "TaskMem/.tm").mkdir(parents=True, exist_ok=True)
    (vault / "TaskMem/.tm/journal.json").write_text(json.dumps({"op": "x", "steps": []}), encoding="utf-8")
    before = _digest(vault)
    env = {**os.environ, "LIVE_REPO": str(tmp_path / "no-repo")}
    out = subprocess.run(["bash", str(SCRIPT), str(vault)], capture_output=True, text=True, encoding="utf-8",
                         env=env, timeout=60)
    assert out.returncode == 1 and "NOT READY" in out.stdout
    assert "pending journal" in out.stdout and "ses-prod-1120-iiiiii" in out.stdout
    assert "live nodes:" in out.stdout and "not a git checkout" in out.stdout
    assert _digest(vault) == before
