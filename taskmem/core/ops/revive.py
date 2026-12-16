"""HOOK REVIVE: bring back the node of a chat that goes on after the sweep ended it.

The sweep stales a node whose chat sat idle past STALE_AFTER_MIN and deletes the note GRACE_MIN later, yet
the chat may go on. A hook event from it (the Stop heartbeat, the PreToolUse tool-start hook) then finds no
live node for its session id; `revive_for_hook` brings it back. The fast path stays in the hook: `gone` is
a pure check on notes the hook has already read, so a live session costs no lock and no write.
"""
from __future__ import annotations

from datetime import datetime

from ..clock import utc_now
from ..notes import Note
from ..store import Store
from .session import (
    _create_session,
    _create_sub,
    _revive,
    find_by_agent_id,
    find_by_session_id,
    sub_transcript,
    this_host,
)


def gone(main: Note | None, sub: Note | None, agent_id: str | None, agent_type: str | None) -> bool:
    """True when the session's node is missing or not live, or (in a sub-agent's call) the sub's is; a missing
    sub counts only when `agent_type` names it (Claude Code's internal agents get no node)."""
    if main is None or main.meta.get("state") != "live":
        return True
    if not agent_id:
        return False
    return sub.meta.get("state") != "live" if sub is not None else bool(agent_type)


def revive_for_hook(store: Store, session_id: str, event: str, agent_id: str | None = None,
                    agent_type: str | None = None, host: str | None = None, cwd: str | None = None,
                    transcript: str | None = None, ai: str | None = None, client: str | None = None,
                    now: datetime | None = None) -> list[str]:
    """A hook event came from a client session (or its sub-agent `agent_id`) that has no live node: the sweep
    ended it while the chat sat idle, and maybe deleted the note GRACE_MIN later. Bring it back: an ended or
    stale note is flipped to live (`ended` cleared, heartbeat now, the revival logged in its body); a deleted
    one is created again the way SessionStart does (same stable id, realm from `cwd`, ai/client). The task is
    not re-attached. For a sub-agent the parent session comes back first, then the sub (created again only
    when `agent_type` names it; Claude Code's internal agents have none). Returns the basenames revived."""
    now, host = utc_now(now), host or this_host()
    why = f"revive ({event}): hook event for a session with no live node"
    out = []
    with store.lock():
        main = find_by_session_id(store, session_id)
        if main is None:
            main = _create_session(store, session_id, host, cwd, transcript, now, f"revive {event}",
                                   ai=ai, client=client)
            out.append(main.basename)
        elif main.meta.get("state") != "live":
            main = _revive(store, main, now, why, ai=ai, client=client)
            out.append(main.basename)
        if agent_id:
            sub = find_by_agent_id(store, agent_id)
            if sub is None and agent_type:
                sub = _create_sub(store, main, agent_id, agent_type, session_id, host, cwd,
                                  sub_transcript(transcript, agent_id), now, ai=ai, client=client)
                out.append(sub.basename)
            elif sub is not None and sub.meta.get("state") != "live":
                out.append(_revive(store, sub, now, why, ai=ai, client=client).basename)
    return out


def revive_call(store: Store, payload: dict, event: str, client: str, client_name: str, ai: str | None,
                now: datetime | None = None) -> list[str]:
    """`revive_for_hook` from a hook payload. Codex: a sub-agent has its own rollout, so a sub's call does not
    carry the session's transcript (as in hooks._on_subagent_start)."""
    agent_id = payload.get("agent_id")
    transcript = None if agent_id and client == "codex" else payload.get("transcript_path") or None
    return revive_for_hook(store, payload["session_id"], event, agent_id=agent_id,
                           agent_type=payload.get("agent_type"), cwd=payload.get("cwd") or None,
                           transcript=transcript, ai=ai, client=client_name, now=now)
