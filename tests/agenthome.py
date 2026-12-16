"""A fake home with healthy TaskMem setups for Claude Code, Codex and Antigravity (synthetic paths only), for
the agent setup check tests. `make_home` returns the Host the check reads it through."""
from __future__ import annotations

import json
from pathlib import Path

from taskmem import codex_trust
from taskmem import hookinstall as hi
from taskmem import hookinstall_claude as hcl
from taskmem import skillinstall as si
from taskmem.agent_check import host_for
from taskmem.hooks import CODEX_EVENTS, codex_handler, settings_snippet

ORCA = {"hooks": [{"type": "command", "command": 'if [ -n "${HOME-}" ]; then "$HOME/.orca/agent-hooks/hook.sh"; fi',
                   "timeout": 10}]}
CLIS = {"claude", "codex", "agy"}


def fake_tm(home: Path) -> Path:
    tm = home / "opt" / "tm bin" / "tm"
    tm.parent.mkdir(parents=True, exist_ok=True)
    tm.write_text("#!/bin/sh\n", encoding="utf-8")
    tm.chmod(0o755)
    (tm.parent / "taskmem-mcp").write_text("#!/bin/sh\n", encoding="utf-8")
    (tm.parent / "taskmem-mcp").chmod(0o755)
    return tm


def write_json(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _mcp(tm: Path, vault: Path) -> dict:
    return {"type": "stdio", "command": str(tm.parent / "taskmem-mcp"), "env": {"TASKMEM_VAULT": str(vault)}}


def claude_setup(home: Path, vault: Path, tm: Path) -> None:
    write_json(home / ".claude.json", {"mcpServers": {"taskmem": _mcp(tm, vault)}, "oauthAccount": {"x": "TOKEN-1"}})
    path = write_json(home / ".claude" / "settings.json", {"hooks": {"SessionStart": [ORCA], "PreToolUse": [ORCA]}})
    hcl.apply(path, "install", str(vault), str(tm))
    hi.apply(path, "install", hi.hook_command(str(vault), str(tm)))
    si.install(home / ".claude" / "skills")


def trust_toml(hooks_path: Path, doc: dict, mcp: dict | None, skip: set = frozenset(), windows: bool = False) -> str:
    lines = []
    if mcp:
        lines += ["[mcp_servers.taskmem]", f"command = {json.dumps(mcp['command'])}",
                  "[mcp_servers.taskmem.env]", f"TASKMEM_VAULT = {json.dumps(mcp['env']['TASKMEM_VAULT'])}"]
    for event, groups in doc["hooks"].items():
        for gi, g in enumerate(groups):
            for ii, h in enumerate(g["hooks"]):
                key = f"{hooks_path}:{codex_trust.label(event)}:{gi}:{ii}"
                if key in skip:
                    continue
                lines += [f"[hooks.state.{json.dumps(key)}]",
                          f"trusted_hash = {json.dumps(codex_trust.hook_hash(event, g, h, windows))}"]
    return "\n".join(lines) + "\n"


def codex_setup(home: Path, vault: Path, tm: Path, windows: bool = False) -> Path:
    hooks_path = home / ".codex" / "hooks.json"
    doc = {"hooks": {name: [ORCA, {"hooks": [codex_handler(str(vault), str(tm), ev, t, windows)]}]
                     for name, (ev, t) in CODEX_EVENTS.items()}}
    write_json(hooks_path, doc)
    (home / ".codex" / "config.toml").write_text(trust_toml(hooks_path, doc, _mcp(tm, vault), windows=windows),
                                                  encoding="utf-8")
    si.install(home / ".codex" / "skills")
    return hooks_path


def agy_setup(home: Path, vault: Path, tm: Path) -> None:
    cfg = home / ".gemini" / "config"
    write_json(cfg / "mcp_config.json", {"mcpServers": {"taskmem": {**_mcp(tm, vault), "disabled": False}}})
    hooks = settings_snippet(str(vault), str(tm), client="antigravity", windows=False)
    hooks["orca-status"] = {"PreToolUse": [ORCA]}
    write_json(cfg / "hooks.json", hooks)
    write_json(cfg / "skills.json", {"entries": [{"path": str(si.shipped_root())}]})


def make_home(tmp_path: Path, vault: Path, clis=CLIS, windows: bool = False, which=None):
    home = tmp_path / "home"
    tm = fake_tm(home)
    claude_setup(home, vault, tm)
    codex_setup(home, vault, tm, windows)
    agy_setup(home, vault, tm)
    which = which or (lambda n: f"/fake/bin/{n}" if n in clis else None)
    return host_for(vault, home=home, env={}, which=which, windows=windows, name="host-a"), tm


def by_id(agent: dict) -> dict:
    return {c["id"]: (c["status"], c.get("detail"), c.get("fix")) for c in agent["checks"]}
