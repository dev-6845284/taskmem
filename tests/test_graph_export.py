"""`tm export graph` (contract tram.graph/1.4): nodes, edges, tree, filters, read-only. Synthetic vaults only."""
from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

import pytest
import taskworld as tw
from conftest import HB, T0, T1, base_spec, build, common
from jsonschema import Draft202012Validator

from taskmem import cli
from taskmem.core import taskbody, taskfront
from taskmem.core.ops.graph_export import CONTRACT, export_graph

W3_TASK = ("w3task00zzzzzzzz", "Trečios bangos darbas")


def _w3_task(root: Path) -> None:
    """A task in AB-W03, whose wave chain is W03 → W02 → core (taskworld has none there)."""
    meta = {"pm-task": True, "projectId": f"[[{tw.W3}|{tw.W3}]]", "parentId": None, "id": W3_TASK[0],
            "title": W3_TASK[1], "type": "task", "status": "todo", "priority": "medium", "start": "", "due": "",
            "progress": 0, "assignees": [], "tags": [], "subtaskIds": [], "dependencies": [],
            "createdAt": tw.STAMP, "updatedAt": tw.STAMP}
    rel = f"Projects/{tw.CORE}/{tw.W3}/_tasks/treciosbangosdarbas.md"
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(taskfront.serialize(meta, taskbody.render_task("x", "Project", meta["projectId"], [])),
                            encoding="utf-8")


def _r2(s: dict) -> None:
    """Realm r2: its realm note lists the plain core, a memory trunk lists taskworld's core (and a missing one)."""
    s["realm-r2-kkkkkk"] = ["TaskMem/r2", {**common("realm", "kkkkkk", "Realm r2", None), "realm": "r2",
                            "memory_core": "[[core-memory-r2-llllll]]", "task_cores": [f"[[{tw.CORE2}]]"]}, ""]
    s["core-memory-r2-llllll"] = ["TaskMem/r2/Memory", {**common("core", "llllll", "Memory r2", "[[realm-r2-kkkkkk]]"),
                                  "realm": "r2", "scope": "memory"}, ""]
    s["trunk-tests-mmmmmm"] = ["TaskMem/r2/Memory", {**common("trunk", "mmmmmm", "Tests", "[[core-memory-r2-llllll]]"),
                               "realm": "r2", "purpose": "p", "keywords": ["t"],
                               "task_cores": [f"[[{tw.CORE}]]", "[[No such core]]"]}, ""]


def _r1_extra(s: dict) -> None:
    """A superseded fact pair and a second session whose task is in realm r2."""
    up = "[[branch-workflow-dddddd]]"
    s["fact-new-rule-nnnnnn"] = ["TaskMem/r1/Memory", {**common("fact", "nnnnnn", "New rule", up),
                                 "type": "project", "source": "s", "supersedes": "[[fact-older-rule-oooooo]]",
                                 "last_used": "2026-11-20", "summary": None}, "New.\n"]
    older = {**common("fact", "oooooo", "Older rule", up, "superseded"), "type": "project", "source": "s",
             "supersedes": None, "superseded_by": "[[fact-new-rule-nnnnnn]]", "last_used": "2026-11-20",
             "summary": None}
    s["fact-older-rule-oooooo"] = ["TaskMem/r1/Memory", older, "Older.\n"]
    s["ses-cross-1120-pppppp"] = ["TaskMem/r1/Sessions", {**common("session", "pppppp", "ses cross 1120",
                                  "[[realm-r1-aaaaaa]]", "live"), "session_id": "x", "host": "h", "cwd": "/x",
                                  "transcript": None, "task": f"[[{tw.basename_of('leaf2')}]]",
                                  "task_id": tw.IDS["leaf2"], "started": T1, "heartbeat": HB, "ended": None,
                                  "ai": "claude", "client": "claude-code"}, ""]


@pytest.fixture
def world(tmp_path) -> Path:
    s = base_spec()
    _r2(s)
    _r1_extra(s)
    root = build(tmp_path / "vault", s)
    tw.build(root)
    _w3_task(root)
    return root


def _nodes(doc) -> dict:
    return {n["key"]: n for n in doc["nodes"]}


def _edges(doc) -> set:
    return {(e["source"], e["target"], e["type"]) for e in doc["edges"]}


def pm(key: str) -> str:
    return f"pm:{tw.IDS[key]}"


def test_document_shape_kinds_and_keys(world):
    doc = export_graph(world, archived=True)
    assert doc["contract"] == CONTRACT and doc["scope"] == {"realms": None, "archived": True}
    assert doc["realms"] == ["r1", "r2"]
    nodes = _nodes(doc)
    assert {n["kind"] for n in nodes.values()} == {"realm", "core", "trunk", "branch", "fact", "summary", "tsummary",
                                                   "session", "sub", "project", "wave", "task"}
    assert nodes["fact-use-dev-eeeeee"]["type"] == "feedback" and "body" not in nodes["fact-use-dev-eeeeee"]
    assert nodes[f"pm:{tw.PIDS[tw.W1]}"]["kind"] == "wave" and nodes[f"pm:{tw.PIDS[tw.CORE]}"]["kind"] == "project"
    branch = nodes[pm("branch")]
    assert (branch["kind"], branch["state"], branch["role"], branch["size"], branch["progress"]) == \
        ("task", "in-progress", "branch", "L", 40)
    assert branch["path"].startswith("Projects/") and branch["created"] == tw.STAMP
    assert nodes[pm("leaf1")]["role"] == "leaf" and "role" not in nodes[pm("empty")]
    ses = nodes["ses-cross-1120-pppppp"]
    assert (ses["ai"], ses["client"], ses["heartbeat"], ses["created"]) == ("claude", "claude-code", HB, T0)
    assert ses["session_id"] == "x" and "ended" not in ses and "agent_type" not in ses
    assert "ai" not in nodes["ses-prod-1120-iiiiii"]
    assert doc["stats"]["nodes"] == len(doc["nodes"]) and doc["stats"]["edges"] == len(doc["edges"])
    assert doc["warnings"] == []


def test_contract_1_1_exports_host(world, monkeypatch):
    """tram.graph/1.1 adds `host`: on session and sub nodes (the agent's machine, from the note) and in
    `producer` (the machine the vault is read on: not TASKMEM_HOST, which tm-route sets to the agent's)."""
    monkeypatch.setattr("taskmem.core.ops.graph_export.socket.gethostname", lambda: "host-a")
    monkeypatch.setenv("TASKMEM_HOST", "win-box")
    doc = export_graph(world, archived=True)
    assert CONTRACT == "tram.graph/1.4" and doc["contract"] == "tram.graph/1.4"
    assert doc["producer"]["host"] == "host-a"
    nodes = _nodes(doc)
    assert nodes["ses-prod-1120-iiiiii"]["host"] == "linux-desk"
    assert nodes["sub-explore-jjjjjj"]["host"] == "linux-desk"
    assert nodes["ses-cross-1120-pppppp"]["host"] == "h"
    assert not any("host" in n for n in doc["nodes"] if n["kind"] not in ("session", "sub"))


def test_edge_dedupe(world):
    doc = export_graph(world, archived=True)
    types = {e["type"] for e in doc["edges"]}
    assert not types & {"taskIds", "subtaskIds", "superseded_by", "memory_core"}
    edges = _edges(doc)
    assert ("realm-r1-aaaaaa", "pm:p1core", "task_cores") in edges
    assert ("trunk-tests-mmmmmm", f"pm:{tw.PIDS[tw.CORE]}", "task_cores") in edges
    assert ("fact-new-rule-nnnnnn", "fact-older-rule-oooooo", "supersedes") in edges
    assert ("ses-prod-1120-iiiiii", "pm:t1open", "task") in edges
    assert ("sum-workflow-gggggg", "fact-old-rule-ffffff", "covers") not in edges   # behind the fact's up
    assert (pm("leaf2"), pm("leaf1"), "dependencies") in edges
    assert len(edges) == len(doc["edges"])


def test_memory_and_session_tree(world):
    nodes = _nodes(export_graph(world, archived=True))
    chain = ["realm-r1-aaaaaa", "core-memory-r1-bbbbbb", "trunk-dev-cccccc", "branch-workflow-dddddd",
             "sum-workflow-gggggg", "fact-old-rule-ffffff"]
    for depth, key in enumerate(chain):
        assert nodes[key]["depth"] == depth
        assert nodes[key]["tree_parent"] == (chain[depth - 1] if depth else None)
    assert nodes["ses-prod-1120-iiiiii"]["tree_parent"] == "pm:t1open"
    assert nodes["sub-explore-jjjjjj"]["tree_parent"] == "ses-prod-1120-iiiiii"
    assert nodes["pm:p1core"]["tree_parent"] == "realm-r1-aaaaaa"
    assert nodes["tsum-w01-hhhhhh"]["tree_parent"] == "pm:p1core"


def test_task_tree_order_and_tree_flags(world):
    doc = export_graph(world, archived=True)
    nodes = _nodes(doc)
    core, w1, w2, w3 = (f"pm:{tw.PIDS[t]}" for t in (tw.CORE, tw.W1, tw.W2, tw.W3))
    assert nodes[core]["tree_parent"] == "trunk-tests-mmmmmm" and nodes[core]["depth"] == 3
    assert (nodes[w1]["tree_parent"], nodes[w2]["tree_parent"], nodes[w3]["tree_parent"]) == (core, core, w2)
    assert nodes[pm("branch")]["tree_parent"] == w1
    assert nodes[pm("leaf1")]["tree_parent"] == pm("branch") and nodes[pm("deep")]["tree_parent"] == pm("leaf1")
    assert (nodes[pm("leaf1")]["order"], nodes[pm("leaf2")]["order"]) == (0, 1)
    tree = [e for e in doc["edges"] if e["tree"]]
    assert len(tree) == sum(1 for n in doc["nodes"] if n["tree_parent"])
    for e in tree:
        child = e["source"] if nodes[e["source"]]["tree_parent"] == e["target"] else e["target"]
        assert nodes[child]["tree_parent"] in (e["source"], e["target"])
    seen = set()
    for n in doc["nodes"]:          # tree order: a parent comes before its children
        assert n["tree_parent"] is None or n["tree_parent"] in seen
        seen.add(n["key"])


def test_task_realm_through_wave_chain(world):
    nodes = _nodes(export_graph(world, archived=True))
    assert nodes[f"pm:{W3_TASK[0]}"]["realm"] == "r2"          # W03 → W02 → core, listed by an r2 trunk
    assert nodes[f"pm:{tw.PIDS[tw.W3]}"]["realm"] == "r2"
    assert nodes[pm("deep")]["realm"] == "r2"
    assert nodes[f"pm:{tw.PIDS[tw.CORE2]}"]["realm"] == "r2"
    assert nodes["pm:t1open"]["realm"] == "r1"


def test_realm_filter_drops_cross_realm_edges(world):
    doc = export_graph(world, realms=["r1"])
    nodes = _nodes(doc)
    assert doc["scope"]["realms"] == ["r1"] and doc["realms"] == ["r1"]
    assert {n["realm"] for n in nodes.values()} == {"r1"}
    assert pm("leaf2") not in nodes
    assert not any(e["target"] == pm("leaf2") for e in doc["edges"])
    assert nodes["ses-cross-1120-pppppp"]["tree_parent"] == "realm-r1-aaaaaa"
    assert all(e["source"] in nodes and e["target"] in nodes for e in doc["edges"])
    both = export_graph(world, realms=["r2", "r1"])
    assert both["scope"]["realms"] == ["r1", "r2"] and (("ses-cross-1120-pppppp", pm("leaf2"), "task") in _edges(both))


def test_archived_excluded_by_default(world):
    default, full = _nodes(export_graph(world)), _nodes(export_graph(world, archived=True))
    archived = {"fact-old-rule-ffffff", f"pm:{tw.PIDS[tw.W2]}", pm("old"), pm("gone")}
    assert archived <= set(full) and not archived & set(default)
    assert all(full[k]["archived"] for k in archived)
    assert default[f"pm:{tw.PIDS[tw.W3]}"]["tree_parent"] is None     # its parent wave is archived
    assert not any(n["archived"] for n in default.values())


def test_unresolved_counted(world):
    assert export_graph(world, archived=True)["stats"]["unresolved"] == 1   # the trunk's [[No such core]]
    assert export_graph(world, realms=["r1"])["stats"]["unresolved"] == 0


def _snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): (p.stat().st_mtime_ns, p.read_bytes())
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_read_only(world, capsys):
    before = _snapshot(world)
    export_graph(world, archived=True)
    export_graph(world, realms=["r2"])
    assert cli.main(["--vault", str(world), "export", "graph", "--archived"]) == 0
    capsys.readouterr()
    assert _snapshot(world) == before


def test_cli_round_trip(world, capsys):
    assert cli.main(["--vault", str(world), "export", "graph", "--realm", "r1", "--realm", "r2"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    doc = json.loads(out)
    assert doc["scope"] == {"realms": ["r1", "r2"], "archived": False}
    assert cli.main(["--vault", str(world), "--json", "export", "graph", "--pretty", "--archived"]) == 0
    pretty = json.loads(capsys.readouterr().out)
    assert pretty["scope"]["archived"] is True and len(pretty["nodes"]) > len(doc["nodes"])
    assert cli.main(["--vault", str(world / "missing"), "--json", "export", "graph"]) == 3
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "E_NOT_FOUND"


def test_export_matches_json_schema(world, tmp_path):
    text = resources.files("taskmem.schema").joinpath("graph/v1/graph.schema.json").read_text(encoding="utf-8")
    validator = Draft202012Validator(json.loads(text))
    Draft202012Validator.check_schema(validator.schema)
    for doc in (export_graph(world), export_graph(world, archived=True), export_graph(world, realms=["r2"]),
                export_graph(build(tmp_path / "empty", {}))):
        errors = [f"{list(e.absolute_path)}: {e.message}" for e in validator.iter_errors(doc)]
        assert errors == []
    doc = export_graph(world)
    for contract, ok in (("tram.graph/1", True), ("tram.graph/1.1", True), ("tram.graph/1.12", True),
                         ("tram.graph/2", False), ("tram.graph/11", False), ("tram.graph/1.", False)):
        assert validator.is_valid({**doc, "contract": contract}) is ok, contract
    assert not validator.is_valid({**doc, "producer": {**doc["producer"], "host": 7}})
