"""OpenAI Codex support: `tm hook --client codex` with synthetic Codex hook payloads (shapes from
codex-rs/hooks/schema/generated/*.command.input.schema.json), and `tm hooks install|remove|status --client
codex` on throwaway hooks.json files (CODEX_HOME is a tmp folder, see conftest: never the real ~/.codex)."""
from __future__ import annotations

import io
import json
from datetime import timedelta

import pytest

from taskmem import cli, hooks
from taskmem import hookinstall_codex as hc
from taskmem.core import links
from taskmem.core.ops import session as ses
from taskmem.core.ops.sweep import _transcript_time
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

SID = "01a24589-4ffc-7c53-ad90-d0d87b5d1df2"   # Codex thread ids are UUIDv7
AGENT = "01a24589-5000-7aaa-8bbb-ccccdddd0001"
ORCA = {"type": "command", "command": ": orca-agent-hook-form=2; /bin/sh ~/.orca/agent-hooks/codex-hook.sh",
        "timeout": 10, "statusMessage": "Reporting status to Orca"}


@pytest.fixture
def repo(tmp_path):
    """A git working dir named r1, so its realm is the fixture's realm r1."""
    d = tmp_path / "src" / "r1"
    (d / ".git").mkdir(parents=True)
    (d / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return d


def _hook(vault, event, payload):
    out = io.StringIO()
    assert hooks.run(event, str(vault), stdin=io.StringIO(json.dumps(payload)), stdout=out, client="codex") == 0
    return json.loads(out.getvalue()) if out.getvalue() else None


def _rollout(tmp_path):
    p = tmp_path / ".codex" / "sessions" / "2026" / "12" / "13" / f"rollout-2026-12-13T10-00-00-{SID}.jsonl"
    p.parent.mkdir(parents=True)
    p.write_text("\n".join(json.dumps(x) for x in (
        {"timestamp": "2026-12-13T10:00:00.000Z", "type": "session_meta", "payload": {"id": SID}},
        {"timestamp": "2026-12-13T10:05:00.000Z", "type": "event_msg", "payload": {"type": "task_started"}},
    )) + "\n", encoding="utf-8")
    return p


def test_codex_hooks_lifecycle(vault, repo, tmp_path):
    store = Store(vault)
    tp = str(_rollout(tmp_path))
    base = {"session_id": SID, "cwd": str(repo), "transcript_path": tp, "model": "gpt-6.1-sol",
            "permission_mode": "default"}
    out = _hook(vault, "session-start", {**base, "hook_event_name": "SessionStart", "source": "startup"})
    ctx = out["hookSpecificOutput"]
    assert ctx["hookEventName"] == "SessionStart"   # Codex requires it, as Claude Code does
    assert "TaskMem session node: ses-codex-gpt-r1-" in ctx["additionalContext"]
    assert "(realm r1; ai gpt; client codex)" in ctx["additionalContext"]
    main = ses.find_by_session_id(store, SID)
    assert (main.meta["ai"], main.meta["client"], main.meta["transcript"]) == ("gpt", "codex", tp)

    # SubagentStart carries the parent's session_id plus agent_id/agent_type
    out = _hook(vault, "subagent-start", {**base, "hook_event_name": "SubagentStart", "turn_id": "t1",
                                          "agent_id": AGENT, "agent_type": "explorer"})
    ctx = out["hookSpecificOutput"]
    assert ctx["hookEventName"] == "SubagentStart" and f"parent: {main.basename}" in ctx["additionalContext"]
    sub = ses.find_by_agent_id(store, AGENT)
    assert sub.basename.startswith("sub-codex-gpt-explorer-") and links.target(sub.meta["parent"]) == main.basename
    assert sub.meta["transcript"] is None            # no Claude-style subagents/ guess for a Codex rollout

    # PreToolUse inside the sub (agent_id) renews only the sub's lease
    assert _hook(vault, "tool-start", {**base, "hook_event_name": "PreToolUse", "turn_id": "t1",
                                       "tool_name": "Bash", "tool_use_id": "c1", "tool_input": {"command": "ls"},
                                       "agent_id": AGENT, "agent_type": "explorer"}) is None

    agent_tp = str(tmp_path / f"rollout-sub-{AGENT}.jsonl")
    assert _hook(vault, "subagent-stop", {**base, "hook_event_name": "SubagentStop", "turn_id": "t1",
                                          "agent_id": AGENT, "agent_type": "explorer", "stop_hook_active": False,
                                          "agent_transcript_path": agent_tp, "last_assistant_message": None}) is None
    m = ses.find_by_agent_id(store, AGENT).meta
    assert m["state"] == "ended" and m["transcript"] == agent_tp

    # Stop prints nothing: Codex accepts an empty stdout on exit 0
    assert _hook(vault, "heartbeat", {**base, "hook_event_name": "Stop", "turn_id": "t1",
                                      "stop_hook_active": False, "last_assistant_message": "done"}) is None
    assert _hook(vault, "session-end", {"session_id": SID, "cwd": str(repo), "transcript_path": tp,
                                        "hook_event_name": "SessionEnd", "reason": "other"}) is None
    assert ses.find_by_session_id(store, SID).meta["state"] == "ended"
    assert validate(vault, include_dotpm=False)["errors"] == []
    assert not (vault / "TaskMem/.tm/hook.log").exists()


def test_codex_null_transcript_and_unknown_model(vault, repo):
    _hook(vault, "session-start", {"session_id": SID, "cwd": str(repo), "transcript_path": None,
                                   "hook_event_name": "SessionStart", "source": "resume", "model": "o4-mini"})
    note = ses.find_by_session_id(Store(vault), SID)
    assert note.meta["ai"] == "gpt" and note.meta["client"] == "codex" and note.meta["transcript"] is None


def test_codex_rollout_time_is_its_newest_entry(tmp_path):
    t = _transcript_time(str(_rollout(tmp_path)))
    assert t is not None and t.isoformat().startswith("2026-12-13T10:05:00")


def test_ai_from_codex_transcript_path():
    assert ses._norm_ai(None, "/home/u/.codex/sessions/2026/12/13/rollout-x.jsonl") == "gpt"
    assert ses._norm_ai("codex") == "gpt" and ses._norm_ai("openai") == "gpt"


def test_codex_session_end_uses_a_short_lock(vault, monkeypatch):
    seen = {}
    real = hooks.Store

    def spy(v, lock_timeout=None, **kw):
        seen["t"] = lock_timeout
        return real(v, lock_timeout=lock_timeout, **kw)

    monkeypatch.setattr(hooks, "Store", spy)
    hooks.handle("session-end", {"session_id": SID}, vault, client="codex")
    assert seen["t"] == hooks.CODEX_END_LOCK_TIMEOUT_S < 3
    hooks.handle("session-end", {"session_id": SID}, vault, client="claude")
    assert seen["t"] == hooks.HOOK_LOCK_TIMEOUT_S


def test_codex_settings_snippet_posix_and_windows():
    snip = hooks.settings_snippet("/v/My Vault", "/opt/tm", client="codex", windows=False)["hooks"]
    assert set(snip) == set(hooks.CODEX_EVENTS)
    h = snip["SessionEnd"][0]["hooks"][0]
    assert h == {"type": "command", "command": 'TASKMEM_VAULT="/v/My Vault" /opt/tm hook --client codex session-end',
                 "timeout": 3, "statusMessage": "TaskMem"}
    assert "matcher" not in snip["PreToolUse"][0]      # no matcher = every tool
    win = hooks.settings_snippet("C:\\Users\\u\\Vault", "C:\\tm\\tm.exe", client="codex", windows=True)["hooks"]
    w = win["Stop"][0]["hooks"][0]
    assert w["commandWindows"] == ('set "TASKMEM_VAULT=C:\\Users\\u\\Vault" && "C:\\tm\\tm.exe" '
                                   "hook --client codex heartbeat")


def test_tm_hook_fast_path_accepts_codex(monkeypatch):
    calls = []
    monkeypatch.setattr(hooks, "run", lambda ev, v, client="claude": calls.append((ev, client)) or 0)
    assert cli.main(["hook", "--client", "codex", "tool-start"]) == 0
    assert calls == [("tool-start", "codex")]


# ---- installer --------------------------------------------------------------------------------------
def _file(tmp_path, data=None, text=None):
    p = tmp_path / "codex-home" / "hooks.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text if text is not None else json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return p


def _orca():
    return {"hooks": {"SessionStart": [{"hooks": [dict(ORCA)]}], "Stop": [{"hooks": [dict(ORCA)]}],
                      "Interrupt": [{"hooks": [dict(ORCA, timeout=3)]}]}}


def test_install_keeps_orca_backs_up_and_is_idempotent(tmp_path):
    from datetime import datetime, timezone
    now = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
    p = _file(tmp_path, _orca())
    before = p.read_text(encoding="utf-8")
    res = hc.apply(p, "install", "/v/My Vault", "/opt/tm", windows=False, now=now)
    assert res["changed"] and res["backup"].endswith("hooks.json.bak-20261213-090000")
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["hooks"]["SessionStart"][0] == {"hooks": [ORCA]}
    assert data["hooks"]["Interrupt"] == _orca()["hooks"]["Interrupt"]
    assert data["hooks"]["SessionStart"][1]["hooks"][0]["command"].endswith("hook --client codex session-start")
    st = hc.status(p)
    assert st["hooks"] is True and st["missing"] == [] and st["mcp"] is False
    again = hc.apply(p, "install", "/v/My Vault", "/opt/tm", windows=False, now=now + timedelta(seconds=1))
    assert not again["changed"] and again["diff"] == "" and again["backup"] is None
    assert hc.apply(p, "remove", now=now + timedelta(seconds=2))["changed"]
    assert p.read_text(encoding="utf-8") == before
    assert not hc.apply(p, "remove")["changed"] and hc.status(p)["hooks"] is False


def test_install_replaces_an_outdated_command_and_dry_run_writes_nothing(tmp_path):
    p = _file(tmp_path, {})
    hc.apply(p, "install", "/old", "/old/tm", windows=False)
    text = p.read_text(encoding="utf-8")
    dry = hc.apply(p, "install", "/new", "/new/tm", windows=False, dry_run=True)
    assert dry["changed"] and "/new/tm hook --client codex" in dry["diff"] and p.read_text(encoding="utf-8") == text
    hc.apply(p, "install", "/new", "/new/tm", windows=False)
    found = hc.find(json.loads(p.read_text(encoding="utf-8")))
    assert all(len(c) == 1 and c[0].startswith('TASKMEM_VAULT="/new" /new/tm') for c in found.values())
    assert set(found) == set(hooks.CODEX_EVENTS)


def test_missing_file_bad_json_and_mcp_status(tmp_path):
    home = tmp_path / "codex-home"
    p = home / "hooks.json"
    assert hc.default_hooks() == p                    # follows CODEX_HOME
    assert hc.status(p)["exists"] is False and hc.status(p)["mcp"] is False
    hc.apply(p, "install", "/v", "/tm", windows=False)
    assert hc.status(p)["hooks"] is True
    (home / "config.toml").write_text('model = "x"\n[mcp_servers.taskmem]\ncommand = "/tm-mcp"\n', encoding="utf-8")
    assert hc.status(p)["mcp"] is True
    (home / "config.toml").write_text("not = [toml", encoding="utf-8")
    assert hc.status(p)["mcp"] is None
    bad = _file(tmp_path, text="{oops")
    try:
        hc.apply(bad, "install", "/v", "/tm")
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", "") == "E_SCHEMA"
    else:
        raise AssertionError("bad JSON accepted")
    assert bad.read_text(encoding="utf-8") == "{oops"


def test_cli_install_status_remove_codex(tmp_path, capsys, vault):
    p = _file(tmp_path, _orca())
    assert cli.main(["--vault", str(vault), "hooks", "install", "--client", "codex", "--settings", str(p),
                     "--tm-bin", "/x/tm", "--dry-run"]) == 0
    assert "dry run, nothing written" in capsys.readouterr().out and hc.status(p)["hooks"] is False
    assert cli.main(["--vault", str(vault), "hooks", "install", "--client", "codex", "--settings", str(p),
                     "--tm-bin", "/x/tm"]) == 0
    out = capsys.readouterr().out
    assert "added TaskMem's Codex hooks; backup" in out and "/hooks" in out
    cmd = hc.find(json.loads(p.read_text(encoding="utf-8")))["SessionStart"][0]
    assert cmd == f"TASKMEM_VAULT={json.dumps(str(vault.resolve()))} /x/tm hook --client codex session-start"
    assert cli.main(["--json", "hooks", "status", "--client", "codex", "--settings", str(p)]) == 0
    assert json.loads(capsys.readouterr().out)["hooks"] is True
    assert cli.main(["hooks", "status", "--client", "codex", "--settings", str(p)]) == 0
    assert "TaskMem Codex hooks on" in capsys.readouterr().out
    assert cli.main(["hooks", "remove", "--client", "codex", "--settings", str(p)]) == 0
    assert hc.status(p)["hooks"] is False
    proj = tmp_path / "proj"
    assert cli.main(["--vault", str(vault), "hooks", "install", "--client", "codex", "--project", str(proj),
                     "--tm-bin", "/x/tm"]) == 0
    assert hc.status(proj / ".codex" / "hooks.json")["hooks"] is True


def test_hooks_config_prints_the_codex_block(capsys, vault):
    assert cli.main(["--vault", str(vault), "hooks-config", "--client", "codex", "--tm-bin", "/x/tm"]) == 0
    block = json.loads(capsys.readouterr().out)
    assert set(block["hooks"]) == set(hooks.CODEX_EVENTS)
