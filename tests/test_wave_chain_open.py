"""WAVE CHAIN: wave_open on the native TaskStore writes the chain parent it reports, so validate shows no
W_WAVE_CHAIN after the 2nd and 3rd wave, nor after a wave opened behind an archived one."""
from __future__ import annotations

from taskmem.core.ops import wave as wv
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore


def _chain_warnings(vault) -> list:
    res = validate(vault)
    assert res["errors"] == []
    return [w for w in res["warnings"] if w["code"] == "W_WAVE_CHAIN"]


def _parent(ts, wave) -> str | None:
    return TaskStore(ts.vault).get_project(wave["id"])["parentId"]


def test_wave_open_chain_then_validate(vault):
    st, ts = Store(vault), TaskStore(vault)
    core = ts.create_project({"title": "Chain core"})
    w1 = wv.wave_open(st, ts, core["id"], "first", code="CH")["project"]
    assert _parent(ts, w1) == core["id"] and _chain_warnings(vault) == []
    r2 = wv.wave_open(st, ts, core["id"], "second")
    w2 = r2["project"]
    assert r2["chain"] and _parent(ts, w2) == w1["id"] and _chain_warnings(vault) == []
    w3 = wv.wave_open(st, ts, core["id"], "third")["project"]
    assert _parent(ts, w3) == w2["id"] and _chain_warnings(vault) == []
    task = ts.create_task(w1["id"], {"title": "First wave work", "tags": ["tm/branch"]})
    ts.update_task(task["id"], {"status": "done"})
    plan = wv.wave_archive(st, ts, w1["id"], mode="plan", realm="r1", force=True)
    bullets = "".join(f"- work done [[{c}]]\n" for c in plan["must_cite"])
    wv.wave_archive(st, ts, w1["id"], mode="commit", bullets_md=bullets, realm="r1", force=True)
    assert _parent(ts, w2) == core["id"] and _chain_warnings(vault) == []   # pivot moved to W02
    w4 = wv.wave_open(st, ts, core["id"], "fourth")["project"]
    assert _parent(ts, w4) == w3["id"] and _chain_warnings(vault) == []
