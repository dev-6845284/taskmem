"""work_kind: the kind of work stored on a wave's project note."""
from __future__ import annotations

from taskmem.core.ops.validate import validate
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
