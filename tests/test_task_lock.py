"""TASK LOCK: leases, lineage-only sharing, force, handoff tickets, fencing, release, double claims, hook
renewal and the graph's holder fields. Synthetic vaults only; host names are fake."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from taskmem import cli, hooks
from taskmem.core import notes
from taskmem.core.clock import iso_z
from taskmem.core.errors import TmError
from taskmem.core.ops import claim as cl
from taskmem.core.ops import memory as mem
from taskmem.core.ops import reserve as rv
from taskmem.core.ops import session as ses
from taskmem.core.ops import task as tk
from taskmem.core.ops.graph_export import export_graph
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore

T0 = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
SID_A = "11111111-2222-4333-8444-555555555555"
SID_B = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
SID_C = "cccccccc-bbbb-4ccc-8ddd-eeeeeeeeeeee"


@pytest.fixture
def store(vault):
    return Store(vault)


@pytest.fixture
def task(store):
    ts = TaskStore(store)                 # one Store: its lock is re-entrant for the ops and the client
    core = ts.create_project({"title": "Lock core"})
    wave = ts.create_project({"title": "LK-W01 first", "parentId": core["id"]})
    return ts.create_task(wave["id"], {"title": "Locked task", "description": "Deliverable: x."})["id"]


def _start(store, sid, host="host-a", agent=None, now=T0):
    kw = {"agent_id": agent, "agent_type": "general-purpose"} if agent else {}
    return ses.session_start(store, sid, host=host, now=now, **kw)["node"]


def _meta(store, bn):
    return ses.find_node(store, bn).meta


def _task_meta(store, task_id):
    return ses._task_index(store).task_by_id[task_id].meta


def _code(fn, *a, **kw):
    with pytest.raises(TmError) as e:
        fn(*a, **kw)
    return e.value


# ---- lease ------------------------------------------------------------------------------------
def test_attach_sets_a_lease_and_a_claim_generation(store, task):
    a = _start(store, SID_A)
    res = ses.session_attach(store, a, task, now=T0)
    m = _meta(store, a)
    assert m["lease_until"] == iso_z(T0 + timedelta(minutes=cl.LEASE_IDLE_MIN)) == res["lease_until"]
    assert m["claim_gen"] == 1 and m["claimed_at"] == iso_z(T0)
    assert _task_meta(store, task)["tm-claim"] == {"gen": 1, "node": a, "at": iso_z(T0)}
    before = TaskStore(store).get_task(task)["updatedAt"]
    ses.session_detach(store, a)
    assert "lease_until" not in _meta(store, a) and "claim_gen" not in _meta(store, a)
    assert TaskStore(store).get_task(task)["updatedAt"] == before     # claims never move the If-Match token


def test_a_live_holder_blocks_until_its_lease_expires_then_any_host_takes_over(store, task):
    a = _start(store, SID_A, host="host-a")
    b = _start(store, SID_B, host="host-b")
    ses.session_attach(store, a, task, now=T0)
    err = _code(ses.session_attach, store, b, task, now=T0 + timedelta(minutes=29))
    assert err.code == "E_CONFLICT" and err.data["holders"] == [a]
    later = T0 + timedelta(minutes=31)              # host-a never swept: the lease alone frees the task
    ses.session_attach(store, b, task, now=later)
    ma, mb = _meta(store, a), _meta(store, b)
    assert ma["state"] == "live" and ma["task_id"] is None
    assert ma["claim_lost"] == {"task_id": task, "by": b, "at": iso_z(later), "why": "lease expired"}
    assert mb["task_id"] == task and mb["claim_gen"] == 2
    assert "took the claim from " + a in ses.find_node(store, b).body
    assert "lease expired by " + b in ses.find_node(store, a).body


def test_a_node_without_a_lease_holds_while_live(store, task, vault):
    """Nodes attached by pre-1.3 code carry no lease: they hold the task as before (until swept)."""
    a = _start(store, SID_A)
    ses.session_attach(store, a, task, now=T0)
    note = ses.find_node(store, a)
    meta = {k: v for k, v in note.meta.items() if k not in cl.CLAIM_FIELDS}
    store.write(note.path, meta, note.body, expected_rev=note.meta["rev"])
    b = _start(store, SID_B, host="host-b")
    assert _code(ses.session_attach, store, b, task, now=T0 + timedelta(days=1)).code == "E_CONFLICT"


# ---- lineage-only sharing and force -----------------------------------------------------------
def test_shared_only_inside_the_lineage(store, task):
    a = _start(store, SID_A)
    sub = _start(store, SID_A, agent="ag1")
    stranger = _start(store, SID_B)
    stranger_sub = _start(store, SID_B, agent="ag2")
    ses.session_attach(store, a, task, now=T0)
    ses.session_attach(store, sub, task, shared=True, now=T0)
    assert _meta(store, sub)["claim_gen"] == _meta(store, a)["claim_gen"] == 1     # a share keeps the generation
    for node in (stranger, stranger_sub):
        err = _code(ses.session_attach, store, node, task, shared=True, now=T0)
        assert err.code == "E_CONFLICT" and "lineage" in str(err) and set(err.data["holders"]) == {a, sub}
    assert _code(ses.session_attach, store, _start(store, SID_A, agent="ag3"), task, now=T0).code == "E_CONFLICT"


def test_parent_may_share_its_own_sub_agents_task(store, task):
    a = _start(store, SID_A)
    sub = _start(store, SID_A, agent="ag1")
    ses.session_attach(store, sub, task, now=T0)
    ses.session_attach(store, a, task, shared=True, now=T0)
    assert _meta(store, a)["task_id"] == task


def test_force_takes_over_and_logs_in_both_nodes_and_the_task(store, task):
    a = _start(store, SID_A)
    sub = _start(store, SID_A, agent="ag1")
    b = _start(store, SID_B, host="host-b")
    ses.session_attach(store, a, task, now=T0)
    ses.session_attach(store, sub, task, shared=True, now=T0)
    ses.session_attach(store, b, task, force=True, now=T0 + timedelta(minutes=1))
    assert _meta(store, b)["claim_gen"] == 2 and _meta(store, b)["task_id"] == task
    for bn in (a, sub):
        assert _meta(store, bn)["task_id"] is None and _meta(store, bn)["claim_lost"]["why"] == "force attach"
        assert f"force attach by {b}" in ses.find_node(store, bn).body
    assert " force (took the claim from " in ses.find_node(store, b).body
    desc = TaskStore(store).get_task(task)["description"]
    assert f"force attach: {b} took the claim from {a}, {sub}" in desc


# ---- handoff tickets ------------------------------------------------------------------------------
def test_ticket_reserves_and_converts_once(store, task):
    res = rv.task_reserve(store, task, ttl="10m", by="orca pane 3", now=T0)
    ticket = res["ticket"]
    assert res["until"] == iso_z(T0 + timedelta(minutes=10))
    stored = _task_meta(store, task)["tm-reserve"]
    assert stored["ticket"] == cl.ticket_hash(ticket) and ticket not in json.dumps(stored)
    other = _start(store, SID_B)
    err = _code(ses.session_attach, store, other, task, now=T0 + timedelta(minutes=1))
    assert err.code == "E_CONFLICT" and err.data["reservation"]["by"] == "orca pane 3"
    assert _code(ses.session_attach, store, other, task, ticket="wrong", now=T0).code == "E_CONFLICT"
    assert _code(rv.task_reserve, store, task, now=T0).code == "E_CONFLICT"          # already reserved
    agent = _start(store, SID_A)
    ses.session_attach(store, agent, task, ticket=ticket, now=T0 + timedelta(minutes=2))
    assert _meta(store, agent)["task_id"] == task and "tm-reserve" not in _task_meta(store, task)
    assert " ticket" in ses.find_node(store, agent).body
    ses.session_detach(store, agent)
    assert _code(ses.session_attach, store, other, task, ticket=ticket, now=T0).code == "E_CONFLICT"  # used up
    assert rv.task_reserve(store, task, now=T0)["ticket"] != ticket                   # free again: a new ticket


def test_unused_reservation_expires(store, task):
    rv.task_reserve(store, task, ttl="90s", now=T0)                   # rounded up to 2 minutes
    other = _start(store, SID_B)
    assert _code(ses.session_attach, store, other, task, now=T0 + timedelta(minutes=1)).code == "E_CONFLICT"
    ses.session_attach(store, other, task, now=T0 + timedelta(minutes=3))
    assert _meta(store, other)["task_id"] == task and "tm-reserve" not in _task_meta(store, task)


def test_reserve_refuses_a_held_task_and_bad_ttls(store, task):
    a = _start(store, SID_A)
    ses.session_attach(store, a, task, now=T0)
    assert _code(rv.task_reserve, store, task, now=T0).code == "E_CONFLICT"
    for bad in ("0m", "25h", "soon", "-1"):
        assert _code(rv.parse_ttl, bad).code == "E_SCHEMA"
    assert (rv.parse_ttl("2h"), rv.parse_ttl(15), rv.parse_ttl("30s")) == (120, 15, 1)


def test_force_overrides_a_reservation(store, task):
    rv.task_reserve(store, task, by="pane", now=T0)
    b = _start(store, SID_B)
    ses.session_attach(store, b, task, force=True, now=T0)
    assert "reservation for pane" in TaskStore(store).get_task(task)["description"]
    assert "tm-reserve" not in _task_meta(store, task)


# ---- fencing ---------------------------------------------------------------------------------------
def test_writes_from_a_node_that_lost_its_claim_are_refused(store, task):
    a = _start(store, SID_A)
    b = _start(store, SID_B, host="host-b")
    ses.session_attach(store, a, task, now=T0)
    ts = TaskStore(store)
    tk.task_update(store, ts, task, progress=10, node=a, now=T0)           # current claim: allowed
    ses.session_attach(store, b, task, force=True, now=T0)
    err = _code(tk.task_update, store, ts, task, progress=20, node=a, now=T0)
    assert err.code == "E_CONFLICT" and err.data["hint"] == "re-attach" and err.data["claim_lost"]["by"] == b
    assert _code(ses.task_done, store, ts, task, "x", node=a, now=T0).code == "E_CONFLICT"
    assert _code(mem.memory_add, store, "r1", "A fact", "Body.\n", "project", branch="branch-workflow-dddddd",
                 node=a).code == "E_CONFLICT"
    assert ts.get_task(task)["progress"] == 10
    tk.task_update(store, ts, task, progress=30, now=T0)                    # no node: the user's own edit
    tk.task_update(store, ts, task, progress=40, node=b, now=T0)
    assert ts.get_task(task)["progress"] == 40
    ses.session_detach(store, a)                                            # detach clears the lost mark
    mem.memory_add(store, "r1", "A fact", "Body.\n", "project", branch="branch-workflow-dddddd", node=a)


def test_an_outdated_generation_is_refused(store, task):
    """E.g. a vault sync brought in a newer claim on the task while this node kept its old one."""
    a = _start(store, SID_A)
    ses.session_attach(store, a, task, now=T0)
    TaskStore(store).set_claim_keys(task, {cl.CLAIM_KEY: {"gen": 5, "node": "ses-elsewhere", "at": iso_z(T0)}})
    err = _code(tk.task_update, store, TaskStore(store), task, progress=5, node=a, now=T0)
    assert err.code == "E_CONFLICT" and (err.data["claim_gen"], err.data["current_gen"]) == (1, 5)
    ses.session_attach(store, a, task, now=T0)                              # re-attach: a fresh claim
    assert _meta(store, a)["claim_gen"] == 6
    tk.task_update(store, TaskStore(store), task, progress=5, node=a, now=T0)


def test_writing_a_task_someone_else_holds_is_refused_and_free_tasks_are_not(store, task):
    a = _start(store, SID_A)
    b = _start(store, SID_B)
    ses.session_attach(store, a, task, now=T0)
    assert _code(tk.task_update, store, TaskStore(store), task, progress=5, node=b, now=T0).code == "E_CONFLICT"
    ses.session_detach(store, a)
    tk.task_update(store, TaskStore(store), task, progress=5, node=b, now=T0)  # a free task (e.g. a leaf)


def test_fenced_write_renews_the_lease(store, task):
    a = _start(store, SID_A)
    ses.session_attach(store, a, task, now=T0)
    t = T0 + timedelta(minutes=25)
    tk.task_update(store, TaskStore(store), task, progress=5, node=a, now=t)
    assert _meta(store, a)["lease_until"] == iso_z(t + timedelta(minutes=cl.LEASE_IDLE_MIN))


# ---- release and double claims ------------------------------------------------------------------------
def test_release_frees_the_task_and_drops_a_reservation(store, task):
    a = _start(store, SID_A)
    sub = _start(store, SID_A, agent="ag1")
    ses.session_attach(store, a, task, now=T0)
    ses.session_attach(store, sub, task, shared=True, now=T0)
    res = rv.task_release(store, task, reason="stuck", now=T0)
    assert sorted(res["released"]) == sorted([a, sub]) and not res["reservation_cleared"]
    assert _meta(store, a)["claim_lost"]["why"] == "released by hand: stuck"
    assert _task_meta(store, task)["tm-claim"]["node"] is None
    rv.task_reserve(store, task, now=T0)
    assert rv.task_release(store, task, now=T0)["reservation_cleared"]
    b = _start(store, SID_B)
    ses.session_attach(store, b, task, now=T0)
    assert rv.task_release(store, task, node=b, now=T0)["released"] == [b]


def test_double_claim_is_reported_and_the_later_claim_yields(store, task, vault):
    a = _start(store, SID_A, host="host-a")
    b = _start(store, SID_B, host="host-b")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    ses.session_attach(store, a, task, now=now)
    note = ses.find_node(store, b)                 # a sync race: b's copy claimed the same generation later
    meta = {**note.meta, "task": _meta(store, a)["task"], "task_id": task, "claim_gen": 1,
            "claimed_at": iso_z(now + timedelta(seconds=5)), "lease_until": iso_z(now + timedelta(minutes=30))}
    store.write(note.path, meta, note.body, expected_rev=note.meta["rev"])
    found = [w for w in validate(vault, include_dotpm=False)["warnings"] if w["code"] == "W_DOUBLE_CLAIM"]
    assert len(found) == 1 and b in found[0]["path"] and a in found[0]["message"]
    err = _code(tk.task_update, store, TaskStore(store), task, progress=5, node=b, now=now)
    assert err.code == "E_CONFLICT" and "later claim yields" in str(err)
    tk.task_update(store, TaskStore(store), task, progress=5, node=a, now=now)


def test_lineage_share_is_not_a_double_claim(store, task, vault):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    a = _start(store, SID_A, now=now)
    sub = _start(store, SID_A, agent="ag1", now=now)
    ses.session_attach(store, a, task, now=now)
    ses.session_attach(store, sub, task, shared=True, now=now)
    assert not [w for w in validate(vault, include_dotpm=False)["warnings"] if w["code"] == "W_DOUBLE_CLAIM"]


# ---- hooks ---------------------------------------------------------------------------------------------
def test_hooks_extend_the_lease_while_a_tool_runs_and_shorten_it_at_turn_end(store, task, vault):
    a = _start(store, SID_A)
    ses.session_attach(store, a, task, now=T0)
    t1 = T0 + timedelta(minutes=5)
    hooks.handle("tool-start", {"session_id": SID_A, "tool_name": "Bash"}, vault, now=t1)
    assert _meta(store, a)["lease_until"] == iso_z(t1 + timedelta(minutes=cl.LEASE_TOOL_MIN))
    rev = _meta(store, a)["rev"]
    hooks.handle("tool-start", {"session_id": SID_A}, vault, now=t1 + timedelta(minutes=3))
    assert _meta(store, a)["rev"] == rev                       # throttled: gains under RENEW_SLACK_MIN
    t2 = t1 + timedelta(minutes=20)
    hooks.handle("heartbeat", {"session_id": SID_A}, vault, now=t2)     # Stop: end of the turn
    assert _meta(store, a)["lease_until"] == iso_z(t2 + timedelta(minutes=cl.LEASE_IDLE_MIN))


def test_tool_hook_renews_the_sub_agent_named_in_the_payload_or_every_holding_child(store, task, vault):
    a = _start(store, SID_A)
    sub = _start(store, SID_A, agent="ag1")
    idle = _start(store, SID_A, agent="ag2")
    ses.session_attach(store, sub, task, now=T0)
    t1 = T0 + timedelta(minutes=15)
    hooks.handle("tool-start", {"session_id": SID_A, "agent_id": "ag1"}, vault, now=t1)
    assert _meta(store, sub)["lease_until"] == iso_z(t1 + timedelta(minutes=cl.LEASE_TOOL_MIN))
    assert "lease_until" not in _meta(store, a) and "lease_until" not in _meta(store, idle)
    t2 = t1 + timedelta(minutes=115)
    hooks.handle("tool-start", {"session_id": SID_A}, vault, now=t2)    # no agent_id: its holding children
    assert _meta(store, sub)["lease_until"] == iso_z(t2 + timedelta(minutes=cl.LEASE_TOOL_MIN))
    hooks.handle("tool-start", {"session_id": SID_C}, vault, now=t2)    # unknown session: created (HOOK REVIVE)
    assert [n.meta.get("state") for n in ses.iter_nodes(store) if n.meta.get("session_id") == SID_C] == ["live"]


# ---- graph, MCP and CLI ------------------------------------------------------------------------------
def test_graph_export_shows_holder_activity_lease_and_reservation(store, task, vault):
    a = _start(store, SID_A)
    sub = _start(store, SID_A, agent="ag1")
    ses.session_attach(store, a, task, now=T0)
    ses.session_attach(store, sub, task, shared=True, now=T0 + timedelta(minutes=2))
    doc = export_graph(vault)
    assert doc["contract"] == "tram.graph/1.4"
    node = next(n for n in doc["nodes"] if n["key"] == f"pm:{task}")
    assert node["holder"] == a and node["holders"] == sorted([a, sub])
    assert node["holder_active"] == iso_z(T0 + timedelta(minutes=2))
    assert node["lease_until"] == iso_z(T0 + timedelta(minutes=32))
    assert next(n for n in doc["nodes"] if n["key"] == a)["lease_until"] == iso_z(T0 + timedelta(minutes=30))
    rv.task_release(store, task, now=T0)
    rv.task_reserve(store, task, ttl="5m", now=T0)
    node = next(n for n in export_graph(vault)["nodes"] if n["key"] == f"pm:{task}")
    assert node["reserved_until"] == iso_z(T0 + timedelta(minutes=5)) and "holder" not in node


def test_cli_reserve_attach_release(store, task, vault, capsys, monkeypatch):
    # 0xf8 bytes made the old base64url ticket start with "-", which argparse took for an option
    monkeypatch.setattr(rv.secrets, "token_bytes", lambda n=None: b"\xf8" * (n or 32))
    a = _start(store, SID_A)
    assert cli.main(["--vault", str(vault), "task", "reserve", task, "--ttl", "10m", "--by", "pane"]) == 0
    ticket = json.loads(capsys.readouterr().out)["ticket"]
    assert not ticket.startswith("-")
    assert cli.main(["--vault", str(vault), "session", "attach", a, task, "--ticket", ticket]) == 0
    capsys.readouterr()
    assert _meta(store, a)["task_id"] == task
    assert cli.main(["--vault", str(vault), "task", "release", task, "--reason", "done by hand"]) == 0
    assert json.loads(capsys.readouterr().out)["released"] == [a]


def test_mcp_tools_reserve_and_release(store, task, vault, monkeypatch):
    monkeypatch.setenv("TASKMEM_VAULT", str(vault))
    from taskmem.mcp_server import server

    def call(name, args):
        res = asyncio.run(server.call_tool(name, args))
        assert not res.is_error, res.content
        return json.loads(res.content[0].text)

    out = call("task_reserve", {"task_id": task, "ttl": "5m", "by": "pane"})
    assert out["ticket"] and out["by"] == "pane"
    a = _start(store, SID_A, now=datetime.now(timezone.utc))
    assert call("session_attach", {"node": a, "task_id": task, "ticket": out["ticket"]})["task_id"] == task
    assert call("task_release", {"task_id": task})["released"] == [a]


def test_invalid_task_note_still_attaches_the_old_way(store, vault):
    """A hand-made task note the store cannot write: the claim has no generation, attach still works."""
    a = _start(store, SID_B)
    ses.session_attach(store, a, "t1open", force=True, now=T0)
    m = _meta(store, a)
    assert m["task_id"] == "t1open" and "claim_gen" not in m and m["lease_until"]
    assert "tm-claim" not in notes.read(vault / "Projects/Core/W01 wave/_tasks/open-task.md").meta
