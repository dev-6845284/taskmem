"""Session nodes (Design.md §7, §8 "Session", §9.3 session_* tools).

Main sessions are `ses-…` notes, sub-agents `sub-…` notes, both under `TaskMem/<realm>/Sessions/`.
Every mutation goes through `Store` (lock + rev CAS + atomic write). Multi-note ops hold the
store lock for the whole op. Node bodies are an append-only plain-text log **without links**, so a
detached task keeps no graph edge.
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
from datetime import datetime
from pathlib import Path

from .. import links, notes
from ..clock import iso_z, parse_dt, utc_now
from ..errors import TmError
from ..ids import ID_RE, make_basename, new_id, slugify
from ..notes import Note
from ..store import Store
from ..vault import TM_DIR, load
from .claim import LEASE_IDLE_MIN, clear_claim, fence, lease_target
from .realm import cwd_name, ensure_realm, realm_for_cwd, taken_ids

HEARTBEAT_MIN_S = 60
NODE_KINDS = ("session", "sub")
AI_ALIASES = {"antigravity": "gemini", "claude-code": "claude", "codex": "gpt", "openai": "gpt"}


def _norm_ai(ai: str | None, transcript: str | None = None) -> str | None:
    """Normalize an AI identifier slug, falling back to transcript path hints (`.claude`/`.gemini`/`.codex`)."""
    if ai and any(ch.isalnum() for ch in ai):
        s = slugify(ai)[:32].rstrip("-")
        return AI_ALIASES.get(s, s)
    if transcript:
        parts = Path(transcript).parts
        if ".claude" in parts:
            return "claude"
        if ".gemini" in parts:
            return "gemini"
        if ".codex" in parts:
            return "gpt"
    return None


CLIENT_ALIASES = {"claude": "claude-code", "agy": "antigravity"}
CLIENT_SHORT = {"antigravity": "agy"}


def _norm_client(client: str | None) -> str | None:
    """The hook client that runs the node: `claude-code` (native) or another CLI such as `antigravity`."""
    if not client or not any(ch.isalnum() for ch in client):
        return None
    s = slugify(client)[:32].rstrip("-")
    return CLIENT_ALIASES.get(s, s)


def _origin_label(ai: str | None, client: str | None) -> str | None:
    """`claude` for native Claude Code; `agy claude` / `agy gemini` when another client runs the model."""
    if client and client != "claude-code":
        short = CLIENT_SHORT.get(client, client)
        return f"{short} {ai}" if ai else short
    return ai


def _fill_origin(m: dict, ai: str | None, client: str | None) -> bool:
    """Set `ai` / `client` on a node that lacks them (nodes made before the fields); True when changed."""
    changed = False
    for key, val in (("ai", _norm_ai(ai, m.get("transcript"))), ("client", _norm_client(client))):
        if val and not m.get(key):
            m[key], changed = val, True
    return changed


# ---- small helpers ------------------------------------------------------------
def this_host() -> str:
    """The machine a session runs on: TASKMEM_HOST when a router runs tm for another machine (over SSH)."""
    return os.environ.get("TASKMEM_HOST") or socket.gethostname() or "localhost"


def _log_line(now: datetime, text: str) -> str:
    """One plain-text log line, local HH:MM; brackets stripped so the body never carries a link."""
    clean = " ".join(text.replace("[", "(").replace("]", ")").split())
    return f"{now.astimezone().strftime('%H:%M')} {clean}\n"


def _append(body: str, line: str) -> str:
    if body and not body.endswith("\n"):
        body += "\n"
    return body + line


def _stable_id(key: str, taken: set[str]) -> str:
    """6-char base32 id derived from a session/agent id (stable across revives); random on clash."""
    cand = base64.b32encode(hashlib.sha1(key.encode()).digest()).decode().lower()[:6]
    return cand if ID_RE.match(cand) and cand not in taken else new_id(taken)


def sub_transcript(main_transcript: str | None, agent_id: str) -> str | None:
    """Claude Code keeps a sub-agent's transcript at `<main>/<session>/subagents/agent-<id>.jsonl`."""
    if not main_transcript:
        return None
    p = Path(main_transcript)
    return str(p.with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl")


def node_summary(note: Note, store: Store, created: bool | None = None) -> dict:
    m = note.meta
    out = {"node": note.basename, "id": m.get("id"), "kind": m.get("kind"), "state": m.get("state"),
           "realm": m.get("realm"), "ai": m.get("ai"), "client": m.get("client"),
           "path": note.path.relative_to(store.vault).as_posix(),
           "task": m.get("task"), "task_id": m.get("task_id"), "rev": m.get("rev")}
    for key in ("lease_until", "claim_gen", "claim_lost"):
        if m.get(key) is not None:
            out[key] = m[key]
    if m.get("kind") == "sub":
        out.update(parent=links.target(m.get("parent")), agent_id=m.get("agent_id"),
                   agent_type=m.get("agent_type"))
    if created is not None:
        out["created"] = created
    return out


# ---- lookup ---------------------------------------------------------------------
def iter_nodes(store: Store):
    """Every session/sub note under TaskMem/*/Sessions/ (unparseable files skipped)."""
    if not store.tm_root.is_dir():
        return
    for p in sorted(store.tm_root.glob("*/Sessions/*.md")):
        try:
            note = notes.read(p)
        except Exception:  # noqa: BLE001 - validator reports broken notes
            continue
        if note.meta.get("kind") in NODE_KINDS:
            yield note


def find_node(store: Store, node: str) -> Note:
    """By basename (`ses-…`/`sub-…`), wikilink, or 6-char id. E_NOT_FOUND otherwise."""
    key = links.target(node) or str(node).strip()
    if key.endswith(".md"):
        key = key[:-3]
    for note in iter_nodes(store):
        if note.basename == key or note.meta.get("id") == key:
            return note
    raise TmError("E_NOT_FOUND", f"no session node {node!r}")


def find_by_session_id(store: Store, session_id: str) -> Note | None:
    for note in iter_nodes(store):
        if note.meta.get("kind") == "session" and note.meta.get("session_id") == session_id:
            return note
    return None


def find_by_agent_id(store: Store, agent_id: str) -> Note | None:
    for note in iter_nodes(store):
        if note.meta.get("kind") == "sub" and note.meta.get("agent_id") == agent_id:
            return note
    return None


def _save(store: Store, note: Note, meta: dict, body: str) -> Note:
    return store.write(note.path, meta, body, expected_rev=note.meta.get("rev"))


# ---- start / revive ---------------------------------------------------------------
def _revive(store: Store, note: Note, now: datetime, why: str, ai: str | None = None,
            client: str | None = None) -> Note:
    m = dict(note.meta)
    _fill_origin(m, ai, client)
    if m.get("state") == "live":
        m["heartbeat"] = iso_z(now)
        return _save(store, note, m, note.body)
    m.update(state="live", ended=None, heartbeat=iso_z(now))
    return _save(store, note, m, _append(note.body, _log_line(now, why)))


def _create_session(store: Store, session_id: str, host: str, cwd: str | None, transcript: str | None,
                    now: datetime, source: str | None, ai: str | None = None, client: str | None = None) -> Note:
    realm = realm_for_cwd(cwd, store.vault)
    realm_bn = ensure_realm(store, realm)
    ai, client = _norm_ai(ai, transcript), _norm_client(client)
    origin = _origin_label(ai, client)
    tail = slugify(cwd_name(cwd)) if cwd else "x"
    mmdd = now.astimezone().strftime("%m%d")
    id_ = _stable_id(session_id, taken_ids(store))
    label = f"{origin} {tail} {mmdd}" if origin else f"{tail} {mmdd}"
    title = f"ses {label}"
    bn = make_basename("session", label, id_)
    meta = {"tmv": 1, "id": id_, "kind": "session", "state": "live", "realm": realm, "ai": ai, "client": client,
            "title": title, "aliases": [title], "up": links.render(realm_bn), "session_id": session_id, "host": host,
            "cwd": cwd or "", "transcript": transcript, "task": None, "task_id": None,
            "started": iso_z(now), "heartbeat": iso_z(now), "ended": None}
    body = _log_line(now, " ".join(p for p in ("start", origin, source) if p))
    return store.write(f"{TM_DIR}/{realm}/Sessions/{bn}.md", meta, body, create=True)


def _create_sub(store: Store, parent: Note, agent_id: str, agent_type: str, session_id: str,
                host: str, cwd: str | None, transcript: str | None, now: datetime,
                ai: str | None = None, client: str | None = None) -> Note:
    pm = parent.meta
    realm = pm["realm"]
    ai = _norm_ai(ai, transcript) or pm.get("ai")
    client = _norm_client(client) or pm.get("client")
    origin = _origin_label(ai, client)
    atype = slugify(agent_type or "agent")
    id_ = _stable_id(f"{session_id}/{agent_id}", taken_ids(store))
    slug_src = f"{origin} {atype}" if origin else atype
    title = f"sub {slug_src} {slugify(agent_id)[:6]}"
    bn = make_basename("sub", slug_src, id_)
    meta = {"tmv": 1, "id": id_, "kind": "sub", "state": "live", "realm": realm, "ai": ai, "client": client,
            "title": title, "aliases": [title], "up": links.render(parent.basename), "session_id": session_id,
            "host": host, "cwd": cwd or pm.get("cwd") or "", "transcript": transcript, "task": None,
            "task_id": None, "started": iso_z(now), "heartbeat": iso_z(now), "ended": None,
            "agent_id": agent_id, "agent_type": agent_type or "", "parent": links.render(parent.basename)}
    body = _log_line(now, " ".join(p for p in ("start", origin, agent_type or "agent", agent_id) if p))
    return store.write(f"{TM_DIR}/{realm}/Sessions/{bn}.md", meta, body, create=True)


def session_start(store: Store, session_id: str, host: str | None = None, cwd: str | None = None,
                  transcript: str | None = None, agent_id: str | None = None, agent_type: str | None = None,
                  parent_session_id: str | None = None, source: str | None = None,
                  ai: str | None = None, client: str | None = None, now: datetime | None = None) -> dict:
    """Create or revive a node; idempotent by session_id (main) or agent_id (sub).

    For a sub-agent the parent is the session node of `parent_session_id or session_id`
    (assumption A1: SubagentStart carries the parent's session_id); it is created if missing.
    """
    now, host = utc_now(now), host or this_host()
    if not session_id:
        raise TmError("E_SCHEMA", "session_id is required")
    with store.lock():
        if not agent_id:
            note = find_by_session_id(store, session_id)
            if note:
                note = _revive(store, note, now, f"resume {source}" if source else "resume",
                               ai=ai, client=client)
                return node_summary(note, store, created=False)
            return node_summary(_create_session(store, session_id, host, cwd, transcript, now, source,
                                                ai=ai, client=client),
                                store, created=True)
        existing = find_by_agent_id(store, agent_id)
        if existing:
            return node_summary(_revive(store, existing, now, "resume", ai=ai, client=client), store, created=False)
        psid = parent_session_id or session_id
        parent = find_by_session_id(store, psid)
        if parent is None:
            parent = _create_session(store, psid, host, cwd, transcript, now, "implicit", ai=ai, client=client)
        elif parent.meta.get("state") != "live":
            parent = _revive(store, parent, now, "revive (sub-agent started)", ai=ai, client=client)
        sub = _create_sub(store, parent, agent_id, agent_type or "", psid, host, cwd,
                          sub_transcript(transcript, agent_id), now, ai=ai, client=client)
        return node_summary(sub, store, created=True)


# ---- attach / detach -------------------------------------------------------------
def _task_index(store: Store):
    return load(store.vault, other_notes=False)


def detach_meta(note: Note, now: datetime, why: str) -> tuple[dict, str]:
    m, body = dict(note.meta), note.body
    if m.get("task_id") or m.get("task"):
        body = _append(body, _log_line(now, f"detach {m.get('task_id')}" + (f" {why}" if why else "")))
    m.update(task=None, task_id=None)
    clear_claim(m)
    return m, body


def session_detach(store: Store, node: str, note: str | None = None, now: datetime | None = None) -> dict:
    now = utc_now(now)
    with store.lock():
        n = find_node(store, node)
        if not n.meta.get("task_id") and not n.meta.get("task") and "claim_lost" not in n.meta:
            return node_summary(n, store)
        m, body = detach_meta(n, now, note or "")
        m.pop("claim_lost", None)
        return node_summary(_save(store, n, m, body), store)


# ---- heartbeat / end ----------------------------------------------------------------
def session_heartbeat(store: Store, node: str, min_interval_s: int = HEARTBEAT_MIN_S,
                      now: datetime | None = None, ai: str | None = None, client: str | None = None) -> dict:
    """heartbeat: now (skipped if the last one is younger than min_interval_s); revives a non-live node."""
    now = utc_now(now)
    with store.lock():
        n = find_node(store, node)
        if n.meta.get("state") != "live":
            return node_summary(_revive(store, n, now, "revive (heartbeat)", ai=ai, client=client), store)
        last = parse_dt(n.meta.get("heartbeat"))
        m = dict(n.meta)
        lease = lease_target(m, now, LEASE_IDLE_MIN, shorten=True)    # end of a turn: back to the idle lease
        if not _fill_origin(m, ai, client) and not lease and last and (now - last).total_seconds() < min_interval_s:
            return {**node_summary(n, store), "skipped": True}
        m["heartbeat"] = iso_z(now)
        if lease:
            m["lease_until"] = lease
        return node_summary(_save(store, n, m, n.body), store)


def live_children(store: Store, basename: str) -> list[Note]:
    return [n for n in _children(store, basename) if n.meta.get("state") == "live"]


def _children(store: Store, basename: str) -> list[Note]:
    return [n for n in iter_nodes(store)
            if n.meta.get("kind") == "sub" and links.target(n.meta.get("parent")) == basename]


def end_node(store: Store, n: Note, now: datetime, why: str, state: str = "ended",
         transcript: str | None = None) -> list[str]:
    """End a node and, recursively, its live/stale children. Returns basenames ended."""
    done = []
    for child in _children(store, n.basename):
        if child.meta.get("state") != "ended":
            done += end_node(store, child, now, "parent ended")
    n = notes.read(n.path)  # re-read: rev may have moved
    if n.meta.get("state") == state and n.meta.get("ended") and not n.meta.get("task_id"):
        return done
    m, body = detach_meta(n, now, "")
    m.update(state=state, ended=m.get("ended") if m.get("state") in ("ended", "stale") and m.get("ended")
             else iso_z(now))
    if transcript:
        m["transcript"] = transcript
    body = _append(body, _log_line(now, f"{state} {why}".strip()))
    _save(store, n, m, body)
    return done + [n.basename]


def session_end(store: Store, node: str, reason: str = "", now: datetime | None = None,
                transcript: str | None = None) -> dict:
    """Detach, state=ended, ended=now; ends all its sub children. File-only (SessionEnd budget)."""
    now = utc_now(now)
    with store.lock():
        n = find_node(store, node)
        ended = end_node(store, n, now, reason or "", transcript=transcript)
        return {**node_summary(notes.read(n.path), store), "ended_nodes": ended}


def session_list(store: Store, live_only: bool = False) -> list[dict]:
    return [node_summary(n, store) for n in iter_nodes(store)
            if not live_only or n.meta.get("state") == "live"]


# ---- task_done (dotpm write + detach every holder) -----------------------------------
def task_done(store: Store, client, task_id: str, summary_md: str, status: str = "done",
              now: datetime | None = None, node: str | None = None) -> dict:
    """dotpm: status (a complete status), progress 100 for done, `## Summary` appended to the
    description (If-Match). Only after dotpm succeeded: detach every node that holds the task.
    `node`: the caller's node, fenced (claim.fence: E_CONFLICT when its claim is no longer current)."""
    now = utc_now(now)
    fence(store, node, task_id, now)
    task = client.get_task(task_id)
    complete = client.complete_statuses(task["projectId"]) if task.get("projectId") else {"done", "cancelled"}
    if status not in complete:
        raise TmError("E_STATE", f"status {status!r} is not a finished status (finished: {sorted(complete)})")
    desc = (task.get("description") or "").rstrip()
    summary = (summary_md or "").strip()
    fields = {"status": status}
    if status == "done":
        fields["progress"] = 100
    if summary:
        fields["description"] = (desc + "\n\n" if desc else "") + \
            f"## Summary ({now.astimezone().strftime('%Y-%m-%d')})\n{summary}\n"
    updated = client.update_task(task_id, fields, task["updatedAt"])
    detached = []
    with store.lock():
        for n in iter_nodes(store):
            if n.meta.get("task_id") == task_id:
                m, body = detach_meta(n, now, status)
                _save(store, n, m, body)
                detached.append(n.basename)
    return {"task": {k: updated.get(k) for k in ("id", "title", "status", "progress", "updatedAt")},
            "detached": detached}


from .attach import session_attach  # noqa: E402,F401 - attach.py builds on this module's helpers
