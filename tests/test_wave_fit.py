"""WAVE SPLIT: task_create / task_split advise a new wave (W_WAVE_FULL, W_WAVE_FIT, W_WAVE_DONE)."""
from __future__ import annotations

import asyncio

import pytest
from conftest import make_client
from test_tasks import FakeClient

from taskmem import mcp_server
from taskmem.core.ops import task as tk
from taskmem.core.ops import wave_fit as wf
from taskmem.core.taskstore import TaskStore

S = {"deliverables": 1, "est_calls": 5}


@pytest.fixture
def dp(client_kind, tmp_path):
    c = make_client(client_kind, FakeClient, tmp_path / "pm")
    c.core = c.add_project("Core")
    c.wave = c.add_project("CO-W01 TRAM Kit", parent=c.core["id"])
    return c


def codes(res: dict) -> list[str]:
    return [w.split()[0] for w in res["warnings"] if not w.startswith("W_SCOPE")]


@pytest.mark.parametrize("title,fam", [
    ("TRAM THEMES - importable themes", "TRAM THEMES"), ("TRAM V5 - Windows fixes", "TRAM"),
    ("TRAM V1 FIX - empty graph", "TRAM"), ("PIXEL ZOOM v2 - faster", "PIXEL ZOOM"),
    ("ŠALTINIAI - naujas", "ŠALTINIAI"), ("Plain title - no codename", None), ("No separator", None),
    ("P probe – TRAM THEMES - x", None), ("V2 - only a version", None)])
def test_family(title, fam):
    assert wf.family(title) == fam


def test_new_family_in_a_themed_wave_warns_with_suggest(dp):
    for t in ("TRAM REPO - repo", "TRAM V1 - first", "TRAM V2 - second"):
        tk.task_create(dp, t, S, "d", "a", wave_id=dp.wave["id"])
    same = tk.task_create(dp, "TRAM V3 - third", S, "d", "a", wave_id=dp.wave["id"])
    assert codes(same) == [] and "suggest" not in same
    new = tk.task_create(dp, "TRAM THEMES - themes", S, "d", "a", wave_id=dp.wave["id"])
    assert codes(new) == ["W_WAVE_FIT"]
    assert new["suggest"] == {"tool": "wave_open", "core_project_id": dp.core["id"], "label": "TRAM THEMES"}
    assert "wave_open(core_project_id=" in new["warnings"][0]


def test_family_named_by_the_wave_label_fits_and_young_waves_skip(dp):
    tk.task_create(dp, "GRAPH - one", S, "d", "a", wave_id=dp.wave["id"])
    assert codes(tk.task_create(dp, "OTHER - two", S, "d", "a", wave_id=dp.wave["id"])) == []  # 1 branch: forming
    assert codes(tk.task_create(dp, "TRAM KIT - three", S, "d", "a", wave_id=dp.wave["id"])) == []  # in the label
    assert codes(tk.task_create(dp, "plain words title", S, "d", "a", wave_id=dp.wave["id"])) == []  # no family


def test_full_wave_by_branch_count_and_by_total(dp):
    for i in range(wf.ADVISE_BRANCH - 1):
        dp.add_task(dp.wave["id"], title=f"TRAM V{i} - x")
    assert "W_WAVE_FULL" not in codes(tk.task_create(dp, "TRAM V8 - x", S, "d", "a", wave_id=dp.wave["id"]))
    res = tk.task_create(dp, "TRAM V9 - x", S, "d", "a", wave_id=dp.wave["id"])
    assert codes(res) == ["W_WAVE_FULL"] and res["suggest"]["label"] == "TRAM"
    other = dp.add_project("CO-W02 small", parent=dp.wave["id"])
    br = dp.add_task(other["id"], title="BIG - x")
    for i in range(wf.ADVISE_TOTAL - 1):
        dp.add_task(other["id"], title=f"leaf {i}", parentId=br["id"], type="subtask")
    assert codes(tk.task_create(dp, "BIG v2 - y", S, "d", "a", wave_id=other["id"])) == ["W_WAVE_FULL"]


def test_done_wave_warns(dp):
    for t in ("TRAM V1 - a", "TRAM V2 - b"):
        dp.add_task(dp.wave["id"], title=t, status="done")
    res = tk.task_create(dp, "TRAM V3 - c", S, "d", "a", wave_id=dp.wave["id"])
    assert codes(res) == ["W_WAVE_DONE"] and res["suggest"]["tool"] == "wave_open"


def test_top_level_project_gets_no_wave_advice(dp):
    for t in ("A - 1", "B - 2", "C - 3"):
        dp.add_task(dp.core["id"], title=t)
    assert codes(tk.task_create(dp, "D - 4", S, "d", "a", wave_id=dp.core["id"])) == ["W_NOT_WAVE"]


def test_split_and_leaf_warn_when_the_wave_crosses_the_total(dp):
    br = dp.add_task(dp.wave["id"], title="TRAM V1 - big", tags=["tm/branch"])
    for i in range(wf.ADVISE_TOTAL - 3):
        dp.add_task(dp.wave["id"], title=f"TRAM V{i + 2} - x")
    kids = [{"key": k, "title": f"{k} part", "deliverable": "d", "acceptance": "a", "scope": S} for k in ("A", "B")]
    res = tk.task_split(dp, br["id"], kids)
    assert [w.split()[0] for w in res["warnings"]] == ["W_WAVE_FULL"]
    leaf = tk.task_create(dp, "C part", S, "d", "a", parent_task_id=br["id"], kind="leaf")
    assert codes(leaf) == []    # already past: the warning fires once, when the wave crosses the advice


def test_wave_list_flags_crowded_waves():
    from taskmem.core.ops.wave_list import core_waves
    core = {"id": "c", "title": "Core", "path": "Projects/Core/Core.md"}
    waves = [{"id": f"w{n}", "title": f"CO-W0{n} x", "parentId": "c", "path": f"Projects/Core/w{n}/w{n}.md",
              "taskCount": count, "doneCount": 0} for n, count in ((1, wf.ADVISE_TOTAL), (2, 3))]
    rows = core_waves([core, *waves], core, "r")["waves"]
    assert [r["crowded"] for r in rows] == [True, False]


def _kind_core(vault):
    ts = TaskStore(vault)
    return ts, ts.create_project({"title": "Kind core"})["id"]


def _kind_wave(ts, core, title, kind=None):
    return ts.create_project({"title": title, "parentId": core, **({"work_kind": kind} if kind else {})})


@pytest.mark.parametrize("kind", ["Looks", None, "Cases 2"], ids=["kind", "none", "unusable"])
def test_full_wave_suggestion_carries_its_kind(vault, kind):
    ts, core = _kind_core(vault)
    wave = _kind_wave(ts, core, "KC-W01 TRAM", kind)
    for i in range(wf.ADVISE_BRANCH):
        ts.create_task(wave["id"], {"title": f"TRAM V{i} - x", "tags": ["tm/branch"]})
    res = tk.task_create(ts, "TRAM V9 - x", {"deliverables": 1, "est_calls": 5}, "d", "a", wave_id=wave["id"])
    assert res["suggest"].get("work_kind") == ("Looks" if kind == "Looks" else None)
    assert ("work_kind" in res["suggest"]) == (kind == "Looks")
    [full] = [w for w in res["warnings"] if w.startswith("W_WAVE_FULL")]
    assert ("work_kind='Looks'" in full) == (kind == "Looks")


def test_only_a_full_wave_suggests_its_kind(vault):
    ts, core = _kind_core(vault)
    wave = _kind_wave(ts, core, "KC-W01 TRAM", "Looks")
    for i in range(wf.MIN_THEMED):
        ts.create_task(wave["id"], {"title": f"TRAM V{i} - x", "tags": ["tm/branch"]})
    res = tk.task_create(ts, "OTHER - y", {"deliverables": 1, "est_calls": 5}, "d", "a", wave_id=wave["id"])
    assert res["suggest"] and "work_kind" not in res["suggest"]


def test_task_create_description_mentions_work_kind():
    tools = {t.name: t for t in asyncio.run(mcp_server.server.list_tools())}
    assert "work_kind" in tools["task_create"].description


def test_full_wave_kind_is_not_paired_with_a_new_codename(vault):
    ts, core = _kind_core(vault)
    wave = _kind_wave(ts, core, "KC-W01 TRAM", "Looks")
    for i in range(wf.ADVISE_BRANCH):
        ts.create_task(wave["id"], {"title": f"TRAM V{i} - x", "tags": ["tm/branch"]})
    res = tk.task_create(ts, "OTHER - y", {"deliverables": 1, "est_calls": 5}, "d", "a", wave_id=wave["id"])
    assert codes(res) == ["W_WAVE_FULL", "W_WAVE_FIT"]
    assert res["suggest"]["label"] == "OTHER" and "work_kind" not in res["suggest"]
    assert not any("work_kind=" in w for w in res["warnings"])
