"""`tm-route`: one machine's Claude Code uses either its own vault or another machine's over SSH.

Claude Code's TaskMem MCP server and hooks call `tm-route` instead of `taskmem-mcp` / `tm`:

    tm-route mcp                  the MCP server (stdio), local or through ssh
    tm-route hook <event>         a hook (payload on stdin); never fails the session
    tm-route tm <args...>         any tm command
    tm-route mode [local|remote]  show or set the default mode
    tm-route init ...             write ~/.taskmem/route.json and create the local vault
    tm-route install-claude       point Claude Code's MCP server, hooks and skill at tm-route

The mode comes from TASKMEM_ROUTE (local|remote) when set, so one session can differ, else from
~/.taskmem/route.json. The MCP server resolves it once, at start. Hooks agree with it: SessionStart
pins the mode it resolved for its session id (route_sessions.py), and the session's later hooks use
TASKMEM_ROUTE when set, else that pin, else route.json; so `tm-route mode` changes new sessions only.
Remote mode runs `ssh -o BatchMode=yes <host> -- <command>` with every
word quoted; it never prompts, and TASKMEM_HOST names this machine on the session nodes.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import route_sessions

MODES = route_sessions.MODES
HOOK_EVENTS = {"SessionStart": ("session-start", 10), "SubagentStart": ("subagent-start", 10),
               "SubagentStop": ("subagent-stop", 10), "Stop": ("heartbeat", 10),
               "SessionEnd": ("session-end", 5)}
MARK = "taskmem.route"


def home() -> Path:
    return Path(os.environ.get("TASKMEM_ROUTE_HOME") or Path.home() / ".taskmem")


def config_path() -> Path:
    return home() / "route.json"


def load() -> dict:
    try:
        cfg = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("mode", "local")
    cfg.setdefault("local", {})
    cfg.setdefault("remote", {})
    return cfg


def save(cfg: dict) -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def sessions_path() -> Path:
    return home() / "route-sessions.json"


def env_mode() -> str | None:
    env = os.environ.get("TASKMEM_ROUTE", "").strip().lower()
    return env if env in MODES else None


def mode_of(cfg: dict) -> str:
    return env_mode() or cfg.get("mode", "local")


def _session_of(payload: bytes) -> tuple[str, str]:
    """(session_id, source) of a hook payload; ('', '') when it has none."""
    try:
        data = json.loads(payload or b"{}")
    except ValueError:
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    return str(data.get("session_id") or ""), str(data.get("source") or "")


def hook_mode(cfg: dict, event: str, payload: bytes) -> str:
    """The mode of one hook, the same as the session's MCP server: TASKMEM_ROUTE when set (the server
    sees the same environment), else the mode pinned at SessionStart, else route.json. SessionStart pins
    the mode it resolves; after a compaction (same process, same server) an existing pin is kept."""
    sid, source = _session_of(payload)
    if not sid:
        return mode_of(cfg)
    try:
        if event == HOOK_EVENTS["SessionStart"][0]:
            keep = source == "compact" and env_mode() is None
            return route_sessions.pin(sessions_path(), sid, mode_of(cfg), keep=keep)
        return env_mode() or route_sessions.lookup(sessions_path(), sid) or mode_of(cfg)
    except OSError as exc:
        log(f"route-sessions: {exc}")
        return mode_of(cfg)


def log(message: str) -> None:
    try:
        home().mkdir(parents=True, exist_ok=True)
        with (home() / "route.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


# ---- remote ---------------------------------------------------------------------------------
def ssh_exe() -> str:
    if os.name == "nt":
        built_in = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
        if built_in.exists():
            return str(built_in)
    return shutil.which("ssh") or "ssh"


def quote(word: str) -> str:
    """A POSIX shell word; a leading ~/ stays expandable on the remote side."""
    if word == "~":
        return '"$HOME"'
    if word.startswith("~/"):
        return '"$HOME"/' + shlex.quote(word[2:])
    return shlex.quote(word)


def realm_hint(payload: bytes) -> str:
    """The realm of the session's folder, worked out here: the remote side cannot see this disk."""
    try:
        cwd = json.loads(payload or b"{}").get("cwd")
    except ValueError:
        return ""
    if not cwd:
        return ""
    from .core.ops.realm import realm_for_cwd
    return realm_for_cwd(cwd, None)


def remote_command(remote: dict, program_key: str, args: list[str], realm: str = "") -> list[str]:
    host = remote.get("host", "")
    if not host or host.startswith("-") or any(c.isspace() for c in host):
        raise SystemExit(f"tm-route: set a valid remote.host in {config_path()}")
    program = remote.get(program_key) or ""
    vault = remote.get("vault") or ""
    if not program or not vault:
        raise SystemExit(f"tm-route: set remote.{program_key} and remote.vault in {config_path()}")
    env = f"TASKMEM_HOST={quote(socket.gethostname())} TASKMEM_VAULT={quote(vault)} PYTHONUTF8=1"
    if realm:
        env += f" TASKMEM_REALM={quote(realm)}"
    line = " ".join([env, quote(program), *(quote(a) for a in args)])
    return [ssh_exe(), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30",
            "-T", "--", host, line]


# ---- local ----------------------------------------------------------------------------------
def local_env(cfg: dict) -> dict:
    vault = (cfg.get("local") or {}).get("vault") or ""
    if not vault:
        raise SystemExit(f"tm-route: set local.vault in {config_path()}")
    return {**os.environ, "TASKMEM_VAULT": vault, "PYTHONUTF8": "1"}


def run_local(cfg: dict, module: str, args: list[str], stdin: bytes | None = None) -> int:
    """Runs `python -m <module> args` with the local vault; the same interpreter as tm-route."""
    cmd = [sys.executable, "-P", "-m", module, *args]  # -P: see route_install.SAFE
    if stdin is None:
        return subprocess.call(cmd, env=local_env(cfg))
    return subprocess.run(cmd, env=local_env(cfg), input=stdin, check=False).returncode


# ---- commands -------------------------------------------------------------------------------
def cmd_mcp(cfg: dict) -> int:
    if mode_of(cfg) == "local":
        return run_local(cfg, "taskmem.mcp_server", [])
    return subprocess.call(remote_command(cfg["remote"], "mcp", []))


def cmd_hook(cfg: dict, event: str) -> int:
    """Hooks must never break a session: failures are logged and the exit code is 0."""
    payload = sys.stdin.buffer.read()
    mode = hook_mode(cfg, event, payload)
    try:
        if mode == "local":
            code = run_local(cfg, "taskmem.cli", ["hook", event], stdin=payload)
        else:
            cmd = remote_command(cfg["remote"], "tm", ["hook", event], realm_hint(payload))
            done = subprocess.run(cmd, input=payload, stderr=subprocess.PIPE, timeout=20, check=False)
            code = done.returncode
            if code:
                log(f"hook {event} remote exit {code}: {done.stderr.decode(errors='replace').strip()[-400:]}")
    except (OSError, subprocess.SubprocessError, SystemExit) as exc:
        log(f"hook {event} {mode}: {exc}")
        return 0
    if code:
        log(f"hook {event} {mode} exit {code}")
    return 0


def cmd_tm(cfg: dict, args: list[str]) -> int:
    if mode_of(cfg) == "local":
        return run_local(cfg, "taskmem.cli", args)
    return subprocess.call(remote_command(cfg["remote"], "tm", args))


def cmd_mode(cfg: dict, value: str | None) -> int:
    if value:
        cfg["mode"] = value
        save(cfg)
    env = os.environ.get("TASKMEM_ROUTE")
    print(json.dumps({"mode": mode_of(cfg), "default": cfg["mode"], "env": env, "config": str(config_path())}))
    return 0


def cmd_init(cfg: dict, a: argparse.Namespace) -> int:
    if a.mode:
        cfg["mode"] = a.mode
    if a.local_vault:
        vault = Path(a.local_vault).expanduser()
        for sub in ("TaskMem", "Projects"):
            (vault / sub).mkdir(parents=True, exist_ok=True)
        cfg["local"]["vault"] = str(vault)
    for key, value in (("host", a.ssh_host), ("tm", a.remote_tm), ("mcp", a.remote_mcp), ("vault", a.remote_vault)):
        if value:
            cfg["remote"][key] = value
    save(cfg)
    print(json.dumps(cfg, indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tm-route", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("mcp", help="run the TaskMem MCP server (stdio)")
    hook = sub.add_parser("hook", help="run a Claude Code hook (payload on stdin)")
    hook.add_argument("event")
    tm = sub.add_parser("tm", help="run a tm command")
    tm.add_argument("args", nargs=argparse.REMAINDER)
    mode = sub.add_parser("mode", help="show or set the default mode")
    mode.add_argument("value", nargs="?", choices=MODES)
    init = sub.add_parser("init", help="write the route config and create the local vault")
    init.add_argument("--mode", choices=MODES)
    init.add_argument("--local-vault")
    init.add_argument("--ssh-host")
    init.add_argument("--remote-tm")
    init.add_argument("--remote-mcp")
    init.add_argument("--remote-vault")
    inst = sub.add_parser("install-claude", help="point Claude Code's MCP server, hooks and skill at tm-route")
    inst.add_argument("--claude-dir", default=str(Path.home() / ".claude"))
    inst.add_argument("--claude-json", default=str(Path.home() / ".claude.json"))
    inst.add_argument("--skill", help="TaskMem skill folder to copy into <claude-dir>/skills/taskmem")
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    cfg = load()
    if a.cmd == "mcp":
        return cmd_mcp(cfg)
    if a.cmd == "hook":
        return cmd_hook(cfg, a.event)
    if a.cmd == "tm":
        return cmd_tm(cfg, a.args)
    if a.cmd == "mode":
        return cmd_mode(cfg, a.value)
    if a.cmd == "init":
        return cmd_init(cfg, a)
    from .route_install import install_claude
    return install_claude(Path(a.claude_dir), Path(a.claude_json), a.skill)


if __name__ == "__main__":
    sys.exit(main())
