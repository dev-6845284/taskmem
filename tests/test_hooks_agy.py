"""`tm hooks install|remove|status --client antigravity`: TaskMem's MCP server, session hooks and skill entry in
Antigravity's mcp_config.json, hooks.json and skills.json, on throwaway config folders that also hold other
servers, Orca's hook group and other skills (never the real ~/.gemini)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from agenthome import ORCA, by_id, make_home, write_json

from taskmem import agent_check as ac
from taskmem import agent_fix as af
from taskmem import cli
from taskmem import hookinstall_agy as hag
from taskmem import skillinstall as si
from taskmem.core.errors import TmError

T0 = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
VAULT, TM = "/v/My Vault", "/opt/tm 2/bin/tm"
ROOT = si.shipped_root()
# Antigravity writes mcp_config.json with sorted keys; a foreign server with a secret-looking env must survive
FOREIGN_MCP = {"mcpServers": {"alpha": {"args": ["mcp", "--x", "/v"], "command": "/usr/bin/alpha"},
                              "beta": {"command": "/opt/beta", "env": {"BETA_TOKEN": "SYNTHETIC-not-a-secret"}}}}
ORCA_GROUP = {"PreInvocation": [{"type": "command", "command": "orca-hook pre", "timeout": 5}],
              "Stop": [{"type": "command", "command": "orca-hook stop", "timeout": 5}],
              "PreToolUse": [{"matcher": "*", **ORCA}]}


def _files(cfg, mcp=None, hooks=None, skills=None, indent=2):
    out = {}
    for name, data in (("mcp_config.json", mcp), ("hooks.json", hooks), ("skills.json", skills)):
        if data is not None:
            out[name] = cfg / name
            out[name].parent.mkdir(parents=True, exist_ok=True)
            out[name].write_text(json.dumps(data, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8")
    return out


def _foreign(tmp_path):
    other = tmp_path / "other-skills"
    other.mkdir()
    cfg = tmp_path / "gemini" / "config"
    return cfg, _files(cfg, FOREIGN_MCP, {"orca-status": ORCA_GROUP}, {"entries": [{"path": str(other)}]})


def _bytes(files):
    return {n: p.read_bytes() for n, p in files.items()}


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_install_then_remove_is_byte_identical_with_foreign_entries(tmp_path):
    cfg, files = _foreign(tmp_path)
    before = _bytes(files)
    res = hag.apply("install", vault=VAULT, tm_bin=TM, folder=cfg, windows=False, now=T0)
    assert res["changed"] and all(f["changed"] for f in res["files"].values())
    assert all(f["backup"].endswith(".bak-20261213-090000") for f in res["files"].values())
    assert (cfg / "hooks.json.bak-20261213-090000").read_bytes() == before["hooks.json"]
    mcp = _json(files["mcp_config.json"])["mcpServers"]
    assert list(mcp) == ["alpha", "beta", "taskmem"] and mcp["beta"] == FOREIGN_MCP["mcpServers"]["beta"]
    assert mcp["taskmem"] == {"command": "/opt/tm 2/bin/taskmem-mcp", "env": {"TASKMEM_VAULT": VAULT},
                              "disabled": False}
    hooks = _json(files["hooks.json"])
    assert list(hooks) == ["orca-status", "taskmem-session"] and hooks["orca-status"] == ORCA_GROUP
    assert hooks["taskmem-session"]["SessionStart"][0]["command"] == \
        'TASKMEM_VAULT="/v/My Vault" "/opt/tm 2/bin/tm" hook --client antigravity session-start'
    assert hooks["taskmem-session"]["Stop"][0]["command"].endswith("hook --client antigravity heartbeat")
    assert _json(files["skills.json"])["entries"][1] == {"path": str(ROOT)}
    again = hag.apply("install", vault=VAULT, tm_bin=TM, folder=cfg, windows=False, now=T0 + timedelta(seconds=1))
    assert not again["changed"] and all(f["diff"] == "" and f["backup"] is None for f in again["files"].values())
    st = hag.status(cfg)
    assert st["hooks"]["on"] and st["mcp"]["disabled"] is False and st["skill"] == "current"
    hag.apply("remove", folder=cfg, now=T0 + timedelta(seconds=2))
    assert _bytes(files) == before
    assert not hag.apply("remove", folder=cfg)["changed"]


def test_outdated_entries_are_updated_in_place_and_only_ours_enabled(tmp_path):
    cfg = tmp_path / "cfg"
    old_hook = {"type": "command", "command": "TASKMEM_VAULT=/old /gone/tm hook --client antigravity heartbeat",
                "timeout": 30}
    mcp = {"mcpServers": {"other": {"command": "/x", "disabled": True},
                          "taskmem": {"args": ["stale"], "command": "/gone/taskmem-mcp", "disabled": True,
                                      "env": {"KEEP": "1", "TASKMEM_VAULT": "/old"}}}}
    hooks = {"mine": {"Stop": [old_hook, dict(old_hook)]}, "orca-status": ORCA_GROUP}
    skills = {"entries": [{"path": "/gone/taskmem/skill"}, {"path": "/elsewhere/other"}]}
    files = _files(cfg, mcp, hooks, skills)
    hag.apply("install", vault=VAULT, tm_bin=TM, folder=cfg, windows=False)
    got = _json(files["mcp_config.json"])["mcpServers"]
    assert got["other"] == {"command": "/x", "disabled": True}                     # foreign: stays disabled
    assert list(got["taskmem"]) == ["command", "disabled", "env"]                  # key order kept, args dropped
    assert got["taskmem"]["disabled"] is False and got["taskmem"]["env"] == {"KEEP": "1", "TASKMEM_VAULT": VAULT}
    h = _json(files["hooks.json"])
    assert len(h["mine"]["Stop"]) == 1 and h["mine"]["Stop"][0]["timeout"] == 30   # in place, duplicate dropped
    assert h["mine"]["Stop"][0]["command"].startswith('TASKMEM_VAULT="/v/My Vault" "/opt/tm 2/bin/tm" hook')
    assert list(h["taskmem-session"]) == ["SessionStart"]                          # only the missing event added
    assert _json(files["skills.json"])["entries"] == [{"path": str(ROOT)}, {"path": "/elsewhere/other"}]


def test_route_entries_other_checkouts_and_the_skills_folder_are_left_alone(tmp_path):
    cfg = tmp_path / "cfg"
    other = tmp_path / "checkout2" / "skill"
    (other / "taskmem").mkdir(parents=True)
    (other / "taskmem" / "SKILL.md").write_text("---\nname: taskmem\n---\n", encoding="utf-8")
    route = {"type": "command", "command": "C:/v/python.exe -P -m taskmem.route hook --client antigravity "
             "session-start", "timeout": 10}
    mcp = {"mcpServers": {"taskmem": {"command": "C:/v/python.exe", "args": ["-P", "-m", "taskmem.route", "mcp"]}}}
    files = _files(cfg, mcp, {"taskmem-session": {"SessionStart": [route]}}, {"entries": [{"path": str(other)}]})
    before = _bytes(files)
    res = hag.apply("install", vault=VAULT, tm_bin=TM, folder=cfg, windows=False)
    assert not res["files"]["mcp"]["changed"] and not res["files"]["skill"]["changed"]
    h = _json(files["hooks.json"])["taskmem-session"]
    assert h["SessionStart"] == [route] and "heartbeat" in h["Stop"][0]["command"]
    assert hag.status(cfg)["skill"] == "elsewhere"
    hag.apply("remove", parts=("skill",), folder=cfg)
    assert files["skills.json"].read_bytes() == before["skills.json"]             # another checkout: not ours
    folder_cfg = tmp_path / "cfg2"
    (folder_cfg / "skills" / "taskmem").mkdir(parents=True)
    (folder_cfg / "skills" / "taskmem" / "SKILL.md").write_text("x", encoding="utf-8")
    res = hag.apply("install", parts=("skill",), vault=VAULT, tm_bin=TM, folder=folder_cfg)
    assert not res["changed"] and not (folder_cfg / "skills.json").exists()
    assert hag.status(folder_cfg)["skill"] == "folder"


def test_missing_files_are_created_and_remove_creates_nothing(tmp_path):
    cfg = tmp_path / "new" / "config"
    assert not hag.apply("remove", folder=cfg)["changed"] and not cfg.exists()
    res = hag.apply("install", vault=VAULT, tm_bin=TM, folder=cfg, windows=False)
    assert res["changed"] and all(f["backup"] is None for f in res["files"].values())
    assert set(p.name for p in cfg.iterdir()) == {"mcp_config.json", "hooks.json", "skills.json"}
    hag.apply("remove", folder=cfg)
    assert all((cfg / n).read_text(encoding="utf-8") == "{}\n" for n in hag.FILES.values())


def test_bad_json_stops_before_any_write_and_dry_run_writes_nothing(tmp_path):
    cfg, files = _foreign(tmp_path)
    before = _bytes(files)
    res = hag.apply("install", vault=VAULT, tm_bin=TM, folder=cfg, dry_run=True)
    assert res["changed"] and "+    \"taskmem\"" in res["files"]["mcp"]["diff"] and _bytes(files) == before
    files["skills.json"].write_text("{broken", encoding="utf-8")
    with pytest.raises(TmError) as e:
        hag.apply("install", vault=VAULT, tm_bin=TM, folder=cfg)
    assert e.value.code == "E_SCHEMA"
    assert files["mcp_config.json"].read_bytes() == before["mcp_config.json"]
    assert not list(cfg.glob("*.bak-*"))
    files["skills.json"].write_text('{"entries": {}}', encoding="utf-8")
    with pytest.raises(TmError):
        hag.apply("install", vault=VAULT, tm_bin=TM, folder=cfg)
    assert hag.status(cfg)["skill"] is None


def test_matcher_groups_crlf_and_tabs(tmp_path):
    cfg = tmp_path / "cfg"
    nested = {"matcher": "*", "hooks": [{"type": "command", "command": "TASKMEM_VAULT=/v /x/tm hook --client "
                                         "antigravity session-start"}]}
    text = json.dumps({"g": {"SessionStart": [nested]}, "orca-status": ORCA_GROUP}, indent="\t") + "\n"
    cfg.mkdir()
    (cfg / "hooks.json").write_bytes(text.replace("\n", "\r\n").encode())
    hag.apply("install", parts=("hooks",), vault=VAULT, tm_bin=TM, folder=cfg, windows=False)
    raw = (cfg / "hooks.json").read_bytes()
    assert b"\r\n\t\"g\"" in raw and b"/opt/tm 2/bin/tm" in raw
    hag.apply("remove", parts=("hooks",), folder=cfg)
    assert json.loads((cfg / "hooks.json").read_bytes()) == {"orca-status": ORCA_GROUP}   # emptied g dropped
    assert b"\r\n\t" in (cfg / "hooks.json").read_bytes()


def test_windows_gets_the_exe_mcp_and_the_doctor_reads_its_hooks(tmp_path, vault):
    assert hag.mcp_bin("C:\\tm\\tm.exe", windows=True) == "C:\\tm\\taskmem-mcp.exe"
    assert hag.mcp_bin("/opt/tm 2/bin/tm") == "/opt/tm 2/bin/taskmem-mcp"
    host, tm = make_home(tmp_path, vault, windows=True)
    hag.apply("install", vault=str(vault), tm_bin=str(tm), folder=host.gemini_dir, windows=True)
    agy = next(by_id(a) for a in ac.check_agents(vault, host) if a["client"] == "antigravity")
    assert agy["hooks"] == ("ok", None, None)
    assert _json(host.gemini_dir / "mcp_config.json")["mcpServers"]["taskmem"]["command"].endswith("taskmem-mcp.exe")


def test_install_fixes_what_the_doctor_reports(tmp_path, vault):
    host, tm = make_home(tmp_path, vault)
    cfg = host.gemini_dir
    for name in hag.FILES.values():
        (cfg / name).unlink()
    write_json(cfg / "hooks.json", {"orca-status": {"PreToolUse": [ORCA]}})
    agy = next(by_id(a) for a in ac.check_agents(vault, host) if a["client"] == "antigravity")
    assert {agy[k][2] for k in ("mcp", "hooks", "skill")} == {"agy.mcp", "agy.hooks", "agy.skill"}
    hag.apply("install", vault=str(vault), tm_bin=str(tm), folder=cfg, windows=False)
    agy = next(by_id(a) for a in ac.check_agents(vault, host) if a["client"] == "antigravity")
    assert agy["mcp"] == agy["hooks"] == ("ok", None, None)
    assert agy["skill"] == ("ok", "linked", None)
    c = af.FixContext(host, str(tm), str(tm.parent / "taskmem-mcp"))
    for fid in ("agy.mcp", "agy.hooks", "agy.skill"):
        f = af.fix(fid, c)
        assert f["kind"] == "cmd" and f["text"].endswith("hooks install --client antigravity") and f["manual"]


def test_cli_install_dry_run_status_remove_and_part_flags(tmp_path, capsys, vault, monkeypatch):
    cfg, files = _foreign(tmp_path)
    before = _bytes(files)
    base = ["--vault", str(vault), "hooks"]
    assert cli.main(base + ["install", "--client", "antigravity", "--config-dir", str(cfg), "--tm-bin", TM,
                            "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "hook --client antigravity session-start" in out and "dry run, nothing written" in out
    assert _bytes(files) == before
    assert cli.main(base + ["install", "--client", "antigravity", "--config-dir", str(cfg), "--tm-bin", TM,
                            "--no-mcp", "--no-skill"]) == 0
    assert "added TaskMem's session hooks" in capsys.readouterr().out
    assert files["mcp_config.json"].read_bytes() == before["mcp_config.json"]
    assert cli.main(base + ["status", "--client", "antigravity", "--config-dir", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "session hooks on" in out and "'taskmem' not registered" in out and "taskmem skill not listed" in out
    assert cli.main(base + ["install", "--client", "antigravity", "--config-dir", str(cfg), "--tm-bin", TM]) == 0
    capsys.readouterr()
    assert cli.main(["--json"] + base + ["status", "--client", "antigravity", "--config-dir", str(cfg)]) == 0
    st = json.loads(capsys.readouterr().out)
    assert "taskmem-mcp" in st["mcp"]["command"] and st["skill"] == "current" and st["unreadable"] == []
    assert cli.main(base + ["remove", "--client", "antigravity", "--config-dir", str(cfg)]) == 0
    assert _bytes(files) == before
    assert cli.main(base + ["install", "--client", "antigravity", "--no-mcp", "--no-hooks", "--no-skill"]) == 2
    monkeypatch.setenv("TASKMEM_AGENT_HOME", str(tmp_path / "fake-home"))
    assert hag.config_dir() == tmp_path / "fake-home" / ".gemini" / "config"
    assert cli.main(base + ["install", "--client", "antigravity", "--tm-bin", TM, "--no-mcp", "--no-skill"]) == 0
    assert (tmp_path / "fake-home" / ".gemini" / "config" / "hooks.json").is_file()


def test_doctor_fix_hint_prints_the_command_and_the_manual_fallback(tmp_path, vault, capsys):
    assert cli.main(["--vault", str(vault), "doctor", "--fix-hint", "agy.hooks"]) == 0
    out = capsys.readouterr().out
    first = out.splitlines()[0]
    assert first.endswith("hooks install --client antigravity") and str(vault) in first.replace("'", "")
    assert "Or by hand:" in out and "hooks-config --client antigravity" in out
