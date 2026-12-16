"""`tm migrate dotpm` on the synthetic every-shape world (tests/taskworld.py):
the dry run writes nothing, apply is a textual insert and idempotent, revert restores every byte, the
guard refuses on a pending journal and on a reachable dotpm API (not fooled by a copy's data.json, never
weakened for a live vault), and --against finds a parity diff."""
from __future__ import annotations

import contextlib
import hashlib
import http.server
import json
import socket
import threading
from pathlib import Path

import pytest
import taskworld as tw

from taskmem import cli
from taskmem.core import notes
from taskmem.core.errors import TmError
from taskmem.core.ops import migrate_dotpm as md
from taskmem.core.ops import migrate_guard as guard
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore

STATUSES = [{"id": "todo", "label": "To Do", "color": "#111111", "icon": "", "complete": False},
            {"id": "in-progress", "label": "Doing", "color": "#222222", "icon": "", "complete": False},
            {"id": "done", "label": "Done", "color": "#333333", "icon": "", "complete": True},
            {"id": "cancelled", "label": "Dropped", "color": "#444444", "icon": "", "complete": True}]


def _dead_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def _api():
    """A stand-in dotpm Local API that answers every GET (health included)."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def _data_json(vault: Path, port: int):
    p = vault / guard.DATA
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"localApiEnabled": True, "localApiPort": port, "localApiToken": "synthetic-token",
                             "statuses": STATUSES}), encoding="utf-8")


@pytest.fixture
def world(tmp_path, monkeypatch):
    vault = tw.build(tmp_path / "vault")
    (vault / "TaskMem/.tm").mkdir(parents=True)
    (vault / "TaskMem/.tm/lock").touch()     # as in a used vault: the store's lock file exists
    _data_json(vault, _dead_port())
    monkeypatch.setattr(guard, "OBSIDIAN_CONFIG", tmp_path / "no-obsidian.json")
    monkeypatch.delenv("DOTPM_URL", raising=False)
    return vault


def _digest(vault: Path) -> dict[str, str]:
    return {p.relative_to(vault).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(vault.rglob("*")) if p.is_file()}


def _tm(vault: Path, *argv) -> int:
    return cli.main(["--vault", str(vault), *argv])


def test_dry_run_is_clean_and_writes_nothing(world, capsys):
    before = _digest(world)
    assert _tm(world, "--json", "migrate", "dotpm") == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["clean"] and rep["plan"]["migrate"] == 14 and rep["plan"]["already"] == 0
    assert rep["counts"]["before"] == rep["counts"]["after"]
    assert rep["counts"]["before"]["kinds"] == {"project": 2, "task": 9, "wave": 3}
    assert rep["counts"]["before"]["archived_task_files"] == 1 and rep["counts"]["before"]["archived_waves"] == 1
    assert _digest(world) == before


def test_apply_inserts_the_envelope_and_is_idempotent(world, capsys):
    before = {rel: (world / rel).read_text(encoding="utf-8") for rel in _digest(world) if rel.startswith("Projects/")}
    assert _tm(world, "--json", "migrate", "dotpm", "--apply") == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["clean"] and rep["applied"]["migrated"] == 14 and rep["plan"]["migrate"] == 0
    for rel, old in before.items():
        new = (world / rel).read_text(encoding="utf-8")
        meta = notes.parse(new).meta
        assert new.replace(f'tmv: 1\nkind: "{meta["kind"]}"\nrev: 1\n', "", 1) == old
    settings = notes.read(world / md.SETTINGS_NOTE).meta
    assert settings["statuses"] == STATUSES and "localApiToken" not in json.dumps(settings)
    snapshot = _digest(world)
    assert _tm(world, "--json", "migrate", "dotpm", "--apply") == 0
    again = json.loads(capsys.readouterr().out)
    assert again["applied"]["migrated"] == 0 and _digest(world) == snapshot
    assert not (world / "TaskMem/.tm/taskindex.json").exists() and not (world / "TaskMem/.tm/changes.jsonl").exists()


def test_revert_restores_every_byte(world, capsys):
    original = _digest(world)
    assert _tm(world, "migrate", "dotpm", "--apply") == 0
    capsys.readouterr()
    assert _tm(world, "--json", "migrate", "dotpm", "--revert") == 0
    assert json.loads(capsys.readouterr().out)["reverted"] == 14
    assert _digest(world) == original
    assert not (world / md.SETTINGS_NOTE).exists()


def test_crlf_notes_keep_every_byte_through_apply_and_revert(world, capsys):
    """A note saved with CRLF (a Windows editor, or a Windows checkout) keeps its line endings."""
    for p in (world / "Projects").rglob("*.md"):
        p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    original = _digest(world)
    assert _tm(world, "migrate", "dotpm", "--apply") == 0
    note = next((world / "Projects").rglob(f"{tw.basename_of('empty')}.md")).read_bytes()
    assert b"\r\ntmv: 1\r\n" in note and b"\n" not in note.replace(b"\r\n", b"")
    assert _tm(world, "migrate", "dotpm", "--revert") == 0
    capsys.readouterr()
    assert _digest(world) == original


def test_store_writes_after_apply_are_counted_by_revert(world):
    store = Store(world)
    p, _ = md.dry_run(world)
    md.apply(store, p, env={})
    ts = TaskStore(store, cache=False)
    t = ts.get_task(tw.IDS["empty"])
    ts.update_task(t["id"], {"progress": 10}, t["updatedAt"])
    res = md.revert(store, env={})
    assert res["reverted"] == 14 and res["written_since_migration"] == 1 and res["settings_note_removed"]
    assert "rev" not in notes.read(world / ts.get_task(t["id"])["path"]).meta


def test_pending_journal_refuses(world):
    store = Store(world)
    store.state_dir.mkdir(parents=True, exist_ok=True)
    (store.state_dir / "journal.json").write_text("{}", encoding="utf-8")
    p, _ = md.dry_run(world)
    with pytest.raises(TmError) as e:
        md.apply(store, p, env={})
    assert e.value.code == "E_STATE" and "journal" in str(e.value)
    with pytest.raises(TmError):
        md.revert(store, env={})


def test_guard_on_a_copy_probes_this_vaults_api_unless_dotpm_url_says_otherwise(world):
    store = Store(world)
    with _api() as port:
        _data_json(world, port)          # a copy's data.json points at the running (live) API
        with pytest.raises(TmError) as e:
            guard.check(store, env={})
        assert e.value.code == "E_STATE" and str(port) in str(e.value)
        dead = f"http://127.0.0.1:{_dead_port()}"
        assert guard.check(store, env={"DOTPM_URL": dead}) == {"live_vault": False, "probed": [dead]}
        with pytest.raises(TmError):
            guard.check(store, env={"DOTPM_URL": f"http://127.0.0.1:{port}"})


def test_guard_is_never_weakened_for_a_live_vault(world, tmp_path, monkeypatch):
    config = tmp_path / "obsidian.json"
    config.write_text(json.dumps({"vaults": {"a1": {"path": str(world)}}}), encoding="utf-8")
    store = Store(world)
    dead = f"http://127.0.0.1:{_dead_port()}"
    with _api() as port:
        _data_json(world, port)
        with pytest.raises(TmError):     # DOTPM_URL cannot replace the live vault's own port
            guard.check(store, env={"DOTPM_URL": dead}, config=config)
    _data_json(world, _dead_port())
    monkeypatch.setattr(guard, "obsidian_running", lambda: True)
    with pytest.raises(TmError) as e:
        guard.check(store, env={"DOTPM_URL": dead}, config=config)
    assert "Obsidian is running" in str(e.value)
    monkeypatch.setattr(guard, "obsidian_running", lambda: False)
    assert guard.check(store, env={}, config=config)["live_vault"] is True


def test_apply_refuses_while_the_api_answers(world):
    with _api() as port:
        _data_json(world, port)
        before = _digest(world)
        assert _tm(world, "migrate", "dotpm", "--apply") == 2
        assert _digest(world) == before


def _snapshot_of(vault: Path) -> dict:
    ts = TaskStore(vault, cache=False)
    projects = ts.list_projects(include_archived=True)
    return {"taken": "x", "projects": projects,
            "project_details": {p["id"]: ts.get_project(p["id"]) for p in projects},
            "tasks": {p["id"]: ts.list_tasks(p["id"], include_archived=True) for p in projects}}


def test_against_reports_known_normalisations_apart_and_finds_a_diff(world, tmp_path, capsys):
    snap = _snapshot_of(world)
    first = snap["tasks"][tw.PIDS[tw.W1]][0]
    first["description"] += "\n"                       # dotpm keeps a trailing newline
    core = next(p for p in snap["projects"] if p["id"] == tw.PIDS[tw.CORE])
    snap["projects"].remove(core)
    snap["projects"].append(core)                       # another list_projects order
    snap["project_details"][core["id"]]["description"] = ""   # dotpm served a cached empty description
    file = tmp_path / "snap.json"
    file.write_text(json.dumps(snap), encoding="utf-8")
    assert _tm(world, "migrate", "dotpm", "--apply") == 0
    capsys.readouterr()
    assert _tm(world, "--json", "migrate", "dotpm", "--against", str(file)) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["parity"]["diffs"] == [] and rep["parity"]["tasks"] == 9
    assert rep["parity"]["known"] == {"list_projects_order": 1, "project_description_cache_only_empty": 1,
                                      "task_description_trailing_newline": 1}
    snap["tasks"][tw.PIDS[tw.W1]][1]["progress"] = 77
    file.write_text(json.dumps(snap), encoding="utf-8")
    assert _tm(world, "--json", "migrate", "dotpm", "--against", str(file)) == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["parity"]["diffs"] == [{"kind": "task", "id": snap["tasks"][tw.PIDS[tw.W1]][1]["id"],
                                       "field": "progress", "side": "value"}]


def test_partial_envelope_and_crlf(world):
    note = next((world / "Projects").rglob(f"{tw.basename_of('empty')}.md"))
    text = note.read_text(encoding="utf-8")
    note.write_text(text.replace("---\n", "---\nrev: 3\n", 1), encoding="utf-8")
    p, rep = md.dry_run(world)
    assert [x["path"] for x in rep["plan"]["problems"]] == [note.relative_to(world).as_posix()]
    with pytest.raises(TmError):
        md.apply(Store(world), p, env={})
    crlf = text.replace("\n", "\r\n")
    out = md.insert_envelope(crlf, "task")
    assert out.count("\r\n") == crlf.count("\r\n") + 3 and md.strip_envelope(out) == crlf


def test_snapshot_must_live_outside_the_vault(world):
    assert _tm(world, "migrate", "dotpm", "--snapshot", str(world / "snap.json")) == 2
    assert not (world / "snap.json").exists()
