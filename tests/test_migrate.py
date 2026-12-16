"""B8: the W00 legacy plan (Design.md §11, §14.8) — read-only."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from conftest import make_client
from test_tasks import FakeClient

from taskmem import cli
from taskmem.core.ops import migrate as mg
from taskmem.core.store import Store
from taskmem.mcp_server import server


@pytest.fixture
def dp(client_kind, tmp_path):
    c = make_client(client_kind, FakeClient, tmp_path / "pm")
    c.core = c.add_project("Core")                       # listed by realm r1 in the fixture
    c.add_project("CO-W01 first", parent=c.core["id"])
    c.other = c.add_project("Other work")
    done = c.add_task(c.core["id"], title="Old done", status="done", completed="2026-10-01")
    needed = c.add_task(c.core["id"], title="Done but needed", status="done")
    c.add_task(c.core["id"], title="Still open", dependencies=[needed["id"]])
    c.add_task(c.core["id"], title="Tagged open", tags=["tm/branch"])
    c.add_task(c.core["id"], title="Child", parentId=done["id"], status="done")
    c.add_task(c.other["id"], title="Twin", path="Projects/Other work/_tasks/twin 1.md")
    c.add_task(c.other["id"], title="Odd", path="Projects/Other work/_tasks/zz-#12-test.md")   # last: the store
    # refuses to rewrite a list holding a '#' link (no real note has one), so nothing is added after it
    return c


def test_w00_plan(vault, dp):
    before = len(dp.calls)
    plans = {p["core"]: p for p in mg.w00_plan(Store(vault), dp)}
    assert set(plans) == {"Core", "Other work"}          # waves (sub-projects) are not cores
    core = plans["Core"]
    assert core["realm"] == "r1" and core["code"] == "CO" and core["waves"] == ["CO-W01"]
    lg = core["legacy"]
    assert (lg["top_level"], lg["open"], lg["finished"]) == (4, 2, 2)
    assert [t["title"] for t in lg["movable"]] == ["Old done"]
    assert [t["title"] for t in lg["held_back"]] == ["Done but needed"]
    assert [t["title"] for t in lg["untagged_open"]] == ["Still open"]
    assert not any("realm" in s for s in core["steps"])
    assert any("CO-W00 Legacy" in s for s in core["steps"])

    other = plans["Other work"]
    assert other["realm"] is None and other["code"] == "OW"
    assert "link the core to a realm" in other["steps"][0]
    issues = {t["title"]: t["problems"] for t in other["title_issues"]}
    assert "#" in issues["Odd"][0] and "F10" in issues["Twin"][0]
    assert len(dp.calls) == before                       # dry run: no writes


def test_w00_one_project(vault, dp):
    assert [p["core"] for p in mg.w00_plan(Store(vault), dp, project_id=dp.other["id"])] == ["Other work"]


def test_cli_migrate(vault, dp, capsys, monkeypatch):
    monkeypatch.setattr("taskmem.cli.common.TaskStore", lambda _s: dp)
    assert cli.main(["--vault", str(vault), "migrate", "w00"]) == 0
    out = capsys.readouterr().out
    assert "## Core" in out and "move: Old done" in out and "keep: Done but needed" in out
    assert "Dry run" in out
    assert cli.main(["--vault", str(vault), "--json", "migrate", "w00", "--project", dp.core["id"]]) == 0
    assert json.loads(capsys.readouterr().out)[0]["code"] == "CO"


def test_skill_covers_every_tool():
    """The taskmem skill names every MCP tool and every `tm` command group (kept in step with the server)."""

    text = (Path(__file__).parents[1] / "skill/taskmem/SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: taskmem\ndescription: ")
    missing = [t.name for t in asyncio.run(server.list_tools()) if f"`{t.name}" not in text]
    assert missing == []
    groups = cli.build_parser()._subparsers._group_actions[0].choices
    assert [g for g in groups if g not in ("hook", "hooks-config", "version") and f"tm {g}" not in text] == []
