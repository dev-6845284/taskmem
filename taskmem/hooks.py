"""Claude Code, OpenAI Codex & Antigravity/Gemini hook handlers: `tm hook <event>` (Design.md §7).

Contract with Claude Code: the hook payload arrives as JSON on stdin; for SessionStart and
SubagentStart we print `hookSpecificOutput.additionalContext` JSON on stdout. Codex (`--client codex`)
uses the same stdin fields and output (its hooks.json events mirror Claude's), so only the node's
ai/client, the sub-agent transcript and the SessionEnd time budget differ. Hooks must never
break a session, so every failure is logged to `TaskMem/.tm/hook.log` and the exit code is 0.
With no vault configured (no --vault, no TASKMEM_VAULT) every hook is a silent no-op.

Every payload's routing fields (no prompt or message text) are appended to `.tm/hooks.jsonl`,
which is how assumption A1 is checked: for SubagentStart, does `session_id` name the parent?
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .core import links
from .core.clock import local_today, now_iso, utc_now
from .core.ops import claim as cl
from .core.ops import revive as rv
from .core.ops import session as ses
from .core.ops import sweep as sw
from .core.ops.summarize import archive_plan
from .core.ops.upkeep import wave_archive_plan
from .core.store import Store
from .core.taskstore import TaskStore
from .core.vault import TM_DIR, TM_STATE_DIR
from .skillinstall import outdated_warning

LOG_KEYS = ("hook_event_name", "session_id", "agent_id", "agent_type", "source", "reason",
            "transcript_path", "agent_transcript_path", "cwd", "stop_hook_active")
LOG_MAX_BYTES = 1_000_000
HOOK_LOCK_TIMEOUT_S = 3.0  # SessionEnd has a short budget; never wait the full 5 s
TOOL_LOCK_TIMEOUT_S = 1.0  # PreToolUse runs before every tool call: a busy lock skips one renewal
CODEX_END_LOCK_TIMEOUT_S = 1.5  # Codex kills SessionEnd hooks after at most 3 s (default 1 s)


def _state_dir(vault: Path) -> Path:
    d = vault / TM_DIR / TM_STATE_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _append_capped(path: Path, line: str):
    try:
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            keep = path.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
            path.write_text("\n".join(keep) + "\n", encoding="utf-8")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line.rstrip("\n") + "\n")
    except OSError:
        pass


def _record(vault: Path, event: str, payload: dict, extra: dict | None = None):
    row = {"ts": now_iso(), "event": event}
    row.update({k: payload.get(k) for k in LOG_KEYS if k in payload})
    row.update(extra or {})
    _append_capped(_state_dir(vault) / "hooks.jsonl", json.dumps(row, ensure_ascii=False))


def _context(event_name: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}


def _a1(store: Store, payload: dict) -> dict:
    """Evidence for A1: is SubagentStart's session_id the parent (main) session?"""
    sid = payload.get("session_id") or ""
    tp = payload.get("transcript_path") or ""
    parts = tp.replace("\\", "/").split("/")   # Windows transcripts arrive with backslashes, also over SSH
    return {"a1_transcript_is_main": bool(tp) and parts[-1].rsplit(".", 1)[0] == sid and "subagents" not in parts,
            "a1_parent_node_known": ses.find_by_session_id(store, sid) is not None}


def _archive_hint(store: Store, realm: str, now: datetime | None = None, client=None) -> str:
    """§5: the archive plans run on SessionStart at most once a day per realm; '' when nothing is due.
    Waves are checked only with a task client; a failure there drops just the wave part."""
    stamp = store.state_dir / f"last_archive_plan-{realm}"
    today = local_today(now)
    if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == today:
        return ""
    due = archive_plan(store, realm, now=now)
    store.state_dir.mkdir(parents=True, exist_ok=True)
    stamp.write_text(today, encoding="utf-8")
    text = ""
    if due:
        names = ", ".join(f"{d['target']} ({d['reason']})" for d in due[:3])
        text = (f" Memory upkeep due in realm {realm}: {names}. When convenient, run taskmem "
                "memory_summarize(target, mode='plan'), write the bullets, then commit.")
    try:
        waves = wave_archive_plan(store, client, realm, now) if client is not None else []
    except Exception:  # noqa: BLE001 - an unreadable task note: the memory hint still counts
        waves = []
    if waves:
        names = ", ".join(f"{w['wave']} (closed {w['last_completed']})" for w in waves[:3])
        text += (f" Closed waves due for archiving in realm {realm}: {names}. When convenient, run taskmem "
                 "wave_archive(wave_id, mode='plan'), write the bullets, then commit.")
    return text


@dataclass
class _Call:
    """One hook invocation: the payload plus where to write and log."""
    store: Store
    vault: Path
    event: str
    payload: dict
    now: datetime | None
    client: str = "claude"

    @property
    def ai(self) -> str:
        """Model family: from the payload's model name when it has one, else the client's default."""
        hint = str(self.payload.get("model") or "").lower()
        return next((f for f in AI_FAMILIES if f in hint), CLIENT_AI.get(self.client, self.client))

    @property
    def client_name(self) -> str:
        return CLIENT_NAME.get(self.client, self.client)

    @property
    def sid(self) -> str | None:
        return self.payload.get("session_id")

    @property
    def cwd(self) -> str | None:
        return self.payload.get("cwd") or None

    @property
    def transcript(self) -> str | None:
        return self.payload.get("transcript_path") or None

    def record(self, **extra):
        # client + host on every row: `tm doctor --agents` reads per-client last activity on this host
        _record(self.vault, self.event, self.payload, {"client": self.client_name, "host": ses.this_host(), **extra})

    def guarded(self, error_key: str, fn):
        """Run a side job (sweep, upkeep hint) whose failure must not cost the session its node."""
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            self.record(**{error_key: f"{type(exc).__name__}: {exc}"})
            return None


def _on_session_start(c: _Call) -> dict:
    node = ses.session_start(c.store, c.sid, cwd=c.cwd, transcript=c.transcript,
                             source=c.payload.get("source"), ai=c.ai, client=c.client_name, now=c.now)
    c.record(node=node["node"], created=node["created"], ai=node.get("ai"), client=node.get("client"))
    c.guarded("sweep_error", lambda: sw.maybe_sweep(c.store, now=c.now))
    text = (f"TaskMem session node: {node['node']} (realm {node['realm']}; ai {node['ai']}; client {node['client']}). "
            "When you start "
            f"work on a task, call taskmem session_attach(node=\"{node['node']}\", "
            "task_id=…); finish it with task_done.")
    text += c.guarded("archive_plan_error", lambda: _archive_hint(
        c.store, node["realm"], c.now, TaskStore(c.store))) or ""
    text += outdated_warning(c.client) if c.client in ("claude", "codex") else ""   # stat-cheap, never raises
    return _context("SessionStart", text)


def _on_subagent_start(c: _Call) -> dict | None:
    agent_id = c.payload.get("agent_id")
    if not agent_id or not c.payload.get("agent_type"):
        c.record(skipped="internal agent (no agent_id/agent_type)")
        return None
    a1 = _a1(c.store, c.payload)
    # Codex: a sub-agent has its own rollout, named only at SubagentStop (agent_transcript_path); Claude Code's
    # <main>/<session>/subagents/agent-<id>.jsonl guess would point nowhere, so the sub starts without one.
    transcript = None if c.client == "codex" else c.transcript
    node = ses.session_start(c.store, c.sid, cwd=c.cwd, transcript=transcript, agent_id=agent_id,
                             agent_type=c.payload.get("agent_type"), ai=c.ai, client=c.client_name, now=c.now)
    c.record(node=node["node"], parent=node.get("parent"), ai=node.get("ai"), client=node.get("client"), **a1)
    return _context("SubagentStart",
                    f"TaskMem session node: {node['node']} (realm {node['realm']}; ai {node['ai']}; "
                    f"client {node['client']}; parent: {node.get('parent')}). "
                    f"If your brief names a task id, call taskmem session_attach(node=\"{node['node']}\", "
                    "task_id=…) before working on it; if it fails with E_CONFLICT because your parent holds "
                    "the task, retry with shared=true. Pass node=… on task_update, task_done and memory_add.")


def _on_subagent_stop(c: _Call) -> None:
    sub = ses.find_by_agent_id(c.store, c.payload.get("agent_id") or "")
    if sub is None:  # internal agents, or a sub started before the hooks were installed
        c.record(skipped="no node for agent_id")
        return
    ses.session_end(c.store, sub.basename, reason="subagent-stop", now=c.now,
                    transcript=c.payload.get("agent_transcript_path"))
    c.record(node=sub.basename)


def _on_heartbeat(c: _Call) -> None:
    note = ses.find_by_session_id(c.store, c.sid)
    if note is None:  # hooks installed mid-session, or the node was swept: (re)create it
        node = ses.session_start(c.store, c.sid, cwd=c.cwd, transcript=c.transcript,
                                 source="heartbeat", ai=c.ai, client=c.client_name, now=c.now)
        c.record(node=node["node"], created=True, ai=node.get("ai"), client=node.get("client"))
    elif not ses.session_heartbeat(c.store, note.basename, now=c.now, ai=c.ai,
                                   client=c.client_name).get("skipped"):
        c.record(node=note.basename, ai=c.ai, client=c.client_name)
    c.guarded("sweep_error", lambda: sw.maybe_sweep(c.store, now=c.now))


def _on_tool_start(c: _Call) -> None:
    """PreToolUse: a tool is about to run, so extend the holding node's lease to LEASE_TOOL_MIN. Nodes whose
    lease still ends more than TOOL_SKIP_MIN ahead are skipped without the lock (most calls write nothing).
    Inside a sub-agent the payload names it (agent_id); without one, the session and its live sub-agents that
    hold a task are renewed. One scan of the session notes; a session with no live node is revived."""
    agent_id, nodes = c.payload.get("agent_id"), list(ses.iter_nodes(c.store))
    main = next((n for n in nodes if n.meta.get("kind") == "session" and n.meta.get("session_id") == c.sid), None)
    sub = next((n for n in nodes if n.meta.get("kind") == "sub" and n.meta.get("agent_id") == agent_id),
               None) if agent_id else None
    if _revive_if_gone(c, main, sub) or (main is None and not agent_id):
        return                                   # a revived node holds no task: nothing to renew
    targets = [sub] if agent_id else [main, *(n for n in nodes if n.meta.get("kind") == "sub" and links.target(
        n.meta.get("parent")) == main.basename and n.meta.get("state") == "live")]
    now = utc_now(c.now)
    renewed = [n.basename for n in targets if n is not None and cl.tool_renewal_due(n.meta, now)
               and cl.renew(c.store, n, cl.LEASE_TOOL_MIN, now=now)]
    if renewed:
        c.record(renewed=renewed)


def _revive_if_gone(c: _Call, main, sub) -> bool:
    """HOOK REVIVE (core/ops/revive.py): no lock and no write while the nodes are live; True when revived."""
    if not rv.gone(main, sub, c.payload.get("agent_id"), c.payload.get("agent_type")):
        return False
    revived = c.guarded("revive_error", lambda: rv.revive_call(c.store, c.payload, c.event, c.client,
                                                               c.client_name, c.ai, c.now))
    if revived:
        c.record(revived=revived, ai=c.ai, client=c.client_name)
    return bool(revived)


def _on_session_end(c: _Call) -> None:
    note = ses.find_by_session_id(c.store, c.sid)
    if note is None:
        c.record(skipped="no node for session_id")
        return
    res = ses.session_end(c.store, note.basename, reason=c.payload.get("reason") or "", now=c.now)
    c.record(node=note.basename, ended_nodes=res["ended_nodes"])


HANDLERS = {
    "session-start": _on_session_start,
    "subagent-start": _on_subagent_start,
    "subagent-stop": _on_subagent_stop,
    "heartbeat": _on_heartbeat,
    "session-end": _on_session_end,
    "tool-start": _on_tool_start,
}
EVENTS = tuple(HANDLERS)
CLIENTS = ("claude", "antigravity", "codex")
CLIENT_AI = {"claude": "claude", "antigravity": "gemini", "codex": "gpt"}           # default model family
CLIENT_NAME = {"claude": "claude-code", "antigravity": "antigravity", "codex": "codex"}  # the node's `client`
AI_FAMILIES = ("claude", "gemini", "gpt")
MODEL_KEYS = ("model", "modelName", "modelId", "model_id")          # Antigravity: the model it runs


def _expand(value: str | None) -> str | None:
    return str(Path(value).expanduser()) if value else None


def _normalize_payload(payload: dict, client: str, event: str) -> dict:
    if client != "antigravity":
        return payload
    workspaces = payload.get("workspacePaths") or []
    raw_cwd = payload.get("cwd") or (workspaces[0] if workspaces else None)
    default_event = "SessionStart" if event == "session-start" else "Stop"
    out = {
        "hook_event_name": payload.get("hookEventName") or default_event,
        "session_id": payload.get("conversationId") or payload.get("session_id"),
        "cwd": _expand(raw_cwd),
        "transcript_path": _expand(payload.get("transcriptPath")),
        "model": next((str(payload[k]) for k in MODEL_KEYS if payload.get(k)), None),
    }
    if event == "session-start":
        out["source"] = "startup"
    return out


def _format_output(event: str, out: dict | None, client: str) -> dict | None:
    if client != "antigravity":
        return out
    if event == "heartbeat":
        return {"decision": "allow"}
    if out:
        text = (out.get("hookSpecificOutput") or {}).get("additionalContext") or ""
        if text:
            return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
    return {}


def _write_out(stdout, obj: dict | None) -> None:
    if obj is not None:
        stdout.write(json.dumps(obj, ensure_ascii=False))
        stdout.flush()


def handle(event: str, payload: dict, vault: Path, now: datetime | None = None,
           client: str = "claude") -> dict | None:
    """Run one hook event; returns the JSON to print on stdout, or None."""
    if event not in HANDLERS:
        raise ValueError(f"unknown hook event {event!r}")
    timeout = TOOL_LOCK_TIMEOUT_S if event == "tool-start" else HOOK_LOCK_TIMEOUT_S
    if client == "codex" and event == "session-end":
        timeout = CODEX_END_LOCK_TIMEOUT_S
    c = _Call(Store(vault, lock_timeout=timeout), vault, event, payload, now, client=client)
    if not c.sid:
        c.record(skipped="no session_id")
        return None
    return HANDLERS[event](c)


def run(event: str, vault_arg: str | None = None, stdin=None, stdout=None, client: str = "claude") -> int:
    """Entry point for `tm hook <event>`. Always returns 0."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    value = vault_arg or os.environ.get("TASKMEM_VAULT")
    if not value:
        _write_out(stdout, _format_output(event, None, client))
        return 0
    vault = Path(value).expanduser().resolve()
    if not (vault / TM_DIR).is_dir():
        _write_out(stdout, _format_output(event, None, client))
        return 0
    t0 = time.monotonic()
    try:
        raw = stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        payload = _normalize_payload(payload, client, event)
        _write_out(stdout, _format_output(event, handle(event, payload, vault, client=client), client))
    except Exception as exc:  # noqa: BLE001 - never fail the session
        _append_capped(_state_dir(vault) / "hook.log",
                       f"{utc_now().isoformat()} {event} {type(exc).__name__}: {exc}\n"
                       + traceback.format_exc(limit=5))
        _write_out(stdout, _format_output(event, None, client))
    finally:
        ms = int((time.monotonic() - t0) * 1000)
        if ms > 1000:
            _append_capped(_state_dir(vault) / "hook.log",
                           f"{utc_now().isoformat()} {event} slow: {ms} ms")
    return 0


# Codex hooks.json: event -> (tm hook event, timeout s). SessionEnd may take at most 3 s in Codex.
CODEX_EVENTS = {
    "SessionStart": ("session-start", 10),
    "SubagentStart": ("subagent-start", 10),
    "SubagentStop": ("subagent-stop", 10),
    "Stop": ("heartbeat", 10),
    "SessionEnd": ("session-end", 3),
    "PreToolUse": ("tool-start", 5),
}
CODEX_STATUS = "TaskMem"


def codex_handler(vault: str, tm_bin: str, event: str, timeout: int, windows: bool = False) -> dict:
    """One Codex hook handler. Codex runs `command` with `$SHELL -lc` on Unix and `commandWindows` with
    `cmd.exe /C` on Windows, where a `VAR=value cmd` prefix does not work."""
    from .hookinstall import shell_word
    h = {"type": "command",
         "command": f"TASKMEM_VAULT={json.dumps(vault, ensure_ascii=False)} {shell_word(tm_bin)} "
                    f"hook --client codex {event}"}
    if windows:
        h["commandWindows"] = f'set "TASKMEM_VAULT={vault}" && "{tm_bin}" hook --client codex {event}'
    h.update(timeout=timeout, statusMessage=CODEX_STATUS)
    return h


def settings_snippet(vault: str, tm_bin: str, client: str = "claude", windows: bool | None = None) -> dict:
    """The hooks block for ~/.claude/settings.json, ~/.codex/hooks.json or ~/.gemini/config/hooks.json."""
    if client == "codex":
        win = os.name == "nt" if windows is None else windows
        return {"hooks": {name: [{"hooks": [codex_handler(vault, tm_bin, ev, t, win)]}]
                          for name, (ev, t) in CODEX_EVENTS.items()}}
    if client == "antigravity":
        from .hookinstall_agy import EVENTS, GROUP, hook_command
        return {GROUP: {name: [{"type": "command", "command": hook_command(vault, tm_bin, ev), "timeout": t}]
                        for name, (ev, t) in EVENTS.items()}}

    def cmd(event: str, timeout: int) -> list:
        return [{"hooks": [{"type": "command",
                            "command": f"TASKMEM_VAULT={json.dumps(vault)} {tm_bin} hook {event}",
                            "timeout": timeout}]}]
    return {"hooks": {
        "SessionStart": cmd("session-start", 10),
        "SubagentStart": cmd("subagent-start", 10),
        "SubagentStop": cmd("subagent-stop", 10),
        "Stop": cmd("heartbeat", 10),
        "SessionEnd": cmd("session-end", 5),
        "PreToolUse": [{"matcher": "*", **cmd("tool-start", 5)[0]}],
    }}
