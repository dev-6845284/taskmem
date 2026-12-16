"""`tm hooks install|remove|status --tool-lease` on throwaway settings files (never the real ~/.claude), the
cheap PreToolUse renewal, the `tm hook` fast path and the export's `producer.tool_lease_hook`."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from taskmem import cli, hooks
from taskmem import hookinstall as hi
from taskmem.core.clock import iso_z
from taskmem.core.ops import claim as cl
from taskmem.core.ops import session as ses
from taskmem.core.ops.graph_export import export_graph
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore

T0 = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
SID = "11111111-2222-4333-8444-555555555555"
OTHER = {"matcher": "*", "hooks": [{"type": "command", "command": "other-tool pre", "timeout": 3}]}
SESSION_CMD = 'TASKMEM_VAULT="/v/My Vault" /opt/tm/bin/tm hook session-start'


def _settings(tmp_path, data=None, text=None):
    p = tmp_path / "cfg" / "settings.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text if text is not None else json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return p


def _base():
    return {"model": "x", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": SESSION_CMD}]}],
                                    "PreToolUse": [OTHER]}, "z-last": "ünïcode"}


def test_install_adds_only_taskmem_entry_backs_up_and_is_idempotent(tmp_path):
    p = _settings(tmp_path, _base())
    before = p.read_text(encoding="utf-8")
    res = hi.apply(p, "install", now=T0)
    assert res["changed"] and res["backup"].endswith("settings.json.bak-20261213-090000")
    assert (tmp_path / "cfg" / "settings.json.bak-20261213-090000").read_text(encoding="utf-8") == before
    data = json.loads(p.read_text(encoding="utf-8"))
    pre = data["hooks"]["PreToolUse"]
    assert pre[0] == OTHER and list(data) == ["model", "hooks", "z-last"] and data["z-last"] == "ünïcode"
    assert pre[1]["hooks"][0]["command"] == 'TASKMEM_VAULT="/v/My Vault" /opt/tm/bin/tm hook tool-start'
    assert hi.status(p)["tool_lease"] is True
    again = hi.apply(p, "install", now=T0 + timedelta(seconds=1))
    assert not again["changed"] and again["backup"] is None and again["diff"] == ""
    assert len(list((tmp_path / "cfg").glob("*.bak-*"))) == 1


def test_remove_restores_the_original_and_touches_nothing_else(tmp_path):
    p = _settings(tmp_path, _base())
    before = p.read_text(encoding="utf-8")
    hi.apply(p, "install", now=T0)
    res = hi.apply(p, "remove", now=T0 + timedelta(seconds=5))
    assert res["changed"] and p.read_text(encoding="utf-8") == before
    assert not hi.apply(p, "remove")["changed"] and hi.status(p)["tool_lease"] is False


def test_remove_drops_keys_it_emptied_and_keeps_shared_groups(tmp_path):
    lone = hi.apply(_settings(tmp_path, {}), "install", "tm hook tool-start")
    p = tmp_path / "cfg" / "settings.json"
    assert lone["changed"] and hi.apply(p, "remove")["changed"]
    assert json.loads(p.read_text(encoding="utf-8")) == {}
    shared = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": "tm hook tool-start"}, {"type": "command", "command": "keep me"}]}]}}
    hi.apply(_settings(tmp_path, shared), "remove")
    assert json.loads(p.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"] == [
        {"type": "command", "command": "keep me"}]


def test_install_updates_an_outdated_command_in_place(tmp_path):
    old = {"hooks": {"PreToolUse": [OTHER, {"matcher": "*", "hooks": [
        {"type": "command", "command": "TASKMEM_VAULT=/old /old/tm hook tool-start", "timeout": 9}]}]}}
    p = _settings(tmp_path, old)
    hi.apply(p, "install", "TASKMEM_VAULT=/new /new/tm hook tool-start")
    pre = json.loads(p.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert len(pre) == 2 and pre[1]["hooks"] == [
        {"type": "command", "command": "TASKMEM_VAULT=/new /new/tm hook tool-start", "timeout": 9}]


def test_dry_run_shows_the_diff_and_writes_nothing(tmp_path):
    p = _settings(tmp_path, _base())
    before = p.read_text(encoding="utf-8")
    res = hi.apply(p, "install", dry_run=True)
    assert res["changed"] and "+" in res["diff"] and "hook tool-start" in res["diff"]
    assert p.read_text(encoding="utf-8") == before and not list(p.parent.glob("*.bak-*"))


def test_missing_file_is_created_and_bad_json_refused(tmp_path):
    p = tmp_path / "new" / ".claude" / "settings.json"
    res = hi.apply(p, "install", "tm hook tool-start")
    assert res["backup"] is None and hi.status(p)["tool_lease"] is True
    bad = _settings(tmp_path, text="{not json")
    try:
        hi.apply(bad, "install", "tm hook tool-start")
        raise AssertionError("expected E_SCHEMA")
    except hi.TmError as exc:
        assert exc.code == "E_SCHEMA"
    assert bad.read_text(encoding="utf-8") == "{not json" and hi.status(bad)["tool_lease"] is None


def test_crlf_tabs_and_windows_paths(tmp_path):
    p = _settings(tmp_path, text='{\r\n\t"a": 1\r\n}\r\n')
    hi.apply(p, "install", hi.hook_command("C:\\Users\\Ann Lee\\Vault", "C:\\Program Files\\tm\\tm.exe"))
    raw = p.read_bytes().decode("utf-8")
    assert "\r\n\t\"a\": 1" in raw and "\n" not in raw.replace("\r\n", "")
    cmd = hi.find_tool_lease(json.loads(raw))[0]
    assert cmd == 'TASKMEM_VAULT="C:\\\\Users\\\\Ann Lee\\\\Vault" "C:/Program Files/tm/tm.exe" hook tool-start'


def test_symlinked_settings_are_written_through_the_link(tmp_path):
    real = _settings(tmp_path, {"a": 1})
    link = tmp_path / "link.json"
    link.symlink_to(real)
    hi.apply(link, "install", "tm hook tool-start")
    assert link.is_symlink() and hi.status(real)["tool_lease"] is True


def test_cli_install_remove_status_with_settings_and_project(tmp_path, capsys, vault):
    p = _settings(tmp_path, _base())
    assert cli.main(["hooks", "install", "--tool-lease", "--settings", str(p), "--dry-run"]) == 0
    assert "hook tool-start" in capsys.readouterr().out and hi.status(p)["tool_lease"] is False
    assert cli.main(["hooks", "install", "--tool-lease", "--settings", str(p)]) == 0
    assert "added the tool-lease hook; backup" in capsys.readouterr().out
    assert cli.main(["--json", "hooks", "status", "--settings", str(p)]) == 0
    assert json.loads(capsys.readouterr().out)["tool_lease"] is True
    assert cli.main(["hooks", "remove", "--tool-lease", "--settings", str(p)]) == 0
    assert cli.main(["hooks", "install", "--no-skill", "--settings", str(p)]) == 2   # nothing to do
    proj = tmp_path / "proj"
    assert cli.main(["--vault", str(vault), "hooks", "install", "--tool-lease", "--project", str(proj),
                     "--tm-bin", "/x/tm"]) == 0
    cmd = hi.find_tool_lease(json.loads((proj / ".claude" / "settings.json").read_text(encoding="utf-8")))[0]
    assert cmd == f"TASKMEM_VAULT={json.dumps(str(vault.resolve()))} /x/tm hook tool-start"


def test_default_settings_follow_claude_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    assert hi.default_settings() == tmp_path / "cc" / "settings.json"
    assert hi.default_settings(str(tmp_path)) == tmp_path / ".claude" / "settings.json"


def test_export_reports_the_tool_lease_hook_read_only(tmp_path, vault, monkeypatch):
    cfg = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    assert export_graph(vault)["producer"]["tool_lease_hook"] is False
    hi.apply(cfg / "settings.json", "install", "tm hook tool-start")
    snapshot = (cfg / "settings.json").read_bytes()
    assert export_graph(vault)["producer"]["tool_lease_hook"] is True
    assert (cfg / "settings.json").read_bytes() == snapshot


# ---- the cheaper hook ----------------------------------------------------------------------------------
def _holder(vault):
    store = Store(vault)
    ts = TaskStore(store)
    core = ts.create_project({"title": "Hook core"})
    wave = ts.create_project({"title": "HK-W01 first", "parentId": core["id"]})
    task = ts.create_task(wave["id"], {"title": "Hook task", "description": "x"})["id"]
    node = ses.session_start(store, SID, host="host-a", now=T0)["node"]
    ses.session_attach(store, node, task, now=T0)
    return store, node


def test_tool_hook_skips_while_the_lease_ends_far_ahead(vault):
    store, node = _holder(vault)
    hooks.handle("tool-start", {"session_id": SID}, vault, now=T0)
    assert ses.find_node(store, node).meta["lease_until"] == iso_z(T0 + timedelta(minutes=cl.LEASE_TOOL_MIN))
    rev = ses.find_node(store, node).meta["rev"]
    t1 = T0 + timedelta(minutes=cl.LEASE_TOOL_MIN - cl.TOOL_SKIP_MIN - 1)      # 91 min left: no lock, no write
    hooks.handle("tool-start", {"session_id": SID}, vault, now=t1)
    assert ses.find_node(store, node).meta["rev"] == rev
    t2 = T0 + timedelta(minutes=cl.LEASE_TOOL_MIN - cl.TOOL_SKIP_MIN + 1)      # 89 min left: renewed
    hooks.handle("tool-start", {"session_id": SID}, vault, now=t2)
    assert ses.find_node(store, node).meta["lease_until"] == iso_z(t2 + timedelta(minutes=cl.LEASE_TOOL_MIN))


def test_tool_renewal_due_rules():
    m = {"task_id": "t", "state": "live"}
    assert cl.tool_renewal_due(m, T0)                                            # no lease yet
    assert not cl.tool_renewal_due({**m, "lease_until": iso_z(T0 + timedelta(minutes=100))}, T0)
    assert cl.tool_renewal_due({**m, "lease_until": iso_z(T0 + timedelta(minutes=30))}, T0)
    assert not cl.tool_renewal_due({"state": "live"}, T0) and not cl.tool_renewal_due({**m, "state": "ended"}, T0)


def test_tm_hook_fast_path_skips_the_command_groups(monkeypatch):
    calls = []
    monkeypatch.setattr(hooks, "run", lambda event, vault, client="claude": calls.append((event, client)) or 0)
    monkeypatch.setattr(cli, "groups", lambda: (_ for _ in ()).throw(AssertionError("full parser built")))
    assert cli.main(["hook", "tool-start"]) == 0 and cli.main(["hook", "--client", "antigravity", "heartbeat"]) == 0
    assert calls == [("tool-start", "claude"), ("heartbeat", "antigravity")]
    assert cli._hook_fast(["nope"]) is None and cli._hook_fast(["--help"]) is None
