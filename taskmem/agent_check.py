"""Per-agent setup check (`tm doctor --agents`, `producer.agents` in `tm export graph`). Read-only, files only.

For each agent client found on this host (Claude Code, Codex, Antigravity) it checks, from config files alone
(never `claude mcp list` / `codex mcp list`, which start the servers):

- `mcp`: the `taskmem` MCP server is registered (user scope), enabled, its command exists, its vault is this one;
- `hooks`: TaskMem's session hooks are all there and run an existing tm on this vault (tm-route: route.json);
- `hook_trust` (Codex): Codex trusts those hooks (codex_trust.py);
- `skill`: the taskmem skill is in the client's skills folder (skillinstall.skill_status; Antigravity: skills.json);
- `tool_lease` (Claude Code, Codex): the PreToolUse tool-start hook.

A client is shown when `detected` is not empty: its CLI is on PATH (`cli`), its config folder exists (`config`),
hooks.jsonl has rows from it (`hooks_seen`) or the vault has a session node of it (`sessions`). Each check has a
`status` (ok | missing | outdated | unknown | n/a), maybe a `detail` from a closed list and, when something is
to do, a `fix` id (agent_fix.py turns it into a command). One client's failure makes only its checks `unknown`.
`public()` keeps only those fields: no paths, commands, hashes or tokens ever reach the export.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from . import agent_probe as ap
from . import codex_trust, skillinstall
from . import hookinstall as hi
from . import hookinstall_claude as hcl
from .agent_probe import Host, Unreadable, check
from .core.vault import TM_DIR, TM_STATE_DIR

CLIENTS = ("claude-code", "codex", "antigravity")
CHECKS = ("mcp", "hooks", "hook_trust", "skill", "tool_lease")
STATUSES = ("ok", "missing", "outdated", "unknown", "n/a")
DETAILS = {"tm_missing", "other_vault", "partial", "routed", "remote", "untrusted", "modified", "disabled",
           "hash_rules_changed", "linked", "copy", "broken_link", "cmd_missing"}
SOURCES = ("cli", "config", "hooks_seen", "sessions")
FIX = {("claude-code", "mcp"): "claude.mcp", ("claude-code", "hooks"): "claude.hooks",
       ("claude-code", "skill"): "claude.skill", ("claude-code", "tool_lease"): "claude.tool_lease",
       ("codex", "mcp"): "codex.mcp", ("codex", "hooks"): "codex.hooks", ("codex", "hook_trust"): "codex.trust",
       ("codex", "skill"): "codex.skill", ("codex", "tool_lease"): "codex.hooks",
       ("antigravity", "mcp"): "agy.mcp", ("antigravity", "hooks"): "agy.hooks", ("antigravity", "skill"): "agy.skill"}
CLI_NAMES = {"claude-code": ("claude",), "codex": ("codex",), "antigravity": ("agy", "antigravity")}
NODE_CLIENT = {"claude": "claude-code", "codex": "codex", "agy": "antigravity"}
CLIENT_LINE = re.compile(r"^client:\s*[\"']?([a-z-]+)", re.M)
LOG_MAX = 2_000_000


# ---- one probe per client: check id -> {status, detail?} ------------------------------------------------
def claude_probe(h: Host) -> dict:
    claude = ap.read_json(h.claude_json) or {}
    servers = claude.get("mcpServers") if isinstance(claude.get("mcpServers"), dict) else {}
    out = {"mcp": ap.mcp_check(h, servers.get("taskmem"))}
    settings = ap.read_json(h.claude_dir / "settings.json") or {}
    found = ap.by_event(ap.scan(settings, hcl.SESSION_RE), {n: ev for n, (ev, _) in hcl.SESSION_EVENTS.items()})
    out["hooks"] = ap.hooks_check(h, list(hcl.SESSION_EVENTS), found)
    out["hook_trust"] = check("n/a")
    out["skill"] = ap.skill_check(skillinstall.skill_status("claude", skills_dir=h.claude_dir / "skills"))
    out["tool_lease"] = ap.tool_lease_check(h, hi.find_tool_lease(settings))
    return out


def _codex_trust(h: Host, hooks_doc: dict, config: dict) -> dict:
    handlers = codex_trust.handlers(h.codex_home / "hooks.json", hooks_doc, config, h.windows)
    res = codex_trust.summarize(handlers, lambda x: bool(ap.CODEX_RE.search(x["command"])))
    return check(res["status"], res.get("detail"))


def codex_probe(h: Host) -> dict:
    config = ap.read_toml(h.codex_home / "config.toml") or {}
    servers = config.get("mcp_servers") if isinstance(config.get("mcp_servers"), dict) else {}
    out = {"mcp": ap.mcp_check(h, servers.get("taskmem"))}
    hooks_doc = ap.read_json(h.codex_home / "hooks.json") or {}
    found = ap.scan(hooks_doc, ap.CODEX_RE, h.windows)
    out["hooks"] = ap.hooks_check(h, list(ap.CODEX_SESSION), ap.by_event(found, ap.CODEX_SESSION))
    out["hook_trust"] = _codex_trust(h, hooks_doc, config) if out["hooks"]["status"] != "missing" else check("unknown")
    info = skillinstall.skill_status("codex", skills_dir=h.codex_home / "skills")
    if info["status"] == "missing":   # Codex also reads ~/.agents/skills
        other = skillinstall.skill_status("codex", skills_dir=h.home / ".agents" / "skills")
        info = other if other["status"] != "missing" else info
    out["skill"] = ap.skill_check(info)
    out["tool_lease"] = ap.tool_lease_check(h, ap.by_event(found, {"PreToolUse": "tool-start"}).get("PreToolUse", []))
    return out


def _agy_skill(h: Host) -> dict:
    """Antigravity lists skill folders (or folders of skills) in skills.json `entries[].path`."""
    if (h.gemini_dir / "skills" / "taskmem" / "SKILL.md").is_file():
        return check("ok", "linked")
    doc = ap.read_json(h.gemini_dir / "skills.json") or {}
    entries = doc.get("entries") if isinstance(doc.get("entries"), list) else []
    paths = [Path(str(e.get("path"))).expanduser() for e in entries if isinstance(e, dict) and e.get("path")]
    for p in paths:
        if (p / "taskmem" / "SKILL.md").is_file() or (p.name == "taskmem" and (p / "SKILL.md").is_file()):
            return check("ok", "linked")
    if any(p.name in ("skill", "taskmem") and not p.exists() for p in paths):
        return check("outdated", "broken_link")
    return check("missing")


def agy_probe(h: Host) -> dict:
    mcp = ap.read_json(h.gemini_dir / "mcp_config.json") or {}
    servers = mcp.get("mcpServers") if isinstance(mcp.get("mcpServers"), dict) else {}
    out = {"mcp": ap.mcp_check(h, servers.get("taskmem"))}
    found: dict[str, list[str]] = {}
    for event, cmd in ap.walk_commands(ap.read_json(h.gemini_dir / "hooks.json") or {}):
        m = ap.AGY_RE.search(cmd)
        if m and ap.AGY_EVENTS.get(event) == m.group(1):
            found.setdefault(event, []).append(cmd)
    out["hooks"] = ap.hooks_check(h, list(ap.AGY_EVENTS), found)
    out["hook_trust"] = check("n/a")
    out["skill"] = _agy_skill(h)
    out["tool_lease"] = check("n/a")
    return out


PROBES = {"claude-code": claude_probe, "codex": codex_probe, "antigravity": agy_probe}


# ---- detection ----------------------------------------------------------------------------------------
ROW_TS = re.compile(rb'"ts":\s*"([^"]{10,40})"')
ROW_CLIENT = re.compile(rb'"client":\s*"([a-z-]+)"')
ROW_NODE = re.compile(rb'"node":\s*"(?:ses|sub)-(claude|codex|agy)-')
ROW_HOST = re.compile(rb'"host":\s*"([^"]*)"')


def log_rows(vault: Path) -> list[dict]:
    """{ts, client, host} of each row of TaskMem/.tm/hooks.jsonl (capped at ~1 MB by the hooks) whose client is
    known: from `client`, else from the node id. Regexes, not json.loads: the whole file takes ~2 ms."""
    path = Path(vault) / TM_DIR / TM_STATE_DIR / "hooks.jsonl"
    try:
        with path.open("rb") as fh:
            fh.seek(max(0, path.stat().st_size - LOG_MAX))
            lines = fh.read().splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        ts, cl, node = ROW_TS.search(line), ROW_CLIENT.search(line), ROW_NODE.search(line)
        client = cl.group(1).decode() if cl and cl.group(1).decode() in CLIENTS else None
        client = client or (NODE_CLIENT[node.group(1).decode()] if node else None)
        if ts and client:
            host = ROW_HOST.search(line)
            rows.append({"ts": ts.group(1).decode(errors="replace"), "client": client,
                         "host": host.group(1).decode(errors="replace") if host else None})
    return rows


def last_seen(rows: list[dict], host: str) -> dict[str, str]:
    """client -> newest row time on this host (rows written before rows had a host count too)."""
    out: dict[str, str] = {}
    for row in rows:
        client, ts = row["client"], row["ts"]
        if row["host"] in (None, host) and ts > out.get(client, ""):
            out[client] = ts
    return out


def session_clients(vault: Path) -> set[str]:
    """Clients of the session/sub nodes in the vault (live work only: nodes vanish after their session)."""
    out = set()
    for p in (Path(vault) / "TaskMem").glob("*/Sessions/*.md"):
        try:
            with p.open(encoding="utf-8", errors="replace") as fh:
                m = CLIENT_LINE.search(fh.read(2048))
        except OSError:
            continue
        if m and m.group(1) in CLIENTS:
            out.add(m.group(1))
    return out


def _config_dir(h: Host, client: str) -> Path:
    return {"claude-code": h.claude_dir, "codex": h.codex_home, "antigravity": h.gemini_dir}[client]


def detected(h: Host, client: str, seen: dict, sessions: set) -> list[str]:
    out = []
    if any(h.which(n) for n in CLI_NAMES[client]):
        out.append("cli")
    if _config_dir(h, client).is_dir() or (client == "claude-code" and h.claude_json.is_file()):
        out.append("config")
    if client in seen:
        out.append("hooks_seen")
    if client in sessions:
        out.append("sessions")
    return out


# ---- the check ----------------------------------------------------------------------------------------
def host_for(vault: Path, home: Path | None = None, env: dict | None = None, which=None,
             windows: bool | None = None, name: str | None = None) -> Host:
    """This host's paths. `home` defaults to TASKMEM_AGENT_HOME (tests point it at a fake home), else ~."""
    kw = {} if name is None else {"name": name}
    env = dict(os.environ) if env is None else env
    home = home or env.get("TASKMEM_AGENT_HOME") or Path.home()
    return Host(vault=Path(vault), home=Path(home), env=env, which=which or shutil.which,
                windows=os.name == "nt" if windows is None else windows, **kw)


def _checks(client: str, results: dict) -> list[dict]:
    out = []
    for cid in CHECKS:
        c = {"id": cid, **results.get(cid, check("unknown"))}
        if c["status"] in ("missing", "outdated") and (client, cid) in FIX:
            c["fix"] = FIX[(client, cid)]
        out.append(c)
    return out


def check_agents(vault: Path, host: Host | None = None) -> list[dict]:
    """One entry per detected client: {client, detected, last_seen, checks}. Never raises for a client."""
    h = host or host_for(vault)
    seen, sessions = last_seen(log_rows(h.vault), h.name), session_clients(h.vault)
    agents = []
    for client in CLIENTS:
        why = detected(h, client, seen, sessions)
        if not why:
            continue
        try:
            results = PROBES[client](h)
        except (Unreadable, OSError, ValueError, TypeError, KeyError, AttributeError):
            results = {}
        if client != "codex":
            results.setdefault("hook_trust", check("n/a"))
        if client == "antigravity":
            results.setdefault("tool_lease", check("n/a"))
        agents.append({"client": client, "detected": why, "last_seen": seen.get(client),
                       "checks": _checks(client, results)})
    return agents


def os_name(platform: str | None = None) -> str:
    """linux | darwin | windows (`producer.os`: picks the shape of fix commands); other platforms as named."""
    p = platform or sys.platform
    return "windows" if p.startswith(("win", "cygwin", "msys")) else ("linux" if p.startswith("linux") else p)


def steps_left(agent: dict) -> int:
    return sum(1 for c in agent["checks"] if c.get("fix"))


def public(agents: list[dict]) -> list[dict]:
    """The export form: closed values only (unknown ids, statuses and details are dropped, not passed on)."""
    out = []
    for a in agents:
        if a.get("client") not in CLIENTS:
            continue
        checks = []
        for c in a.get("checks", []):
            if c.get("id") not in CHECKS or c.get("status") not in STATUSES:
                continue
            item = {"id": c["id"], "status": c["status"]}
            if c.get("detail") in DETAILS:
                item["detail"] = c["detail"]
            if c.get("fix") in FIX.values():
                item["fix"] = c["fix"]
            checks.append(item)
        ts = a.get("last_seen")
        out.append({"client": a["client"], "detected": [d for d in a.get("detected", []) if d in SOURCES],
                    "last_seen": ts if isinstance(ts, str) and re.fullmatch(r"[\dT:.Z+-]{10,35}", ts) else None,
                    "checks": checks})
    return out
