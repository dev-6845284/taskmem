"""Contract versions (vault-upgrade design §4) and the refusal of a vault newer than the tool (§3):
the versioned contract file matches the code and is an additive successor of the frozen a2ac898 set; every
MCP write tool refuses a vault one version ahead with E_CONTRACT_VERSION and nothing changes on disk, while
reads keep working; `tm version`, `validate` and the graph export report the versions."""
from __future__ import annotations

import asyncio
import hashlib
import json
import socket
from pathlib import Path

import pytest
import taskworld as tw
import upgradeworld as uw

from taskmem import cli, contract
from taskmem.core import vaultmeta
from taskmem.core.ops import migrate_guard
from taskmem.core.ops import wave as wv
from taskmem.core.ops.graph_export import export_graph
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore
from taskmem.mcp_server import server

DATA = Path(__file__).parent / "data"
CACHES = {"lock", "taskindex.json"}   # the store lock and the rebuildable task index cache (.tm/)
OPEN = "<open task>"         # placeholders filled by _prepare: an open task in W3 (W1 gets closed) ...
W4 = "<fourth wave>"         # ... a fresh open wave with 13 branch tasks for wave_rebalance ...
BULLETS = "<bullets>"        # ... and wave_archive bullets citing every W1 task
W1, W3, CORE = tw.PIDS[tw.W1], tw.PIDS[tw.W3], tw.PIDS[tw.CORE]
FACT, BRANCH, TRUNK = "fact-use-dev-eeeeee", "branch-workflow-dddddd", "trunk-dev-cccccc"
SCOPE = {"deliverables": 1, "est_calls": 5}
SES, SUB = "ses-prod-1120-iiiiii", "sub-explore-jjjjjj"

# every MCP tool that writes, with arguments that would succeed on the fixture vault
WRITES = {
    "branch_archive": {"id": BRANCH},
    "branch_create": {"up": TRUNK, "title": "New topic", "purpose": "a new topic"},
    "cluster_keywords": {"target": TRUNK, "en": ["dev"], "lt": ["kodas"]},
    "cluster_tag": {"target": TRUNK, "cluster": "dev"},
    "memory_add": {"realm": "r1", "title": "A new fact", "body": "x", "type": "project", "branch": BRANCH},
    "memory_delink": {"realm": "r1", "apply": True},
    "memory_move": {"id": FACT, "branch": BRANCH},
    "memory_move_realm": {"id": FACT, "realm": "r2", "branch": BRANCH},
    "memory_restore": {"id": "fact-old-rule-ffffff"},
    "memory_summarize": {"target": BRANCH, "mode": "commit", "bullets_md": "- x [[fact-use-dev-eeeeee]]",
                         "covers": [FACT], "force": True},
    "memory_update": {"id": FACT, "body": "new body", "rev": 1},
    "project_archive": {"project_id": tw.PIDS[tw.CORE2]},
    "project_create": {"title": "Another core"},
    "session_attach": {"node": SES, "task_id": OPEN},
    "session_detach": {"node": SUB},
    "session_end": {"node": SES},
    "session_heartbeat": {"node": SES},
    "session_start": {"session_id": "11111111-2222-3333-4444-555555555555", "cwd": "/tmp/x"},
    "session_sweep": {"stale_after_min": 0, "grace_min": 0},
    "task_archive": {"task_id": OPEN},
    "task_core_move_realm": {"core": CORE, "realm": "r2"},
    "task_core_place": {"core": CORE, "trunk": TRUNK},
    "task_create": {"title": "NEW TASK - x", "scope": SCOPE, "deliverable": "d", "acceptance": "a", "wave_id": W1},
    "task_done": {"task_id": OPEN, "summary_md": "- done"},
    "task_move": {"task_id": OPEN, "top_level": True, "project_id": W1},
    "task_split": {"task_id": OPEN, "children": [{"title": "LEAF - a", "deliverable": "d", "acceptance": "a",
                                                   "scope": SCOPE}]},
    "task_update": {"task_id": OPEN, "progress": 10},
    "upkeep_done": {"job": "validate", "realm": "r1"},
    "usage_note": {"kind": "idea", "title": "An idea", "body": "x"},
    "validate": {"fix": True},
    "wave_move": {"wave_id": tw.PIDS[tw.W3], "core_id": tw.PIDS[tw.CORE2]},
    "wave_open": {"core_project_id": CORE, "label": "Next", "realm": "r1"},
    "wave_rebalance": {"wave_id": W4, "mode": "commit"},
    "wave_archive": {"wave_id": W1, "mode": "commit", "bullets_md": BULLETS, "force": True},
    "wave_kind": {"wave_id": W4, "work_kind": "Looks"},
}
READS = {
    "memory_get": {"id": FACT}, "memory_recall": {"realm": "r1", "query": "dev"}, "memory_tree": {"realm": "r1"},
    "task_get": {"task_id": OPEN}, "task_list": {"project_id": W4}, "project_list": {},
    "wave_list": {"realm": "r1"}, "task_brief": {"task_id": OPEN}, "validate": {},
}


def _dead_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _prepare(vault: Path) -> dict:
    """Make every WRITES call valid: both cores listed by the realm, W1 closed (archivable), a new wave W4 with 13
    branch tasks (rebalance has work) and an open one for the task tools. Returns the placeholder values."""
    realm = next((vault / "TaskMem/r1").glob("realm-*.md"))
    realm.write_text(realm.read_text(encoding="utf-8").replace(
        f"[[{tw.CORE}]]", f"[[{tw.CORE}]]', '[[{tw.CORE2}]]"), encoding="utf-8")
    ts = TaskStore(Store(vault), cache=False)
    for key in ("leaf2", "empty", "branch"):
        t = ts.get_task(tw.IDS[key])
        ts.update_task(t["id"], {"status": "done"}, t["updatedAt"])
    w4 = wv.wave_open(Store(vault), ts, tw.PIDS[tw.CORE2], "First", code="PC", realm="r1")["project"]["id"]
    made = [ts.create_task(w4, {"title": f"Extra task {i}", "tags": ["tm/branch"],
                                "description": "**Deliverable:** x\n"}) for i in range(13)]
    plan = wv.wave_archive(Store(vault), ts, W1, mode="plan", force=True)
    return {OPEN: made[0]["id"], W4: w4, BULLETS: "\n".join(f"- {t} done [[{t}]]" for t in plan["must_cite"])}


def _fill(calls: dict, values: dict) -> dict:
    return {name: {k: values.get(v, v) if isinstance(v, str) else v for k, v in args.items()}
            for name, args in calls.items()}


@pytest.fixture
def ahead(tmp_path, monkeypatch):
    """A v1 fixture vault whose record says 2: one version ahead of this tool."""
    monkeypatch.setattr(migrate_guard, "OBSIDIAN_CONFIG", tmp_path / "no-obsidian.json")
    monkeypatch.setenv("TASKMEM_BACKUP_DIR", str(tmp_path / "backups"))
    vault = uw.v1(tmp_path / "v", _dead_port())
    values = _prepare(vault)
    vaultmeta.write_record(Store(vault), 2, [{"id": "m002-future", "from": 1, "to": 2}])
    monkeypatch.setenv("TASKMEM_VAULT", str(vault))
    return vault, values


def _digest(vault: Path) -> dict[str, str]:
    return {p.relative_to(vault).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(vault.rglob("*")) if p.is_file() and p.name not in CACHES}


def _call(name: str, args: dict):
    try:
        res = asyncio.run(server.call_tool(name, args))
    except Exception as exc:   # ToolError carries the contract error as JSON
        text = str(exc)
        return json.loads(text[text.index("{"):])["error"]
    return res


def test_contract_file_matches_the_code():
    assert contract.dump() == json.loads((DATA / "contract_1.5.json").read_text(encoding="utf-8"))
    assert vaultmeta.CONTRACT == "taskmem.contract/1.5"


def test_contract_1_2_is_an_additive_successor_of_1_1():
    """1.2 added `tm memory health` (and the export's health block); every 1.1 tool and CLI path is unchanged."""
    old = json.loads((DATA / "contract_1.1.json").read_text(encoding="utf-8"))
    assert old["contract"] == "taskmem.contract/1.1"
    cur = json.loads((DATA / "contract_1.2.json").read_text(encoding="utf-8"))
    assert contract.breaks(old, cur) == []
    assert set(cur["cli"]) - set(old["cli"]) == {"memory health"}
    assert cur["tools"] == old["tools"]


def test_contract_1_3_is_an_additive_successor_of_1_2():
    """1.3 (TASK LOCK) added task_reserve/task_release (MCP and CLI), session_attach force/ticket and an optional
    node= on the fenced writes; every 1.2 tool, argument and CLI path is unchanged and nothing new is required."""
    old = json.loads((DATA / "contract_1.2.json").read_text(encoding="utf-8"))
    cur = json.loads((DATA / "contract_1.3.json").read_text(encoding="utf-8"))
    assert contract.breaks(old, cur) == [] and contract.breaks(
        json.loads((DATA / "contract_1.1.json").read_text(encoding="utf-8")), cur) == []
    assert set(cur["cli"]) - set(old["cli"]) == {"task reserve", "task release"}
    assert set(cur["tools"]) - set(old["tools"]) == {"task_reserve", "task_release"}
    added = {n: set(cur["tools"][n]["properties"]) - set(s["properties"]) for n, s in old["tools"].items()
             if cur["tools"][n] != s}
    assert added == {"session_attach": {"force", "ticket"}, "task_update": {"node"}, "task_done": {"node"},
                     "memory_add": {"node"}, "memory_update": {"node"}}


def test_contract_1_4_is_an_additive_successor_of_1_3():
    """1.4 (LEASE HOOK) added only the `tm hooks` CLI group; every MCP tool and argument is unchanged."""
    old = json.loads((DATA / "contract_1.3.json").read_text(encoding="utf-8"))
    cur = json.loads((DATA / "contract_1.4.json").read_text(encoding="utf-8"))
    assert contract.breaks(old, cur) == []
    assert set(cur["cli"]) - set(old["cli"]) == {"hooks", "hooks install", "hooks remove", "hooks status"}
    assert cur["tools"] == old["tools"]


def test_contract_1_5_is_an_additive_successor_of_1_4():
    """1.5 (WAVE GROUPS) added wave_kind, `tm wave kind` and an optional work_kind on wave_open; every 1.4 tool,
    argument and CLI path is unchanged and nothing new is required."""
    old = json.loads((DATA / "contract_1.4.json").read_text(encoding="utf-8"))
    cur = contract.dump()
    assert contract.breaks(old, cur) == []
    assert set(cur["cli"]) - set(old["cli"]) == {"wave kind"}
    assert set(cur["tools"]) - set(old["tools"]) == {"wave_kind"}
    added = {n: set(cur["tools"][n]["properties"]) - set(s["properties"]) for n, s in old["tools"].items()
             if cur["tools"][n] != s}
    assert added == {"wave_open": {"work_kind"}}


def test_contract_is_an_additive_successor_of_a2ac898():
    frozen = json.loads((DATA / "contract_a2ac898.json").read_text(encoding="utf-8"))
    assert contract.breaks(frozen, contract.dump()) == []
    changed = json.loads(json.dumps(frozen))
    changed["tools"]["memory_add"]["required"].append("branch")
    del changed["tools"]["validate"]
    assert contract.breaks(frozen, changed) == ["memory_add: new required argument branch", "tool removed: validate"]


def test_every_write_tool_refuses_a_newer_vault_and_writes_nothing(ahead):
    ahead, values = ahead
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert set(WRITES) <= names
    before = _digest(ahead)
    codes = {name: _call(name, args) for name, args in _fill(WRITES, values).items()}
    wrong = {n: c for n, c in codes.items() if not (isinstance(c, dict) and c.get("code") == "E_CONTRACT_VERSION")}
    assert wrong == {}
    assert codes["memory_add"]["data"]["vault_recorded"] == 2
    assert _digest(ahead) == before


def test_reads_keep_working_on_a_newer_vault(ahead):
    ahead, values = ahead
    before = _digest(ahead)
    for name, args in _fill(READS, values).items():
        res = _call(name, args)
        assert not (isinstance(res, dict) and "code" in res), (name, res)
    assert _digest(ahead) == before


def test_validate_and_export_report_versions(ahead, capsys):
    ahead, _ = ahead
    res = validate(ahead)
    assert ("E_CONTRACT_VERSION", "TaskMem/_meta/vault.md") in {(e["code"], e["path"]) for e in res["errors"]}
    assert res["versions"]["contract"] == "taskmem.contract/1.5" and res["versions"]["vault_recorded"] == 2
    doc = export_graph(ahead)
    assert doc["producer"]["vault_version"] == 2 and doc["producer"]["contract"] == "taskmem.contract/1.5"
    assert {"code": "W_VAULT_NEWER", "path": "TaskMem/_meta/vault.md"} in doc["warnings"]
    assert cli.main(["version"]) == 0
    v = json.loads(capsys.readouterr().out)
    assert (v["tmv"], v["vault_version"], v["contract"], v["graph"]) == (1, 1, "taskmem.contract/1.5", "tram.graph/1.5")


def test_an_older_record_is_a_warning_and_writes_go_on(ahead):
    ahead, _ = ahead
    vaultmeta.write_record(Store(ahead), 0, [{"id": "x", "from": 0, "to": 0}])
    assert [w["code"] for w in validate(ahead)["warnings"] if w["code"] == "W_VAULT_OLD"] == ["W_VAULT_OLD"]
    res = _call("usage_note", WRITES["usage_note"])
    assert not (isinstance(res, dict) and "code" in res)


def test_a_1_3_tool_writes_a_version_1_vault(ahead):
    """The contract minor is independent of the vault shape: 1.3 still writes vault version 1, no warning."""
    ahead, _ = ahead
    assert vaultmeta.VAULT_VERSION == 1
    vaultmeta.write_record(Store(ahead), 1, [{"id": "m001-dotpm-envelope", "from": 0, "to": 1}])
    res = validate(ahead)
    assert not {e["code"] for e in res["errors"]} & {"E_CONTRACT_VERSION"}
    assert res["versions"]["vault_recorded"] == 1 and res["versions"]["contract"] == "taskmem.contract/1.5"
    out = _call("usage_note", WRITES["usage_note"])
    assert not (isinstance(out, dict) and "code" in out)
