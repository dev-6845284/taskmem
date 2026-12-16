"""TaskStore: the DotpmClient contract (parametrised over the test FakeClient and TaskStore) and the
store-only behaviour (files, lists, checkboxes, moves, archive, journal, lock, change log)."""
from __future__ import annotations

import re

import pytest
from test_pm import PMClient

from taskmem.core import changes, journal, notes
from taskmem.core.errors import TmError
from taskmem.core.ops.task_records import brief_of
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore

RECORD_KEYS = {"id", "title", "type", "status", "progress", "parentId", "projectId", "tags", "dependencies",
               "path", "updatedAt", "description", "archived"}


@pytest.fixture(params=["fake", "store"])
def client(request, tmp_path):
    c = PMClient() if request.param == "fake" else TaskStore(tmp_path)
    c.core = c.create_project({"title": "Core"})
    c.wave = c.create_project({"title": "CO-W01 first", "parentId": c.core["id"]})
    c.wave2 = c.create_project({"title": "CO-W02 second", "parentId": c.core["id"]})
    return c


def _branch(c, title="Branch one", **extra):
    return c.create_task(c.wave["id"], {"title": title, "type": "task", "tags": ["tm/branch"],
                                        "description": "**Deliverable:** d", **extra})


def _leaf(c, parent, title="Leaf one"):
    return c.create_task(c.wave["id"], {"title": title, "type": "subtask", "parentId": parent["id"],
                                        "tags": ["tm/leaf"]})


# ---- contract: both implementations ------------------------------------------------------------
def test_projects_and_statuses(client):
    got = client.get_project(client.wave["id"])
    assert got["parentId"] == client.core["id"] and got["title"] == "CO-W01 first" and not got["archived"]
    assert {s["id"] for s in got["statuses"]} >= {"todo", "done", "cancelled"}
    assert client.complete_statuses(client.wave["id"]) == {"done", "cancelled"}
    assert {p["id"] for p in client.list_projects()} >= {client.core["id"], client.wave["id"]}


def test_create_and_read_tasks(client):
    b = _branch(client)
    leaf = _leaf(client, b)
    assert RECORD_KEYS <= set(b) and set(brief_of(b)) <= RECORD_KEYS
    assert (b["projectId"], b["parentId"], b["status"], b["tags"]) == (client.wave["id"], None, "todo", ["tm/branch"])
    assert leaf["parentId"] == b["id"] and leaf["type"] == "subtask"
    assert client.get_task(b["id"])["description"].startswith("**Deliverable:**")
    assert {t["id"] for t in client.list_tasks(client.wave["id"])} == {b["id"], leaf["id"]}


def test_update_with_if_match(client):
    b = _branch(client)
    upd = client.update_task(b["id"], {"progress": 50, "status": "in-progress"}, b["updatedAt"])
    assert upd["progress"] == 50 and upd["updatedAt"] != b["updatedAt"]
    with pytest.raises(TmError) as e:
        client.update_task(b["id"], {"progress": 60}, b["updatedAt"])
    assert e.value.code == "E_CONFLICT"
    assert client.get_task(b["id"])["progress"] == 50


def test_merge_list_keeps_existing(client):
    b = _branch(client)
    out = client.merge_list(b["id"], "tags", add=["tm/c/x", "tm/branch"])
    assert out["tags"] == ["tm/branch", "tm/c/x"]
    assert client.merge_list(b["id"], "tags", remove=["tm/c/x"])["tags"] == ["tm/branch"]


def test_errors(client):
    for call in (lambda: client.get_task("nope"), lambda: client.get_project("nope")):
        with pytest.raises(TmError) as e:
            call()
        assert e.value.code == "E_NOT_FOUND"
    with pytest.raises(TmError) as e:
        client.create_task(client.wave["id"], {"title": "bad #title"})
    assert e.value.code == "E_SCHEMA" and client.list_tasks(client.wave["id"]) == []


def test_archive_project_and_task(client):
    b = _branch(client)
    assert client.archive_task(b["id"])["archived"] is True
    assert client.list_tasks(client.wave["id"]) == []
    assert client.archive_project(client.wave2["id"])["archived"] is True
    assert client.wave2["id"] not in {p["id"] for p in client.list_projects()}
    assert client.wave2["id"] in {p["id"] for p in client.list_projects(include_archived=True)}


def test_move_under_parent_and_to_other_wave(client):
    a, b = _branch(client, "Branch A"), _branch(client, "Branch B")
    moved = client.move_task(b["id"], parentId=a["id"])
    assert moved["parentId"] == a["id"] and moved["projectId"] == client.wave["id"]
    other = client.move_task(a["id"], projectId=client.wave2["id"])
    assert other["projectId"] == client.wave2["id"]


def test_search(client):
    _branch(client, "Find the parser")
    _branch(client, "Other thing")
    assert [t["title"] for t in client.search_tasks(query="parser")] == ["Find the parser"]


# ---- store only ------------------------------------------------------------------------------------
@pytest.fixture
def ts(tmp_path):
    s = TaskStore(tmp_path)
    s.core = s.create_project({"title": "Kėdainių branduolys", "icon": "🧪"})
    s.wave = s.create_project({"title": "KE-W01 pirma", "parentId": s.core["id"]})
    s.wave2 = s.create_project({"title": "KE-W02 antra", "parentId": s.core["id"]})
    return s


def _note(ts, rec):
    return notes.read(ts.vault / rec["path"])


def test_files_envelope_and_parent_lists(ts):
    b = _branch(ts, "Šaknis – pirma")
    assert b["path"].endswith("KE-W01 pirma/_tasks/šaknis-–-pirma.md")
    n = _note(ts, b)
    assert (n.meta["tmv"], n.meta["kind"], n.meta["rev"]) == (1, "task", 1)
    assert n.body.endswith("\n\nProject: [[KE-W01 pirma|KE-W01 pirma]]")
    wave_before = ts.get_project(ts.wave["id"])
    leaf = _leaf(ts, b, "Lapas")
    parent = _note(ts, b)
    assert parent.meta["subtaskIds"] == ["[[lapas|Lapas]]"] and parent.meta["rev"] == 2
    assert parent.body.endswith("## Subtasks\n- [ ] [[lapas|Lapas]]")
    assert ts.get_task(b["id"])["updatedAt"] == b["updatedAt"]      # child lists are not record changes
    assert ts.get_project(ts.wave["id"])["updatedAt"] == wave_before["updatedAt"]
    assert _note(ts, leaf).body == "\nParent: [[šaknis-–-pirma|Šaknis – pirma]]"
    wave_note = notes.read(ts.vault / ts.wave["path"])
    assert wave_note.meta["parent"] == "[[Projects/Kėdainių branduolys/Kėdainių branduolys]]"
    assert wave_note.body == "\n# 📋 KE-W01 pirma\n\n## Tasks\n- [ ] [[šaknis-–-pirma|Šaknis – pirma]]\n"


def test_status_checkbox_and_completed(ts):
    b = _branch(ts)
    leaf = _leaf(ts, b)
    done = ts.update_task(leaf["id"], {"status": "done", "progress": 100})
    assert done["completed"] and "- [x] [[leaf-one|Leaf one]]" in _note(ts, b).body
    back = ts.update_task(leaf["id"], {"status": "todo"})
    assert back["completed"] == "" and "- [ ] [[leaf-one|Leaf one]]" in _note(ts, b).body
    with pytest.raises(TmError) as e:
        ts.update_task(leaf["id"], {"status": "nearly"})
    assert e.value.code == "E_SCHEMA"


def test_positions_and_reorder(ts):
    a, b, c = (_branch(ts, t) for t in ("Alpha", "Beta", "Gamma"))
    assert [t["position"] for t in ts.list_tasks(ts.wave["id"])] == [0, 1, 2]
    ts.move_task(c["id"], before=a["id"])
    assert [t["title"] for t in ts.list_tasks(ts.wave["id"])] == ["Gamma", "Alpha", "Beta"]
    ts.move_task(c["id"], after=b["id"])
    assert [t["title"] for t in ts.list_tasks(ts.wave["id"])] == ["Alpha", "Beta", "Gamma"]
    leaf = _leaf(ts, a, "Under alpha")
    assert [t["title"] for t in ts.list_tasks(ts.wave["id"])] == ["Alpha", "Under alpha", "Beta", "Gamma"]
    with pytest.raises(TmError) as e:
        ts.move_task(a["id"], parentId=leaf["id"])
    assert e.value.code == "E_CYCLE"


def test_move_to_other_wave_moves_the_subtree(ts):
    b = _branch(ts)
    leaf = _leaf(ts, b)
    ts.move_task(b["id"], projectId=ts.wave2["id"])
    moved, kid = ts.get_task(b["id"]), ts.get_task(leaf["id"])
    assert "KE-W02 antra/_tasks/" in moved["path"] and "KE-W02 antra/_tasks/" in kid["path"]
    assert kid["projectId"] == ts.wave2["id"] and kid["parentId"] == b["id"]
    assert not (ts.vault / b["path"]).exists()
    assert notes.read(ts.vault / ts.wave["path"]).meta["taskIds"] == []
    assert ts.get_project(ts.wave2["id"])["taskCount"] == 2


def test_archive_moves_files_and_back(ts):
    b = _branch(ts)
    leaf = _leaf(ts, b)
    ts.archive_task(b["id"])
    assert "/_tasks/Archive/" in ts.get_task(leaf["id"])["path"]
    assert ts.list_tasks(ts.wave["id"]) == [] and len(ts.list_tasks(ts.wave["id"], include_archived=True)) == 2
    assert ts.get_project(ts.wave["id"])["taskCount"] == 0
    ts.archive_task(b["id"], archived=False)
    assert "/Archive/" not in ts.get_task(leaf["id"])["path"]


def test_update_project_chain_and_guards(ts):
    w2 = ts.update_project(ts.wave2["id"], {"parentId": ts.wave["id"], "description": "prev: [[KE-W01 pirma]]"})
    assert w2["parentId"] == ts.wave["id"] and w2["description"].startswith("prev: [[KE-W01 pirma]]")
    note = notes.read(ts.vault / ts.wave2["path"])
    assert note.meta["parent"] == "[[Projects/Kėdainių branduolys/KE-W01 pirma/KE-W01 pirma]]"
    assert ts.archive_project(ts.wave["id"])["archived"] and ts.get_project(ts.wave2["id"])["archived"]
    for fields, code in (({"parentId": ts.wave2["id"]}, "E_CYCLE"), ({"parentId": None}, "E_STATE"),
                         ({"title": "New"}, "E_SCHEMA")):
        with pytest.raises(TmError) as e:
            ts.update_project(ts.wave["id"], fields)
        assert e.value.code == code


def test_rename_keeps_basename_and_updates_aliases(ts):
    b = _branch(ts)
    leaf = _leaf(ts, b)
    ts.update_task(b["id"], {"title": "Branch renamed"})
    assert ts.get_task(b["id"])["path"] == b["path"]
    assert "[[branch-one|Branch renamed]]" in notes.read(ts.vault / ts.wave["path"]).body
    assert _note(ts, leaf).body.endswith("Parent: [[branch-one|Branch renamed]]")


def test_dependencies_are_ids_outside_links_inside(ts):
    a = _branch(ts, "Alpha")
    b = _branch(ts, "Beta", dependencies=[a["id"]])
    assert b["dependencies"] == [a["id"]] and _note(ts, b).meta["dependencies"] == ["[[alpha|Alpha]]"]
    with pytest.raises(TmError) as e:
        ts.update_task(b["id"], {"dependencies": ["missing"]})
    assert e.value.code == "E_NOT_FOUND"


def test_unmigrated_note_gets_the_envelope_on_first_write(ts):
    b = _branch(ts)
    p = ts.vault / b["path"]
    text = p.read_text(encoding="utf-8")
    p.write_text(text.replace("tmv: 1\n", "").replace('kind: "task"\n', "").replace("rev: 1\n", ""), "utf-8")
    ts.update_task(b["id"], {"progress": 10})
    after = p.read_text(encoding="utf-8")
    assert "tmv: 1\n" in after and "rev: 1\n" in after and 'progress: 10\n' in after


def test_journal_rolls_forward_after_a_crash(ts, monkeypatch):
    b = _branch(ts)
    real, calls = journal.apply_step, []

    def crash_on_second(store, step):
        calls.append(step["op"])
        if len(calls) == 2:
            raise RuntimeError("power cut")
        real(store, step)

    monkeypatch.setattr(journal, "apply_step", crash_on_second)
    with pytest.raises(RuntimeError):
        _leaf(ts, b, "Half written")
    monkeypatch.setattr(journal, "apply_step", real)
    assert journal.roll_forward(ts.store) is not None
    parent = ts.get_task(b["id"])
    kids = [t for t in ts.list_tasks(ts.wave["id"]) if t["parentId"] == b["id"]]
    assert [k["title"] for k in kids] == ["Half written"] and parent["id"] == b["id"]


def test_lock_timeout_and_change_log(ts):
    other = Store(ts.vault, lock_timeout=0.1)
    before = changes.last_seq(ts.store.state_dir)
    with ts.store.lock():
        with pytest.raises(TmError) as e:
            TaskStore(other).create_task(ts.wave["id"], {"title": "Blocked"})
    assert e.value.code == "E_LOCKED"
    _branch(ts)
    assert changes.last_seq(ts.store.state_dir) == before + 2      # the new note and the wave's list


def test_updated_at_strictly_increases(ts):
    b = _branch(ts)
    stamps = [b["updatedAt"]]
    for i in range(5):
        stamps.append(ts.update_task(b["id"], {"progress": i})["updatedAt"])
    assert stamps == sorted(stamps) and len(set(stamps)) == len(stamps)


def test_store_keeps_families_apart(ts):
    b = _note(ts, _branch(ts))
    with pytest.raises(TmError) as e:
        ts.store.write("TaskMem/global/x.md", b.meta, b.body, create=True)
    assert e.value.code == "E_SCHEMA"


def test_store_mints_16_character_ids(ts):
    """The schema accepts 4–32 characters (test and older ids); TaskStore itself always makes 16."""
    t = _branch(ts)
    for rid in (t["id"], ts.core["id"], ts.wave["id"]):
        assert re.fullmatch(r"[a-z0-9]{16}", rid), rid
