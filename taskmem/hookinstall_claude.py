"""`tm hooks install|remove|status --client claude`: TaskMem's session hooks in a Claude Code settings file.

The session hooks are SessionStart, SubagentStart, SubagentStop, Stop (heartbeat) and SessionEnd, the set that
`tm hooks-config` prints and `tm-route install-claude` writes; the PreToolUse tool-lease hook stays with
`--tool-lease` (hookinstall.py). TaskMem's entries are recognised by command (SESSION_RE): `<tm> hook <event>`
with any tm path and vault, `--client claude` or none, and tm-route's `<python> -P -m taskmem.route hook
<event>`. Everything else (Orca's hooks, the tool-lease hook, the user's own) is never changed.

Install is idempotent: a TaskMem entry already on the event is updated in place (another tm path or vault is
replaced; a tm-route entry is left as it is, because tm-route picks the vault itself), a second TaskMem entry on
the same event is dropped, and an event without one gets a new group at the end. Remove drops only TaskMem's
session entries (and groups and keys it emptied), so install + remove gives the file back byte for byte. Writes
go through hookinstall's backup + atomic replace.
"""
from __future__ import annotations

import copy
import difflib
import re
from datetime import datetime
from pathlib import Path

from . import hookinstall as hi
from .core.errors import TmError

# Claude Code event -> (tm hook event, timeout s), as in hooks.settings_snippet and route.HOOK_EVENTS
SESSION_EVENTS = {"SessionStart": ("session-start", 10), "SubagentStart": ("subagent-start", 10),
                  "SubagentStop": ("subagent-stop", 10), "Stop": ("heartbeat", 10), "SessionEnd": ("session-end", 5)}
SESSION_RE = re.compile(r"(?:^|[\s/\\\"])(?:tm(?:\.exe)?\"?|taskmem\.route|taskmem\.cli)\s+hook\s+"
                        r"(?:--client\s+claude\s+)?(session-start|subagent-start|subagent-stop|heartbeat|session-end)\b")
ROUTE_MARK = "taskmem.route"


def ours(item) -> str | None:
    """The tm event of a TaskMem Claude session-hook handler, else None."""
    if not isinstance(item, dict):
        return None
    m = SESSION_RE.search(str(item.get("command") or ""))
    return m.group(1) if m else None


def _groups(data: dict, name: str) -> list:
    hooks = data.get("hooks")
    groups = hooks.get(name) if isinstance(hooks, dict) else None
    return groups if isinstance(groups, list) else []


def _items(group) -> list:
    items = group.get("hooks") if isinstance(group, dict) else None
    return items if isinstance(items, list) else []


def find(data: dict) -> dict[str, list[str]]:
    """Claude event -> commands of TaskMem's session handlers that run that event's tm hook."""
    out: dict[str, list[str]] = {}
    for name, (event, _) in SESSION_EVENTS.items():
        cmds = [str(i.get("command")) for g in _groups(data, name) for i in _items(g) if ours(i) == event]
        if cmds:
            out[name] = cmds
    return out


def status(path: Path) -> dict:
    """Read-only: which session hooks are in this settings file. `hooks` True/False, None when unreadable."""
    res = {"settings": str(path), "exists": path.exists(), "client": "claude"}
    try:
        _, data = hi.read_settings(path)
    except (OSError, TmError, UnicodeDecodeError):
        return {**res, "hooks": None, "missing": None, "commands": {}}
    found = find(data)
    missing = [n for n in SESSION_EVENTS if n not in found]
    return {**res, "hooks": not missing, "missing": missing, "commands": found}


def _update(groups: list, event: str, command: str, timeout: int) -> bool:
    """Keep one TaskMem handler for `event` (updated unless tm-route's), drop the others. True if one was found."""
    seen, emptied = False, []
    for g in groups:
        items = _items(g)
        keep = []
        for item in items:
            if ours(item) != event:
                keep.append(item)
            elif not seen:
                if ROUTE_MARK not in str(item.get("command")):
                    item.update(type="command", command=command)
                    item.setdefault("timeout", timeout)
                keep.append(item)
                seen = True
        if len(keep) != len(items):
            g["hooks"] = keep
            if not keep:
                emptied.append(id(g))
    groups[:] = [g for g in groups if id(g) not in emptied]
    return seen


def _with_entries(data: dict, vault: str, tm_bin: str) -> dict:
    out = copy.deepcopy(data)
    hooks = out.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise TmError("E_SCHEMA", "settings `hooks` is not an object; nothing was changed")
    for name, (event, timeout) in SESSION_EVENTS.items():
        groups = hooks.get(name)
        if groups is not None and not isinstance(groups, list):
            raise TmError("E_SCHEMA", f"settings `hooks.{name}` is not a list; nothing was changed")
        command = hi.hook_command(vault, tm_bin, event)
        if not _update(groups or [], event, command, timeout):
            hooks.setdefault(name, []).append({"hooks": [{"type": "command", "command": command,
                                                          "timeout": timeout}]})
    return out


def _without_entries(data: dict) -> dict:
    out = copy.deepcopy(data)
    hooks = out.get("hooks")
    if not isinstance(hooks, dict):
        return out
    for name, (event, _) in SESSION_EVENTS.items():
        groups = hooks.get(name)
        if not isinstance(groups, list):
            continue
        kept = []
        for g in groups:
            items = _items(g)
            if any(ours(i) == event for i in items):
                g["hooks"] = [i for i in items if ours(i) != event]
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
          dry_run: bool = False, now: datetime | None = None) -> dict:
    """install (needs vault and tm_bin) or remove. The result names what changed, the diff and the backup."""
    old_text, data = hi.read_settings(path)
    if action == "install":
        if not vault or not tm_bin:
            raise TmError("E_SCHEMA", "no tm command: pass --tm-bin and set a vault (TASKMEM_VAULT / --vault)")
        new = _with_entries(data, vault, tm_bin)
    elif action == "remove":
        new = _without_entries(data)
    else:
        raise ValueError(action)
    changed = new != data
    new_text = hi.render(new, old_text) if changed else old_text
    diff = "".join(difflib.unified_diff(old_text.splitlines(True), new_text.splitlines(True),
                                        f"{path} (before)", f"{path} (after)"))
    res = {"settings": str(path), "client": "claude", "action": action, "changed": changed, "dry_run": dry_run,
           "events": list(SESSION_EVENTS), "diff": diff, "backup": None}
    if changed and not dry_run:
        res["backup"] = hi._write(path, new_text, now)
    return res
