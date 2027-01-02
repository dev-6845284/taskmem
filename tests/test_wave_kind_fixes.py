"""Wave groups, fixes from the branch review: emptied kinds, shared wave numbers, archived cores, batch keys."""
from __future__ import annotations

import pytest

from taskmem.core.ops import chain
from taskmem.core.ops import realm as rl
from taskmem.core.ops import wave_kind as wk
from taskmem.core.ops import wave_list as wl
from taskmem.core.ops.graph_export import export_graph
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore
from taskmem.core.vault import load

EMPTIED = pytest.mark.parametrize("value", ["null", '""', "false", "0"], ids=["null", "empty", "false", "zero"])


def _core(vault, title="Kind core"):
    st, ts = Store(vault), TaskStore(vault)
    return st, ts, ts.create_project({"title": title})["id"]


def _wave(ts, core, title, kind=None):
    return ts.create_project({"title": title, "parentId": core, **({"work_kind": kind} if kind else {})})


def _hand_edit(vault, wave, value):
    """What Obsidian leaves behind when a property is emptied."""
    note = vault / wave["path"]
    text = note.read_text(encoding="utf-8")
    note.write_text(text.replace("---\n", f"---\nwork_kind: {value}\n", 1), encoding="utf-8")
    return note


@EMPTIED
def test_a_write_heals_an_emptied_kind(vault, value):
    _, ts, core = _core(vault)
    wave = _wave(ts, core, "KC-W01 a")
    note = _hand_edit(vault, wave, value)
    ts.create_task(wave["id"], {"title": "A task"})
    assert "work_kind" not in note.read_text(encoding="utf-8")
    ts.archive_project(wave["id"])
    assert ts.get_project(wave["id"])["archived"]


@EMPTIED
def test_clearing_repairs_an_emptied_kind(vault, value):
    _, ts, core = _core(vault)
    wave = _wave(ts, core, "KC-W01 a")
    note = _hand_edit(vault, wave, value)
    assert wk.wave_kind(ts, wave["id"], "")["work_kind"] is None
    assert "work_kind" not in note.read_text(encoding="utf-8")


def test_clearing_one_wave_always_writes(vault):
    _, ts, core = _core(vault)
    wave = _wave(ts, core, "KC-W01 a")
    wk.wave_kind(ts, wave["id"], "")
    assert ts.get_project(wave["id"])["updatedAt"] != wave["updatedAt"]


def test_update_project_with_an_empty_kind_removes_the_key(vault):
    _, ts, core = _core(vault)
    wave = _wave(ts, core, "KC-W01 a", "Looks")
    ts.update_project(wave["id"], {"work_kind": ""})
    assert "work_kind" not in (vault / wave["path"]).read_text(encoding="utf-8")


def test_waves_sharing_a_number_group_the_same_everywhere(vault):
    st, ts, core = _core(vault)
    for n in range(1, 12):
        _wave(ts, core, f"KC-W{n:02d} w", "Looks")
    ids = [_wave(ts, core, title, "Looks")["id"] for title in ("W12 alpha", "W12 Beta")]
    chain.relink_live(ts, core)
    assert chain.findings(load(vault), "Kind core") == []
    [res] = wl.wave_list(st, ts, core=core)
    listed = {w["wave_id"]: w["group"] for w in res["waves"]}
    nodes = {n["key"]: n for n in export_graph(vault)["nodes"]}
    assert {i: nodes[f"pm:{i}"]["group"] for i in listed} == listed
    assert sorted(listed[i] for i in ids) == ["Looks 1", "Looks 2"]


def test_upkeep_skips_the_waves_of_an_archived_core(vault):
    st, ts, core = _core(vault)
    rl.link_core_to_realm(st, "r1", "Kind core")
    waves = [_wave(ts, core, f"KC-W{n:02d} w")["id"] for n in range(1, 14)]
    ts.archive_project(waves[0])
    assert [t["wave_id"] for t in wk.unsorted_waves(st, ts)] == waves      # an archived wave still counts
    ts.archive_project(core)
    assert wk.unsorted_waves(st, ts) == []


def test_batch_code_finds_waves_with_punctuation_after_the_number(vault):
    _, ts, core = _core(vault)
    ids = [_wave(ts, core, t)["id"] for t in ("W01. foo", "W02-bar", "W03, baz", "KC-W04, x")]
    wanted = {"W01": "Looks", "W02": "Looks", "W03": "Looks", "KC-W04": "Looks"}
    res = wk.set_kinds(ts, core, wanted, commit=True)
    assert res["unknown"] == [] and [ts.get_project(i)["work_kind"] for i in ids] == ["Looks"] * 4
    assert wk.set_kinds(ts, core, {"W01.": "Sounds"})["unknown"] == []      # the first word still works


def test_batch_code_that_fits_two_waves_stays_unknown(vault):
    _, ts, core = _core(vault)
    for title in ("W01. foo", "W01 bar"):
        _wave(ts, core, title)
    assert wk.set_kinds(ts, core, {"W01": "Looks"})["unknown"] == ["W01"]
