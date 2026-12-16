"""The persistent TaskIndex cache `.tm/taskindex.json`: a new process re-parses only changed notes, sees hand
edits and deletions, and survives a broken cache file. Synthetic notes only."""
from __future__ import annotations

import json
import os

import pytest

from taskmem.core import indexcache, notes
from taskmem.core.ops import backup
from taskmem.core.taskindex import TaskIndex
from taskmem.core.taskstore import TaskStore


@pytest.fixture
def world(tmp_path):
    ts = TaskStore(tmp_path)
    core = ts.create_project({"title": "Core"})
    wave = ts.create_project({"title": "CO-W01 first", "parentId": core["id"]})
    tasks = [ts.create_task(wave["id"], {"title": f"Task {n}", "type": "task"}) for n in range(3)]
    ts.list_projects()                                    # a read saves the cache
    return ts, wave, tasks


def _cold(ts: TaskStore, monkeypatch) -> tuple[TaskStore, list]:
    """A TaskStore as a new process sees it, counting the notes it parses."""
    seen, real = [], notes.read
    monkeypatch.setattr(notes, "read", lambda p: seen.append(p.name) or real(p))
    return TaskStore(ts.vault), seen


def test_cold_store_parses_nothing_when_unchanged(world, monkeypatch):
    ts, wave, tasks = world
    assert (ts.store.state_dir / indexcache.NAME).is_file()
    cold, seen = _cold(ts, monkeypatch)
    assert {t["id"] for t in cold.list_tasks(wave["id"])} == {t["id"] for t in tasks}
    assert cold.get_task(tasks[0]["id"])["title"] == "Task 0" and seen == []


def test_hand_edit_and_delete_are_seen(world, monkeypatch):
    ts, wave, tasks = world
    path, gone = (ts.vault / ts.get_task(t["id"])["path"] for t in tasks[:2])
    text = path.read_text(encoding="utf-8").replace('title: "Task 0"', 'title: "Task zero"')
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000))
    gone.unlink()
    cold, seen = _cold(ts, monkeypatch)
    assert cold.get_task(tasks[0]["id"])["title"] == "Task zero" and seen == [path.name]
    assert {t["id"] for t in cold.list_tasks(wave["id"])} == {tasks[0]["id"], tasks[2]["id"]}
    files = json.loads((ts.store.state_dir / indexcache.NAME).read_text(encoding="utf-8"))["files"]
    assert len(files) == 4                                # core, wave, two tasks: saved again


def test_store_writes_reach_other_cold_stores(world, monkeypatch):
    ts, _, tasks = world
    ts.update_task(tasks[2]["id"], {"progress": 70}, ts.get_task(tasks[2]["id"])["updatedAt"])
    cold, _ = _cold(ts, monkeypatch)
    assert cold.get_task(tasks[2]["id"])["progress"] == 70


@pytest.mark.parametrize("junk", ["", "{not json", '{"v": 999, "files": {}}', '{"v": 1, "files": {"x": [1]}}'])
def test_broken_cache_counts_as_empty(world, monkeypatch, junk):
    ts, wave, tasks = world
    (ts.store.state_dir / indexcache.NAME).write_text(junk, encoding="utf-8")
    cold, seen = _cold(ts, monkeypatch)
    assert len(cold.list_tasks(wave["id"])) == 3 and len(seen) == 5


def test_frontmatter_json_cannot_hold_is_parsed_each_time(tmp_path):
    note = tmp_path / "Projects" / "Odd.md"
    note.parent.mkdir(parents=True)
    note.write_text("---\nid: odd1234\ntitle: Odd\npm-project: true\n1: int key\n---\n", encoding="utf-8")
    cache = tmp_path / "cache.json"
    TaskIndex(tmp_path, cache=cache).refresh()
    assert json.loads(cache.read_text(encoding="utf-8"))["files"] == {}
    assert TaskIndex(tmp_path, cache=cache).refresh().by_id["odd1234"].meta[1] == "int key"


def test_unwritable_cache_is_ignored(world, monkeypatch):
    ts, wave, _ = world
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError("read-only")))
    cold = TaskStore(ts.vault)
    cold.idx._disk = ts.vault / "nowhere" / indexcache.NAME
    assert len(cold.list_tasks(wave["id"])) == 3
    assert not list(cold.idx._disk.parent.glob("*.tmp"))


def test_backups_leave_the_cache_out_and_keep_the_journal(world):
    ts, _, _ = world
    (ts.store.state_dir / "journal.json").write_text("{}", encoding="utf-8")
    rels = {rel for rel, _ in backup._collect(ts.vault)}
    assert f"TaskMem/.tm/{indexcache.NAME}" not in rels and any(r.startswith("Projects/") for r in rels)
    assert "TaskMem/.tm/journal.json" in rels and "TaskMem/.tm/changes.jsonl" in rels
