"""B11: memory topology (findings, memory_move, branch_archive), the usage log and the upkeep schedule."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from taskmem.core import links, notes
from taskmem.core.errors import TmError
from taskmem.core.ops import memory as mem
from taskmem.core.ops import schedule as sch
from taskmem.core.ops import summarize as sm
from taskmem.core.ops import topology as topo
from taskmem.core.ops import usage as us
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
LATER = datetime(2027, 1, 15, 12, 0, tzinfo=timezone.utc)  # every note created "today" is ≥ 30 d old then


def _clean(vault, now=NOW):
    res = validate(vault, include_dotpm=False, now=now)
    assert res["errors"] == [], res["errors"]
    return res


@pytest.fixture
def store(vault):
    return Store(vault)


def _tree(store):
    t = mem.trunk_create(store, "r1", "Infra", "Infra notes", ["infra"])["node"]
    deploy = mem.branch_create(store, t, "Deploys", "Deploy facts", ["deploy", "release"])["node"]
    backup = mem.branch_create(store, t, "Backups", "Backup facts", ["backup", "snapshot", "restore"])["node"]
    empty = mem.branch_create(store, t, "Spare", "Nothing yet", ["spare"])["node"]
    return t, deploy, backup, empty


def _fact(store, branch, title, body, when=NOW):
    return mem.memory_add(store, "r1", title, body + "\n\n**Why:** x", "project", branch=branch, now=when)["node"]


def test_topology_findings_and_fixes(store, vault):
    t, deploy, backup, empty = _tree(store)
    _fact(store, deploy, "Release on Fridays is banned", "No release or deploy on a Friday.")
    wrong = _fact(store, deploy, "Nightly backup snapshot restore check",
                  "The backup snapshot is restored nightly; restore checks verify each backup snapshot.")
    assert {f["issue"] for f in topo.memory_topology(store, "r1", now=NOW)} <= {"misrouted_fact"}  # all new
    found = {(f["issue"], f["target"]) for f in topo.memory_topology(store, "r1", now=LATER)}
    assert ("empty_node", empty) in found and ("empty_node", backup) in found
    assert ("misrouted_fact", wrong) in found
    moved = topo.memory_move(store, wrong, backup)
    assert moved["moved"] and moved["up"] == backup
    assert notes.read(vault / f"TaskMem/r1/Memory/{backup}.md").meta["active_leaves"] == 1
    assert notes.read(vault / f"TaskMem/r1/Memory/{deploy}.md").meta["active_leaves"] == 1
    res = topo.branch_archive(store, empty)
    assert res["state"] == "archived" and "/Archive/" in res["path"]
    with pytest.raises(TmError) as e:
        topo.branch_archive(store, deploy)
    assert e.value.code == "E_STATE"
    with pytest.raises(TmError):
        topo.branch_archive(store, t)
    _clean(vault)


def test_branch_archive_lifts_summaries(store, vault):
    t, deploy, _, _ = _tree(store)
    old = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
    facts = [_fact(store, deploy, f"Deploy rule {i}", f"Deploy rule {i}.", when=old) for i in range(2)]
    s = sm.memory_summarize(store, deploy, mode="commit", covers=facts, now=NOW,
                            bullets_md=f"- Deploy rules [[{facts[0]}]] [[{facts[1]}]]\n")["node"]
    res = topo.branch_archive(store, deploy)
    assert res["summaries_moved"] == [s]
    assert links.target(notes.read(vault / f"TaskMem/r1/Memory/{s}.md").meta["up"]) == t
    _clean(vault)


def test_move_refuses_other_realm(store, vault):
    _, deploy, _, _ = _tree(store)
    f = _fact(store, deploy, "Deploy rule", "Deploy rule.")
    other = us.usage_branch(store)
    assert us.usage_branch(store) == other  # idempotent
    with pytest.raises(TmError) as e:
        topo.memory_move(store, f, other)
    assert e.value.code == "E_INVARIANT"


def test_usage_log_and_plan_trigger(store, vault):
    a = us.usage_note(store, "bug", "major", "task_create scope rejects list unknowns",
                      "task_create(scope={unknowns: [...]}) fails E_SCHEMA.", from_realm="r1", tool="task_create")
    assert a["realm"] == "taskmem"
    meta = notes.read(vault / a["path"]).meta
    assert {"usage/bug", "sev/major", "from/r1", "tool/task-create"} <= set(meta["tags"])
    st = us.usage_status(store)
    assert st["open"] == 1 and not st["plan_due"]
    for i in range(2):
        us.usage_note(store, "bug", "critical", f"Broken thing {i}", "It broke.")
    st = us.usage_status(store)
    assert st["major_bugs"] == 3 and st["plan_due"]
    jobs = sch.upkeep_next(store, None, now=NOW)["jobs"]
    assert [j["job"] for j in jobs][:2] == ["validate", "usage_plan"]
    with pytest.raises(TmError):
        us.usage_note(store, "rant", "minor", "x", "y")
    _clean(vault)


def test_schedule_cadence(store, vault):
    _tree(store)
    first = {(j["job"], j["realm"]) for j in sch.upkeep_next(store, None, now=LATER)["jobs"]}
    assert ("validate", "*") in first and ("topology", "r1") in first
    sch.upkeep_done(store, "topology", "r1", note="archived Spare", now=LATER)
    sch.upkeep_done(store, "validate", now=LATER)
    again = {(j["job"], j["realm"]) for j in sch.upkeep_next(store, None, now=LATER)["jobs"]}
    assert ("topology", "r1") not in again and ("validate", "*") not in again
    week = datetime(2027, 1, 22, 12, 0, tzinfo=timezone.utc)
    assert ("topology", "r1") in {(j["job"], j["realm"]) for j in sch.upkeep_next(store, None, now=week)["jobs"]}
    assert (store.state_dir / "upkeep.jsonl").read_text(encoding="utf-8").count("\n") == 2
    with pytest.raises(TmError):
        sch.upkeep_done(store, "nap")


def test_delink_and_warning(store, vault):
    _, deploy, backup, _ = _tree(store)
    a = _fact(store, deploy, "Deploy rule", "Deploy rule.")
    b = _fact(store, backup, "Backup rule", f"See [[{a}]] and [[{a}|the deploy rule]]; also [[Design]].")
    res = validate(vault, include_dotpm=False, now=NOW)
    assert [w["code"] for w in res["warnings"]].count("W_FACT_LINK") == 1
    dry = topo.memory_delink(store, "r1")
    assert dry["links"] == 2 and dry["facts"] == 1 and not dry["applied"]
    assert f"[[{a}]]" in notes.read(vault / f"TaskMem/r1/Memory/{b}.md").body
    topo.memory_delink(store, "r1", apply=True)
    body = notes.read(vault / f"TaskMem/r1/Memory/{b}.md").body
    assert f"See `{a}` and the deploy rule (`{a}`)" in body and "[[Design]]" in body
    assert "W_FACT_LINK" not in [w["code"] for w in _clean(vault)["warnings"]]
    assert topo.memory_delink(store, "r1")["links"] == 0
