"""I14: validate checks the task notes TaskStore owns (schema, placement, child lists); B2."""
from __future__ import annotations

import pytest
from conftest import NOW

from taskmem.core import notes
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore


@pytest.fixture
def made(vault):
    ts = TaskStore(Store(vault))
    core = ts.create_project({"title": "Valid core"})
    wave = ts.create_project({"title": "VC-W01 first", "parentId": core["id"]})
    branch = ts.create_task(wave["id"], {"title": "Branch", "type": "task"})
    leaf = ts.create_task(wave["id"], {"title": "Leaf", "type": "subtask", "parentId": branch["id"]})
    return vault, branch, leaf


def _i14(vault):
    r = validate(vault, now=NOW)
    return [(f["code"], f["severity"], f["path"].rsplit("/", 1)[-1]) for f in r["errors"] + r["warnings"]
            if f["rule"] == "I14"]


def test_store_written_notes_are_clean(made):
    vault, _, _ = made
    r = validate(vault, now=NOW)
    assert r["errors"] == [] and r["warnings"] == [] and r["dotpm"] == []


def test_schema_and_placement_errors_on_migrated_notes(made):
    vault, branch, leaf = made
    p = vault / branch["path"]
    n = notes.read(p)
    p.write_text(p.read_text(encoding="utf-8").replace(f'createdAt: "{n.meta["createdAt"]}"\n', ""), "utf-8")
    moved = vault / leaf["path"].replace("/_tasks/", "/")
    (vault / leaf["path"]).rename(moved)
    found = _i14(vault)
    assert ("E_SCHEMA", "error", "branch.md") in found and ("E_INVARIANT", "error", "leaf.md") in found


def test_child_list_mismatch_is_a_warning(made):
    vault, branch, _ = made
    p = vault / branch["path"]
    p.write_text(p.read_text(encoding="utf-8").replace('subtaskIds: ["[[leaf|Leaf]]"]',
                                                       'subtaskIds: ["[[leaf|Leaf]]", "[[gone|Gone]]"]'), "utf-8")
    assert _i14(vault) == [("W_TASK_LIST", "warning", "branch.md")]
    assert validate(vault, now=NOW)["errors"] == []


def test_unmigrated_notes_are_not_schema_checked(vault):
    """The fixture's dotpm notes have no envelope and no list keys: nothing to report (pre-migration state)."""
    assert _i14(vault) == []
