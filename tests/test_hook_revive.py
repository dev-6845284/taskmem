"""HOOK REVIVE: a hook event from a chat whose node the sweep ended (or ended and deleted) brings the node back.

The 2026-12-14 case: a Claude Code session sat idle overnight, the sweep staled its node and deleted the note
GRACE_MIN later, and the chat went on; its tool calls (PreToolUse) did not recreate the node, so TRAM saw a
working agent with no live session node until the turn's Stop hook.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from taskmem import hooks
from taskmem.core.errors import TmError
from taskmem.core.ops import revive as rv
from taskmem.core.ops import session as ses
from taskmem.core.ops import sweep as sw
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

HOST = "test-host"
SID = "e1e1e1e1-2222-4333-8444-555555555555"
T0 = datetime(2026, 12, 13, 20, 55, tzinfo=timezone.utc)


@pytest.fixture
def setup(vault, tmp_path, monkeypatch):
    """A git working dir (realm r1) and a transcript whose last entry is the evening before."""
    monkeypatch.setenv("TASKMEM_HOST", HOST)
    repo = tmp_path / "src" / "r1"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    tp = tmp_path / f"{SID}.jsonl"
    tp.write_text(json.dumps({"type": "user", "timestamp": "2026-12-13T20:54:00Z"}) + "\n", encoding="utf-8")
    payload = {"session_id": SID, "cwd": str(repo), "transcript_path": str(tp)}
    return Store(vault), vault, payload


def _main(store):
    return ses.find_by_session_id(store, SID)


def _rows(vault, event):
    lines = (vault / "TaskMem" / ".tm" / "hooks.jsonl").read_text(encoding="utf-8").splitlines()
    return [r for r in map(json.loads, lines) if r["event"] == event and r.get("session_id") == SID]


def _start_and_sweep_away(store, vault, payload, delete=True):
    """SessionStart, attach a task, then the overnight sweeps: stale at +3 h, deleted GRACE_MIN later."""
    hooks.handle("session-start", {**payload, "source": "startup"}, vault, now=T0)
    bn = _main(store).basename
    ses.session_attach(store, bn, "t1open", force=True, now=T0)
    t1 = T0 + timedelta(hours=3)
    assert sw.session_sweep(store, host=HOST, now=t1)["staled"] == [bn]
    if delete:
        t1 += timedelta(minutes=sw.GRACE_MIN + 1)
        assert bn in sw.session_sweep(store, host=HOST, now=t1)["deleted"]
        assert _main(store) is None
    return bn, t1


@pytest.mark.parametrize("event", ["tool-start", "heartbeat"])
def test_a_hook_call_recreates_a_swept_and_deleted_session(setup, event):
    store, vault, payload = setup
    bn, t1 = _start_and_sweep_away(store, vault, payload)
    now = t1 + timedelta(hours=7)                                     # the user is back in the morning
    hooks.handle(event, {**payload, "tool_name": "Bash"}, vault, now=now)
    m = _main(store)
    assert m is not None and m.meta["state"] == "live" and m.meta["ended"] is None
    assert m.meta["id"] == bn.rsplit("-", 1)[1]                       # stable id from the session id
    assert m.meta["realm"] == "r1" and m.meta["client"] == "claude-code" and m.meta["ai"] == "claude"
    assert m.meta["task_id"] is None and m.meta["task"] is None      # the old task is not re-attached
    # the old transcript does not get it swept again: the revival's heartbeat is the sign of life
    rep = sw.session_sweep(store, host=HOST, now=now + timedelta(minutes=30))
    assert m.basename not in rep["staled"] and _main(store).meta["state"] == "live"
    assert validate(vault, include_dotpm=False)["errors"] == []


def test_tool_call_revive_is_logged(setup):
    store, vault, payload = setup
    _start_and_sweep_away(store, vault, payload)
    now = T0 + timedelta(hours=10)
    hooks.handle("tool-start", payload, vault, now=now)
    m = _main(store)
    assert "start claude revive tool-start" in m.body
    assert _rows(vault, "tool-start")[-1]["revived"] == [m.basename]


def test_a_tool_call_flips_an_ended_note_back_to_live(setup):
    store, vault, payload = setup
    bn, t1 = _start_and_sweep_away(store, vault, payload, delete=False)
    assert _main(store).meta["state"] == "stale"
    now = t1 + timedelta(minutes=5)                                   # within the grace: the note is still there
    hooks.handle("tool-start", payload, vault, now=now)
    m = _main(store)
    assert m.basename == bn and m.meta["state"] == "live" and m.meta["ended"] is None
    assert m.meta["heartbeat"] == now.strftime("%Y-%m-%dT%H:%M:%SZ") and m.meta["task_id"] is None
    assert "revive (tool-start): hook event for a session with no live node" in m.body
    # SessionEnd's `ended` state too
    hooks.handle("session-end", {**payload, "reason": "other"}, vault, now=now + timedelta(minutes=1))
    assert _main(store).meta["state"] == "ended"
    hooks.handle("tool-start", payload, vault, now=now + timedelta(minutes=2))
    assert _main(store).meta["state"] == "live" and _main(store).basename == bn


def test_a_live_node_is_untouched_by_the_tool_hook(setup):
    store, vault, payload = setup
    hooks.handle("session-start", {**payload, "source": "startup"}, vault, now=T0)
    before = _main(store)
    hooks.handle("tool-start", payload, vault, now=T0 + timedelta(minutes=30))
    after = _main(store)
    assert after.meta["rev"] == before.meta["rev"] and after.body == before.body
    assert not any("revived" in r for r in _rows(vault, "tool-start"))


def test_a_sub_agent_tool_call_revives_the_parent_and_the_sub(setup):
    store, vault, payload = setup
    _start_and_sweep_away(store, vault, payload, delete=False)
    sub_payload = {**payload, "agent_id": "ag1", "agent_type": "general-purpose"}
    hooks.handle("subagent-start", sub_payload, vault, now=T0 + timedelta(hours=4))   # revives the parent
    sub = ses.find_by_agent_id(store, "ag1")
    sw.session_sweep(store, host=HOST, now=T0 + timedelta(hours=7))                  # both staled
    sw.session_sweep(store, host=HOST, now=T0 + timedelta(hours=7, minutes=11))      # and deleted
    assert _main(store) is None and ses.find_by_agent_id(store, "ag1") is None
    now = T0 + timedelta(hours=8)
    hooks.handle("tool-start", sub_payload, vault, now=now)
    main, again = _main(store), ses.find_by_agent_id(store, "ag1")
    assert main.meta["state"] == "live" and again.meta["state"] == "live"
    assert again.basename == sub.basename and again.meta["parent"] == f"[[{main.basename}]]"
    # an internal agent (no agent_type) gets no node, but its session still comes back
    sw.session_sweep(store, host=HOST, now=now + timedelta(hours=3))
    hooks.handle("tool-start", {**payload, "agent_id": "internal"}, vault, now=now + timedelta(hours=3, minutes=1))
    assert _main(store).meta["state"] == "live" and ses.find_by_agent_id(store, "internal") is None


def test_codex_tool_call_revives_with_codex_fields(setup):
    store, vault, payload = setup
    hooks.handle("session-start", {**payload, "source": "startup"}, vault, now=T0, client="codex")
    sw.session_sweep(store, host=HOST, now=T0 + timedelta(hours=3))
    sw.session_sweep(store, host=HOST, now=T0 + timedelta(hours=3, minutes=11))
    assert _main(store) is None
    hooks.handle("tool-start", payload, vault, now=T0 + timedelta(hours=4), client="codex")
    m = _main(store)
    assert m.meta["state"] == "live" and m.meta["client"] == "codex" and m.meta["ai"] == "gpt"


def test_antigravity_stop_recreates_a_deleted_session(setup):
    """Antigravity installs only SessionStart and Stop: the Stop heartbeat is its revive path."""
    store, vault, payload = setup
    raw = {"conversationId": SID, "workspacePaths": [payload["cwd"]]}
    hooks.handle("session-start", hooks._normalize_payload(raw, "antigravity", "session-start"), vault,
                 now=T0, client="antigravity")
    sw.session_sweep(store, host=HOST, now=T0 + timedelta(hours=3))
    sw.session_sweep(store, host=HOST, now=T0 + timedelta(hours=3, minutes=11))
    assert _main(store) is None
    hooks.handle("heartbeat", hooks._normalize_payload(raw, "antigravity", "heartbeat"), vault,
                 now=T0 + timedelta(hours=4), client="antigravity")
    m = _main(store)
    assert m.meta["state"] == "live" and m.meta["client"] == "antigravity" and m.meta["realm"] == "r1"


def test_a_busy_lock_skips_the_revive_without_failing(setup, monkeypatch):
    store, vault, payload = setup
    monkeypatch.setattr(rv, "revive_for_hook", lambda *a, **k: (_ for _ in ()).throw(TmError("E_LOCK", "busy")))
    assert hooks.handle("tool-start", payload, vault, now=T0) is None
    assert _main(store) is None and "E_LOCK" in _rows(vault, "tool-start")[-1]["revive_error"]
