"""`tm hooks install|remove|status --tool-lease`: add or remove TaskMem's PreToolUse hook in a Claude Code
settings file, without touching anything else in it.

TaskMem's entry is the one whose command runs `hook tool-start` (TOOL_LEASE_RE); other PreToolUse hooks
(Orca's, the user's own) are never changed. Install is idempotent: an entry that already runs the wanted
command is left alone, an outdated TaskMem command (another vault or tm path) is replaced in place. Every
write is preceded by a timestamped copy next to the file (`settings.json.bak-YYYYmmdd-HHMMSS`) and done
atomically (temp file + replace, on the symlink target when the file is a link). Key order, indent and line
endings are kept as far as JSON allows. Reading the file for `status` (and `tm export graph`) never writes.
"""
from __future__ import annotations

import copy
import difflib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from .core.errors import TmError

TOOL_LEASE_RE = re.compile(r"\bhook\s+(?:--client\s+\S+\s+)?tool-start\b")
TASKMEM_HOOK_RE = re.compile(r"\bhook\s+(?:--client\s+\S+\s+)?(session-start|heartbeat|subagent-start)\b")
EVENT = "PreToolUse"
TIMEOUT_S = 5


def default_settings(project: str | None = None) -> Path:
    """`<project>/.claude/settings.json`, else the user's (CLAUDE_CONFIG_DIR, then ~/.claude)."""
    if project is not None:
        return Path(project).expanduser() / ".claude" / "settings.json"
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base).expanduser() if base else Path.home() / ".claude") / "settings.json"


def shell_word(value: str) -> str:
    """A path as one word of the POSIX shell Claude Code runs hooks in (Git Bash on Windows): forward
    slashes, double-quoted when it has spaces or quotes."""
    value = value.replace("\\", "/")
    return json.dumps(value, ensure_ascii=False) if re.search(r"[\s\"'$`]", value) else value


def hook_command(vault: str, tm_bin: str, event: str = "tool-start") -> str:
    return f"TASKMEM_VAULT={json.dumps(vault, ensure_ascii=False)} {shell_word(tm_bin)} hook {event}"


# ---- reading ------------------------------------------------------------------------------------------
def read_settings(path: Path) -> tuple[str, dict]:
    """(text, data) of a settings file; ('', {}) when it does not exist. E_SCHEMA when it is not a JSON object."""
    if not path.exists():
        return "", {}
    with path.open(encoding="utf-8-sig", newline="") as fh:   # newline="": keep CRLF to write it back
        text = fh.read()
    try:
        data = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as exc:
        raise TmError("E_SCHEMA", f"{path} is not valid JSON ({exc}); nothing was changed") from exc
    if not isinstance(data, dict):
        raise TmError("E_SCHEMA", f"{path} does not hold a JSON object; nothing was changed")
    return text, data


def _groups(data: dict) -> list:
    hooks = data.get("hooks")
    groups = hooks.get(EVENT) if isinstance(hooks, dict) else None
    return groups if isinstance(groups, list) else []


def _commands(group) -> list[str]:
    items = group.get("hooks") if isinstance(group, dict) else None
    return [str(h.get("command") or "") for h in items or [] if isinstance(h, dict)]


def _is_tool_lease(item) -> bool:
    return isinstance(item, dict) and bool(TOOL_LEASE_RE.search(str(item.get("command") or "")))


def find_tool_lease(data: dict) -> list[str]:
    """The commands of TaskMem's PreToolUse hooks in parsed settings ([] when none)."""
    return [c for g in _groups(data) for c in _commands(g) if TOOL_LEASE_RE.search(c)]


def status(path: Path) -> dict:
    """Read-only: is the tool-lease hook in this settings file? `tool_lease` is True/False, None when unreadable."""
    try:
        _, data = read_settings(path)
    except (OSError, TmError, UnicodeDecodeError):
        return {"settings": str(path), "exists": path.exists(), "tool_lease": None, "commands": []}
    found = find_tool_lease(data)
    return {"settings": str(path), "exists": path.exists(), "tool_lease": bool(found), "commands": found}


def command_from_session_hooks(data: dict) -> str | None:
    """The tool-start command built from TaskMem's own session hooks in the same file (same vault and tm path),
    so the new entry matches how TaskMem was set up there; None when there are none."""
    hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    for groups in hooks.values():
        for g in groups if isinstance(groups, list) else []:
            for cmd in _commands(g):
                if TASKMEM_HOOK_RE.search(cmd) and "--client" not in cmd:
                    return TASKMEM_HOOK_RE.sub("hook tool-start", cmd, count=1)
    return None


# ---- changing -----------------------------------------------------------------------------------------
def _with_entry(data: dict, command: str) -> dict:
    out = copy.deepcopy(data)
    seen = False
    for g in _groups(out):
        for item in g.get("hooks") or [] if isinstance(g, dict) else []:
            if _is_tool_lease(item):
                if not seen:
                    item.update(type="command", command=command)
                    item.setdefault("timeout", TIMEOUT_S)
                seen = True
    if not seen:
        hooks = out.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise TmError("E_SCHEMA", "settings `hooks` is not an object; nothing was changed")
        hooks.setdefault(EVENT, []).append(
            {"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": TIMEOUT_S}]})
    return out


def _without_entry(data: dict) -> dict:
    out = copy.deepcopy(data)
    hooks = out.get("hooks")
    if not isinstance(hooks, dict) or not isinstance(hooks.get(EVENT), list):
        return out
    kept = []
    for g in hooks[EVENT]:
        if isinstance(g, dict) and isinstance(g.get("hooks"), list) and any(map(_is_tool_lease, g["hooks"])):
            g["hooks"] = [h for h in g["hooks"] if not _is_tool_lease(h)]
            if not g["hooks"]:
                continue
        kept.append(g)
    if kept:
        hooks[EVENT] = kept
    else:
        del hooks[EVENT]
        if not hooks:
            del out["hooks"]
    return out


def _indent(text: str) -> int | str:
    m = re.search(r"\n([ \t]+)\S", text)
    if not m:
        return 2
    return len(m.group(1)) if " " in m.group(1) else "\t"


def render(data: dict, old_text: str) -> str:
    """JSON in the old file's indent, line endings and escaping, with a final newline."""
    escaped = "\\u" in old_text and old_text.isascii()     # the file escapes non-ASCII: keep doing so
    text = json.dumps(data, indent=_indent(old_text), ensure_ascii=escaped) + "\n"
    return text.replace("\n", "\r\n") if "\r\n" in old_text else text


def _write(path: Path, text: str, now: datetime | None) -> str | None:
    """Back up (when the file exists), then replace atomically. Returns the backup path."""
    target = path.resolve() if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if target.exists():
        stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
        backup = target.with_name(f"{target.name}.bak-{stamp}")
        n = 1
        while backup.exists():
            backup, n = target.with_name(f"{target.name}.bak-{stamp}-{n}"), n + 1
        shutil.copy2(target, backup)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        if backup:
            shutil.copymode(backup, tmp)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return str(backup) if backup else None


def apply(path: Path, action: str, command: str | None = None, dry_run: bool = False,
          now: datetime | None = None) -> dict:
    """install (needs `command`, else the one derived from TaskMem's session hooks) or remove. The result names
    what changed, the unified diff, and the backup."""
    old_text, data = read_settings(path)
    if action == "install":
        command = command or command_from_session_hooks(data)
        if not command:
            raise TmError("E_SCHEMA", "no tm command: pass --tm-bin or set a vault (TASKMEM_VAULT / --vault)")
        new = _with_entry(data, command)
    elif action == "remove":
        new = _without_entry(data)
    else:
        raise ValueError(action)
    changed = new != data
    new_text = render(new, old_text) if changed else old_text
    diff = "".join(difflib.unified_diff(old_text.splitlines(True), new_text.splitlines(True),
                                        f"{path} (before)", f"{path} (after)"))
    res = {"settings": str(path), "action": action, "changed": changed, "dry_run": dry_run,
           "command": command, "diff": diff, "backup": None}
    if changed and not dry_run:
        res["backup"] = _write(path, new_text, now)
    return res
