"""AGENT SETUP: the per-agent setup check (`tm doctor --agents`, `producer.agents`) on fake homes with synthetic
configs, and the Codex trust hash port. Never reads the real ~/.claude, ~/.codex or ~/.gemini."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from importlib import resources

from agenthome import ORCA, by_id, make_home, trust_toml, write_json
from jsonschema import Draft202012Validator

from taskmem import agent_check as ac
from taskmem import cli, codex_trust
from taskmem.core.ops.graph_export import export_graph

TM_CMD = "TASKMEM_VAULT=/v /x/tm hook --client codex session-start"


# ---- Codex trust hash ---------------------------------------------------------------------------------
def test_trust_hash_matches_the_documented_algorithm():
    """Golden value from the rule written out by hand: sha256 of the compact sorted JSON identity."""
    h = {"type": "command", "command": TM_CMD, "timeout": 10, "statusMessage": "TaskMem"}
    ident = ('{"event_name":"session_start","hooks":[{"async":false,"command":"' + TM_CMD
             + '","statusMessage":"TaskMem","timeout":10,"type":"command"}]}')
    want = "sha256:" + hashlib.sha256(ident.encode()).hexdigest()
    assert codex_trust.hook_hash("SessionStart", {"hooks": [h]}, h) == want
    # Stop drops the matcher; SessionEnd clamps the timeout to 1..3 (default 1); 2500 context limit is dropped
    stop = {"type": "command", "command": "x"}
    assert codex_trust.hook_hash("Stop", {"matcher": "*"}, stop) == codex_trust.hook_hash("Stop", {}, stop)
    end = ('{"event_name":"session_end","hooks":[{"async":false,"command":"x","timeout":3,"type":"command"}]}')
    assert codex_trust.hook_hash("SessionEnd", {}, {"command": "x", "timeout": 9, "additionalContextLimit": 2500}) \
        == "sha256:" + hashlib.sha256(end.encode()).hexdigest()
    pre = '{"event_name":"pre_tool_use","hooks":[{"async":false,"command":"w","timeout":600,"type":"command"}],' \
          '"matcher":"*"}'
    assert codex_trust.hook_hash("PreToolUse", {"matcher": "*"}, {"command": "x", "commandWindows": "w"}, True) \
        == "sha256:" + hashlib.sha256(pre.encode()).hexdigest()


def _trust(tmp_path, doc, toml_text):
    import tomllib
    hooks_path = tmp_path / "hooks.json"
    handlers = codex_trust.handlers(hooks_path, doc, tomllib.loads(toml_text))
    return codex_trust.summarize(handlers, lambda x: "--client codex" in x["command"])


def test_trust_statuses_and_drift_guard(tmp_path):
    ours = {"type": "command", "command": TM_CMD, "timeout": 10}
    doc = {"hooks": {"SessionStart": [ORCA, {"hooks": [ours]}]}}
    path = tmp_path / "hooks.json"
    good = trust_toml(path, doc, None)
    assert _trust(tmp_path, doc, good)["status"] == "ok"
    untrusted = trust_toml(path, doc, None, skip={f"{path}:session_start:1:0"})
    assert (_trust(tmp_path, doc, untrusted)["status"], _trust(tmp_path, doc, untrusted)["detail"]) == \
        ("missing", "untrusted")
    changed = {"hooks": {"SessionStart": [ORCA, {"hooks": [{**ours, "command": TM_CMD + " "}]}]}}
    assert _trust(tmp_path, changed, good)["detail"] == "modified"          # Orca still matches: ours changed
    drift = good.replace('trusted_hash = "sha256:', 'trusted_hash = "sha256:0')
    assert _trust(tmp_path, doc, drift) == {"status": "unknown", "detail": "hash_rules_changed",
                                            "counts": {"trusted": 0, "modified": 1, "untrusted": 0, "disabled": 0}}
    key = json.dumps(f"{path}:session_start:1:0")                       # TOML-escaped, as trust_toml writes it
    disabled = good.replace(f"[hooks.state.{key}]", f"[hooks.state.{key}]\nenabled = false")
    assert _trust(tmp_path, doc, disabled)["detail"] == "disabled"


# ---- the check on a fake home -------------------------------------------------------------------------
def test_healthy_home_is_ready_for_every_client(tmp_path, vault):
    host, _ = make_home(tmp_path, vault)
    agents = ac.check_agents(vault, host)
    assert [a["client"] for a in agents] == ["claude-code", "codex", "antigravity"]
    for a in agents:
        assert ac.steps_left(a) == 0, a
        assert a["detected"] == ["cli", "config"] and a["last_seen"] is None
    assert by_id(agents[1])["hook_trust"] == ("ok", None, None)
    assert by_id(agents[0])["hook_trust"][0] == "n/a" and by_id(agents[2])["tool_lease"][0] == "n/a"


def test_nothing_detected_on_an_empty_home(tmp_path, vault):
    host = ac.host_for(vault, home=tmp_path / "empty", env={}, which=lambda n: None)
    assert ac.check_agents(vault, host) == []


def test_broken_setups_get_statuses_details_and_fix_ids(tmp_path, vault):
    host, tm = make_home(tmp_path, vault)
    (tm.parent / "taskmem-mcp").unlink()                                          # every MCP command gone
    tm.unlink()                                                                   # every hook's tm gone
    agents = {a["client"]: by_id(a) for a in ac.check_agents(vault, host)}
    assert agents["claude-code"]["mcp"] == ("outdated", "cmd_missing", "claude.mcp")
    assert agents["claude-code"]["hooks"] == ("outdated", "tm_missing", "claude.hooks")
    assert agents["claude-code"]["tool_lease"] == ("outdated", "tm_missing", "claude.tool_lease")
    assert agents["codex"]["hooks"] == ("outdated", "tm_missing", "codex.hooks")
    assert agents["antigravity"]["hooks"] == ("outdated", "tm_missing", "agy.hooks")


def test_other_vault_partial_disabled_untrusted_and_missing_skill(tmp_path, vault):
    host, tm = make_home(tmp_path, vault)
    home = host.home
    other = tmp_path / "other-vault"
    other.mkdir()
    s = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    del s["hooks"]["SubagentStop"]
    write_json(home / ".claude" / "settings.json", s)
    mcp = json.loads((home / ".gemini/config/mcp_config.json").read_text(encoding="utf-8"))
    mcp["mcpServers"]["taskmem"]["disabled"] = True
    write_json(home / ".gemini/config/mcp_config.json", mcp)
    cj = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    cj["mcpServers"]["taskmem"]["env"]["TASKMEM_VAULT"] = str(other)
    write_json(home / ".claude.json", cj)
    (home / ".codex" / "config.toml").write_text("[mcp_servers.taskmem]\ncommand = 'taskmem-mcp'\n", encoding="utf-8")
    for link in (home / ".claude" / "skills" / "taskmem", home / ".gemini/config/skills.json"):
        link.unlink() if link.is_symlink() or link.is_file() else shutil.rmtree(link)
    host.which = lambda n: f"/fake/bin/{n}"
    agents = {a["client"]: by_id(a) for a in ac.check_agents(vault, host)}
    assert agents["claude-code"]["hooks"] == ("outdated", "partial", "claude.hooks")
    assert agents["claude-code"]["mcp"] == ("outdated", "other_vault", "claude.mcp")
    assert agents["claude-code"]["skill"] == ("missing", None, "claude.skill")
    assert agents["antigravity"]["mcp"] == ("missing", "disabled", "agy.mcp")
    assert agents["antigravity"]["skill"] == ("missing", None, "agy.skill")
    assert agents["codex"]["mcp"] == ("ok", None, None)
    assert agents["codex"]["hook_trust"] == ("missing", "untrusted", "codex.trust")


def test_routed_hooks_follow_route_json(tmp_path, vault):
    host, _ = make_home(tmp_path, vault)
    routed = {"hooks": {n: [{"hooks": [{"type": "command", "command": f"/py -P -m taskmem.route hook {ev}"}]}]
                        for n, ev in (("SessionStart", "session-start"), ("SubagentStart", "subagent-start"),
                                      ("SubagentStop", "subagent-stop"), ("Stop", "heartbeat"),
                                      ("SessionEnd", "session-end"))}}
    write_json(host.claude_dir / "settings.json", routed)
    write_json(host.route_json, {"mode": "local", "local": {"vault": str(vault)}})
    claude = by_id(ac.check_agents(vault, host)[0])
    assert claude["hooks"] == ("ok", "routed", None) and claude["tool_lease"] == ("missing", None, "claude.tool_lease")
    write_json(host.route_json, {"mode": "remote", "remote": {"host": "h"}})
    assert by_id(ac.check_agents(vault, host)[0])["hooks"] == ("ok", "remote", None)


def test_unreadable_config_is_unknown_not_missing(tmp_path, vault):
    host, _ = make_home(tmp_path, vault)
    (host.codex_home / "config.toml").write_text("not = [toml", encoding="utf-8")
    (host.claude_dir / "settings.json").write_text("{half", encoding="utf-8")
    agents = {a["client"]: by_id(a) for a in ac.check_agents(vault, host)}
    assert {s for s, _, _ in agents["codex"].values()} == {"unknown"}
    assert agents["claude-code"]["hooks"] == ("unknown", None, None)


def test_detection_from_hook_log_and_session_nodes(tmp_path, vault):
    host = ac.host_for(vault, home=tmp_path / "empty", env={}, which=lambda n: None, name="host-a")
    log = vault / "TaskMem" / ".tm" / "hooks.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"ts": "2026-12-01T10:00:00Z", "event": "session-start", "node": "ses-codex-gpt-abc"},   # old row
            {"ts": "2026-12-02T10:00:00Z", "event": "heartbeat", "client": "codex", "host": "host-a"},
            {"ts": "2026-12-03T10:00:00Z", "event": "heartbeat", "client": "codex", "host": "host-b"},
            {"ts": "2026-12-04T10:00:00Z", "event": "heartbeat"}]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
    agents = ac.check_agents(vault, host)
    assert [(a["client"], a["detected"], a["last_seen"]) for a in agents] == \
        [("codex", ["hooks_seen"], "2026-12-02T10:00:00Z")]
    assert {c["status"] for c in agents[0]["checks"]} <= {"missing", "unknown"}


def test_hook_rows_carry_client_and_host(vault, monkeypatch):
    from taskmem import hooks
    monkeypatch.setenv("TASKMEM_HOST", "host-z")
    hooks.handle("session-start", {"session_id": "11111111-2222-3333-4444-555555555555", "cwd": "/x"},
                 vault.resolve(), client="codex")
    rows = [json.loads(x) for x in (vault / "TaskMem/.tm/hooks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["client"] == "codex" and rows[-1]["host"] == "host-z"
    assert ac.last_seen(ac.log_rows(vault), "host-z") == {"codex": rows[-1]["ts"]}


# ---- export -------------------------------------------------------------------------------------------
def test_export_agents_are_public_schema_valid_and_path_free(tmp_path, vault, monkeypatch):
    host, tm = make_home(tmp_path, vault)
    (host.codex_home / "config.toml").write_text(
        (host.codex_home / "config.toml").read_text(encoding="utf-8") + 'api_key = "sk-SECRET-123"\n', encoding="utf-8")
    tm.unlink()
    monkeypatch.setenv("TASKMEM_AGENT_HOME", str(host.home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(host.claude_dir))      # moves .claude.json there too
    shutil.copy(host.home / ".claude.json", host.claude_dir / ".claude.json")
    monkeypatch.setenv("CODEX_HOME", str(host.codex_home))
    monkeypatch.setattr(ac.shutil, "which", host.which)
    doc = export_graph(vault)
    agents = doc["producer"]["agents"]
    assert doc["contract"] == "tram.graph/1.4" and doc["producer"]["os"] in ("linux", "darwin", "windows")
    assert [a["client"] for a in agents] == ["claude-code", "codex", "antigravity"]
    text = json.dumps(agents).replace('"n/a"', "")   # the one status value with a slash
    for bad in ("/", "\\\\", "sha256", "TASKMEM_VAULT", "SECRET", "TOKEN", str(host.home), str(vault), "tm bin"):
        assert bad not in text, bad
    schema = json.loads(resources.files("taskmem.schema").joinpath("graph/v1/graph.schema.json")
                        .read_text(encoding="utf-8"))
    assert [e.message for e in Draft202012Validator(schema).iter_errors(doc)] == []
    assert "agents" not in export_graph(vault, agents=False)["producer"]


def test_public_drops_unknown_values():
    raw = [{"client": "claude-code", "detected": ["cli", "x"], "last_seen": "/etc/passwd",
            "checks": [{"id": "mcp", "status": "ok", "detail": "/home/x", "fix": "rm -rf"},
                       {"id": "evil", "status": "ok"}, {"id": "hooks", "status": "weird"}]},
           {"client": "other", "detected": ["cli"], "checks": []}]
    assert ac.public(raw) == [{"client": "claude-code", "detected": ["cli"], "last_seen": None,
                               "checks": [{"id": "mcp", "status": "ok"}]}]


def test_check_is_fast_on_a_synthetic_home(tmp_path, vault):
    host, _ = make_home(tmp_path, vault)
    ac.check_agents(vault, host)                   # warm (tomllib import)
    t0 = time.perf_counter()
    for _ in range(5):
        ac.check_agents(vault, host)
    assert (time.perf_counter() - t0) / 5 < 0.25   # ~5 ms here; generous for CI runners


# ---- tm doctor --agents -------------------------------------------------------------------------------
def test_doctor_agents_text_json_fix_hint_and_strict(tmp_path, vault, capsys, monkeypatch):
    host, tm = make_home(tmp_path, vault)
    (host.codex_home / "hooks.json").write_text(json.dumps({"hooks": {}}), encoding="utf-8")
    monkeypatch.setenv("TASKMEM_AGENT_HOME", str(host.home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(host.claude_dir))      # moves .claude.json there too
    shutil.copy(host.home / ".claude.json", host.claude_dir / ".claude.json")
    monkeypatch.setenv("CODEX_HOME", str(host.codex_home))
    monkeypatch.setattr(ac.shutil, "which", host.which)
    base = ["--vault", str(vault), "doctor"]
    assert cli.main(base + ["--agents"]) == 0
    out = capsys.readouterr().out
    assert "Claude Code — ready" in out and "Codex — 2 steps left" in out and "Antigravity — ready" in out
    assert f"--vault {vault}" in out.replace("'", "") and "hooks install --client codex --no-skill" in out
    assert cli.main(base + ["--agents", "--strict"]) == 1
    capsys.readouterr()
    assert cli.main(["--json"] + base + ["--agents"]) == 0
    res = json.loads(capsys.readouterr().out)
    codex = next(a for a in res["agents"] if a["client"] == "codex")
    assert codex["steps_left"] == 2 and codex["checks"][1]["fix_command"]["kind"] == "cmd"
    assert cli.main(base + ["--fix-hint", "codex.trust"]) == 0
    assert "/hooks" in capsys.readouterr().out
    assert cli.main(base + ["--fix-hint", "claude.mcp"]) == 0
    assert capsys.readouterr().out.startswith("claude mcp add --scope user taskmem --env")
    assert cli.main(base + ["--fix-hint", "nope"]) == 2
