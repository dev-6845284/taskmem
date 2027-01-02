"""work_kind: the kind of work stored on a wave's project note."""
from __future__ import annotations

import asyncio
import json

import pytest

from taskmem import cli, mcp_server
from taskmem.core.errors import TmError
from taskmem.core.ops import realm as rl
from taskmem.core.ops import rebalance as rb
from taskmem.core.ops import schedule as sch
from taskmem.core.ops import wave as wv
from taskmem.core.ops import wave_kind as wk
from taskmem.core.ops import wave_list as wl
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
    first = _open(st, ts, core, "a", "Kite repairs")
    assert first["work_kind"] == "Kite repairs" and first["kinds"] == {"Kite repairs": 1} and first["warnings"] == []
    second = _open(st, ts, core, "b", "kite  REPAIRS")
    assert second["work_kind"] == "Kite repairs" == _stored(ts, second)
    assert second["kinds"] == {"Kite repairs": 2} and second["warnings"] == []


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
    ts.update_project(first["id"], {"work_kind": "Kite  repairs"})
    second = _open(st, ts, core, "b", "kite repairs")
    assert second["work_kind"] == "Kite repairs" and second["kinds"] == {"Kite repairs": 2}
    assert _open(st, ts, core, "a")["work_kind"] == "Kite repairs"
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


def _waves(ts, core, kinds, code="KC"):
    """One wave per entry of `kinds`, numbered from 1; returns their ids."""
    return [ts.create_project({"title": f"{code}-W{n:02d} w", "parentId": core,
                               **({"work_kind": k} if k else {})})["id"] for n, k in enumerate(kinds, 1)]


def _kinds(ts, ids):
    return [ts.get_project(i)["work_kind"] for i in ids]


def test_wave_kind_sets_changes_and_clears(vault):
    _, ts, core = _project(vault)
    a, b = _waves(ts, core, ["Looks", None])
    res = wk.wave_kind(ts, b, "looks")
    assert res == {"wave": "KC-W02 w", "wave_id": b, "work_kind": "Looks", "kinds": {"Looks": 2}, "warnings": []}
    assert wk.wave_kind(ts, b, "Sounds")["kinds"] == {"Looks": 1, "Sounds": 1}
    assert _kinds(ts, [a, b]) == ["Looks", "Sounds"]
    cleared = wk.wave_kind(ts, b, "")
    assert cleared["work_kind"] is None and cleared["kinds"] == {"Looks": 1} and _kinds(ts, [b]) == [None]
    assert cleared["warnings"][0].startswith("W_WORK_KIND")
    assert wk.wave_kind(ts, a, "LOOKS")["work_kind"] == "LOOKS"      # the only wave of a kind can re-spell it
    sub = ts.create_project({"title": "Plain sub", "parentId": core})["id"]
    for not_a_wave in (core, sub):
        with pytest.raises(TmError) as e:
            wk.wave_kind(ts, not_a_wave, "Looks")
        assert e.value.code == "E_STATE"
    ts.archive_project(a)
    assert wk.wave_kind(ts, a, "Sounds")["work_kind"] == "Sounds" and _kinds(ts, [a]) == ["Sounds"]


def test_batch_previews_then_commits(vault):
    _, ts, core = _project(vault)
    ids = _waves(ts, core, ["Looks"] + [None] * 12)
    wanted = {"KC-W01": "Looks", ids[1]: "looks", "KC-W03": "Kite repairs", "KC-W04": "kite  REPAIRS"}
    preview = wk.set_kinds(ts, "Kind core", wanted)
    assert preview == {
        "core": "Kind core", "committed": False, "unchanged": 1, "unknown": [],
        "changes": [{"wave": "KC-W02 w", "from": None, "to": "Looks"},
                    {"wave": "KC-W03 w", "from": None, "to": "Kite repairs"},
                    {"wave": "KC-W04 w", "from": None, "to": "Kite repairs"}],
        "unsorted": [f"KC-W{n:02d} w" for n in range(5, 14)],
        "groups": {"Looks": 2, "Kite repairs": 2, "Not sorted yet": 9}}
    assert _kinds(ts, ids) == ["Looks"] + [None] * 12
    done = wk.set_kinds(ts, core, wanted, commit=True)
    assert done == {**preview, "committed": True}
    assert _kinds(ts, ids[:4]) == ["Looks", "Looks", "Kite repairs", "Kite repairs"]
    again = wk.set_kinds(ts, core, wanted, commit=True)
    assert again["changes"] == [] and again["unchanged"] == 4


def test_batch_with_an_unknown_wave_writes_nothing(vault):
    _, ts, core = _project(vault)
    [a] = _waves(ts, core, [None])
    wanted = {"KC-W01": "Looks", "CO-W99": "Looks"}
    preview = wk.set_kinds(ts, core, wanted)
    assert preview["unknown"] == ["CO-W99"] and preview["groups"] == {}
    with pytest.raises(TmError) as e:
        wk.set_kinds(ts, core, wanted, commit=True)
    assert e.value.code == "E_SCHEMA" and "CO-W99" in str(e.value) and _kinds(ts, [a]) == [None]


@pytest.mark.parametrize("bad", [
    lambda ids: {"KC-W01": "Looks", "KC-W02": "Cases 2"},
    lambda ids: {"KC-W01": "Looks", "KC-W02": 3},
    lambda ids: {"KC-W01": "Looks", ids[0]: "Sounds"},      # one wave twice, by code and by id
    lambda ids: ["KC-W01"]])
def test_batch_with_a_bad_item_writes_nothing(vault, bad):
    _, ts, core = _project(vault)
    ids = _waves(ts, core, [None, None])
    with pytest.raises(TmError) as e:
        wk.set_kinds(ts, core, bad(ids), commit=True)
    assert e.value.code == "E_SCHEMA" and _kinds(ts, ids) == [None, None]


def test_batch_refuses_an_ambiguous_code_and_an_unknown_core(vault):
    _, ts, core = _project(vault)
    for label in ("a", "b"):
        ts.create_project({"title": f"KC-W01 {label}", "parentId": core})
    assert wk.set_kinds(ts, core, {"KC-W01": "Looks"})["unknown"] == ["KC-W01"]
    with pytest.raises(TmError) as e:
        wk.set_kinds(ts, "Nope", {})
    assert e.value.code == "E_NOT_FOUND"


@pytest.mark.parametrize("count", [12, 13])
def test_wave_list_shows_kind_and_group(vault, count):
    st, ts, core = _project(vault)
    _waves(ts, core, ["Looks", "looks"] + [None] * (count - 2))
    [res] = wl.wave_list(st, ts, core=core)
    assert res["kinds"] == {"Looks": 2}
    assert [w["work_kind"] for w in res["waves"]] == ["Looks", "looks"] + [None] * (count - 2)
    want = ["Looks", "Looks"] + ["Not sorted yet"] * 11 if count == 13 else [None] * 12
    assert [w["group"] for w in res["waves"]] == want


def test_upkeep_offers_unsorted_waves(vault):
    st, ts, core = _project(vault)
    rl.link_core_to_realm(st, "r1", "Kind core")
    ids = _waves(ts, core, ["Looks"] * 11 + [None, "Cases 2"])    # the last is unusable, so unsorted
    ts.archive_project(ids[11])
    small = ts.create_project({"title": "Small core"})["id"]
    rl.link_core_to_realm(st, "r1", "Small core")
    _waves(ts, small, [None] * 12, code="SC")
    jobs = [j for j in sch.upkeep_next(st, ts)["jobs"] if j["job"] == "wave_kind"]
    assert len(jobs) == 1 and jobs[0]["realm"] == "r1" and not jobs[0]["deterministic"]
    assert jobs[0]["targets"] == [
        {"wave": f"KC-W{n} w", "wave_id": ids[n - 1], "realm": "r1", "core": "Kind core", "kinds": ["Looks"]}
        for n in (12, 13)]
    assert "wave_kind(wave_id, work_kind)" in jobs[0]["steps"]
    assert sch.JOBS.index("wave_kind") == sch.JOBS.index("wave_archive") + 1
    assert wk.unsorted_waves(st, ts, "nobody") == []
    sch.upkeep_done(st, "wave_kind", "r1")
    assert "wave_kind" not in [j["job"] for j in sch.upkeep_next(st, ts)["jobs"]]


def test_cli_wave_kind_one_and_many(vault, tmp_path, capsys):
    _, ts, core = _project(vault)
    ids = _waves(ts, core, [None, None])
    base = ["--vault", str(vault), "--json", "wave", "kind"]
    assert cli.main([*base, ids[0], "Looks"]) == 0
    assert _kinds(TaskStore(vault), ids) == ["Looks", None]
    assert cli.main([*base, ids[0], ""]) == 0
    assert _kinds(TaskStore(vault), ids) == [None, None]
    batch = tmp_path / "kinds.json"
    batch.write_text(json.dumps({"KC-W02": "\u017dvalgyba"}, ensure_ascii=False), encoding="utf-8")
    assert cli.main([*base, "--core", core, "--from", str(batch)]) == 0
    assert _kinds(TaskStore(vault), ids) == [None, None]
    assert cli.main([*base, "--core", core, "--from", str(batch), "--commit"]) == 0
    assert _kinds(TaskStore(vault), ids) == [None, "\u017dvalgyba"]
    capsys.readouterr()
    for bad in ([], [ids[0]], ["--core", core], ["--from", str(batch)], [ids[0], "Looks", "--commit"],
                [ids[0], "Looks", "--core", core, "--from", str(batch)]):
        assert cli.main([*base, *bad]) == 2, bad
    assert _kinds(TaskStore(vault), ids) == [None, "\u017dvalgyba"]


def test_mcp_wave_kind(vault, monkeypatch):
    _, ts, core = _project(vault)
    [a] = _waves(ts, core, [None])
    monkeypatch.setenv("TASKMEM_VAULT", str(vault))
    asyncio.run(mcp_server.server.call_tool("wave_kind", {"wave_id": a, "work_kind": "Looks"}))
    assert _kinds(TaskStore(vault), [a]) == ["Looks"]
    asyncio.run(mcp_server.server.call_tool("wave_kind", {"wave_id": a, "work_kind": ""}))
    assert _kinds(TaskStore(vault), [a]) == [None]


def test_batch_keeps_a_spelling_held_by_a_named_wave(vault):
    _, ts, core = _project(vault)
    ids = _waves(ts, core, [None, "Looks", "Looks"])
    res = wk.set_kinds(ts, core, {"KC-W01": "looks", "KC-W02": "Looks", "KC-W03": "Looks"}, commit=True)
    assert res["changes"] == [{"wave": "KC-W01 w", "from": None, "to": "Looks"}] and res["unchanged"] == 2
    assert _kinds(ts, ids) == ["Looks"] * 3


def test_batch_cannot_respell_a_kind_by_naming_every_holder(vault):
    _, ts, core = _project(vault)
    ids = _waves(ts, core, ["Looks", "Looks"])
    res = wk.set_kinds(ts, core, {"KC-W01": "looks", "KC-W02": "LOOKS"}, commit=True)
    assert res["changes"] == [] and res["unchanged"] == 2 and _kinds(ts, ids) == ["Looks", "Looks"]


def _batch(vault, core, path, *extra):
    return cli.main(["--vault", str(vault), "--json", "wave", "kind", "--core", core, "--from", str(path), *extra])


def _error(capsys):
    return json.loads(capsys.readouterr().err)["error"]


def test_cli_batch_refuses_a_repeated_key(vault, tmp_path, capsys):
    _, ts, core = _project(vault)
    ids = _waves(ts, core, [None, None])
    batch = tmp_path / "twice.json"
    batch.write_text('{"KC-W01": "Looks", "KC-W02": "Looks", "KC-W02": "Sounds"}', encoding="utf-8")
    assert _batch(vault, core, batch, "--commit") == 2
    err = _error(capsys)
    assert err["code"] == "E_SCHEMA" and "KC-W02" in err["message"] and _kinds(TaskStore(vault), ids) == [None, None]


@pytest.mark.parametrize(("content", "code", "exit_code"), [
    (None, "E_NOT_FOUND", 3), (b'{"KC-W01": ', "E_SCHEMA", 2), (b'{"KC-W01": "\xff"}', "E_SCHEMA", 2)],
    ids=["missing", "malformed", "not-utf8"])
def test_cli_batch_reports_a_bad_file(vault, tmp_path, capsys, content, code, exit_code):
    _, ts, core = _project(vault)
    ids = _waves(ts, core, [None])
    batch = tmp_path / "bad.json"
    if content is not None:
        batch.write_bytes(content)
    assert _batch(vault, core, batch, "--commit") == exit_code
    err = _error(capsys)
    assert err["code"] == code and "bad.json" in err["message"] and _kinds(TaskStore(vault), ids) == [None]


def test_cli_batch_accepts_a_bom(vault, tmp_path):
    _, ts, core = _project(vault)
    ids = _waves(ts, core, [None])
    batch = tmp_path / "bom.json"
    batch.write_text('{"KC-W01": "Looks"}', encoding="utf-8-sig")
    assert _batch(vault, core, batch, "--commit") == 0
    assert _kinds(TaskStore(vault), ids) == ["Looks"]


class _SecondWriteFails(TaskStore):
    writes = 0

    def update_project(self, project_id, fields, expected_updated_at=None):
        self.writes += 1
        if self.writes == 2:
            raise TmError("E_CONFLICT", "project changed", holder="x")
        return super().update_project(project_id, fields, expected_updated_at)


def test_batch_that_fails_partway_says_how_far_it_got(vault):
    _, ts, core = _project(vault)
    ids = _waves(ts, core, [None, None, None])
    wanted = {f"KC-W{n:02d}": "Looks" for n in (1, 2, 3)}
    with pytest.raises(TmError) as e:
        wk.set_kinds(_SecondWriteFails(vault), core, wanted, commit=True)
    assert e.value.code == "E_CONFLICT" and e.value.data == {"holder": "x"}
    assert "project changed" in e.value.message and "1 of 3 changes were written" in e.value.message
    assert "run the same batch again" in e.value.message and _kinds(ts, ids) == ["Looks", None, None]
    assert len(wk.set_kinds(ts, core, wanted, commit=True)["changes"]) == 2 and _kinds(ts, ids) == ["Looks"] * 3
