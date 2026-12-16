"""B1: session nodes, attach/detach, heartbeat, end, sweep, task_done, hooks."""
from __future__ import annotations

import io
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from http.server import HTTPServer
from pathlib import Path

import pytest
from test_dotpm import TOKEN, FakeDotpm

from taskmem import hooks
from taskmem.core import links, notes
from taskmem.core.clock import iso_z
from taskmem.core.dotpm import DotpmClient
from taskmem.core.errors import TmError
from taskmem.core.ops import session as ses
from taskmem.core.ops import sweep as sw
from taskmem.core.ops.realm import cwd_name, realm_for_cwd
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore

HOST = "test-host"
SID_A = "11111111-2222-4333-8444-555555555555"
SID_B = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def _clean(vault):
    res = validate(vault, include_dotpm=False)
    assert res["errors"] == [], res["errors"]
    return res


def fake_git(d):
    """The least that counts as a repository root: a `.git` folder with `HEAD`."""
    (d / ".git").mkdir(parents=True)
    (d / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")


def test_only_real_git_roots_name_a_realm(tmp_path):
    stray = tmp_path / "scratch"
    (stray / ".git").mkdir(parents=True)                     # an empty .git folder is not a repository
    (stray / "wd").mkdir()
    assert realm_for_cwd(str(stray / "wd")) == "global"
    wt = tmp_path / "proj-wt"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: /somewhere/.git/worktrees/proj-wt\n", encoding="utf-8")   # a linked worktree
    assert realm_for_cwd(str(wt)) == "proj-wt"
    (tmp_path / "junk").mkdir()
    (tmp_path / "junk" / ".git").write_text("not a gitdir file", encoding="utf-8")
    assert realm_for_cwd(str(tmp_path / "junk")) == "global"


@pytest.fixture
def repo(tmp_path):
    """A git working dir whose root is named r1, so its realm is the fixture's realm r1."""
    d = tmp_path / "src" / "r1"
    fake_git(d)
    (d / "pkg").mkdir()
    return d


@pytest.fixture
def store(vault):
    return Store(vault)


def _node(store, bn):
    return ses.find_node(store, bn)


# ---- realm ---------------------------------------------------------------------------
def test_realm_for_cwd(tmp_path, repo):
    assert realm_for_cwd(str(repo / "pkg")) == "r1"
    assert realm_for_cwd(str(tmp_path / "nowhere")) == "global"
    assert realm_for_cwd(None) == "global"


def test_realm_map_wins_over_git_root(tmp_path, vault):
    app = tmp_path / "ai" / "demo-app"
    for repo in ("src/dev", "src/prod", "other"):
        fake_git(app / repo)
    (vault / "TaskMem/_meta").mkdir()
    (vault / "TaskMem/_meta/realms.md").write_text(
        "---\nrealms:\n"
        f"  {app}: demo-app\n"
        f"  {app}/other: other-app\n"
        "realm_titles:\n  demo-app: Demo App Dashboard\n---\nRealm map.\n", encoding="utf-8")
    assert realm_for_cwd(str(app / "src/prod"), vault) == "demo-app"
    assert realm_for_cwd(str(app / "src/dev/x"), vault) == "demo-app"
    assert realm_for_cwd(str(app / "other"), vault) == "other-app"  # longest prefix wins
    assert realm_for_cwd(str(app / "src/prod"), None) == "prod"  # no map: git root name
    assert realm_for_cwd(str(tmp_path / "ai" / "demo-app-x"), vault) == "global"  # not a path prefix
    store = Store(vault)
    a = ses.session_start(store, SID_A, host=HOST, cwd=str(app / "src/prod"))
    b = ses.session_start(store, SID_B, host=HOST, cwd=str(app / "src/dev"))
    assert a["realm"] == b["realm"] == "demo-app"
    realm_note = notes.read(next((vault / "TaskMem/demo-app").glob("realm-demo-app-*.md")))
    assert realm_note.meta["title"] == "Demo App Dashboard"
    assert realm_note.meta["aliases"] == ["Demo App Dashboard", "demo-app"]
    _clean(vault)


def test_session_outside_git_bootstraps_global_realm(store, vault, tmp_path):
    node = ses.session_start(store, SID_A, host=HOST, cwd=str(tmp_path), transcript=None)
    assert node["realm"] == "global" and node["created"]
    realm_notes = list((vault / "TaskMem/global").glob("realm-global-*.md"))
    assert len(realm_notes) == 1
    assert list((vault / "TaskMem/global/Memory").glob("core-memory-global-*.md"))
    ses.session_start(store, SID_B, host=HOST, cwd=str(tmp_path))  # reuses the realm
    assert len(list((vault / "TaskMem/global").glob("realm-global-*.md"))) == 1
    _clean(vault)


# ---- start / revive ---------------------------------------------------------------------
def test_session_start_idempotent_and_revive(store, vault, repo):
    a = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), transcript="/t/x.jsonl", source="startup")
    assert a["created"] and a["node"].startswith("ses-r1-") and a["realm"] == "r1"
    b = ses.session_start(store, SID_A, host=HOST, cwd=str(repo))
    assert not b["created"] and b["node"] == a["node"]
    note = _node(store, a["node"])
    assert note.meta["up"] == "[[realm-r1-aaaaaa]]" and note.meta["state"] == "live"
    ses.session_end(store, a["node"], reason="exit")
    assert _node(store, a["node"]).meta["state"] == "ended"
    c = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), source="resume")
    note = _node(store, c["node"])
    assert c["node"] == a["node"] and note.meta["state"] == "live" and note.meta["ended"] is None
    assert "resume" in note.body and "[[" not in note.body
    _clean(vault)


@pytest.mark.parametrize(("cwd", "name"), [
    (r"C:\Users\x\ai\taskmem", "taskmem"),          # a Windows cwd routed to a vault on Linux
    ("C:/Users/x/ai/taskmem/", "taskmem"),
    ("C:\\Users\\x\\ai\\taskmem\\", "taskmem"),
    (r"\\nas\share\proj", "proj"),
    ("C:\\", "C"),
    ("/home/x/ai/taskmem", "taskmem"),
    ("/home/x/ai/taskmem/", "taskmem"),
    ("/", ""),
])
def test_cwd_name_reads_windows_and_posix_paths(cwd, name):
    assert cwd_name(cwd) == name


def test_session_name_from_a_windows_cwd(store, vault, monkeypatch):
    monkeypatch.setenv("TASKMEM_REALM", "global")      # as tm-route sets it for a session from another machine
    node = ses.session_start(store, SID_A, host="win-box", cwd=r"C:\Users\x\ai\taskmem", ai="claude")
    assert node["node"].startswith("ses-claude-taskmem-"), node["node"]
    root = ses.session_start(store, SID_B, host="win-box", cwd="D:\\")
    assert root["node"].startswith("ses-d-"), root["node"]
    _clean(vault)


def test_sub_links_parent_and_creates_missing_parent(store, vault, repo):
    sub = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), transcript="/p/" + SID_A + ".jsonl",
                            agent_id="a0829c8385caac212", agent_type="Explore")
    assert sub["kind"] == "sub" and sub["node"].startswith("sub-explore-")
    parent = ses.find_by_session_id(store, SID_A)
    assert parent is not None and sub["parent"] == parent.basename
    m = _node(store, sub["node"]).meta
    assert m["up"] == m["parent"] == links.render(parent.basename)
    assert Path(m["transcript"]) == Path(f"/p/{SID_A}/subagents/agent-a0829c8385caac212.jsonl")
    again = ses.session_start(store, SID_A, host=HOST, agent_id="a0829c8385caac212", agent_type="Explore")
    assert again["node"] == sub["node"] and not again["created"]
    _clean(vault)


def test_plugin_agent_type_is_slugged(store, vault, repo):
    sub = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), agent_id="x1", agent_type="obsidian:helper")
    assert sub["node"].startswith("sub-obsidian-helper-")
    _clean(vault)


# ---- attach / detach -------------------------------------------------------------------
def test_attach_rules(store, vault, repo):
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo))["node"]
    with pytest.raises(TmError) as e:
        ses.session_attach(store, n, "nope")
    assert e.value.code == "E_NOT_FOUND"
    with pytest.raises(TmError) as e:
        ses.session_attach(store, n, "t2done")
    assert e.value.code == "E_STATE"
    with pytest.raises(TmError) as e:  # the fixture's live ses-prod-1120-iiiiii holds t1open
        ses.session_attach(store, n, "t1open")
    assert e.value.code == "E_CONFLICT" and e.value.data["holders"] == ["ses-prod-1120-iiiiii"]
    with pytest.raises(TmError) as e:  # shared=true is only for the holder's own lineage
        ses.session_attach(store, n, "t1open", shared=True)
    assert e.value.code == "E_CONFLICT" and "lineage" in str(e.value)
    res = ses.session_attach(store, n, "t1open", force=True)
    assert res["task"] == "[[open-task]]" and res["task_id"] == "t1open"
    again = ses.session_attach(store, n, "t1open")  # already held by this node: no-op
    assert again["rev"] == res["rev"]
    _clean(vault)
    d1 = ses.session_detach(store, n, note="paused")
    d2 = ses.session_detach(store, n)
    assert d1["task"] is None and d2["rev"] == d1["rev"]
    body = _node(store, n).body
    assert "attach t1open" in body and "detach t1open paused" in body and "[[" not in body
    _clean(vault)


def _realm_files(vault):
    return sorted(p.relative_to(vault).as_posix() for p in (vault / "TaskMem").rglob("*.md"))


def test_attach_names_the_task_realm(store, vault, repo, tmp_path):
    """REALM HINT: a node of realm `global` attaching to a task whose core realm r1 lists gets write_realm r1
    and a hint; its own realm stays `global` and nothing is written into realm r1's memory."""
    same = ses.session_start(store, SID_A, host=HOST, cwd=str(repo))["node"]
    res = ses.session_attach(store, same, "t1open", force=True)
    assert res["realm"] == res["write_realm"] == "r1" and "hint" not in res
    other = ses.session_start(store, SID_B, host=HOST, cwd=str(tmp_path / "nowhere"))["node"]
    before = [f for f in _realm_files(vault) if f.startswith("TaskMem/r1/") and "/Sessions/" not in f]
    res = ses.session_attach(store, other, "t1open", force=True)
    assert res["realm"] == "global" and res["write_realm"] == "r1"
    assert "realm 'r1'" in res["hint"] and "not changed" in res["hint"]
    assert _node(store, other).meta["realm"] == "global"
    assert [f for f in _realm_files(vault) if f.startswith("TaskMem/r1/") and "/Sessions/" not in f] == before
    again = ses.session_attach(store, other, "t1open")    # no-op re-attach names it too
    assert again["write_realm"] == "r1" and again["rev"] == res["rev"]
    _clean(vault)


def test_attach_unlisted_core_falls_back_to_node_realm(store, vault, repo, spec):
    spec_realm = vault / "TaskMem/r1/realm-r1-aaaaaa.md"
    note = notes.read(spec_realm)
    spec_realm.write_text(notes.serialize({**note.meta, "task_cores": []}, note.body), encoding="utf-8")
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo))["node"]
    res = ses.session_attach(store, n, "t1open", force=True)
    assert res["write_realm"] == "r1" and "hint" not in res


def test_attach_refused_when_not_live(store, repo):
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo))["node"]
    ses.session_end(store, n)
    with pytest.raises(TmError) as e:
        ses.session_attach(store, n, "t1open", force=True)
    assert e.value.code == "E_STATE"


# ---- heartbeat / end ---------------------------------------------------------------------
def test_heartbeat_throttle(store, repo):
    t = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), now=t)["node"]
    r1 = ses.session_heartbeat(store, n, now=t + timedelta(seconds=30))
    assert r1.get("skipped")
    r2 = ses.session_heartbeat(store, n, now=t + timedelta(seconds=90))
    assert not r2.get("skipped") and _node(store, n).meta["heartbeat"] == "2026-11-20T12:01:30Z"


def test_end_ends_children_and_detaches(store, vault, repo):
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo))["node"]
    s1 = ses.session_start(store, SID_A, host=HOST, agent_id="ag1", agent_type="general-purpose")["node"]
    ses.session_attach(store, s1, "t1open", force=True)
    res = ses.session_end(store, n, reason="logout")
    assert set(res["ended_nodes"]) == {n, s1}
    for bn in (n, s1):
        m = _node(store, bn).meta
        assert m["state"] == "ended" and m["ended"] and m["task"] is None and m["task_id"] is None
    _clean(vault)


# ---- sweep ----------------------------------------------------------------------------------
def test_sweep_stale_end_delete(store, vault, repo, tmp_path):
    t0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=3)
    old =ses.session_start(store, SID_A, host=HOST, cwd=str(repo), now=t0)["node"]
    sub = ses.session_start(store, SID_A, host=HOST, agent_id="ag1", agent_type="Explore", now=t0)["node"]
    ses.session_attach(store, old, "t1open", force=True, now=t0)
    transcript = tmp_path / "live.jsonl"
    transcript.write_text("{}\n", encoding="utf-8")
    fresh = ses.session_start(store, SID_B, host=HOST, cwd=str(repo), transcript=str(transcript), now=t0)["node"]
    t1 = datetime.now(timezone.utc)  # > 2 h after t0; the fresh node's transcript was just written

    dry = sw.session_sweep(store, host=HOST, dry_run=True, now=t1)
    assert set(dry["staled"]) == {old, sub} and dry["deleted"] == []
    assert _node(store, old).meta["state"] == "live"  # dry run changed nothing

    rep = sw.session_sweep(store, host=HOST, now=t1)
    assert set(rep["staled"]) == {old, sub}
    assert rep["other_host"] == 2  # the fixture's linux-desk nodes are not ours to touch
    assert _node(store, old).meta["state"] == "stale" and _node(store, old).meta["task"] is None
    assert _node(store, fresh).meta["state"] == "live"
    assert _node(store, "ses-prod-1120-iiiiii").meta["state"] == "live"
    _clean(vault)

    later = sw.session_sweep(store, host=HOST, now=t1 + timedelta(minutes=11))
    assert set(later["deleted"]) == {old, sub}
    with pytest.raises(TmError):
        _node(store, old)
    _clean(vault)


def _jsonl(path, *entries):
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return str(path)


def _touch(path, when):
    """Move a file's mtime without writing to it (what Claude Code does to an idle session's transcript)."""
    os.utime(path, (when.timestamp(), when.timestamp()))


def test_sweep_stales_an_idle_session_whose_transcript_mtime_was_bumped(store, vault, repo, tmp_path):
    """The 2026-12-12 case: last turn 17:31Z, the transcript's mtime bumped to 21:31Z with no new
    entries, sweep at 21:38Z. The newest entry, not the mtime, is the sign of life."""
    t0 = datetime(2026, 12, 12, 17, 30, 35, tzinfo=timezone.utc)
    tp = tmp_path / "idle.jsonl"
    _jsonl(tp, {"type": "user", "timestamp": "2026-12-12T17:30:40.000Z"},
           {"type": "system", "subtype": "turn_duration", "timestamp": "2026-12-12T17:31:47.701Z"},
           {"type": "data-flow-records", "v": 1, "records": []},              # no timestamp
           {"type": "system", "subtype": "away_summary", "timestamp": "2026-12-12T17:34:50.018Z"})
    now = datetime(2026, 12, 12, 21, 38, tzinfo=timezone.utc)
    _touch(tp, datetime(2026, 12, 12, 21, 31, 4, tzinfo=timezone.utc))
    idle = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), transcript=str(tp), now=t0)["node"]
    ses.session_heartbeat(store, idle, now=t0 + timedelta(minutes=1, seconds=12))
    assert sw._transcript_time(str(tp)) == datetime(2026, 12, 12, 17, 34, 50, 18000, tzinfo=timezone.utc)
    assert [f for f in validate(vault, include_dotpm=False, now=now)["warnings"]
            if f["code"] == "W_STALE" and idle in f["path"]]
    assert sw.session_sweep(store, host=HOST, now=now)["staled"] == [idle]
    assert _node(store, idle).meta["state"] == "stale"
    # the user comes back and finishes a turn: the Stop heartbeat revives the node
    ses.session_heartbeat(store, idle, now=now + timedelta(minutes=5))
    assert _node(store, idle).meta["state"] == "live"
    _clean(vault)


def test_sweep_keeps_a_session_whose_transcript_got_a_recent_entry(store, repo, tmp_path):
    """No Stop heartbeat for hours (one long turn), but entries keep coming: live, whatever the mtime."""
    now = datetime(2026, 12, 12, 21, 38, tzinfo=timezone.utc)
    tp = tmp_path / "busy.jsonl"
    _jsonl(tp, {"type": "user", "timestamp": "2026-12-12T17:30:40Z"},
           {"type": "assistant", "timestamp": "2026-12-12T21:20:00Z"})
    _touch(tp, now - timedelta(hours=5))                 # an old mtime (copied file, coarse clock) is ignored
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), transcript=str(tp),
                          now=now - timedelta(hours=4))["node"]
    assert sw.session_sweep(store, host=HOST, now=now)["staled"] == []
    assert _node(store, n).meta["state"] == "live"


def test_transcript_time_reads_past_a_long_last_line(tmp_path, monkeypatch):
    monkeypatch.setattr(sw, "TAIL_START", 1024)
    tp = tmp_path / "long.jsonl"
    _jsonl(tp, {"type": "user", "timestamp": "2026-12-12T17:00:00Z"},
           {"type": "assistant", "timestamp": "2026-12-12T17:31:47Z", "text": "é" * 5000},   # > 4 windows
           {"type": "data-flow-records", "records": ["x" * 3000]})
    assert sw._transcript_time(str(tp)) == datetime(2026, 12, 12, 17, 31, 47, tzinfo=timezone.utc)


def test_transcript_time_falls_back_to_mtime_without_timestamped_entries(tmp_path, monkeypatch):
    when = datetime(2026, 12, 12, 20, 0, tzinfo=timezone.utc)
    other = tmp_path / "t.md"                            # another client's transcript format
    other.write_text("# conversation\nuser: hi\n", encoding="utf-8")
    _touch(other, when)
    assert sw._transcript_time(str(other)) == when
    plain = tmp_path / "plain.jsonl"
    _jsonl(plain, {"type": "user"}, [1, 2])
    _touch(plain, when)
    assert sw._transcript_time(str(plain)) == when
    monkeypatch.setattr(sw, "TAIL_START", 16)
    monkeypatch.setattr(sw, "TAIL_MAX", 64)              # the entry sits beyond the largest window
    deep = tmp_path / "deep.jsonl"
    _jsonl(deep, {"timestamp": "2026-12-12T10:00:00Z"}, {"type": "x", "pad": "y" * 200})
    _touch(deep, when)
    assert sw._transcript_time(str(deep)) == when
    assert sw._transcript_time(str(tmp_path / "missing.jsonl")) is None and sw._transcript_time(None) is None


def test_sweep_ends_sub_of_ended_parent(store, vault, repo):
    t = datetime.now(timezone.utc)
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), now=t)["node"]
    s = ses.session_start(store, SID_A, host=HOST, agent_id="ag9", agent_type="Explore", now=t)["node"]
    # simulate a parent that ended without taking the child along (crash between writes)
    note = _node(store, n)
    m = {**note.meta, "state": "ended", "ended": iso_z(t)}
    store.write(note.path, m, note.body, expected_rev=note.meta["rev"])
    rep = sw.session_sweep(store, host=HOST, now=t)
    assert rep["ended"] == [s] and _node(store, s).meta["state"] == "ended"


def test_maybe_sweep_throttled(store):
    assert sw.maybe_sweep(store, host=HOST) is not None
    assert sw.maybe_sweep(store, host=HOST) is None


def test_maybe_sweep_throttles_each_host_alone(store, monkeypatch):
    """Each host sweeps only its own nodes, so one host's sweep must not hold another's back."""
    assert sw.maybe_sweep(store, host="host-a") is not None
    assert sw.maybe_sweep(store, host="win-box") is not None
    assert sw.maybe_sweep(store, host="host-a") is None and sw.maybe_sweep(store, host="win-box") is None
    monkeypatch.setenv("TASKMEM_HOST", "Host B.lan")       # no host given: this_host(), slugged
    assert sw.maybe_sweep(store)["host"] == "Host B.lan" and sw.maybe_sweep(store) is None
    assert sorted(p.name for p in store.state_dir.glob("last_sweep*")) == \
        ["last_sweep.host-a", "last_sweep.host-b-lan", "last_sweep.win-box"]


def test_maybe_sweep_ignores_and_keeps_the_old_shared_stamp(store):
    store.state_dir.mkdir(parents=True, exist_ok=True)
    old = store.state_dir / "last_sweep"
    old.write_text("", encoding="utf-8")                    # fresh: it would have throttled every host
    assert sw.maybe_sweep(store, host="host-a") is not None
    assert old.exists()


# ---- task_done ---------------------------------------------------------------------------
@pytest.fixture
def fake_dotpm():
    FakeDotpm.tasks = {"t1open": {"id": "t1open", "projectId": "p2wave", "title": "Open task",
                                  "description": "Deliverable: x.", "status": "todo", "progress": 10,
                                  "updatedAt": "u1"}}
    FakeDotpm.seen = []
    srv = HTTPServer(("127.0.0.1", 0), FakeDotpm)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_task_done_detaches_every_holder(store, vault, repo, fake_dotpm):
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo))["node"]
    ses.session_attach(store, n, "t1open", force=True)
    client = DotpmClient(url=fake_dotpm, token=TOKEN, cli_fallback=False)
    res = ses.task_done(store, client, "t1open", "- built it")
    assert res["task"]["status"] == "done" and res["task"]["progress"] == 100
    assert res["detached"] == [n]          # the force attach took the claim from ses-prod-1120-iiiiii
    desc = FakeDotpm.tasks["t1open"]["description"]
    assert desc.startswith("Deliverable: x.\n\n## Summary (") and desc.endswith("- built it\n")
    patch = [s for s in FakeDotpm.seen if s[0] == "PATCH"][0]
    assert patch[2]["if-match"] == '"u1"'
    for bn in res["detached"]:
        assert _node(store, bn).meta["task"] is None


def test_task_done_refuses_open_status_and_keeps_links(store, fake_dotpm):
    client = DotpmClient(url=fake_dotpm, token=TOKEN, cli_fallback=False)
    with pytest.raises(TmError) as e:
        ses.task_done(store, client, "t1open", "x", status="todo")
    assert e.value.code == "E_STATE"
    assert _node(store, "ses-prod-1120-iiiiii").meta["task_id"] == "t1open"


def test_task_done_dotpm_down_writes_nothing(store):
    client = DotpmClient(url="http://127.0.0.1:9", token=TOKEN, cli_fallback=False, timeout=1)
    with pytest.raises(TmError) as e:
        ses.task_done(store, client, "t1open", "x")
    assert e.value.code == "E_DOTPM_DOWN"
    assert _node(store, "ses-prod-1120-iiiiii").meta["task_id"] == "t1open"


def _store_task(store):
    ts = TaskStore(store)                 # one Store: its lock is re-entrant for the ops and the client
    core = ts.create_project({"title": "Done core"})
    wave = ts.create_project({"title": "DC-W01 first", "parentId": core["id"]})
    return ts, ts.create_task(wave["id"], {"title": "Finish me", "description": "Deliverable: x."})


def test_task_done_on_task_store(store, repo):
    ts, t = _store_task(store)
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo))["node"]
    ses.session_attach(store, n, t["id"])
    res = ses.task_done(store, ts, t["id"], "- built it")
    assert res["task"]["status"] == "done" and res["task"]["progress"] == 100 and res["detached"] == [n]
    desc = ts.get_task(t["id"])["description"]
    assert desc.startswith("Deliverable: x.\n\n## Summary (") and desc.endswith("- built it")
    got = ts.get_task(t["id"])
    assert got["completed"] and _node(store, n).meta["task"] is None
    with pytest.raises(TmError) as e:
        ses.session_attach(store, n, t["id"])
    assert e.value.code == "E_STATE"


def test_task_done_on_task_store_conflict_writes_nothing(store, repo):
    """The If-Match intent of the HTTP test above: a change between read and write refuses, nodes keep it."""
    ts, t = _store_task(store)
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo))["node"]
    ses.session_attach(store, n, t["id"])

    class Racing(TaskStore):
        def get_task(self, task_id):
            rec = super().get_task(task_id)
            TaskStore(store).update_task(task_id, {"progress": 5})    # another writer, after our read
            return rec

    with pytest.raises(TmError) as e:
        ses.task_done(store, Racing(store), t["id"], "x")
    assert e.value.code == "E_CONFLICT"
    assert _node(store, n).meta["task_id"] == t["id"] and ts.get_task(t["id"])["status"] == "todo"


# ---- hooks -----------------------------------------------------------------------------------
def _hook(vault, event, payload, raw=None, client="claude"):
    out = io.StringIO()
    rc = hooks.run(event, str(vault), stdin=io.StringIO(raw if raw is not None else json.dumps(payload)),
                   stdout=out, client=client)
    assert rc == 0
    text = out.getvalue()
    return json.loads(text) if text else None


def test_hooks_full_lifecycle(vault, repo, tmp_path):
    store = Store(vault)
    tp = str(tmp_path / f"{SID_A}.jsonl")
    base = {"session_id": SID_A, "cwd": str(repo), "transcript_path": tp}
    out = _hook(vault, "session-start", {**base, "hook_event_name": "SessionStart", "source": "startup"})
    ctx = out["hookSpecificOutput"]
    assert ctx["hookEventName"] == "SessionStart"
    assert "TaskMem session node: ses-claude-r1-" in ctx["additionalContext"]
    assert "(realm r1; ai claude; client claude-code)" in ctx["additionalContext"]
    ses_note = ses.find_by_session_id(store, SID_A)
    ses_bn = ses_note.basename
    assert ses_bn.startswith("ses-claude-r1-") and ses_note.meta["ai"] == "claude"

    out = _hook(vault, "subagent-start", {**base, "hook_event_name": "SubagentStart",
                                          "agent_id": "a8ed51da96cb159f8", "agent_type": "Explore"})
    ctx = out["hookSpecificOutput"]
    assert ctx["hookEventName"] == "SubagentStart"
    assert f"ai claude; client claude-code; parent: {ses_bn}" in ctx["additionalContext"]
    assert "TaskMem session node: sub-claude-" in ctx["additionalContext"]
    assert "(realm r1; ai claude;" in ctx["additionalContext"]
    sub = ses.find_by_agent_id(store, "a8ed51da96cb159f8")
    assert sub.basename.startswith("sub-claude-explore-") and sub.meta["ai"] == "claude"
    assert links.target(sub.meta["parent"]) == ses_bn

    # internal agents (no agent_type) are ignored at start and stop
    assert _hook(vault, "subagent-start", {**base, "agent_id": "int1", "agent_type": ""}) is None
    assert ses.find_by_agent_id(store, "int1") is None
    assert _hook(vault, "subagent-stop", {**base, "agent_id": "int1"}) is None

    _hook(vault, "subagent-stop", {**base, "agent_id": "a8ed51da96cb159f8",
                                   "agent_transcript_path": "/x/agent-a8ed51da96cb159f8.jsonl"})
    m = ses.find_by_agent_id(store, "a8ed51da96cb159f8").meta
    assert m["state"] == "ended" and m["transcript"] == "/x/agent-a8ed51da96cb159f8.jsonl"

    assert _hook(vault, "heartbeat", {**base, "hook_event_name": "Stop"}) is None
    assert _hook(vault, "session-end", {**base, "reason": "prompt_input_exit"}) is None
    assert ses.find_by_session_id(store, SID_A).meta["state"] == "ended"
    _clean(vault)

    rows = [json.loads(x) for x in (vault / "TaskMem/.tm/hooks.jsonl").read_text(encoding="utf-8").splitlines()]
    a1 = [r for r in rows if r["event"] == "subagent-start" and "node" in r][0]
    assert a1["a1_transcript_is_main"] is True and a1["a1_parent_node_known"] is True
    assert not (vault / "TaskMem/.tm/hook.log").exists()


def test_heartbeat_creates_missing_node(vault, repo):
    _hook(vault, "heartbeat", {"session_id": SID_B, "cwd": str(repo), "transcript_path": "/t.jsonl"})
    note = ses.find_by_session_id(Store(vault), SID_B)
    assert note is not None and note.meta["state"] == "live"


def test_hook_never_fails(vault, tmp_path, monkeypatch):
    assert _hook(vault, "session-start", None, raw="{not json") is None
    assert "JSONDecodeError" in (vault / "TaskMem/.tm/hook.log").read_text(encoding="utf-8")
    assert _hook(vault, "session-start", {"cwd": "/x"}) is None  # no session_id: skipped
    monkeypatch.delenv("TASKMEM_VAULT", raising=False)
    out = io.StringIO()
    assert hooks.run("session-start", None, stdin=io.StringIO("{}"), stdout=out) == 0 and out.getvalue() == ""


def test_settings_snippet_quotes_vault():
    snip = hooks.settings_snippet("/v/Obsidian Vault", "/bin/tm")
    cmd = snip["hooks"]["SessionEnd"][0]["hooks"][0]
    assert cmd["command"] == 'TASKMEM_VAULT="/v/Obsidian Vault" /bin/tm hook session-end' and cmd["timeout"] == 5
    assert set(snip["hooks"]) == {"SessionStart", "SubagentStart", "SubagentStop", "Stop", "SessionEnd", "PreToolUse"}
    pre = snip["hooks"]["PreToolUse"][0]
    assert pre["matcher"] == "*" and pre["hooks"][0]["command"].endswith("/bin/tm hook tool-start")


def test_antigravity_hooks_lifecycle(vault, repo):
    store = Store(vault)
    out = _hook(vault, "session-start", {
        "conversationId": SID_A,
        "workspacePaths": [str(repo)],
        "transcriptPath": "~/t.jsonl",
        "hookEventName": "SessionStart",
    }, client="antigravity")
    msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "TaskMem session node: ses-agy-gemini-r1-" in msg and "(realm r1; ai gemini; client antigravity)" in msg
    note = ses.find_by_session_id(store, SID_A)
    assert note is not None and note.meta["state"] == "live"
    assert note.basename.startswith("ses-agy-gemini-r1-") and note.meta["ai"] == "gemini"
    assert note.meta["client"] == "antigravity"
    assert not note.meta["transcript"].startswith("~") and Path(note.meta["transcript"]).name == "t.jsonl"
    hb = _hook(vault, "heartbeat", {
        "conversationId": SID_A,
        "cwd": str(repo),
        "hookEventName": "Stop",
    }, client="antigravity")
    assert hb == {"decision": "allow"}
    _clean(vault)


def test_session_ai_identifier_and_sub_inheritance(store, vault, repo):
    a = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), ai="antigravity")
    assert a["ai"] == "gemini" and a["node"].startswith("ses-gemini-r1-")
    assert _node(store, a["node"]).meta["title"].startswith("ses gemini r1 ")
    sub = ses.session_start(store, SID_A, host=HOST, agent_id="ag2", agent_type="Explore")
    assert sub["ai"] == "gemini" and sub["node"].startswith("sub-gemini-explore-")
    assert _node(store, sub["node"]).meta["ai"] == "gemini"
    _clean(vault)


def test_session_ai_inferred_from_transcript(store, vault, repo):
    a = ses.session_start(store, SID_A, host=HOST, cwd=str(repo),
                          transcript="/home/u/.claude/projects/p/x.jsonl")
    b = ses.session_start(store, SID_B, host=HOST, cwd=str(repo),
                          transcript="/home/u/.gemini/antigravity-cli/brain/id/t.jsonl")
    assert a["ai"] == "claude" and a["node"].startswith("ses-claude-r1-")
    assert b["ai"] == "gemini" and b["node"].startswith("ses-gemini-r1-")
    _clean(vault)


def test_heartbeat_backfills_missing_ai(store, vault, repo):
    t = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), now=t)["node"]
    assert _node(store, n).meta["ai"] is None
    hb = ses.session_heartbeat(store, n, min_interval_s=3600, now=t + timedelta(seconds=10), ai="gemini")
    assert not hb.get("skipped") and hb["ai"] == "gemini" and _node(store, n).meta["ai"] == "gemini"

    b = ses.session_start(store, SID_B, host=HOST, cwd=str(repo), now=t)["node"]
    note = _node(store, b)
    store.write(note.path, {**note.meta, "transcript": "/home/u/.claude/projects/p/x.jsonl"},
                note.body, expected_rev=note.meta["rev"])
    hb2 = ses.session_heartbeat(store, b, min_interval_s=3600, now=t + timedelta(seconds=10))
    assert not hb2.get("skipped") and hb2["ai"] == "claude" and _node(store, b).meta["ai"] == "claude"
    _clean(vault)


def test_antigravity_hook_fallbacks(vault, monkeypatch):
    assert _hook(vault, "session-start", None, raw="{not json", client="antigravity") == {}
    assert "JSONDecodeError" in (vault / "TaskMem/.tm/hook.log").read_text(encoding="utf-8")
    assert _hook(vault, "heartbeat", None, raw="{not json", client="antigravity") == {"decision": "allow"}
    monkeypatch.delenv("TASKMEM_VAULT", raising=False)
    for event, expected in (("session-start", {}), ("heartbeat", {"decision": "allow"})):
        out = io.StringIO()
        rc = hooks.run(event, None, stdin=io.StringIO("{}"), stdout=out, client="antigravity")
        assert rc == 0 and json.loads(out.getvalue()) == expected


def test_antigravity_settings_snippet():
    snip = hooks.settings_snippet("/v/Obsidian Vault", "/bin/tm", client="antigravity")
    assert set(snip) == {"taskmem-session"}
    group = snip["taskmem-session"]
    assert set(group) == {"SessionStart", "Stop"}
    assert group["SessionStart"][0] == {
        "type": "command",
        "command": 'TASKMEM_VAULT="/v/Obsidian Vault" /bin/tm hook --client antigravity session-start',
        "timeout": 10,
    }
    assert group["Stop"][0] == {
        "type": "command",
        "command": 'TASKMEM_VAULT="/v/Obsidian Vault" /bin/tm hook --client antigravity heartbeat',
        "timeout": 10,
    }


def test_native_claude_vs_claude_in_antigravity(vault, repo, tmp_path):
    store = Store(vault)
    _hook(vault, "session-start", {"session_id": SID_A, "cwd": str(repo), "hook_event_name": "SessionStart",
                                   "transcript_path": str(tmp_path / "a.jsonl"), "source": "startup"})
    native = ses.find_by_session_id(store, SID_A)
    assert native.basename.startswith("ses-claude-r1-")
    assert (native.meta["ai"], native.meta["client"]) == ("claude", "claude-code")
    out = _hook(vault, "session-start", {"conversationId": SID_B, "workspacePaths": [str(repo)],
                                         "model": "Claude Sonnet 4.5 (Thinking)"}, client="antigravity")
    assert "ai claude; client antigravity" in out["injectSteps"][0]["systemMessage"]["systemMessage"]
    agy = ses.find_by_session_id(store, SID_B)
    assert agy.basename.startswith("ses-agy-claude-r1-") and agy.meta["title"].startswith("ses agy claude r1 ")
    assert (agy.meta["ai"], agy.meta["client"]) == ("claude", "antigravity")
    sub = ses.session_start(store, SID_B, host=HOST, agent_id="ag9", agent_type="Explore")
    assert sub["node"].startswith("sub-agy-claude-explore-") and sub["client"] == "antigravity"
    _clean(vault)


def test_heartbeat_backfills_missing_client(store, vault, repo):
    t = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    n = ses.session_start(store, SID_A, host=HOST, cwd=str(repo), ai="claude", now=t)["node"]
    assert n.startswith("ses-claude-r1-") and _node(store, n).meta["client"] is None
    hb = ses.session_heartbeat(store, n, min_interval_s=3600, now=t + timedelta(seconds=10), client="claude")
    assert not hb.get("skipped") and hb["client"] == "claude-code"
    again = ses.session_heartbeat(store, n, min_interval_s=3600, now=t + timedelta(seconds=20), client="agy")
    assert again.get("skipped") and _node(store, n).meta["client"] == "claude-code"   # never overwritten
    _clean(vault)
