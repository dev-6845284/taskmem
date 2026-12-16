"""dotpm project/task tools on the taskmem server (B17): pass-through reads, guarded writes."""
from __future__ import annotations

import asyncio
import json

import pytest
from conftest import make_client
from mcp.server.mcpserver.exceptions import ToolError
from test_rebalance import MoveClient

from taskmem import mcp_server
from taskmem.core.errors import TmError
from taskmem.core.ops import pm

DOTPM_TOOLS = {"project_list", "project_get", "project_create", "project_archive", "task_get", "task_list",
               "task_search", "task_move", "task_archive"}


class PMClient(MoveClient):
    def move_task(self, tid, **move):
        self.calls.append(("move_task", tid, move))
        t = self.tasks[tid]
        if "parentId" in move:
            t["parentId"] = move["parentId"]
            if move["parentId"]:
                t["projectId"] = self.tasks[move["parentId"]]["projectId"]
        if "projectId" in move:
            t["projectId"] = move["projectId"]
        return dict(t)

    def archive_project(self, pid, archived=True):
        self.calls.append(("archive_project", pid, archived))
        self.projects[pid]["archived"] = archived
        return dict(self.projects[pid])

    def archive_task(self, tid, archived=True):
        self.calls.append(("archive_task", tid, archived))
        self.tasks[tid]["archived"] = archived
        return dict(self.tasks[tid])

    def search_tasks(self, query=None, project_id=None, status=None, include_archived=None, limit=None,
                     assignee=None):
        self.calls.append(("search_tasks", query, project_id, status, assignee))
        return [dict(t) for t in self.tasks.values() if (query or "").lower() in t["title"].lower()]


@pytest.fixture
def c(client_kind, tmp_path):
    c = make_client(client_kind, PMClient, tmp_path / "pm")
    c.core = c.add_project("Core")
    c.w1 = c.add_project("CO-W01 a", parent=c.core["id"])
    c.w2 = c.add_project("CO-W02 b", parent=c.w1["id"])
    return c


def test_create_and_archive_refuse_waves(c):
    with pytest.raises(TmError) as e:
        pm.project_create(c, "CO-W03 c", parent_id=c.w2["id"])
    assert e.value.code == "E_STATE" and "wave_open" in e.value.message
    core = pm.project_create(c, "New core", description="d")
    assert core["parentId"] is None and ("create_project", {"title": "New core", "description": "d"}) in c.calls
    with pytest.raises(TmError) as e:
        pm.project_archive(c, c.w1["id"])
    assert e.value.code == "E_STATE" and "wave_archive" in e.value.message
    assert pm.project_archive(c, core["id"])["archived"] is True
    assert pm.project_archive(c, c.w1["id"], archived=False)["archived"] is False   # restoring is allowed


def test_move_enforces_wave_and_branch_caps(c):
    for i in range(20):
        c.add_task(c.w1["id"], title=f"t{i}")
    loose = c.add_task(c.w2["id"], title="loose")
    with pytest.raises(TmError) as e:
        pm.task_move(c, loose["id"], project_id=c.w1["id"])
    assert e.value.code == "E_CAP" and not [x for x in c.calls if x[0] == "move_task"]
    res = pm.task_move(c, loose["id"], project_id=c.core["id"])      # a core is not a wave: no cap
    assert res["warnings"] == [] and c.tasks[loose["id"]]["projectId"] == c.core["id"]
    branch = c.add_task(c.w2["id"], title="branch")
    for i in range(10):
        c.add_task(c.w2["id"], title=f"s{i}", parentId=branch["id"], type="subtask")
    sub = c.add_task(c.w2["id"], title="one more")
    res = pm.task_move(c, sub["id"], parent_id=branch["id"])
    assert any("W_CAP" in w for w in res["warnings"])
    assert c.calls[-1] == ("move_task", sub["id"], {"parentId": branch["id"]})


def test_move_reorder_and_arguments(c):
    for i in range(20):
        c.add_task(c.w1["id"], title=f"t{i}")
    first, second = list(c.tasks)[:2]
    assert pm.task_move(c, first, after=second)["warnings"] == []   # reorder inside a full wave: fine
    with pytest.raises(TmError) as e:
        pm.task_move(c, first)
    assert e.value.code == "E_SCHEMA"
    with pytest.raises(TmError):
        pm.task_move(c, first, parent_id="t0002", top_level=True)


def test_tools_are_registered_and_run(c, monkeypatch):
    names = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert DOTPM_TOOLS <= names
    monkeypatch.setattr(mcp_server, "_client", lambda: c)
    t = c.add_task(c.w1["id"], title="Find me", assignees=["Ana"])
    res = asyncio.run(mcp_server.server.call_tool("task_search", {"query": "find", "assignee": "Ana"}))
    assert "Find me" in json.dumps(res.structured_content if getattr(res, "structured_content", None)
                                   is not None else [x.text for x in res.content])
    assert c.calls[-1] == ("search_tasks", "find", None, None, "Ana")
    asyncio.run(mcp_server.server.call_tool("task_archive", {"task_id": t["id"]}))
    assert c.tasks[t["id"]]["archived"] is True
    with pytest.raises(ToolError) as e:
        asyncio.run(mcp_server.server.call_tool("project_archive", {"project_id": c.w1["id"]}))
    assert json.loads(str(e.value).split(": ", 1)[-1] if not str(e.value).startswith("{") else str(e.value))[
        "error"]["code"] == "E_STATE"
