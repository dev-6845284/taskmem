"""work_kind: the kind of work stored on a wave's project note."""
from __future__ import annotations

import asyncio

import pytest

from taskmem import cli, mcp_server
from taskmem.core.errors import TmError
from taskmem.core.ops import rebalance as rb
from taskmem.core.ops import wave as wv
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore


def test_store_round_trip(vault):
    ts = TaskStore(vault)
    core = ts.create_project({"title": "Core two"})
    w = ts.create_project({"title": "CO-W01 a", "parentId": core["id"], "work_kind": "Looks"})
    assert w["work_kind"] == "Looks" and ts.get_project(core["id"])["work_kind"] is None
    assert {p["title"]: p["work_kind"] for p in ts.list_projects()} == {
        "Core": None, "W01 wave": None, "Core two": None, "CO-W01 a": "Looks"}      # the first two are the fixture's
    ts.update_project(w["id"], {"description": "x"})
    assert ts.get_project(w["id"])["work_kind"] == "Looks"          # other edits keep it
    assert validate(vault)["errors"] == []
    ts.update_project(w["id"], {"work_kind": None})
    assert ts.get_project(w["id"])["work_kind"] is None
    assert "work_kind" not in (vault / w["path"]).read_text(encoding="utf-8")


def _project(vault):
    st, ts = Store(vault), TaskStore(vault)
    return st, ts, ts.create_project({"title": "Kind core"})["id"]


def _open(st, ts, core, label, kind=None):
    return wv.wave_open(st, ts, core, label, code="KC", work_kind=kind)


def _stored(ts, res):
    return ts.get_project(res["project"]["id"])["work_kind"]


def test_open_stores_the_kind_in_the_existing_spelling(vault):
    st, ts, core = _project(vault)
    first = _open(st, ts, core, "a", "Crime cases")
    assert first["work_kind"] == "Crime cases" and first["kinds"] == {"Crime cases": 1} and first["warnings"] == []
    second = _open(st, ts, core, "b", "crime  CASES")
    assert second["work_kind"] == "Crime cases" == _stored(ts, second)
    assert second["kinds"] == {"Crime cases": 2} and second["warnings"] == []


def test_open_without_a_kind_warns_only_when_it_matters(vault):
    st, ts, core = _project(vault)
    for label in ("a", "b"):
        res = _open(st, ts, core, label)
        assert res["warnings"] == [] and res["work_kind"] is None and res["kinds"] == {}
    _open(st, ts, core, "c", "Looks")
    warned = _open(st, ts, core, "d")["warnings"]
    assert len(warned) == 1 and warned[0].startswith("W_WORK_KIND") and "Kinds in use: Looks" in warned[0]


def test_thirteenth_wave_without_a_kind_warns(vault):
    st, ts, core = _project(vault)
    for i in range(12):
        assert _open(st, ts, core, f"w{i}")["warnings"] == []
    warned = _open(st, ts, core, "last")["warnings"]
    assert len(warned) == 1 and warned[0].startswith("W_WORK_KIND") and "Kinds in use: none" in warned[0]


def test_thirteenth_kind_warns(vault):
    st, ts, core = _project(vault)
    names = [f"Kind {chr(ord('A') + i)}" for i in range(12)]
    for name in names:
        assert _open(st, ts, core, name.lower(), name)["warnings"] == []
    res = _open(st, ts, core, "extra", "Extra")
    assert res["existing"] is False and _stored(ts, res) == "Extra" and len(res["kinds"]) == 13
    assert res["warnings"] == [
        f"W_WORK_KIND Extra is kind number 13 of this project; reuse one if it fits: {', '.join(names)}"]


def test_reopen_fills_a_missing_kind_only(vault):
    st, ts, core = _project(vault)
    assert _open(st, ts, core, "a")["work_kind"] is None
    filled = _open(st, ts, core, "a", "Looks")
    assert filled["existing"] and filled["work_kind"] == "Looks" == _stored(ts, filled)
    assert filled["kinds"] == {"Looks": 1} and filled["warnings"] == []
    for kind in ("Sounds", None):
        again = _open(st, ts, core, "a", kind)
        assert again["existing"] and again["work_kind"] == "Looks" == _stored(ts, again)
        assert again["kinds"] == {"Looks": 1} and again["warnings"] == []


def test_bad_kind_opens_nothing(vault):
    st, ts, core = _project(vault)
    before = len(ts.list_projects(include_archived=True))
    with pytest.raises(TmError) as e:
        _open(st, ts, core, "a", "Cases 2")
    assert e.value.code == "E_SCHEMA" and len(ts.list_projects(include_archived=True)) == before


def test_overflow_waves_inherit_the_kind(vault):
    st, ts, core = _project(vault)
    wave = _open(st, ts, core, "a", "Looks")["project"]
    for i in range(13):
        ts.create_task(wave["id"], {"title": f"Look {i:02d}", "tags": ["tm/branch"]})
    moved = rb.wave_rebalance(st, ts, wave["id"], mode="commit")["moved"]
    assert [ts.get_project(m["wave_id"])["work_kind"] for m in moved] == ["Looks"]


def test_rebalance_of_a_wave_with_an_invalid_stored_kind(vault):
    st, ts, core = _project(vault)
    wave = _open(st, ts, core, "a")["project"]
    ts.update_project(wave["id"], {"work_kind": "Cases 2"})              # a hand edit
    for i in range(13):
        ts.create_task(wave["id"], {"title": f"Look {i:02d}", "tags": ["tm/branch"]})
    moved = rb.wave_rebalance(st, ts, wave["id"], mode="commit")["moved"]
    assert [ts.get_project(m["wave_id"])["work_kind"] for m in moved] == [None]


def test_open_reads_hand_edited_kinds_tidied(vault):
    st, ts, core = _project(vault)
    first = _open(st, ts, core, "a")["project"]
    ts.update_project(first["id"], {"work_kind": "Crime  cases"})
    second = _open(st, ts, core, "b", "crime cases")
    assert second["work_kind"] == "Crime cases" and second["kinds"] == {"Crime cases": 2}
    assert _open(st, ts, core, "a")["work_kind"] == "Crime cases"
    ts.update_project(first["id"], {"work_kind": "Cases 2"})             # unusable: counts as missing
    again = _open(st, ts, core, "a", "Looks")
    assert again["work_kind"] == "Looks" == _stored(ts, again)


def test_cli_kind_reaches_the_stored_wave(vault, capsys):
    _, ts, core = _project(vault)
    args = ["--vault", str(vault), "--json", "wave", "open", core, "--label", "a", "--kind", "Looks"]
    assert cli.main(args) == 0
    capsys.readouterr()
    assert [p["work_kind"] for p in TaskStore(vault).list_projects() if p["title"].endswith("-W01 a")] == ["Looks"]


def test_mcp_work_kind_reaches_the_stored_wave(vault, monkeypatch):
    _, ts, core = _project(vault)
    monkeypatch.setenv("TASKMEM_VAULT", str(vault))
    args = {"core_project_id": core, "label": "a", "work_kind": "Looks"}
    asyncio.run(mcp_server.server.call_tool("wave_open", args))
    assert [p["work_kind"] for p in TaskStore(vault).list_projects() if p["title"].endswith("-W01 a")] == ["Looks"]
