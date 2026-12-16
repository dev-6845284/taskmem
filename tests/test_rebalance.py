"""Wave rebalance (Design.md §4 wave cap 12/20) and its vault-wide upkeep job."""
from __future__ import annotations

import pytest
from conftest import make_client
from test_tasks import FakeClient

from taskmem.core.errors import TmError
from taskmem.core.ops import realm as rl
from taskmem.core.ops import rebalance as rb
from taskmem.core.ops import schedule as sch
from taskmem.core.ops import task as tk
from taskmem.core.store import Store


class MoveClient(FakeClient):
    def move_task(self, tid, **move):
        self.calls.append(("move_task", tid, move))
        t = self.tasks[tid]
        t["projectId"] = move["projectId"]
        for kid in self.tasks.values():   # dotpm moves subtasks with their branch
            if kid["parentId"] == tid:
                kid["projectId"] = move["projectId"]
        return dict(t)


@pytest.fixture
def store(vault):
    return Store(vault)


@pytest.fixture
def dp(store, client_kind, tmp_path):
    c = make_client(client_kind, MoveClient, tmp_path / "pm")
    c.core = c.add_project("Core")
    c.wave = c.add_project("CO-W01 Effects", parent=c.core["id"])
    rl.ensure_realm(store, "r1")
    rl.link_core_to_realm(store, "r1", "Core")
    for i in range(29):
        c.add_task(c.wave["id"], title=f"fx{i:02d}", status="done", tags=["tm/branch"],
                   createdAt=f"2026-11-21T10:{i:02d}:00Z")
    c.leaf = c.add_task(c.wave["id"], title="fx28 leaf", parentId="t0031", type="subtask", tags=["tm/leaf"])
    return c


def _wave(dp, title):
    return next(p for p in dp.projects.values() if p["title"] == title)


def test_plan_is_read_only(store, dp):
    plan = rb.wave_rebalance(store, dp, dp.wave["id"])
    assert plan["tasks"] == 29 and plan["keep"] == 12 and plan["realm"] == "r1"
    assert [(m["label"], len(m["tasks"])) for m in plan["moves"]] == [("Effects 2", 12), ("Effects 3", 5)]
    assert plan["moves"][0]["tasks"][0]["title"] == "fx12"
    assert not [c for c in dp.calls if c[0] in ("move_task", "create_project")]


def test_commit_moves_overflow_in_creation_order(store, dp):
    res = rb.wave_rebalance(store, dp, dp.wave["id"], mode="commit")
    assert [(m["wave"], len(m["tasks"])) for m in res["moved"]] == [("CO-W02 Effects 2", 12),
                                                                     ("CO-W03 Effects 3", 5)]
    left = sorted(t["title"] for t in dp.list_tasks(dp.wave["id"]))
    assert left == [f"fx{i:02d}" for i in range(12)]
    w3 = _wave(dp, "CO-W03 Effects 3")
    assert dp.tasks[dp.leaf["id"]]["projectId"] == w3["id"]          # the leaf followed fx28
    assert "Overflow of CO-W01 Effects" in w3["description"] and "[[CO-W01" not in w3["description"]
    assert rb.overfull_waves(store, dp) == []
    again = rb.wave_rebalance(store, dp, dp.wave["id"], mode="commit")   # idempotent
    assert again["moved"] == []


def test_rerun_fills_existing_overflow_wave(store, dp):
    tk_ids = [t["id"] for t in rb._branch_tasks(dp, dp.wave)]
    w2 = dp.add_project("CO-W02 Effects 2", parent=dp.core["id"])
    for tid in tk_ids[12:20]:                     # a run that died after 8 moves
        dp.move_task(tid, projectId=w2["id"])
    res = rb.wave_rebalance(store, dp, dp.wave["id"], mode="commit")
    assert [(m["wave"], len(m["tasks"]), m["created"]) for m in res["moved"]] == [
        ("CO-W02 Effects 2", 4, False), ("CO-W03 Effects 3", 5, True)]


def test_refuses_non_wave(store, dp):
    with pytest.raises(TmError) as e:
        rb.wave_rebalance(store, dp, dp.core["id"])
    assert e.value.code == "E_STATE"


def test_finished_tasks_count_toward_wave_cap(dp):
    with pytest.raises(TmError) as e:   # 29 finished tasks: the 30th is over the hard cap
        tk.task_create(dp, "One more", {"est_calls": 5}, "d", "a", wave_id=dp.wave["id"])
    assert e.value.code == "E_CAP"


def test_upkeep_job_is_vault_wide_and_deterministic(store, dp):
    other = dp.add_project("Other")
    dp.add_project("OT-W01 loose", parent=other["id"])
    nxt = sch.upkeep_next(store, dp)
    job = next(j for j in nxt["jobs"] if j["job"] == "wave_rebalance")
    assert job["realm"] == sch.VAULT and job["deterministic"]
    assert job["targets"] == [{"wave": "CO-W01 Effects", "wave_id": dp.wave["id"], "realm": "r1", "tasks": 29}]
    assert nxt["unlinked_cores"] == ["Other"]
    sch.upkeep_done(store, "wave_rebalance")
    assert not [j for j in sch.upkeep_next(store, dp)["jobs"] if j["job"] == "wave_rebalance"]
    assert "wave_rebalance" in sch.upkeep_next(store, None)["skipped"]


def test_rebalancing_an_overflow_wave_counts_on_not_stacks(store, dp):
    rb.wave_rebalance(store, dp, dp.wave["id"], mode="commit")       # → Effects 2 (12), Effects 3 (5)
    w2 = _wave(dp, "CO-W02 Effects 2")
    for i in range(10):                                               # Effects 2 grows past its cap
        dp.add_task(w2["id"], title=f"gx{i:02d}", status="done", tags=["tm/branch"],
                    createdAt=f"2026-11-22T10:{i:02d}:00Z")
    plan = rb.wave_rebalance(store, dp, w2["id"])
    assert [(m["label"], len(m["tasks"])) for m in plan["moves"]] == [("Effects 3", 10)]
    res = rb.wave_rebalance(store, dp, w2["id"], mode="commit")
    assert [(m["wave"], len(m["tasks"])) for m in res["moved"]] == [("CO-W03 Effects 3", 7),
                                                                     ("CO-W04 Effects 4", 3)]
    titles = {p["title"] for p in dp.projects.values()}
    assert not [t for t in titles if t.endswith((" 2 2", " 3 2", " 2 3"))]


@pytest.mark.parametrize(("label", "want"), [("Effects", ("Effects", 2)), ("Effects 2", ("Effects", 3)),
                                              ("Wizard pilot fixes 3", ("Wizard pilot fixes", 4)),
                                              ("", ("overflow", 2))])
def test_base_label_strips_a_trailing_overflow_number(label, want):
    title = f"CO-W05 {label}".strip()
    m = rb.wv.WAVE_RE.match(title)
    assert rb._base_label({"title": title}, m) == want
