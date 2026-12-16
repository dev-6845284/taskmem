"""`tm hooks install|remove|status --client antigravity`: TaskMem in Antigravity's three config files.

All three live in `~/.gemini/config` (`%USERPROFILE%\\.gemini\\config` on Windows; TASKMEM_AGENT_HOME replaces
the home folder, as in `tm doctor --agents`):

- `mcp_config.json`: `mcpServers.taskmem` = `{command: <taskmem-mcp>, env: {TASKMEM_VAULT}, disabled: false}`;
- `hooks.json`: the `taskmem-session` group (`SessionStart` -> `tm hook --client antigravity session-start`,
  `Stop` -> `... heartbeat`), the block `tm hooks-config --client antigravity` prints;
- `skills.json`: an `entries[]` item `{"path": "<checkout>/skill"}` (the folder holding the taskmem skills).

What counts as TaskMem's: the `taskmem` MCP server; a hook handler whose command runs `hook --client antigravity
<event>` (agent_probe.AGY_RE) under the event it belongs to, in any group; a skills entry whose path is this
checkout's `skill/`, or a missing folder with `taskmem` in its path. Everything else (other servers, Orca's hook
group, other skills, other keys, their order) is never changed. Install is idempotent and updates TaskMem's
entries in place (another tm/taskmem-mcp path or vault; `disabled: true` -> false on our server only); a tm-route
entry (`taskmem.route`) keeps its command. A skills entry pointing at another TaskMem checkout is left alone.
Remove drops only TaskMem's entries and the containers it emptied, so install + remove gives each file back byte
for byte. Writes go through hookinstall's backup + atomic replace, keeping indent and line endings.
"""
from __future__ import annotations

import copy
import difflib
import json
import os
import shutil
from datetime import datetime
from pathlib import Path

from . import hookinstall as hi
from . import skillinstall as si
from .agent_probe import AGY_RE, same_path
from .core.errors import TmError

GROUP = "taskmem-session"
EVENTS = {"SessionStart": ("session-start", 10), "Stop": ("heartbeat", 10)}   # as hooks.settings_snippet
MCP_NAME = "taskmem"
ROUTE_MARK = "taskmem.route"
FILES = {"mcp": "mcp_config.json", "hooks": "hooks.json", "skill": "skills.json"}


def config_dir() -> Path:
    """`<home>/.gemini/config`; home is TASKMEM_AGENT_HOME when set, else ~ (%USERPROFILE% on Windows)."""
    home = os.environ.get("TASKMEM_AGENT_HOME")
    return (Path(home).expanduser() if home else Path.home()) / ".gemini" / "config"


def hook_command(vault: str, tm_bin: str, event: str) -> str:
    """The hook command line, `TASKMEM_VAULT="…" <tm> hook --client antigravity <event>` (the form hooks-config has
    always printed). Which shell Antigravity runs hooks in on Windows is not verified yet, so Windows gets the same
    form for now (open in the WINDOWS ROUTE task)."""
    return f"TASKMEM_VAULT={json.dumps(vault, ensure_ascii=False)} {hi.shell_word(tm_bin)} hook --client " \
           f"antigravity {event}"


def mcp_bin(tm_bin: str, windows: bool = False) -> str:
    """taskmem-mcp from the same folder as tm (both come with one install); for a bare `tm`, the one on PATH."""
    exe = "taskmem-mcp.exe" if windows else "taskmem-mcp"
    if "/" not in tm_bin and "\\" not in tm_bin:
        return shutil.which("taskmem-mcp") or exe
    cut = max(tm_bin.rfind("/"), tm_bin.rfind("\\")) + 1     # keep the path's own separators
    return tm_bin[:cut] + exe


# ---- mcp_config.json ----------------------------------------------------------------------------------
def _servers(data: dict, create: bool = False) -> dict | None:
    servers = data.get("mcpServers")
    if servers is None and create:
        servers = data["mcpServers"] = {}
    if servers is not None and not isinstance(servers, dict):
        raise TmError("E_SCHEMA", "mcp_config.json `mcpServers` is not an object; nothing was changed")
    return servers


def _is_route(entry: dict) -> bool:
    words = [str(entry.get("command") or "")] + [str(a) for a in entry.get("args") or []
                                                 if isinstance(entry.get("args"), list)]
    return any(ROUTE_MARK in w or Path(w).stem == "tm-route" for w in words)


def mcp_install(data: dict, vault: str, command: str) -> dict:
    out = copy.deepcopy(data)
    servers = _servers(out, create=True)
    entry = servers.get(MCP_NAME)
    if not isinstance(entry, dict):
        servers[MCP_NAME] = {"command": command, "env": {"TASKMEM_VAULT": vault}, "disabled": False}
        return out
    if entry.get("disabled") is True:
        entry["disabled"] = False
    if entry.get("enabled") is False:
        entry["enabled"] = True
    if _is_route(entry):
        return out
    if entry.get("command") != command:
        entry["command"] = command
        entry.pop("args", None)
    env = entry.get("env")
    if not isinstance(env, dict):
        entry["env"] = env = {}
    env["TASKMEM_VAULT"] = vault
    return out


def mcp_remove(data: dict) -> dict:
    out = copy.deepcopy(data)
    servers = _servers(out)
    if servers and MCP_NAME in servers:
        del servers[MCP_NAME]
        if not servers:
            del out["mcpServers"]
    return out


def mcp_find(data: dict) -> dict | None:
    servers = data.get("mcpServers")
    entry = servers.get(MCP_NAME) if isinstance(servers, dict) else None
    return entry if isinstance(entry, dict) else None


# ---- hooks.json ---------------------------------------------------------------------------------------
def ours(item, event: str) -> bool:
    """Is this a TaskMem handler for the Antigravity `event` (SessionStart, Stop)?"""
    m = AGY_RE.search(str(item.get("command") or "")) if isinstance(item, dict) else None
    return bool(m) and EVENTS[event][0] == m.group(1)


def _slots(data: dict, event: str):
    """(list, index, name, matcher) of every handler under `event` in every group: `list` holds the handler,
    `name` is the group, `matcher` the matcher group (`{"hooks": [...]}`) around it, or None."""
    for name, group in data.items():
        items = group.get(event) if isinstance(group, dict) else None
        for i, item in enumerate(items if isinstance(items, list) else []):
            if isinstance(item, dict) and isinstance(item.get("hooks"), list):
                yield from ((item["hooks"], j, name, item) for j in range(len(item["hooks"])))
            else:
                yield items, i, name, None


def hooks_find(data: dict) -> dict[str, list[str]]:
    """Antigravity event -> commands of TaskMem's handlers on it (only events that have one)."""
    out: dict[str, list[str]] = {}
    for event in EVENTS:
        cmds = [str(s[0][s[1]]["command"]) for s in _slots(data, event) if ours(s[0][s[1]], event)]
        if cmds:
            out[event] = cmds
    return out


def _prune(data: dict, event: str, name: str, matcher: dict | None) -> None:
    """Drop the matcher group, event list and group that a removal just emptied (only those)."""
    group = data[name]
    if matcher is not None and not matcher["hooks"]:
        del group[event][next(k for k, i in enumerate(group[event]) if i is matcher)]   # in place: later
        # (lower-index) slots still point into this list
    if not group[event]:
        del group[event]
        if not group:
            del data[name]


def _drop(data: dict, event: str, keep_first: bool) -> bool:
    """Remove TaskMem's handlers for `event` (all, or all but the first) and the containers that leaves empty.
    True if one was kept."""
    found = [s for s in _slots(data, event) if ours(s[0][s[1]], event)]
    for lst, i, name, matcher in reversed(found[1:] if keep_first else found):   # back to front: indexes hold
        del lst[i]
        if not lst:
            _prune(data, event, name, matcher)
    return keep_first and bool(found)


def hooks_install(data: dict, vault: str, tm_bin: str) -> dict:
    out = copy.deepcopy(data)
    group = out.get(GROUP)
    if group is not None and not isinstance(group, dict):
        raise TmError("E_SCHEMA", f"hooks.json `{GROUP}` is not an object; nothing was changed")
    for event, (tm_event, timeout) in EVENTS.items():
        command = hook_command(vault, tm_bin, tm_event)
        hit = next((s for s in _slots(out, event) if ours(s[0][s[1]], event)), None)
        if hit:
            item = hit[0][hit[1]]
            if ROUTE_MARK not in str(item.get("command")):
                item.update(type="command", command=command)
                item.setdefault("timeout", timeout)
            _drop(out, event, keep_first=True)
            continue
        target = out.setdefault(GROUP, {})
        if target.get(event) is not None and not isinstance(target.get(event), list):
            raise TmError("E_SCHEMA", f"hooks.json `{GROUP}.{event}` is not a list; nothing was changed")
        target.setdefault(event, []).append({"type": "command", "command": command, "timeout": timeout})
    return out


def hooks_remove(data: dict) -> dict:
    out = copy.deepcopy(data)
    for event in EVENTS:
        _drop(out, event, keep_first=False)
    return out


# ---- skills.json --------------------------------------------------------------------------------------
def _entries(data: dict, create: bool = False) -> list | None:
    entries = data.get("entries")
    if entries is None and create:
        entries = data["entries"] = []
    if entries is not None and not isinstance(entries, list):
        raise TmError("E_SCHEMA", "skills.json `entries` is not a list; nothing was changed")
    return entries


def skill_kind(entry, root: Path | None) -> str | None:
    """current (this checkout's skill/) | elsewhere (another folder holding the taskmem skill) | broken (a
    missing folder with taskmem in its path) | None (not TaskMem's)."""
    path = entry.get("path") if isinstance(entry, dict) else None
    if not isinstance(path, str) or not path:
        return None
    p = Path(path).expanduser()
    if root is not None and (same_path(p, root) or same_path(p, root / "taskmem")):
        return "current"
    if (p / "taskmem" / "SKILL.md").is_file() or (p.name == "taskmem" and (p / "SKILL.md").is_file()):
        return "elsewhere"
    if not p.exists() and "taskmem" in path.lower():
        return "broken"
    return None


def skills_install(data: dict, root: Path | None) -> dict:
    out = copy.deepcopy(data)
    if root is None:
        return out
    entries = _entries(out, create=True)
    kinds = [skill_kind(e, root) for e in entries]
    if "current" in kinds or "elsewhere" in kinds:
        return out
    if "broken" in kinds:
        entries[kinds.index("broken")]["path"] = str(root)
    else:
        entries.append({"path": str(root)})
    return out


def skills_remove(data: dict, root: Path | None) -> dict:
    out = copy.deepcopy(data)
    entries = _entries(out)
    if not entries:
        return out
    kept = [e for e in entries if skill_kind(e, root) not in ("current", "broken")]
    if len(kept) != len(entries):
        if kept:
            out["entries"] = kept
        else:
            del out["entries"]
    return out


def skill_found(data: dict, root: Path | None, folder: Path) -> str | None:
    """How the taskmem skill reaches Antigravity: folder (skills/taskmem), current, elsewhere, broken, or None."""
    if (folder / "skills" / "taskmem" / "SKILL.md").is_file():
        return "folder"
    entries = data.get("entries") if isinstance(data.get("entries"), list) else []
    kinds = [skill_kind(e, root) for e in entries]
    return next((k for k in ("current", "elsewhere", "broken") if k in kinds), None)


# ---- applying -----------------------------------------------------------------------------------------
def _one(path: Path, change, dry_run: bool, now: datetime | None) -> dict:
    old_text, data = hi.read_settings(path)
    new = change(data)
    changed = new != data
    new_text = hi.render(new, old_text) if changed else old_text
    diff = "".join(difflib.unified_diff(old_text.splitlines(True), new_text.splitlines(True),
                                        f"{path} (before)", f"{path} (after)"))
    res = {"path": str(path), "changed": changed, "diff": diff, "backup": None}
    if changed and not dry_run:
        res["backup"] = hi._write(path, new_text, now)
    return res


def _changes(action: str, vault: str | None, tm_bin: str | None, windows: bool,
             root: Path | None, folder: Path) -> dict:
    if action == "remove":
        return {"mcp": mcp_remove, "hooks": hooks_remove, "skill": lambda d: skills_remove(d, root)}
    if action != "install":
        raise ValueError(action)
    if not vault or not tm_bin:
        raise TmError("E_SCHEMA", "no tm command: pass --tm-bin and set a vault (TASKMEM_VAULT / --vault)")
    in_folder = (folder / "skills" / "taskmem" / "SKILL.md").is_file()
    return {"mcp": lambda d: mcp_install(d, vault, mcp_bin(tm_bin, windows)),
            "hooks": lambda d: hooks_install(d, vault, tm_bin),
            "skill": lambda d: d if in_folder else skills_install(d, root)}


def apply(action: str, parts=("mcp", "hooks", "skill"), vault: str | None = None, tm_bin: str | None = None,
          folder: Path | None = None, dry_run: bool = False, windows: bool | None = None,
          root: Path | None = None, now: datetime | None = None) -> dict:
    """install (needs vault and tm_bin) or remove, for the chosen parts (mcp, hooks, skill). Every file is read
    and its change built before the first write, so a broken file stops the run before anything is written."""
    folder = folder or config_dir()
    win = os.name == "nt" if windows is None else windows
    root = si.shipped_root() if root is None else root
    changes = _changes(action, vault, tm_bin, win, root, folder)
    for part in parts:                                  # validate every file first (raises E_SCHEMA, writes nothing)
        _one(folder / FILES[part], changes[part], True, now)
    files = {part: _one(folder / FILES[part], changes[part], dry_run, now) for part in parts}
    return {"client": "antigravity", "action": action, "dry_run": dry_run, "config_dir": str(folder),
            "changed": any(f["changed"] for f in files.values()), "files": files}


def status(folder: Path | None = None, root: Path | None = None) -> dict:
    """Read-only: the taskmem MCP server ({command, disabled} or None), TaskMem's hooks ({on, missing, commands})
    and how the skill is listed (skill_found). `unreadable` names the files that could not be read (their part is
    None)."""
    folder = folder or config_dir()
    root = si.shipped_root() if root is None else root
    out = {"client": "antigravity", "config_dir": str(folder), "unreadable": []}
    for part, name in FILES.items():
        try:
            _, data = hi.read_settings(folder / name)
        except (OSError, TmError, UnicodeDecodeError):
            out[part] = None
            out["unreadable"].append(part)
            continue
        if part == "mcp":
            entry = mcp_find(data)
            out["mcp"] = None if entry is None else {"command": entry.get("command"),
                                                     "disabled": entry.get("disabled") is True}
        elif part == "hooks":
            found = hooks_find(data)
            out["hooks"] = {"on": all(e in found for e in EVENTS), "missing": [e for e in EVENTS if e not in found],
                            "commands": found}
        else:
            out["skill"] = skill_found(data, root, folder)
    return out
