"""REALM MOVE: a task core's listing and a memory fact move to another realm; validate stays clean."""
from __future__ import annotations

import pytest
from test_clusters import store, world  # noqa: F401 - shared fixtures

from taskmem.core import notes
from taskmem.core.errors import TmError
from taskmem.core.ops import memory as mem
from taskmem.core.ops import realm as rl
from taskmem.core.ops import realm_move as rmv
from taskmem.core.ops import upkeep as up
from taskmem.core.ops.validate import validate


def _errors(s):
    return validate(s.vault)["errors"]


def test_core_moves_to_a_new_realm(store, world):  # noqa: F811
    before = len(_errors(store))
    res = rmv.core_move_realm(store, "Anim", "r2")
    assert res["changed"] is True and res["from"][0][0] == "r1"
    assert rl.realm_for_core(store, "Anim") == "r2"
    assert "[[Anim]]" not in notes.read(rl.find_realm(store, "r1")).meta["task_cores"]
    assert notes.read(rl.find_realm(store, "r2")).meta["task_cores"] == ["[[Anim]]"]
    assert ("r2", "Anim") in up.realm_cores(store) and ("r1", "Anim") not in up.realm_cores(store)
    assert rmv.core_move_realm(store, "Anim", "r2")["changed"] is False          # idempotent
    assert len(_errors(store)) == before


def test_trunk_listed_core_moves_too(store, world):  # noqa: F811
    rl.place_core(store, "Anim", trunk=world.trunk)
    rmv.core_move_realm(store, "Anim", "r2")
    assert notes.read(mem.find_memory(store, world.trunk).path).meta["task_cores"] == []
    assert [r for r, c, _ in rl.core_listings(store) if c == "Anim"] == ["r2"]


def test_unlisted_core_gets_its_first_listing(store, world):  # noqa: F811
    p = rl.find_realm(store, "r1")
    n = store.read(p)
    store.write(p, {**n.meta, "task_cores": [x for x in n.meta["task_cores"] if x != "[[Anim]]"]}, n.body,
                expected_rev=n.meta["rev"])
    assert rl.realm_for_core(store, "Anim") is None
    res = rmv.core_move_realm(store, "Anim", "r3")
    assert res["from"] == [] and rl.realm_for_core(store, "Anim") == "r3"


def test_core_move_refusals(store, world):  # noqa: F811
    with pytest.raises(TmError) as e:
        rmv.core_move_realm(store, "Nobody", "r2")
    assert e.value.code == "E_NOT_FOUND"
    with pytest.raises(TmError) as e:
        rmv.core_move_realm(store, "Anim", "Bad Realm!")
    assert e.value.code == "E_SCHEMA"


def _fact(s, w):
    return mem.memory_add(s, "r1", "Renders use the explainer engine", "Body text.\n**Why:** x\n", "project",
                          branch=w.branch, tags=["tm/c/motion-graphics"])


def _branch_r2(s):
    core = mem.find_core(s, "r2")
    t = mem.trunk_create(s, "r2", "Video", "video work", ["video"], up=core.basename)
    return mem.branch_create(s, t["node"], "Rendering", "render facts", ["render"])["node"]


def test_fact_moves_and_old_one_is_superseded(store, world):  # noqa: F811
    old = _fact(store, world)
    before = len(_errors(store))
    br = _branch_r2(store)
    res = rmv.memory_move_realm(store, old["node"], "r2", br)
    assert res["realm"] == "r2" and res["from_realm"] == "r1" and res["moved_from"] == old["node"]
    new = notes.read(store.vault / res["path"])
    assert new.meta["title"] == "Renders use the explainer engine" and new.meta["type"] == "project"
    assert new.meta["tags"] == ["tm/c/motion-graphics"] and new.meta["supersedes"] == f"[[{old['node']}]]"
    assert "Body text." in new.body and f"Moved from realm r1 (`{old['node']}`)" in new.body
    o = notes.read(mem.find_memory(store, old["node"]).path)
    assert o.meta["state"] == "superseded" and o.meta["superseded_by"] == f"[[{res['node']}]]"
    assert notes.read(mem.find_memory(store, world.branch).path).meta.get("active_leaves", 0) == 0
    hits = [h["node"] for h in mem.memory_recall(store, "r2", "explainer engine renders")]
    assert res["node"] in hits and old["node"] not in hits
    assert len(_errors(store)) == before


def test_fact_move_refusals(store, world):  # noqa: F811
    old = _fact(store, world)
    br = _branch_r2(store)
    with pytest.raises(TmError) as e:
        rmv.memory_move_realm(store, old["node"], "r1", world.branch)
    assert e.value.code == "E_STATE"                                 # same realm: memory_move is the tool
    with pytest.raises(TmError) as e:
        rmv.memory_move_realm(store, old["node"], "r2", world.branch)
    assert e.value.code == "E_INVARIANT"                             # branch of another realm
    rmv.memory_move_realm(store, old["node"], "r2", br)
    with pytest.raises(TmError) as e:
        rmv.memory_move_realm(store, old["node"], "r2", br)
    assert e.value.code == "E_STATE"                                 # superseded facts do not move again
