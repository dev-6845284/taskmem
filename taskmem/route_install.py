"""`tm-route install-claude`: points Claude Code's TaskMem MCP server, hooks and skill at tm-route.

Edits the user-level files only, each after a dated backup: `<claude-dir>/settings.json` (hooks)
and the user-scope `taskmem` MCP server, through `claude mcp add` when the `claude` command is on
PATH (safe while Claude Code runs), else by editing `~/.claude.json` (close Claude Code first).
Earlier TaskMem hooks (`tm hook …` or tm-route) are replaced, other hooks are kept.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .route import HOOK_EVENTS, MARK


def python_path() -> str:
    """This interpreter, with forward slashes: works from Git Bash and from cmd on Windows."""
    return sys.executable.replace("\\", "/")


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _write(path: Path, data: dict) -> str | None:
    backup = None
    if path.exists():
        backup = str(path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"))
        shutil.copy2(path, backup)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return backup


# -P: do not put the current folder on sys.path. Hooks and the MCP server run in the session's
# folder; one that holds a `taskmem` folder (the parent of a checkout) shadowed the installed package.
SAFE = "-P"


def _ours(group: dict) -> bool:
    return any(MARK in h.get("command", "") or " tm hook " in f" {h.get('command', '')} "
               or "/tm hook " in h.get("command", "") or "tm.exe hook " in h.get("command", "")
               for h in group.get("hooks", []))


def program(python: str) -> str:
    """Unquoted when it has no spaces: then the same line runs in Git Bash, cmd and PowerShell."""
    return f'"{python}"' if " " in python else python


def hooks_block(python: str) -> dict:
    line = f"{program(python)} {SAFE} -m {MARK} hook"
    return {event: [{"hooks": [{"type": "command", "command": f"{line} {arg}", "timeout": t}]}]
            for event, (arg, t) in HOOK_EVENTS.items()}


def merge_hooks(settings: dict, python: str) -> dict:
    hooks = settings.setdefault("hooks", {})
    for event, groups in hooks_block(python).items():
        kept = [g for g in hooks.get(event, []) if not _ours(g)]
        hooks[event] = kept + groups
    return settings


def merge_mcp(claude: dict, python: str) -> dict:
    server = {"type": "stdio", "command": python, "args": [SAFE, "-m", MARK, "mcp"]}
    claude.setdefault("mcpServers", {})["taskmem"] = server
    return claude


def add_mcp_with_cli(python: str) -> bool:
    """`claude mcp add --scope user`: safe while Claude Code runs (a running session may rewrite
    ~/.claude.json on exit and drop an entry written behind its back)."""
    claude = shutil.which("claude")
    if not claude:
        return False
    subprocess.run([claude, "mcp", "remove", "--scope", "user", "taskmem"], capture_output=True, check=False)
    done = subprocess.run([claude, "mcp", "add", "--scope", "user", "taskmem", "--", python, SAFE, "-m", MARK, "mcp"],
                          capture_output=True, check=False)
    return done.returncode == 0


def install_claude(claude_dir: Path, claude_json: Path, skill: str | None) -> int:
    python = python_path()
    settings_file = claude_dir / "settings.json"
    settings_backup = _write(settings_file, merge_hooks(_read(settings_file), python))
    if add_mcp_with_cli(python):
        claude_backup = "not touched: registered with `claude mcp add --scope user`"
    else:
        claude_backup = _write(claude_json, merge_mcp(_read(claude_json), python))
    report = {"python": python, "settings": str(settings_file), "settings_backup": settings_backup,
              "claude_json": str(claude_json), "claude_json_backup": claude_backup}
    if skill:
        target = claude_dir / "skills" / "taskmem"
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(skill, target)
        report["skill"] = str(target)
    print(json.dumps(report, indent=2))
    return 0
