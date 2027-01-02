import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import build

from taskmem import cli, mcp_server
from taskmem.core.taskstore import TaskStore
from taskmem.mcp_server import server


def test_cli_clean_and_dirty(tmp_path, spec, capsys, monkeypatch):
    root = build(tmp_path / "v", spec)
    assert cli.main(["--vault", str(root), "validate"]) == 0
    spec["fact-use-dev-eeeeee"][1]["g"] = "bad-g"
    root2 = build(tmp_path / "v2", spec)
    capsys.readouterr()
    assert cli.main(["--vault", str(root2), "--json", "validate"]) == 2
    out = json.loads(capsys.readouterr().out)
    assert {f["rule"] for f in out["errors"]} == {"I9"}


def test_cli_version(capsys):
    assert cli.main(["version"]) == 0
    assert json.loads(capsys.readouterr().out)["tmv"] == 1


def test_mcp_lists_and_calls_validate(tmp_path, spec, monkeypatch):
    root = build(tmp_path / "v", spec)
    monkeypatch.setenv("TASKMEM_VAULT", str(root))
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert "validate" in names
    res = asyncio.run(server.call_tool("validate", {"scope": "all"}))
    payload = res.structured_content if getattr(res, "structured_content", None) is not None else \
        getattr(res, "structuredContent", None)
    if payload is None:
        payload = json.loads(res.content[0].text)
    if "result" in payload and "errors" not in payload:
        payload = payload["result"]
    assert payload["errors"] == [] and payload["tm_notes"] == 10


def test_mcp_lists_session_tools():
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"session_start", "session_attach", "session_detach", "session_heartbeat", "session_end",
            "session_sweep", "task_done"} <= names


def test_cli_session_roundtrip(tmp_path, spec, capsys):
    root = build(tmp_path / "v", spec)
    sid = "12345678-1234-4234-8234-123456789abc"
    assert cli.main(["--vault", str(root), "--json", "session", "start", "--session-id", sid,
                     "--cwd", str(tmp_path), "--host", "h"]) == 0
    node = json.loads(capsys.readouterr().out)["node"]
    assert cli.main(["--vault", str(root), "session", "attach", node, "t2done"]) == 2  # finished task
    assert "E_STATE" in capsys.readouterr().err
    assert cli.main(["--vault", str(root), "session", "end", node]) == 0
    assert cli.main(["--vault", str(root), "validate"]) == 0


def test_cli_session_start_ai_and_heartbeat(tmp_path, spec, capsys):
    root = build(tmp_path / "v", spec)
    sid1 = "12345678-1234-4234-8234-123456789abc"
    assert cli.main(["--vault", str(root), "--json", "session", "start", "--session-id", sid1,
                     "--cwd", str(tmp_path), "--host", "h", "--ai", "gemini"]) == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["node"].startswith("ses-gemini-") and out1["ai"] == "gemini"

    sid2 = "22345678-1234-4234-8234-123456789abc"
    assert cli.main(["--vault", str(root), "--json", "session", "start", "--session-id", sid2,
                     "--cwd", str(tmp_path), "--host", "h"]) == 0
    node2 = json.loads(capsys.readouterr().out)["node"]
    assert cli.main(["--vault", str(root), "--json", "session", "heartbeat", node2, "--ai", "claude"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["ai"] == "claude"
    assert cli.main(["--vault", str(root), "validate"]) == 0


def test_mcp_unexpected_error_is_reported(monkeypatch):
    """A non-TmError inside a tool comes back as E_INTERNAL with the exception type, not a bare failure."""
    import pytest
    from mcp.server.mcpserver.exceptions import ToolError

    from taskmem import mcp_server

    def boom():
        raise AttributeError("module has no attribute 'X'")
    with pytest.raises(ToolError) as ei:
        mcp_server._run(boom)
    err = json.loads(str(ei.value))["error"]
    assert err["code"] == "E_INTERNAL" and "AttributeError" in err["message"]


# ---- B3: frozen contract, the long-lived task store, the hidden --no-dotpm -----------------------------
FROZEN = Path(__file__).parent / "data" / "contract_a2ac898.json"


def _cli_paths(parser, prefix=()):
    out = []
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            for name, p in sorted(a.choices.items()):
                out.append(" ".join(prefix + (name,)))
                out += _cli_paths(p, prefix + (name,))
    return out


CLI_ADDED = {"migrate dotpm", "export", "export graph",   # additions since a2ac898 (task-store §5.1, TRAM Kit B1)
             "import",                                  # MEMORY IMPORT B1
             "upgrade",                                 # VAULT MIGRATION B1
             "memory health",                           # MEMORY HEALTH
             "task reserve", "task release",            # TASK LOCK
             "hooks", "hooks install", "hooks remove", "hooks status",   # LEASE HOOK
             "wave kind"}                                   # WAVE GROUPS
TOOLS_ADDED = {"task_reserve", "task_release",          # TASK LOCK (contract 1.3)
               "wave_kind"}                             # WAVE GROUPS
ARGS_ADDED: dict[str, set[str]] = {   # tool -> optional params added since a2ac898 (frozen schema + only these)
    "task_update": {"title", "depends_on", "node"},  # TASK EDIT; node: TASK LOCK
    "memory_topology": {"dismiss"},           # QUIET UPKEEP B1
    "memory_get": {"touch"},                  # QUIET UPKEEP B2
    "session_attach": {"force", "ticket"},    # TASK LOCK
    "task_done": {"node"},                    # TASK LOCK (fencing)
    "memory_add": {"node"},
    "memory_update": {"node"},
    "wave_open": {"work_kind"},               # WAVE GROUPS
}


def _without_added(name: str, schema: dict) -> dict:
    """The schema with this tool's ARGS_ADDED params removed; each must be optional (not required)."""
    added = ARGS_ADDED.get(name, set())
    if not added:
        return schema
    assert added <= set(schema.get("properties", {})), (name, added)
    assert not added & set(schema.get("required", [])), (name, "added params must be optional")
    out = dict(schema)
    out["properties"] = {k: v for k, v in schema["properties"].items() if k not in added}
    return out


def test_contract_equals_a2ac898():
    """MCP tool names and every argument schema, and the `tm` subcommand tree, as before the task store
    (generated by running a2ac898's code; tool descriptions may change, names and arguments may not,
    except the optional params listed in ARGS_ADDED).
    The CLI keeps every a2ac898 path and adds only CLI_ADDED."""
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))
    tools = {t.name: t.input_schema for t in asyncio.run(server.list_tools())}
    assert sorted(set(tools) - TOOLS_ADDED) == sorted(frozen["tools"]) and TOOLS_ADDED <= set(tools)
    assert {n: s for n, s in tools.items() if n not in TOOLS_ADDED and _without_added(n, s) != frozen["tools"][n]} == {}
    for n, added in ARGS_ADDED.items():
        assert added <= set(tools[n]["properties"]), f"{n}: ARGS_ADDED names a param the tool lacks"
    paths = _cli_paths(cli.build_parser())
    assert sorted(set(paths) - CLI_ADDED) == sorted(frozen["cli"]) and CLI_ADDED <= set(paths)


SCOPED = "**Deliverable:** x\n\n```tm-scope\ndeliverables: 1\nest_calls: 10\n```\n"


def _task_store_world(root):
    ts = TaskStore(root)
    core = ts.create_project({"title": "Cross core"})
    wave = ts.create_project({"title": "CR-W01 first", "parentId": core["id"]})
    return ts.create_task(wave["id"], {"title": "Shared task", "description": SCOPED})


def _payload(res):
    data = res.structured_content if getattr(res, "structured_content", None) is not None else \
        json.loads(res.content[0].text)
    return data.get("result", data) if isinstance(data, dict) else data


def test_mcp_task_store_sees_writes_of_other_processes(tmp_path, spec, monkeypatch):
    """The server keeps one TaskStore per vault; a write by another process (here `tm task update` in a
    subprocess) is seen on the next call, with no restart."""
    root = build(tmp_path / "v", spec)
    monkeypatch.setenv("TASKMEM_VAULT", str(root))
    task = _task_store_world(root)
    first = _payload(asyncio.run(server.call_tool("task_get", {"task_id": task["id"]})))
    assert first["progress"] == 0 and mcp_server._client() is mcp_server._client()
    code = "import sys; from taskmem.cli import main; sys.exit(main(sys.argv[1:]))"
    argv = ["--vault", str(root), "--json", "task", "update", task["id"], "--progress", "40"]
    out = subprocess.run([sys.executable, "-X", "utf8", "-c", code, *argv], capture_output=True, text=True,
                         encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    again = _payload(asyncio.run(server.call_tool("task_get", {"task_id": task["id"]})))
    assert again["progress"] == 40 and again["updatedAt"] > first["updatedAt"]


def test_cli_uses_the_task_store(tmp_path, spec, capsys):
    root = build(tmp_path / "v", spec)
    task = _task_store_world(root)
    assert cli.main(["--vault", str(root), "--json", "task", "scope", task["id"]]) == 0
    assert json.loads(capsys.readouterr().out)["size"] == "S"


def test_no_dotpm_flag_is_a_hidden_no_op(tmp_path, spec, capsys):
    root = build(tmp_path / "v", spec)
    assert cli.main(["--vault", str(root), "--json", "upkeep", "next", "--no-dotpm"]) == 0
    with_flag = json.loads(capsys.readouterr().out)
    assert cli.main(["--vault", str(root), "--json", "upkeep", "next"]) == 0
    assert json.loads(capsys.readouterr().out) == with_flag
    with pytest.raises(SystemExit):
        cli.main(["upkeep", "next", "--help"])
    assert "--no-dotpm" not in capsys.readouterr().out
