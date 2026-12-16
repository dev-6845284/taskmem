"""`tm hooks install|remove|status --client codex`: TaskMem's session hooks in a Codex hooks.json.

The file is `$CODEX_HOME/hooks.json` (default `~/.codex/hooks.json`), or `<project>/.codex/hooks.json`, or any
path given. TaskMem's handlers are the ones whose command runs `hook --client codex <event>` (CODEX_HOOK_RE);
other handlers (Orca's, the user's own) are never changed. Install is idempotent: a handler that already runs
the wanted command is left alone, an outdated TaskMem handler (another vault or tm path) is replaced in place,
and an event without one gets a new matcher group of its own at the end. The write goes through the same
backup + atomic replace as the Claude Code installer (hookinstall), keeping indent and line endings.

Codex runs a new or changed hook only after the user trusts it (`/hooks` in the Codex TUI records a hash in
config.toml); this module never writes config.toml, so it never trusts anything on the user's behalf. `status`
also reads config.toml (read-only) to say whether the `taskmem` MCP server is registered.
"""
from __future__ import annotations

import copy
import difflib
import os
import re
from datetime import datetime
from pathlib import Path

from . import hookinstall as hi
from .core.errors import TmError
from .hooks import CODEX_EVENTS, codex_handler

CODEX_HOOK_RE = re.compile(r"\bhook\s+--client\s+codex\s+(session-start|subagent-start|subagent-stop|heartbeat|"
                           r"session-end|tool-start)\b")
MCP_NAME = "taskmem"


def codex_home() -> Path:
    base = os.environ.get("CODEX_HOME")
    return Path(base).expanduser() if base else Path.home() / ".codex"


def default_hooks(project: str | None = None) -> Path:
    """`<project>/.codex/hooks.json`, else the user's `$CODEX_HOME/hooks.json`."""
    if project is not None:
        return Path(project).expanduser() / ".codex" / "hooks.json"
    return codex_home() / "hooks.json"


def _ours(item) -> str | None:
    """The tm hook event of a TaskMem Codex handler, else None."""
    if not isinstance(item, dict):
        return None
    m = CODEX_HOOK_RE.search(str(item.get("command") or ""))
    return m.group(1) if m else None


def _groups(data: dict, name: str) -> list:
    hooks = data.get("hooks")
    groups = hooks.get(name) if isinstance(hooks, dict) else None
    return groups if isinstance(groups, list) else []


def _items(group) -> list:
    items = group.get("hooks") if isinstance(group, dict) else None
    return items if isinstance(items, list) else []


def find(data: dict) -> dict[str, list[str]]:
    """Codex event -> commands of TaskMem's handlers on it (only events that have one)."""
    out: dict[str, list[str]] = {}
    hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    for name in hooks:
        cmds = [str(i.get("command")) for g in _groups(data, name) for i in _items(g) if _ours(i)]
        if cmds:
            out[name] = cmds
    return out


def mcp_registered(config: Path) -> bool | None:
    """Is `[mcp_servers.taskmem]` in Codex's config.toml? None when the file cannot be read."""
    try:
        import tomllib
        with config.open("rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return None
    servers = data.get("mcp_servers")
    return isinstance(servers, dict) and MCP_NAME in servers


def status(path: Path, config: Path | None = None) -> dict:
    """Read-only: which TaskMem hooks are in this hooks.json, and is the MCP server registered."""
    config = config or path.parent / "config.toml"
    res = {"settings": str(path), "exists": path.exists(), "client": "codex", "config": str(config),
           "mcp": mcp_registered(config)}
    try:
        _, data = hi.read_settings(path)
    except (OSError, TmError, UnicodeDecodeError):
        return {**res, "hooks": None, "missing": None, "commands": {}}
    found = find(data)
    missing = [n for n in CODEX_EVENTS if n not in found]
    return {**res, "hooks": not missing, "missing": missing, "commands": found}


def _with_entries(data: dict, vault: str, tm_bin: str, windows: bool) -> dict:
    out = copy.deepcopy(data)
    hooks = out.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise TmError("E_SCHEMA", "hooks.json `hooks` is not an object; nothing was changed")
    for name, (event, timeout) in CODEX_EVENTS.items():
        want = codex_handler(vault, tm_bin, event, timeout, windows)
        seen = False
        for g in _groups(out, name):
            for item in _items(g):
                if _ours(item) == event:
                    if not seen:
                        item.update(type="command", command=want["command"])
                        if "commandWindows" in want:
                            item["commandWindows"] = want["commandWindows"]
                        else:
                            item.pop("commandWindows", None)
                        item.setdefault("timeout", timeout)
                        item.setdefault("statusMessage", want["statusMessage"])
                    seen = True
        if not seen:
            groups = hooks.get(name)
            if groups is not None and not isinstance(groups, list):
                raise TmError("E_SCHEMA", f"hooks.json `hooks.{name}` is not a list; nothing was changed")
            hooks.setdefault(name, []).append({"hooks": [want]})
    return out


def _without_entries(data: dict) -> dict:
    out = copy.deepcopy(data)
    hooks = out.get("hooks")
    if not isinstance(hooks, dict):
        return out
    for name in list(hooks):
        groups = hooks[name]
        if not isinstance(groups, list):
            continue
        kept = []
        for g in groups:
            items = _items(g)
            if any(map(_ours, items)):
                g["hooks"] = [i for i in items if not _ours(i)]
                if not g["hooks"]:
                    continue
            kept.append(g)
        if kept:
            hooks[name] = kept
        else:
            del hooks[name]
    if not hooks:
        del out["hooks"]
    return out


def apply(path: Path, action: str, vault: str | None = None, tm_bin: str | None = None,
          dry_run: bool = False, windows: bool | None = None, now: datetime | None = None) -> dict:
    """install (needs vault and tm_bin) or remove. The result names what changed, the diff and the backup."""
    old_text, data = hi.read_settings(path)
    win = os.name == "nt" if windows is None else windows
    if action == "install":
        if not vault or not tm_bin:
            raise TmError("E_SCHEMA", "no tm command: pass --tm-bin and set a vault (TASKMEM_VAULT / --vault)")
        new = _with_entries(data, vault, tm_bin, win)
    elif action == "remove":
        new = _without_entries(data)
    else:
        raise ValueError(action)
    changed = new != data
    new_text = hi.render(new, old_text) if changed else old_text
    diff = "".join(difflib.unified_diff(old_text.splitlines(True), new_text.splitlines(True),
                                        f"{path} (before)", f"{path} (after)"))
    res = {"settings": str(path), "client": "codex", "action": action, "changed": changed, "dry_run": dry_run,
           "events": list(CODEX_EVENTS), "diff": diff, "backup": None}
    if changed and not dry_run:
        res["backup"] = hi._write(path, new_text, now)
    return res
