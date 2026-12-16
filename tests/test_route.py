"""tm-route: local mode on a fresh vault, remote mode through a fake `ssh` that runs the remote
command in a local shell (so the quoting is exercised), failure-proof hooks, Claude config merge."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from taskmem import route, route_sessions
from taskmem.route_install import hooks_block, merge_hooks, merge_mcp

ROOT = Path(__file__).resolve().parents[1]
SID = "0f3c1a2b-0000-4000-8000-00000000abcd"
PAYLOAD = {"hook_event_name": "SessionStart", "session_id": SID, "source": "startup",
           "transcript_path": rf"C:\Users\me\.claude\projects\p\{SID}.jsonl", "cwd": r"C:\work\proj"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "route-home"
    e = {**os.environ, "TASKMEM_ROUTE_HOME": str(home), "PYTHONPATH": str(ROOT)}
    e.pop("TASKMEM_ROUTE", None)
    e.pop("TASKMEM_VAULT", None)
    monkeypatch.setenv("TASKMEM_ROUTE_HOME", str(home))
    return e


def run(env, *args, stdin: bytes | None = None):
    return subprocess.run([sys.executable, "-m", "taskmem.route", *args], env=env, cwd=ROOT, input=stdin,
                          capture_output=True, timeout=60, check=False)


def sessions(vault: Path) -> list[str]:
    return [p.read_text(encoding="utf-8") for p in (vault / "TaskMem").rglob("ses-*.md")]


def test_quote_keeps_home_and_neutralises_shell():
    assert route.quote("~/bin/tm") == '"$HOME"/bin/tm'
    assert route.quote("$(rm -rf /)") == "'$(rm -rf /)'"
    assert route.quote("my vault") == "'my vault'"


def test_local_mode_hook_creates_session_in_fresh_vault(env, tmp_path):
    vault = tmp_path / "Win Vault"
    assert run(env, "init", "--mode", "local", "--local-vault", str(vault)).returncode == 0
    assert (vault / "TaskMem").is_dir() and (vault / "Projects").is_dir()
    done = run(env, "hook", "session-start", stdin=json.dumps(PAYLOAD).encode())
    assert done.returncode == 0, done.stderr
    assert "additionalContext" in done.stdout.decode()
    [text] = sessions(vault)
    assert "0f3c1a2b-0000-4000-8000-00000000abcd" in text
    graph = run(env, "tm", "export", "graph")
    assert graph.returncode == 0, graph.stderr
    keys = {n.get("session_id") for n in json.loads(graph.stdout)["nodes"]}
    assert "0f3c1a2b-0000-4000-8000-00000000abcd" in keys


def fake_remote(tmp_path: Path) -> tuple[Path, Path]:
    """A bin dir with a fake `ssh`, and a `tm` that runs this checkout's CLI."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ssh = bin_dir / "ssh"
    ssh.write_text('#!/bin/sh\nfor last in "$@"; do :; done\nexec sh -c "$last"\n', encoding="utf-8")
    tm = tmp_path / "remote tm"
    tm.write_text(f'#!/bin/sh\nPYTHONPATH={ROOT} exec {sys.executable} -m taskmem.cli "$@"\n', encoding="utf-8")
    for p in (ssh, tm):
        p.chmod(0o755)
    return bin_dir, tm


@pytest.mark.skipif(sys.platform == "win32", reason="the fake ssh and remote tm are #!/bin/sh scripts on a "
                    "colon-separated PATH; Windows cannot exec them")
def test_remote_mode_runs_hooks_through_ssh(env, tmp_path):
    bin_dir, tm = fake_remote(tmp_path)
    vault = tmp_path / "linux 'vault"
    (vault / "TaskMem").mkdir(parents=True)
    (vault / "Projects").mkdir()
    assert run(env, "init", "--mode", "remote", "--local-vault", str(tmp_path / "local"), "--ssh-host", "me@box",
               "--remote-tm", str(tm), "--remote-mcp", str(tm), "--remote-vault", str(vault)).returncode == 0
    env = {**env, "PATH": f"{bin_dir}:{env['PATH']}"}
    proj = tmp_path / "proj"   # stands for the Windows folder: no git repo, so realm global
    proj.mkdir()
    done = run(env, "hook", "session-start", stdin=json.dumps({**PAYLOAD, "cwd": str(proj)}).encode())
    assert done.returncode == 0, done.stderr
    [text] = sessions(vault)
    assert "0f3c1a2b-0000-4000-8000-00000000abcd" in text and f"host: {socket.gethostname()}" in text
    assert "realm: global" in text   # the Windows folder is no git repo here: global, worked out locally
    assert not sessions(tmp_path / "local")
    # one session can override the default mode
    local = run({**env, "TASKMEM_ROUTE": "local"}, "hook", "session-start",
                stdin=json.dumps({**PAYLOAD, "session_id": "11111111-2222-4333-8444-555555555555"}).encode())
    assert local.returncode == 0 and len(sessions(tmp_path / "local")) == 1


def test_hook_never_fails_and_logs(env, tmp_path):
    run(env, "init", "--mode", "remote")
    done = run(env, "hook", "heartbeat", stdin=b"{}")
    assert done.returncode == 0
    assert "remote.host" in (tmp_path / "route-home" / "route.log").read_text(encoding="utf-8")


def test_mode_switch(env):
    assert json.loads(run(env, "mode", "remote").stdout)["mode"] == "remote"
    shown = json.loads(run({**env, "TASKMEM_ROUTE": "local"}, "mode").stdout)
    assert shown["mode"] == "local" and shown["default"] == "remote"


def test_install_merges_claude_config():
    py = "C:/Users/me/.taskmem/venv/Scripts/python.exe"
    old = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "TASKMEM_VAULT=x /a/tm hook heartbeat"}]},
                              {"hooks": [{"type": "command", "command": "notify-send done"}]}]},
           "model": "x"}
    merged = merge_hooks(old, py)
    stop = [h["command"] for g in merged["hooks"]["Stop"] for h in g["hooks"]]
    # -P: the session's folder must not shadow the installed package (a `taskmem` folder in it)
    assert stop == ["notify-send done", f"{py} -P -m taskmem.route hook heartbeat"]
    spaced = merge_hooks({}, "C:/Users/Jo Doe/python.exe")["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert spaced.startswith('"C:/Users/Jo Doe/python.exe" -P -m')
    assert set(merged["hooks"]) == set(hooks_block(py)) and merged["model"] == "x"
    again = merge_hooks(merged, py)
    assert len(again["hooks"]["Stop"]) == 2
    mcp = merge_mcp({"mcpServers": {"other": {}}}, py)["mcpServers"]
    assert mcp["taskmem"]["args"] == ["-P", "-m", "taskmem.route", "mcp"] and "other" in mcp


# ---- the route mode is pinned per session -----------------------------------------------------
SID2 = "22222222-3333-4444-8555-666666666666"


def hook_payload(sid: str = SID, **extra) -> bytes:
    return json.dumps({**PAYLOAD, "session_id": sid, **extra}).encode()


@pytest.fixture
def pins(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("TASKMEM_ROUTE_HOME", str(tmp_path / "route-home"))
    monkeypatch.delenv("TASKMEM_ROUTE", raising=False)
    return tmp_path / "route-home" / "route-sessions.json"


def test_mode_change_after_session_start_does_not_move_the_session(pins):
    cfg = {"mode": "local"}
    assert route.hook_mode(cfg, "session-start", hook_payload()) == "local"
    cfg["mode"] = "remote"                                   # `tm-route mode remote` mid-session
    for event in ("heartbeat", "subagent-start", "subagent-stop", "session-end"):
        assert route.hook_mode(cfg, event, hook_payload()) == "local", event
    assert route.hook_mode(cfg, "session-start", hook_payload(SID2)) == "remote"   # a new session: new mode
    assert route.hook_mode(cfg, "heartbeat", hook_payload(SID2)) == "remote"
    assert route.hook_mode(cfg, "heartbeat", hook_payload("never-started")) == "remote"
    assert route.hook_mode(cfg, "heartbeat", b"not json") == "remote"
    assert {k: v["mode"] for k, v in json.loads(pins.read_text(encoding="utf-8")).items()} == \
        {SID: "local", SID2: "remote"}


def test_compact_keeps_the_pin_other_starts_repin(pins):
    cfg = {"mode": "local"}
    route.hook_mode(cfg, "session-start", hook_payload(source="startup"))
    cfg["mode"] = "remote"
    assert route.hook_mode(cfg, "session-start", hook_payload(source="compact")) == "local"   # same process
    assert route.hook_mode(cfg, "session-start", hook_payload(source="resume")) == "remote"   # a new MCP server
    assert route.hook_mode(cfg, "heartbeat", hook_payload()) == "remote"


def test_taskmem_route_env_wins_like_the_mcp_server(pins, monkeypatch):
    cfg = {"mode": "local"}
    route.hook_mode(cfg, "session-start", hook_payload())
    monkeypatch.setenv("TASKMEM_ROUTE", "remote")            # the server, started with it, runs remote
    assert route.hook_mode(cfg, "heartbeat", hook_payload()) == "remote"
    assert route.hook_mode(cfg, "session-start", hook_payload(SID2, source="compact")) == "remote"
    monkeypatch.delenv("TASKMEM_ROUTE")
    assert route.hook_mode(cfg, "heartbeat", hook_payload()) == "local"


def test_pin_file_corrupt_or_unwritable_falls_back(pins, tmp_path):
    pins.parent.mkdir(parents=True)
    pins.write_text("{not json", encoding="utf-8")
    cfg = {"mode": "remote"}
    assert route.hook_mode(cfg, "heartbeat", hook_payload()) == "remote"
    assert route.hook_mode(cfg, "session-start", hook_payload()) == "remote"
    assert json.loads(pins.read_text(encoding="utf-8"))[SID]["mode"] == "remote"
    pins.write_text(json.dumps({SID: {"mode": "sideways", "ts": 1}, SID2: "x"}), encoding="utf-8")
    assert route_sessions.read(pins) == {}
    pins.unlink()
    pins.mkdir()                                             # cannot be replaced: logged, default mode
    assert route.hook_mode({"mode": "local"}, "session-start", hook_payload()) == "local"
    assert "route-sessions" in (pins.parent / "route.log").read_text(encoding="utf-8")
    assert [p.name for p in pins.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_pins_expire_and_are_capped(pins):
    t0 = 1_000_000.0
    route_sessions.pin(pins, "old", "remote", now=t0)
    route_sessions.pin(pins, "kept", "local", now=t0 + route_sessions.KEEP_S - 60)
    assert route_sessions.lookup(pins, "old", now=t0 + route_sessions.KEEP_S) is None
    route_sessions.pin(pins, "new", "local", now=t0 + route_sessions.KEEP_S)
    assert set(route_sessions.read(pins)) == {"kept", "new"}
    for i in range(route_sessions.MAX_ENTRIES + 5):
        route_sessions.pin(pins, f"s{i}", "local", now=t0 + route_sessions.KEEP_S + i)
    entries = route_sessions.read(pins)
    assert len(entries) == route_sessions.MAX_ENTRIES and f"s{route_sessions.MAX_ENTRIES + 4}" in entries
    assert "s0" not in entries


def test_a_long_session_refreshes_its_pin(pins):
    t0 = 1_000_000.0
    route_sessions.pin(pins, SID, "local", now=t0)
    later = t0 + route_sessions.REFRESH_S + 1
    assert route_sessions.lookup(pins, SID, now=later) == "local"
    assert route_sessions.read(pins)[SID]["ts"] == later
    assert route_sessions.lookup(pins, SID, now=later + route_sessions.KEEP_S - 1) == "local"


def test_hooks_stay_local_after_mode_switch(env, tmp_path):
    """End to end: the remote side is not even configured, so a hook routed there would log an error."""
    vault = tmp_path / "vault"
    assert run(env, "init", "--mode", "local", "--local-vault", str(vault)).returncode == 0
    assert run(env, "hook", "session-start", stdin=hook_payload()).returncode == 0
    assert run(env, "mode", "remote").returncode == 0
    assert run(env, "hook", "heartbeat", stdin=hook_payload()).returncode == 0
    assert run(env, "hook", "session-end", stdin=hook_payload()).returncode == 0
    log = tmp_path / "route-home" / "route.log"
    assert not log.exists(), log.read_text(encoding="utf-8")
    [text] = sessions(vault)
    assert "state: ended" in text
    assert run(env, "hook", "session-start", stdin=hook_payload(SID2)).returncode == 0
    assert "remote.host" in log.read_text(encoding="utf-8")   # the new session went to the new mode
