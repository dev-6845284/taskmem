"""`tm hooks install|remove|status --client claude`: TaskMem's Claude Code session hooks, on throwaway settings
files that also hold Orca-style hooks and the tool-lease hook (never the real ~/.claude)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from taskmem import cli
from taskmem import hookinstall as hi
from taskmem import hookinstall_claude as hcl

T0 = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
ORCA = {"hooks": [{"type": "command", "command": 'if [ -f "$HOME/.orca/agent-hooks/claude-hook.sh" ]; then '
                   '"$HOME/.orca/agent-hooks/claude-hook.sh" session-start; fi', "timeout": 10}]}
ORCA_ANY = {"matcher": "*", "hooks": [{"type": "command", "command": "orca-hook pre-tool", "timeout": 30}]}
LEASE = {"matcher": "*", "hooks": [{"type": "command", "command": 'TASKMEM_VAULT="/v/My Vault" /opt/tm/bin/tm hook '
                                    "tool-start", "timeout": 5}]}
VAULT, TM = "/v/My Vault", "/opt/tm 2/bin/tm"


def _file(tmp_path, data, indent=2):
    p = tmp_path / "cfg" / "settings.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


def _base():
    return {"model": "x", "hooks": {"SessionStart": [ORCA], "Stop": [ORCA], "UserPromptSubmit": [ORCA],
                                    "PreToolUse": [ORCA_ANY, LEASE]}, "permissions": {"allow": ["Bash(ls)"]},
            "z": "ünïcode"}


def test_install_then_remove_is_byte_identical_and_keeps_orca_and_tool_lease(tmp_path):
    p = _file(tmp_path, _base())
    before = p.read_bytes()
    res = hcl.apply(p, "install", VAULT, TM, now=T0)
    assert res["changed"] and res["backup"].endswith("settings.json.bak-20261213-090000")
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["hooks"]["SessionStart"][0] == ORCA and data["hooks"]["PreToolUse"] == [ORCA_ANY, LEASE]
    assert data["hooks"]["SessionStart"][1]["hooks"][0]["command"] == \
        'TASKMEM_VAULT="/v/My Vault" "/opt/tm 2/bin/tm" hook session-start'
    assert data["hooks"]["SessionEnd"] == [{"hooks": [{"type": "command", "timeout": 5,
                                                       "command": 'TASKMEM_VAULT="/v/My Vault" "/opt/tm 2/bin/tm" '
                                                                  "hook session-end"}]}]
    assert hcl.status(p)["hooks"] is True and hi.status(p)["tool_lease"] is True
    again = hcl.apply(p, "install", VAULT, TM, now=T0 + timedelta(seconds=1))
    assert not again["changed"] and again["backup"] is None
    assert hcl.apply(p, "remove", now=T0 + timedelta(seconds=2))["changed"]
    assert p.read_bytes() == before
    assert not hcl.apply(p, "remove")["changed"]


def test_existing_entries_are_replaced_in_place_not_duplicated(tmp_path):
    old = 'TASKMEM_VAULT="/old vault" /old/venv/bin/tm hook heartbeat'
    data = _base()
    data["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": old, "timeout": 7}, ORCA["hooks"][0]]},
                             {"hooks": [{"type": "command", "command": "/other/tm hook heartbeat"}]}]
    p = _file(tmp_path, data)
    hcl.apply(p, "install", VAULT, TM, now=T0)
    stop = json.loads(p.read_text(encoding="utf-8"))["hooks"]["Stop"]
    assert len(stop) == 1 and stop[0]["hooks"][1] == ORCA["hooks"][0]          # duplicate group dropped
    assert stop[0]["hooks"][0] == {"type": "command", "timeout": 7,
                                   "command": 'TASKMEM_VAULT="/v/My Vault" "/opt/tm 2/bin/tm" hook heartbeat'}


def test_tm_route_entries_are_left_alone(tmp_path):
    routed = {"hooks": [{"type": "command", "command": "C:/py/python.exe -P -m taskmem.route hook session-start",
                         "timeout": 10}]}
    data = _base()
    data["hooks"]["SessionStart"] = [routed, ORCA]
    p = _file(tmp_path, data)
    hcl.apply(p, "install", VAULT, TM, now=T0)
    start = json.loads(p.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    assert start == [routed, ORCA]
    hcl.apply(p, "remove", now=T0 + timedelta(seconds=1))
    assert json.loads(p.read_text(encoding="utf-8"))["hooks"]["SessionStart"] == [ORCA]


def test_foreign_and_other_client_commands_are_not_ours():
    for cmd in (ORCA["hooks"][0]["command"], "mytm hook session-start", "tm hook --client codex session-start",
                "tm hook --client antigravity heartbeat", "tm hook tool-start", "echo hook heartbeat"):
        assert hcl.ours({"command": cmd}) is None, cmd
    for cmd in ("tm hook session-start", '"C:\\tm dir\\tm.exe" hook heartbeat',
                "/x/tm hook --client claude session-end", "py -P -m taskmem.route hook subagent-stop"):
        assert hcl.ours({"command": cmd}), cmd


def test_cli_install_dry_run_status_remove_and_no_hooks(tmp_path, capsys, vault):
    p = _file(tmp_path, _base())
    before = p.read_bytes()
    base = ["--vault", str(vault), "hooks"]
    assert cli.main(base + ["install", "--settings", str(p), "--tm-bin", "/x/tm", "--dry-run", "--no-skill"]) == 0
    assert "hook session-start" in capsys.readouterr().out and p.read_bytes() == before
    assert cli.main(base + ["install", "--settings", str(p), "--tm-bin", "/x/tm"]) == 0
    out = capsys.readouterr().out
    assert "added TaskMem's Claude Code session hooks" in out and "skill taskmem" in out
    assert cli.main(["--json"] + base + ["status", "--settings", str(p)]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["session_hooks"]["hooks"] is True and st["tool_lease"] is True
    assert cli.main(base + ["remove", "--settings", str(p), "--no-hooks"]) == 0          # skills only
    assert hcl.status(p)["hooks"] is True
    assert cli.main(base + ["remove", "--settings", str(p)]) == 0
    assert p.read_bytes() == before
    assert cli.main(base + ["install", "--tool-lease", "--settings", str(p), "--no-skill"]) == 0   # lease only
    assert hcl.status(p)["hooks"] is False and hi.status(p)["tool_lease"] is True
