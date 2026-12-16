"""Building blocks of the per-agent setup check (agent_check.py): config paths of this host, tolerant readers,
and the pure check functions (mcp, hooks, skill, tool lease) that turn what a config file holds into a
`{status, detail?}` pair. Read-only; everything is injectable (home, env, which, windows) for tests.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import hookinstall_claude as hcl
from .hooks import CODEX_EVENTS

MAX_BYTES = 5_000_000
POSIX_RE = re.compile(r'TASKMEM_VAULT=(?P<v>"(?:[^"\\]|\\.)*"|\S+)\s+(?P<t>"(?:[^"\\]|\\.)*"|\S+)\s+hook\b')
WIN_RE = re.compile(r'set\s+"TASKMEM_VAULT=(?P<v>[^"]*)"\s*&&\s*(?P<t>"[^"]*"|\S+)\s+hook\b')
CODEX_SESSION = {n: ev for n, (ev, _) in CODEX_EVENTS.items() if ev != "tool-start"}
AGY_EVENTS = {"SessionStart": "session-start", "Stop": "heartbeat"}
AGY_RE = re.compile(r"\bhook\s+--client\s+antigravity\s+(session-start|heartbeat)\b")
CODEX_RE = re.compile(r"\bhook\s+--client\s+codex\s+([a-z-]+)\b")


class Unreadable(Exception):
    """A config file exists but cannot be read or parsed: its checks are `unknown`, never `missing`."""


@dataclass
class Host:
    """Where this host's agent configs are. Built by `host_paths`; tests pass a fake home."""
    vault: Path
    home: Path
    env: dict
    which: Callable[[str], str | None] = shutil.which
    windows: bool = os.name == "nt"
    name: str = field(default_factory=socket.gethostname)

    def _dir(self, var: str, default: str) -> Path:
        v = self.env.get(var)
        return Path(v).expanduser() if v else self.home / default

    @property
    def claude_dir(self) -> Path:
        return self._dir("CLAUDE_CONFIG_DIR", ".claude")

    @property
    def claude_json(self) -> Path:
        return (self.claude_dir if self.env.get("CLAUDE_CONFIG_DIR") else self.home) / ".claude.json"

    @property
    def codex_home(self) -> Path:
        return self._dir("CODEX_HOME", ".codex")

    @property
    def gemini_dir(self) -> Path:
        return self.home / ".gemini" / "config"

    @property
    def route_json(self) -> Path:
        return self._dir("TASKMEM_ROUTE_HOME", ".taskmem") / "route.json"


def check(status: str, detail: str | None = None) -> dict:
    out = {"status": status}
    if detail:
        out["detail"] = detail
    return out


# ---- reading ------------------------------------------------------------------------------------------
def read_json(path: Path) -> dict | None:
    """Parsed JSON object, None when the file does not exist; Unreadable when it is too big or broken."""
    try:
        if path.stat().st_size > MAX_BYTES:
            raise Unreadable(str(path))
        data = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise Unreadable(str(path)) from exc
    if not isinstance(data, dict):
        raise Unreadable(str(path))
    return data


def read_toml(path: Path) -> dict | None:
    import tomllib
    try:
        if path.stat().st_size > MAX_BYTES:
            raise Unreadable(str(path))
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise Unreadable(str(path)) from exc


def same_path(a: str | Path, b: str | Path) -> bool:
    try:
        return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()
    except (OSError, RuntimeError):
        return str(a) == str(b)


def executable(h: Host, cmd: str | None) -> bool:
    if not cmd:
        return False
    if "/" in cmd or "\\" in cmd:
        p = Path(cmd).expanduser()
        return p.is_file() and (h.windows or os.access(p, os.X_OK))
    return h.which(cmd) is not None


def _unquote(word: str) -> str:
    if word.startswith('"'):
        try:
            return json.loads(word)
        except ValueError:
            return word.strip('"')
    return word


def route_target(h: Host) -> str:
    """ok-ish detail of a tm-route hook: remote, routed (local, this vault) or other_vault."""
    try:
        cfg = read_json(h.route_json) or {}
    except Unreadable:
        return "routed"
    if cfg.get("mode") == "remote":
        return "remote"
    vault = (cfg.get("local") or {}).get("vault")
    return "other_vault" if vault and not same_path(vault, h.vault) else "routed"


def target(h: Host, command: str) -> str:
    """Where a hook command leads: ok | routed | remote | tm_missing | other_vault."""
    if hcl.ROUTE_MARK in command:
        return route_target(h)
    m = WIN_RE.search(command) or POSIX_RE.search(command)
    if not m:
        return "ok"   # no TASKMEM_VAULT prefix: the vault comes from the agent's environment
    if not executable(h, _unquote(m.group("t"))):
        return "tm_missing"
    return "ok" if same_path(_unquote(m.group("v")), h.vault) else "other_vault"


def hooks_check(h: Host, expected: list[str], found: dict[str, list[str]]) -> dict:
    """The `hooks` check from event -> TaskMem commands found."""
    if not any(found.get(e) for e in expected):
        return check("missing")
    targets = [target(h, c) for e in expected for c in found.get(e, [])]
    for bad in ("tm_missing", "other_vault"):
        if bad in targets:
            return check("outdated", bad)
    if any(e not in found for e in expected):
        return check("outdated", "partial")
    return check("ok", next((t for t in ("remote", "routed") if t in targets), None))


def mcp_check(h: Host, server) -> dict:
    """The `mcp` check of one client's `taskmem` MCP server entry (None: not registered)."""
    if not isinstance(server, dict):
        return check("missing")
    if server.get("disabled") is True or server.get("enabled") is False:
        return check("missing", "disabled")
    if not executable(h, server.get("command")):
        return check("outdated", "cmd_missing")
    vault = (server.get("env") or {}).get("TASKMEM_VAULT") if isinstance(server.get("env"), dict) else None
    if vault and not same_path(vault, h.vault):
        return check("outdated", "other_vault")
    return check("ok")


def skill_check(info: dict) -> dict:
    """The `skill` check from skillinstall.skill_status (the taskmem skill's status)."""
    st = info["status"]
    if st in ("linked", "linked_elsewhere"):
        return check("ok", "linked")
    if st == "current_copy":
        return check("ok", "copy")
    if st == "outdated_copy":
        return check("outdated", "copy")
    if st == "missing":
        path = Path(info["skills"]["taskmem"]["path"])
        return check("outdated", "broken_link") if path.is_symlink() else check("missing")
    return check("unknown")


def scan(doc: dict, regex: re.Pattern, windows: bool = False) -> dict[str, list[tuple[str, str]]]:
    """Claude/Codex-shaped hooks: event -> [(tm event, command)] of the handlers `regex` matches."""
    out: dict[str, list[tuple[str, str]]] = {}
    hooks = doc.get("hooks") if isinstance(doc.get("hooks"), dict) else {}
    for name, groups in hooks.items():
        for g in groups if isinstance(groups, list) else []:
            for item in g.get("hooks") or [] if isinstance(g, dict) else []:
                cmd = str(item.get("command") or "") if isinstance(item, dict) else ""
                m = regex.search(cmd)
                if m:
                    shown = (item.get("commandWindows") or cmd) if windows else cmd
                    out.setdefault(name, []).append((m.group(1), shown))
    return out


def by_event(found: dict[str, list[tuple[str, str]]], expected: dict[str, str]) -> dict[str, list[str]]:
    return {n: [c for ev, c in found.get(n, []) if ev == want] for n, want in expected.items()
            if any(ev == want for ev, _ in found.get(n, []))}


def tool_lease_check(h: Host, commands: list[str]) -> dict:
    if not commands:
        return check("missing")
    t = target(h, commands[0])
    if t in ("tm_missing", "other_vault"):
        return check("outdated", t)
    if t in ("routed", "remote"):
        return check("outdated", "routed")   # tm-route has no tool-start yet
    return check("ok")


def walk_commands(node, event: str | None = None):
    """(event, command) of every `command` string in an Antigravity hooks.json, whatever its nesting: event keys
    are the CamelCase ones (SessionStart), group names (taskmem-session) are skipped over."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "command" and isinstance(value, str):
                yield event, value
            else:
                yield from walk_commands(value, key if key[:1].isupper() else event)
    elif isinstance(node, list):
        for item in node:
            yield from walk_commands(item, event)
