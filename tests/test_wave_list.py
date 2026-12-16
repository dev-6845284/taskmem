"""wave_list and task_recall recency (B18): reach the newest wave without walking the graph."""
from __future__ import annotations

import asyncio

import pytest
from conftest import make_client
from test_tasks import FakeClient

from taskmem import mcp_server
from taskmem.core.errors import TmError
from taskmem.core.ops import realm as rl
from taskmem.core.ops import task_recall as tr
from taskmem.core.ops import wave_list as wl
from taskmem.core.store import Store


@pytest.fixture
def store(vault):
    return Store(vault)


@pytest.fixture
def chain(store, client_kind, tmp_path):
    """Core ← W02 (pivot, open) ← W03 (open); W01 (archived) hangs behind W02 — the wave chain shape."""
    c = make_client(client_kind, FakeClient, tmp_path / "pm")
    c.core = c.add_project("Core")
    c.w2 = c.add_project("CO-W02 b", parent=c.core["id"])
    c.w1 = c.add_project("CO-W01 a", parent=c.w2["id"], archived=True)
    c.w3 = c.add_project("CO-W03 c", parent=c.w2["id"])
    c.projects[c.w3["id"]]["parentId"] = c.w2["id"]
    if client_kind == "fake":
        c.projects[c.w3["id"]].update(taskCount=4, doneCount=1)
    else:                                                         # the store counts real tasks
        for i in range(4):
            c.add_task(c.w3["id"], title=f"task {i}", status="done" if i == 0 else "todo")
    c.add_project("Other")                                        # a core no realm lists
    rl.ensure_realm(store, "r1")
    rl.link_core_to_realm(store, "r1", "Core")
    return c


def test_newest_newest_open_and_pivot(store, chain):
    [res] = wl.wave_list(store, chain, core="Core")
    assert [(w["n"], w["archived"], w["parent"]) for w in res["waves"]] == [
        (1, True, "CO-W02 b"), (2, False, "Core"), (3, False, "CO-W02 b")]
    assert res["newest"] == {"wave": "CO-W03 c", "wave_id": chain.w3["id"]} == res["newest_open"]
    assert res["pivot"]["wave"] == "CO-W02 b" and res["realm"] == "r1"
    assert res["waves"][2]["tasks"] == 4 and res["waves"][2]["done"] == 1
    assert wl.wave_list(store, chain, core=chain.core["id"]) == [res]
    assert wl.wave_list(store, chain, realm="r1") == [res] == wl.wave_list(store, chain)   # "Other" is unlisted


def test_newest_open_skips_archived_newest_and_errors(store, chain):
    chain.projects[chain.w3["id"]]["archived"] = True
    [res] = wl.wave_list(store, chain, core="Core")
    assert res["newest"]["wave"] == "CO-W03 c" and res["newest_open"]["wave"] == "CO-W02 b"
    with pytest.raises(TmError) as e:
        wl.wave_list(store, chain, core="Nope")
    assert e.value.code == "E_NOT_FOUND"
    with pytest.raises(TmError):
        wl.wave_list(store, chain, realm="nobody")
    [other] = wl.wave_list(store, chain, core="Other")
    assert other["waves"] == [] and other["newest"] is None and other["realm"] is None


def test_task_recall_prefers_the_newer_wave_on_equal_scores(store, chain):
    old = chain.add_task(chain.w2["id"], title="Parser cache", createdAt="2026-11-01T00:00:00Z")
    new = chain.add_task(chain.w3["id"], title="Parser cache", createdAt="2026-11-02T00:00:00Z")
    hits = tr.task_recall(store, chain, "r1", "parser cache")
    assert [h["id"] for h in hits] == [new["id"], old["id"]] and [h["wave_n"] for h in hits] == [3, 2]
    assert "_created" not in hits[0]
    twin = chain.add_task(chain.w3["id"], title="Parser cache", createdAt="2026-11-03T00:00:00Z")
    assert [h["id"] for h in tr.task_recall(store, chain, "r1", "parser cache")][:2] == [twin["id"], new["id"]]


def test_wave_list_tool(store, chain, monkeypatch):
    monkeypatch.setattr(mcp_server, "_client", lambda: chain)
    monkeypatch.setattr(mcp_server, "_store", lambda: store)
    res = asyncio.run(mcp_server.server.call_tool("wave_list", {"core": "Core"}))
    assert "CO-W03 c" in str(res)
