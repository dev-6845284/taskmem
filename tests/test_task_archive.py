"""B2 guidance 1: two archive views stay as they were.

- TaskStore's API record (dotpm parity): a task is archived only when its file is in `_tasks/Archive/`; a todo
  task in an archived wave reports `archived: false`, its wave `archived: true`.
- tm's own view (vault.py): everything below an archived project folder counts as archived, so validate (the
  wave caps), session_attach and the wave archive plan treat that task as archived.

The same checks run on the notes as TaskStore wrote them (after migration: with the tm envelope) and with the
envelope stripped (before migration, as dotpm wrote them): the results must be equal.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from taskmem.core.errors import TmError
from taskmem.core.ops import realm as rl
from taskmem.core.ops import session as ses
from taskmem.core.ops import upkeep
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.taskstore import TaskStore
from taskmem.core.vault import load

LATER = datetime.now(timezone.utc) + timedelta(days=30)      # W02's task finished today: due by then
ENVELOPE_RE = re.compile(r'(?m)^(?:tmv: 1|kind: "(?:task|wave|project)"|rev: \d+)\n')


@pytest.fixture
def world(vault):
    store = Store(vault)
    ts = TaskStore(store)
    core = ts.create_project({"title": "Arch core"})
    w1 = ts.create_project({"title": "AR-W01 closed", "parentId": core["id"]})
    w2 = ts.create_project({"title": "AR-W02 open", "parentId": core["id"]})
    held = ts.create_task(w1["id"], {"title": "Still todo", "type": "task"})
    for i in range(20):                                   # 21 branch tasks: over the wave hard cap (20)
        ts.create_task(w1["id"], {"title": f"Branch {i:02d}", "type": "task", "tags": ["tm/branch"]})
    ts.create_task(w2["id"], {"title": "Done work", "type": "task", "tags": ["tm/branch"], "status": "done"})
    rl.link_core_to_realm(store, "r1", "Arch core")
    assert _caps(store)                                   # control: while W01 is open its branches count
    assert upkeep.wave_archive_plan(store, ts, "r1", now=LATER) == []    # control: W01's open task blocks
    ts.archive_project(w1["id"])
    return store, ts, w1, held


def _caps(store) -> list:
    r = validate(store.vault)
    return [f for f in r["errors"] + r["warnings"] if f["rule"] == "I3" and "AR-W01" in f["path"]]


def _strip_envelopes(root):
    for p in (root / "Projects").rglob("*.md"):
        text = p.read_text(encoding="utf-8")
        end = text.find("\n---", 4)
        p.write_text(ENVELOPE_RE.sub("", text[:end + 1]) + text[end + 1:], encoding="utf-8")


def _tm_view(store, ts, held, w1, repo) -> dict:
    caps = _caps(store)
    node = ses.session_start(store, "2d46c0d6-8ebc-42b0-b276-e2501e14e1d0", host="h", cwd=str(repo))["node"]
    with pytest.raises(TmError) as e:
        ses.session_attach(store, node, held["id"])
    return {"archived_in_index": load(store.vault).task_by_id[held["id"]].archived, "caps": caps,
            "attach": e.value.code, "plan": [w["wave"] for w in upkeep.wave_archive_plan(store, ts, "r1", now=LATER)],
            "api_task": ts.get_task(held["id"])["archived"], "api_wave": ts.get_project(w1["id"])["archived"],
            "api_lists_it": held["id"] in {t["id"] for t in ts.list_tasks(w1["id"])}}


def test_todo_task_in_archived_wave_before_and_after_migration(world, tmp_path):
    store, ts, w1, held = world
    repo = tmp_path / "repo"
    repo.mkdir()
    after = _tm_view(store, ts, held, w1, repo)
    assert after == {"archived_in_index": True, "caps": [], "attach": "E_STATE", "plan": ["AR-W02 open"],
                     "api_task": False, "api_wave": True, "api_lists_it": True}
    _strip_envelopes(store.vault)
    assert "tmv" not in (store.vault / held["path"]).read_text(encoding="utf-8")
    assert _tm_view(store, TaskStore(store), held, w1, repo) == after
