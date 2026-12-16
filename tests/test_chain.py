"""Wave chain (chain.py): waves link core → pivot → neighbours, never as a star around the core."""
from __future__ import annotations

import pytest
from conftest import make_client
from test_waves import ArchClient

from taskmem.core.errors import TmError
from taskmem.core.ops import chain
from taskmem.core.ops import wave as wv
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.vault import load

CORE = "Projects/K/K.md"


def _note(root, rel, meta: str):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    stamps = 'taskIds: []\ncreatedAt: "2026-11-01T08:00:00.000Z"\nupdatedAt: "2026-11-01T08:00:00.000Z"\n'
    p.write_text(f"---\npm-project: true\n{meta}{stamps}---\n\n# x\n\nprev: [[y]]\n", encoding="utf-8")


def _vault(tmp_path, archived=()):
    root = tmp_path / "v"
    (root / "TaskMem").mkdir(parents=True)
    _note(root, CORE, 'id: "kcore"\ntitle: "K"\n')
    for n in range(1, 6):
        t = f"KK-W{n:02d} w{n}"
        arch = "archived: true\n" if n in archived else ""
        _note(root, f"Projects/K/{t}/{t}.md", f'id: "wave{n}"\ntitle: "{t}"\nparent: "[[Projects/K/K]]"\n{arch}')
    return root


def _parents(root):
    projects = {i.basename: i.project for i in load(root).dotpm.values() if i.kind == "project"}
    return [projects[f"KK-W{n:02d} w{n}"] for n in range(1, 6)]


def test_rule_pivot_is_first_open_wave(tmp_path):
    root = _vault(tmp_path, archived=(1, 2))
    assert len(chain.findings(load(root))) == 4          # a star: every wave but the pivot is off-chain
    fixed, failed = chain.relink(root, load(root))
    assert failed == [] and len(fixed) == 4
    assert _parents(root) == ["KK-W02 w2", "KK-W03 w3", "K", "KK-W03 w3", "KK-W04 w4"]
    assert chain.findings(load(root)) == []              # idempotent
    text = (root / "Projects/K/KK-W05 w5/KK-W05 w5.md").read_text(encoding="utf-8")
    assert 'parent: "[[Projects/K/KK-W04 w4/KK-W04 w4]]"' in text and "prev: [[y]]" in text


def test_all_archived_pivot_is_newest(tmp_path):
    root = _vault(tmp_path, archived=(1, 2, 3, 4, 5))
    chain.relink(root, load(root))
    assert _parents(root) == ["KK-W02 w2", "KK-W03 w3", "KK-W04 w4", "KK-W05 w5", "K"]


def test_validate_warns_and_doctor_fixes(tmp_path):
    root = _vault(tmp_path)
    warn = [w for w in validate(root)["warnings"] if w["code"] == "W_WAVE_CHAIN"]
    assert len(warn) == 4
    res = validate(root, fix=True)
    assert sum("wave chain" in f for f in res["fixed"]) == 4
    assert not [w for w in validate(root)["warnings"] if w["code"] == "W_WAVE_CHAIN"]
    assert _parents(root) == ["K", "KK-W01 w1", "KK-W02 w2", "KK-W03 w3", "KK-W04 w4"]


def test_archive_refuses_out_of_order(vault, client_kind, tmp_path):
    c = make_client(client_kind, ArchClient, tmp_path / "pm")
    core = c.add_project("Core")
    w1 = c.add_project("CO-W01 a", parent=core["id"])
    c.add_task(w1["id"], title="open one", status="todo")
    w2 = c.add_project("CO-W02 b", parent=w1["id"])            # chained: parent is the previous wave
    c.add_task(w2["id"], title="done one", status="done", completed="2026-11-01")
    with pytest.raises(TmError) as e:
        wv.wave_archive(Store(vault), c, w2["id"], realm="r1", force=True)
    assert e.value.code == "E_STATE" and "CO-W01 a" in e.value.message
    assert chain.api_core(c, c.get_project(w2["id"]))["id"] == core["id"]
    assert [n for n, _, _ in chain.api_waves(c.list_projects(), core["id"])] == [1, 2]
