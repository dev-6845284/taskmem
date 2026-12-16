"""Fixture vault: one valid note per kind + fake dotpm notes. Tests mutate `spec` and call build()."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from taskmem.core import notes
from taskmem.core.summaries import source_hash

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
T0 = "2026-11-20T07:00:00Z"
T1 = "2026-11-20T08:00:00Z"
HB = "2026-11-20T11:30:00Z"   # recent heartbeat: the fixture's live nodes are not stale at NOW
SID = "2d46c0d6-8ebc-42b0-b276-e2501e14e1dc"

DOTPM_FILES = {
    ".obsidian/plugins/project-manager/data.json": json.dumps({
        "localApiEnabled": True, "localApiPort": 1, "localApiToken": "SECRET-TOKEN-xyz",
        "statuses": [{"id": "todo", "complete": False}, {"id": "in-progress", "complete": False},
                     {"id": "done", "complete": True}, {"id": "cancelled", "complete": True}]}),
    "Projects/Core/Core.md": '---\npm-project: true\nid: "p1core"\ntitle: "Core"\n---\n# Core\n',
    "Projects/Core/W01 wave/W01 wave.md": '---\npm-project: true\nid: "p2wave"\ntitle: "W01 wave"\n'
                                          'parent: "[[Projects/Core/Core]]"\n---\n# W01\n',
    "Projects/Core/W01 wave/_tasks/open-task.md": '---\npm-task: true\nprojectId: "[[W01 wave|W01 wave]]"\n'
        'id: "t1open"\ntitle: "Open task"\ntype: "task"\nstatus: "todo"\ntags: ["tm/branch"]\n---\n',
    "Projects/Core/W01 wave/_tasks/done-task.md": '---\npm-task: true\nprojectId: "[[W01 wave|W01 wave]]"\n'
        'id: "t2done"\ntitle: "Done task"\ntype: "task"\nstatus: "done"\ntags: ["tm/branch"]\n---\n',
}


def common(kind, id_, title, up, state="active"):
    return {"tmv": 1, "id": id_, "kind": kind, "state": state, "g": f"{state}-{kind}", "realm": "r1",
            "title": title, "aliases": [title], "up": up, "created": T0, "updated": T1, "rev": 1}


def base_spec() -> dict:
    """basename -> [vault-relative folder, meta, body]"""
    s = {}
    s["realm-r1-aaaaaa"] = ["TaskMem/r1", {**common("realm", "aaaaaa", "Realm r1", None),
                            "memory_core": "[[core-memory-r1-bbbbbb]]", "task_cores": ["[[Core]]"]}, "Realm.\n"]
    s["core-memory-r1-bbbbbb"] = ["TaskMem/r1/Memory", {**common("core", "bbbbbb", "Memory r1", "[[realm-r1-aaaaaa]]"),
                                  "scope": "memory"}, "Memory core.\n"]
    s["trunk-dev-cccccc"] = ["TaskMem/r1/Memory", {**common("trunk", "cccccc", "Dev", "[[core-memory-r1-bbbbbb]]"),
                             "purpose": "dev practice", "keywords": ["dev"]}, ""]
    s["branch-workflow-dddddd"] = ["TaskMem/r1/Memory",
                                   {**common("branch", "dddddd", "Workflow", "[[trunk-dev-cccccc]]"),
                                   "purpose": "workflow", "keywords": ["dev", "prod"], "active_leaves": 1}, ""]
    s["fact-use-dev-eeeeee"] = ["TaskMem/r1/Memory", {**common("fact", "eeeeee", "Use DEV for code changes",
                                "[[branch-workflow-dddddd]]"), "type": "feedback", "source": "session:x",
                                "supersedes": None, "last_used": "2026-11-20", "summary": None},
                                "Use DEV.\n\n**Why:** safety.\n\n**How to apply:** edit src/dev.\n"]
    s["fact-old-rule-ffffff"] = ["TaskMem/r1/Memory/Archive", {**common("fact", "ffffff", "Old rule",
                                 "[[sum-workflow-gggggg]]", "archived"), "type": "project", "source": "session:y",
                                 "supersedes": None, "last_used": "2026-10-01", "summary": "[[sum-workflow-gggggg]]"},
                                 "Old.\n"]
    s["sum-workflow-gggggg"] = ["TaskMem/r1/Memory", {**common("summary", "gggggg", "Workflow summary",
                                "[[branch-workflow-dddddd]]"), "covers": ["[[fact-old-rule-ffffff]]"],
                                "period": "2026-10-01..2026-11-20",
                                "source_hash": source_hash([("fact-old-rule-ffffff", "Old.\n")])},
                                "- the old rule [[fact-old-rule-ffffff]]\n"]
    s["tsum-w01-hhhhhh"] = ["TaskMem/r1/Summaries", {**common("tsummary", "hhhhhh", "W01 summary", "[[Core]]"),
                            "wave": "[[W01 wave]]", "covers": ["[[done-task]]"], "covers_ids": ["t2done"]},
                            "- done [[done-task]]\n"]
    s["ses-prod-1120-iiiiii"] = ["TaskMem/r1/Sessions", {**common("session", "iiiiii", "ses prod 1120",
                                 "[[realm-r1-aaaaaa]]", "live"), "session_id": SID, "host": "linux-desk",
                                 "cwd": "/x", "transcript": None, "task": "[[open-task]]", "task_id": "t1open",
                                 "started": T0, "heartbeat": HB, "ended": None}, "07:00 start\n"]
    s["sub-explore-jjjjjj"] = ["TaskMem/r1/Sessions", {**common("sub", "jjjjjj", "sub explore",
                               "[[ses-prod-1120-iiiiii]]", "live"), "session_id": SID, "host": "linux-desk",
                               "cwd": "/x", "transcript": None, "task": None, "task_id": None,
                               "started": T1, "heartbeat": HB, "ended": None, "agent_id": "a1b2c3",
                               "agent_type": "Explore", "parent": "[[ses-prod-1120-iiiiii]]"}, ""]
    return s


@pytest.fixture(autouse=True)
def _claude_config(tmp_path, monkeypatch):
    """Claude Code, Codex, Antigravity and tm-route settings live in throwaway folders: no test reads or writes
    the real ~/.claude, ~/.codex, ~/.gemini or ~/.taskmem."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setenv("TASKMEM_AGENT_HOME", str(tmp_path / "agent-home"))    # ~/.gemini, ~/.claude.json, ~/.agents
    monkeypatch.setenv("TASKMEM_ROUTE_HOME", str(tmp_path / "route-home"))


def build(root: Path, spec: dict) -> Path:
    for rel, text in DOTPM_FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    (root / "TaskMem").mkdir(exist_ok=True)
    (root / "TaskMem/Design.md").write_text("# Design (no tm frontmatter)\n", encoding="utf-8")
    for basename, (folder, meta, body) in spec.items():
        p = root / folder / f"{basename}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(notes.serialize(meta, body), encoding="utf-8")
    return root


@pytest.fixture
def spec():
    return copy.deepcopy(base_spec())


@pytest.fixture
def vault(tmp_path, spec):
    return build(tmp_path / "vault", spec)


@pytest.fixture(params=["fake", "store"])
def client_kind(request):
    """The ops tests run on the in-memory fake and on TaskStore (tests/storeclient.py): B2 parity."""
    return request.param


def make_client(kind: str, fake_cls, pm_vault: Path):
    """A fake of `fake_cls`, or a StoreClient on `pm_vault` (the store's own vault, as the fake is apart)."""
    if kind == "fake":
        return fake_cls()
    from storeclient import StoreClient
    return StoreClient(pm_vault)

