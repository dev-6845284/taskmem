"""Fix ids of the agent setup check -> the exact command (or step) for this host, and the human report of
`tm doctor --agents`. Local output only: unlike the export, it may name this host's paths (tm, vault, configs).

Every fix id is `cmd` (a command to run) or `step` (something to do by hand, e.g. trust hooks in Codex). The
Antigravity ids (agy.*) are all `tm hooks install --client antigravity`, which writes the three config files; their
`manual` field keeps the by-hand edit as a fallback. TRAM shows the path-free form
(`tm doctor --agents --fix-hint <id>`) and the user's terminal prints this one.
"""
from __future__ import annotations

import json
import shlex
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from . import codex_trust, skillinstall
from .agent_check import steps_left
from .agent_probe import Host

NAMES = {"claude-code": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}
FIX_IDS = ("claude.mcp", "claude.hooks", "claude.tool_lease", "claude.skill", "codex.mcp", "codex.hooks",
           "codex.trust", "codex.skill", "agy.mcp", "agy.hooks", "agy.skill")


@dataclass
class FixContext:
    host: Host
    tm: str
    mcp: str

    def q(self, word: str) -> str:
        if self.host.windows:
            return f'"{word}"' if any(c in word for c in ' &()^%!"') else word
        return shlex.quote(word)

    def tm_cmd(self, *args: str) -> str:
        return " ".join([self.q(self.tm), "--vault", self.q(str(self.host.vault)), *args])


def context(host: Host, tm: str | None = None) -> FixContext:
    tm = tm or shutil.which("tm") or str(Path(sys.argv[0]).resolve())
    exe = "taskmem-mcp.exe" if host.windows else "taskmem-mcp"
    mcp = shutil.which("taskmem-mcp") or str(Path(tm).with_name(exe))
    return FixContext(host, tm, mcp)


def _mcp_add(c: FixContext, cli: str, scope: list[str]) -> str:
    return " ".join([cli, "mcp", "add", *scope, "taskmem", "--env", c.q(f"TASKMEM_VAULT={c.host.vault}"), "--",
                     c.q(c.mcp)])


def _agy_mcp(c: FixContext) -> str:
    entry = {"taskmem": {"command": c.mcp, "env": {"TASKMEM_VAULT": str(c.host.vault)}, "disabled": False}}
    return (f"Add this under \"mcpServers\" in {c.host.gemini_dir / 'mcp_config.json'} (or set \"disabled\" to "
            f"false on the existing entry), then restart Antigravity:\n{json.dumps(entry, indent=2)}")


def _agy_skill(c: FixContext) -> str:
    root = skillinstall.shipped_root()
    where = json.dumps({"path": str(root)}) if root else "the folder that holds TaskMem's skill/ (a repo checkout)"
    return f"Add {where} to \"entries\" in {c.host.gemini_dir / 'skills.json'}, then restart Antigravity."


def fix(fix_id: str, c: FixContext) -> dict:
    """{id, kind: cmd|step, text} for one fix id (KeyError for an unknown one)."""
    cmds = {
        "claude.mcp": lambda: _mcp_add(c, "claude", ["--scope", "user"]),
        "claude.hooks": lambda: c.tm_cmd("hooks", "install", "--client", "claude", "--no-skill"),
        "claude.tool_lease": lambda: c.tm_cmd("hooks", "install", "--tool-lease", "--no-skill"),
        "claude.skill": lambda: c.tm_cmd("hooks", "install", "--client", "claude", "--no-hooks"),
        "codex.mcp": lambda: _mcp_add(c, "codex", []),
        "codex.hooks": lambda: c.tm_cmd("hooks", "install", "--client", "codex", "--no-skill"),
        "codex.skill": lambda: c.tm_cmd("hooks", "install", "--client", "codex", "--no-hooks"),
    }
    steps = {
        "codex.trust": lambda: ("Open Codex, run /hooks, trust the TaskMem entries, then start a new Codex session "
                                f"(trust check verified with {codex_trust.VERIFIED_WITH})."),
    }
    manual = {
        "agy.mcp": lambda: _agy_mcp(c),
        "agy.hooks": lambda: (f"Run {c.tm_cmd('hooks-config', '--client', 'antigravity')} and merge its "
                              f"\"taskmem-session\" group into {c.host.gemini_dir / 'hooks.json'} (back it up "
                              "first), then restart Antigravity."),
        "agy.skill": lambda: _agy_skill(c),
    }
    if fix_id in manual:
        return {"id": fix_id, "kind": "cmd", "text": c.tm_cmd("hooks", "install", "--client", "antigravity"),
                "manual": manual[fix_id]()}
    if fix_id in cmds:
        return {"id": fix_id, "kind": "cmd", "text": cmds[fix_id]()}
    return {"id": fix_id, "kind": "step", "text": steps[fix_id]()}


def with_fixes(agents: list[dict], c: FixContext) -> list[dict]:
    """The agents with `fix_command` ({kind, text}) on each check that has a fix (the --json form)."""
    out = []
    for a in agents:
        checks = [{**ch, "fix_command": fix(ch["fix"], c)} if ch.get("fix") else ch for ch in a["checks"]]
        out.append({**a, "name": NAMES[a["client"]], "steps_left": steps_left(a), "checks": checks})
    return out


def _headline(a: dict) -> str:
    n = steps_left(a)
    state = "ready" if n == 0 else f"{n} step{'s' if n > 1 else ''} left"
    seen = f" (last hook {a['last_seen']})" if a.get("last_seen") else ""
    return f"{NAMES[a['client']]} — {state}{seen}"


def report(agents: list[dict], c: FixContext) -> str:
    """The human `tm doctor --agents` text."""
    lines = [f"Agent setup on {c.host.name} (vault {c.host.vault})"]
    if not agents:
        lines.append("No agent client found here (no claude, codex or agy on PATH, config folder or hook activity).")
    for a in agents:
        lines.append(_headline(a))
        shown = set()
        for ch in a["checks"]:
            if ch["status"] in ("ok", "n/a"):
                continue
            detail = f" ({ch['detail']})" if ch.get("detail") else ""
            lines.append(f"  {ch['id']}: {ch['status']}{detail}")
            if ch.get("fix") in shown:
                lines.append("    (the same fix as above)")
            elif ch.get("fix"):
                shown.add(ch["fix"])
                f = fix(ch["fix"], c)
                prefix = "run: " if f["kind"] == "cmd" else "do:  "
                lines.append("    " + prefix + f["text"].replace("\n", "\n         "))
            elif ch.get("detail") == "hash_rules_changed":
                lines.append("    Codex's trust rules may have changed: run /hooks in Codex to check.")
    return "\n".join(lines)
