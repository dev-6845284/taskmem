"""TASK EDIT: task_update renames a task (title) and replaces its dependencies (depends_on)."""
from __future__ import annotations

import asyncio
import json

import pytest
from test_tasks import dp  # noqa: F401  (fixture)

from taskmem import cli
from taskmem.core import notes
from taskmem.core.errors import TmError
from taskmem.core.ops import task as tk
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore
from taskmem.mcp_server import server


@pytest.fixture
def world(vault):
    ts = TaskStore(vault)
    ts.core = ts.create_project({"title": "Edit core"})
    ts.wave = ts.create_project({"title": "ED-W01 first", "parentId": ts.core["id"]})
    mk = lambda title, **f: ts.create_task(ts.wave["id"], {"title": title, "tags": ["tm/branch"], **f})  # noqa: E731
    ts.a = mk("Alpha task")
    ts.b = mk("Branch one")
    ts.leaf = ts.create_task(ts.wave["id"], {"title": "Leaf under branch", "type": "subtask",
                                             "parentId": ts.b["id"], "tags": ["tm/leaf"]})
    ts.dep = mk("Depends on branch", dependencies=[ts.b["id"]])
    return ts


def _text(ts, rec) -> str:
    return (ts.vault / ts.get_task(rec["id"])["path"]).read_text(encoding="utf-8") if "type" in rec else \
        (ts.vault / ts.get_project(rec["id"])["path"]).read_text(encoding="utf-8")


def _errors(ts) -> list:
    return validate(ts.vault)["errors"]


def test_rename_rewrites_every_alias(world):
    ts = world
    bn = ts.b["path"].rsplit("/", 1)[1][:-3]
    out = tk.task_update(Store(ts.vault), ts, ts.b["id"], title="Branch renamed")
    assert out["task"]["title"] == "Branch renamed"
    assert ts.get_task(ts.b["id"])["path"] == ts.b["path"]                 # file keeps its basename
    new, old = f"[[{bn}|Branch renamed]]", f"[[{bn}|Branch one]]"
    for rec in (ts.wave, ts.leaf, ts.dep):                                  # project note, child, dependent
        text = _text(ts, rec)
        assert new in text and old not in text, rec.get("title")
    assert notes.read(ts.vault / ts.b["path"]).meta["title"] == "Branch renamed"
    assert ts.get_task(ts.dep["id"])["dependencies"] == [ts.b["id"]]
    assert _errors(ts) == []


def test_rename_leaf_updates_parent_list(world):
    ts = world
    tk.task_update(Store(ts.vault), ts, ts.leaf["id"], title="Leaf renamed")
    assert "|Leaf renamed]]" in _text(ts, ts.b) and "|Leaf under branch]]" not in _text(ts, ts.b)
    assert _errors(ts) == []


def test_rename_refuses_bad_title_and_noop(world):
    ts = world
    with pytest.raises(TmError) as e:
        tk.task_update(Store(ts.vault), ts, ts.b["id"], title="bad: title")
    assert e.value.code == "E_SCHEMA"
    with pytest.raises(TmError) as e:                                       # same title: nothing to update
        tk.task_update(Store(ts.vault), ts, ts.b["id"], title="Branch one")
    assert e.value.code == "E_SCHEMA"


def test_depends_on_older_task_replace_and_clear(world):
    ts, st = world, Store(world.vault)
    tk.task_update(st, ts, ts.a["id"], depends_on=[ts.b["id"], ts.b["id"]])     # older task gains a dependency
    assert ts.get_task(ts.a["id"])["dependencies"] == [ts.b["id"]]
    tk.task_update(st, ts, ts.a["id"], depends_on=[ts.leaf["id"]])               # replaces, not appends
    assert ts.get_task(ts.a["id"])["dependencies"] == [ts.leaf["id"]]
    assert _errors(ts) == []
    tk.task_update(st, ts, ts.a["id"], depends_on=[])
    assert ts.get_task(ts.a["id"])["dependencies"] == []
    assert _errors(ts) == []


def test_depends_on_refusals_write_nothing(world):
    ts, st = world, Store(world.vault)
    before = ts.get_task(ts.b["id"])
    for deps, code in (([ts.b["id"]], "E_CYCLE"),          # itself
                       ([ts.dep["id"]], "E_CYCLE"),        # dep already depends on b
                       (["nope0000nope0000"], "E_NOT_FOUND"),
                       ("not-a-list", "E_SCHEMA")):
        with pytest.raises(TmError) as e:
            tk.task_update(st, ts, ts.b["id"], depends_on=deps)
        assert e.value.code == code, deps
    assert ts.get_task(ts.b["id"])["updatedAt"] == before["updatedAt"]
    # transitive: b -> a is fine; then a -> dep would close the loop a -> dep -> b -> a
    tk.task_update(st, ts, ts.b["id"], depends_on=[ts.a["id"]])
    with pytest.raises(TmError) as e:
        tk.task_update(st, ts, ts.a["id"], depends_on=[ts.dep["id"]])
    assert e.value.code == "E_CYCLE" and e.value.data["cycle"][0] == e.value.data["cycle"][-1] == ts.a["id"]


def test_depends_on_parity_fake_and_store(dp):  # noqa: F811
    one = dp.add_task(dp.wave["id"], title="One")
    two = dp.add_task(dp.wave["id"], title="Two")
    tk.task_update(None, dp, one["id"], depends_on=[two["id"]])
    assert dp.get_task(one["id"])["dependencies"] == [two["id"]]
    with pytest.raises(TmError) as e:
        tk.task_update(None, dp, two["id"], depends_on=[one["id"]])
    assert e.value.code == "E_CYCLE"


def _payload(res) -> dict:
    payload = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
    if payload is None:
        payload = json.loads(res.content[0].text)
    return payload.get("result", payload) if "task" not in payload else payload


def test_mcp_and_cli_task_update_edit(world, monkeypatch, capsys):
    ts = world
    monkeypatch.setenv("TASKMEM_VAULT", str(ts.vault))
    res = _payload(asyncio.run(server.call_tool("task_update", {"task_id": ts.a["id"], "title": "Alpha renamed",
                                                                "depends_on": [ts.b["id"]]})))
    assert res["task"]["title"] == "Alpha renamed"
    assert cli.main(["--vault", str(ts.vault), "--json", "task", "update", ts.dep["id"], "--title", "Dep renamed",
                     "--depends-on", f"{ts.a['id']},{ts.b['id']}"]) == 0
    capsys.readouterr()
    fresh = TaskStore(ts.vault)
    assert fresh.get_task(ts.a["id"])["title"] == "Alpha renamed"
    assert fresh.get_task(ts.dep["id"])["dependencies"] == [ts.a["id"], ts.b["id"]]
    assert "|Alpha renamed]]" in (ts.vault / ts.dep["path"]).read_text(encoding="utf-8")
    assert cli.main(["--vault", str(ts.vault), "task", "update", ts.dep["id"], "--depends-on", ""]) == 0
    assert TaskStore(ts.vault).get_task(ts.dep["id"])["dependencies"] == []
    assert _errors(ts) == []
