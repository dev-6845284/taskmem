"""MEMORY IMPORT B4: the adapter a fresh agent wrote from skill/taskmem-import alone, for an unseen
synthetic SQLite format, passes the B1 checks: 0 lost, validate 0 errors, re-run unchanged, source
unchanged, backup restore byte-identical."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from conftest import NOW
from test_import import _snapshot

from taskmem.core.ops import backup as bk
from taskmem.core.ops.adapters import source_hash
from taskmem.core.ops.import_run import import_file
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

DIR = Path(__file__).parent / "data" / "import" / "skill-test"
SKILL = Path(__file__).parents[1] / "skill" / "taskmem-import" / "SKILL.md"


def test_skill_has_frontmatter_description():
    text = SKILL.read_text(encoding="utf-8")
    assert text.startswith("---\nname: taskmem-import\ndescription: ") and "\n---\n" in text[4:]


def test_agent_written_adapter_passes_import_checks(vault, tmp_path):
    (vault / "Projects/Core").mkdir(parents=True, exist_ok=True)
    (vault / "Projects/Core/Core.md").write_text("---\npm-project: true\n---\n# Core\n", encoding="utf-8")
    store, db, doc = Store(vault), tmp_path / "export" / "zettl.db", tmp_path / "doc.json"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.executescript((DIR / "zettl.sql").read_text(encoding="utf-8"))
    con.close()
    h0, before = source_hash(db), _snapshot(vault)
    out = subprocess.run([sys.executable, "-I", "-X", "utf8", str(DIR / "zettl_adapter.py"), str(db)], check=True,
                         capture_output=True, text=True, encoding="utf-8").stdout
    doc.write_text(out, encoding="utf-8")
    plan = json.loads((DIR / "zettl-plan.json").read_text(encoding="utf-8"))

    res = import_file(store, doc, "r1", plan=plan, apply=True, backup_dir=tmp_path / "b", now=NOW)
    assert res["lost"] == 0 and res["counts"]["facts"] == {"new": 7} and res["counts"]["links"] == {"resolved": 2}
    assert validate(vault, include_dotpm=False)["errors"] == []
    again = import_file(store, doc, "r1", plan=plan, apply=True, backup_dir=tmp_path / "b", now=NOW)
    assert again["counts"]["facts"] == {"unchanged": 7} and again["backup"] is None
    assert source_hash(db) == h0
    bk.backup_restore(res["backup"], tmp_path / "restored")
    assert _snapshot(tmp_path / "restored") == before
