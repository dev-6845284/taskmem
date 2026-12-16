"""SCOPE COUNTS: numeric `modules` / `external` scope values are counts, not one-item name lists."""
from __future__ import annotations

import asyncio

import pytest
from test_tasks import dp, store  # noqa: F401  (fixtures)

from taskmem.core.errors import TmError
from taskmem.core.ops import scope as sc
from taskmem.core.ops import task as tk
from taskmem.mcp_server import server

BASE = {"deliverables": 2, "est_calls": 200, "est_hours": 4}     # XL: splits on R2, gives a template


def _keys(template):
    return [k["key"] for k in template]


@pytest.mark.parametrize("external", [0, "0", ["0"], [0], 0.0, [], None])
def test_external_zero_means_none(external):
    res = sc.task_scope({**BASE, "modules": ["a/b"], "external": external})
    assert not [r for r in res["reasons"] if r.startswith("R3")]
    assert "W" not in _keys(res["template"])
    assert res["signals"]["X"] in (0, [])


def test_external_count_is_a_watch_step():
    res = sc.task_scope({**BASE, "modules": 3, "external": 2})
    r3 = [r for r in res["reasons"] if r.startswith("R3")]
    assert r3 and "2 external step(s)" in r3[0] and "'2'" not in r3[0]
    w = next(k for k in res["template"] if k["key"] == "W")
    assert w["deliverable"] == "external step done: 2 external step(s)" and w["scope"]["external"] == 2
    assert "W" in next(k for k in res["template"] if k["key"] == "V")["depends_on_local"]


@pytest.mark.parametrize("modules", [6, "6", ["6"], 6.0])
def test_numeric_modules_is_a_count(modules):
    res = sc.task_scope({**BASE, "modules": modules})
    assert res["signals"]["F"] == 6 and res["scope"]["modules"] == 6
    b1 = next(k for k in res["template"] if k["key"] == "B1")
    assert b1["scope"]["modules"] == 6
    block = sc.render_scope(b1["scope"])
    assert "modules: 6" in block and "['6']" not in block and "'6'" not in block
    assert not [r for r in res["reasons"] if r.startswith("R5")]      # a count names no packages


def test_module_names_still_lists():
    res = sc.task_scope({**BASE, "modules": ["a/b", "c/d", "e/f"], "external": ["paid scan"]})
    assert res["scope"]["modules"] == ["a/b", "c/d", "e/f"] and res["scope"]["external"] == ["paid scan"]
    assert {r[:2] for r in res["reasons"]} >= {"R3", "R5"}
    assert sc.task_scope({**BASE, "modules": "taskmem/core"})["scope"]["modules"] == ["taskmem/core"]


@pytest.mark.parametrize("bad", [True, {"a": 1}, 2.5, -1, [{"a": 1}], [None]])
def test_bad_types_are_e_schema(bad):
    for key in ("modules", "external"):
        with pytest.raises(TmError) as e:
            sc.task_scope({**BASE, key: bad})
        assert e.value.code == "E_SCHEMA" and key in str(e.value)


def test_stored_block_with_old_string_counts_round_trips():
    desc = "**Deliverable:** x\n\n**Acceptance:** y\n\n```tm-scope\ndeliverables: 1\nmodules: ['20']\n" \
           "external: ['0']\nest_calls: 20\nest_hours: 0.5\nsize: S\n```\n"
    res = sc.task_scope(desc)
    assert res["scope"]["modules"] == 20 and res["scope"]["external"] == 0 and not res["split"]


def test_task_create_external_zero_numeric_modules(dp):  # noqa: F811
    out = tk.task_create(dp, "Count task", {**BASE, "modules": 5, "external": 0}, "d", "a", wave_id=dp.wave["id"])
    desc = dp.tasks[out["task"]["id"]]["description"]
    assert "modules: 5" in desc and "['5']" not in desc
    assert not [r for r in out["split"]["reasons"] if r.startswith("R3")]
    assert "W" not in _keys(out["split"]["template"])


def test_brief_shows_module_count(store, dp):  # noqa: F811
    t = dp.add_task(dp.wave["id"], title="Counted",
                    description=sc.render_description("x", "y", {"modules": 4, "external": 1, "est_calls": 5}))
    md = tk.task_brief(store, dp, t["id"])["markdown"]
    assert "Modules: 4." in md and "External steps: 1." in md


def test_tool_descriptions_name_every_scope_key():
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    for name in ("task_scope", "task_create"):
        desc = tools[name].description
        for key in sc.SCOPE_KEYS:
            assert key in desc, (name, key)
        assert "int count" in desc and "0 = none" in desc

