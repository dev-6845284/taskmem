"""QUIET UPKEEP B1: a stricter misrouted_fact rule and dismissable topology findings (synthetic fixtures)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from taskmem.core.errors import TmError
from taskmem.core.ops import memory as mem
from taskmem.core.ops import schedule as sch
from taskmem.core.ops import topology as topo
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(vault):
    return Store(vault)


def _fact(store, branch, title, body):
    return mem.memory_add(store, "r1", title, body + "\n\n**Why:** x", "project", branch=branch, now=NOW)["node"]


def _tree(store):
    t = mem.trunk_create(store, "r1", "Infra", "Infra notes", ["infra"])["node"]
    deploy = mem.branch_create(store, t, "Deploys", "Deploy facts", ["deploy", "release"])["node"]
    backup = mem.branch_create(store, t, "Backups", "Backup facts", ["backup", "snapshot", "restore"])["node"]
    return t, deploy, backup


def _misrouted(store):
    return {f["target"]: f for f in topo.memory_topology(store, "r1", now=NOW) if f["issue"] == "misrouted_fact"}


def test_clear_misroute_still_fires(store, vault):
    _, deploy, backup = _tree(store)
    wrong = _fact(store, deploy, "Nightly backup snapshot restore check",
                  "The backup snapshot is restored nightly.")
    found = _misrouted(store)
    assert found[wrong]["to"] == backup and found[wrong]["key"].startswith(f"misrouted_fact:{wrong}:{backup}:")


def test_old_false_positive_shapes_no_longer_fire(store, vault):
    """The usage-note cases: the target matched only through body words, or through its trunk/purpose, or
    the current branch's title already names the fact's topic."""
    _, deploy, backup = _tree(store)
    body_only = _fact(store, deploy, "Friday freeze rule",
                      "Backup snapshot restore backup snapshot restore windows are skipped on Fridays.")
    own_title = _fact(store, deploy, "Deploys need a backup snapshot restore drill first",
                      "Before deploys, a backup snapshot restore drill runs.")
    one_word = _fact(store, deploy, "Weekly backup of the release notes", "Release notes are copied weekly.")
    found = _misrouted(store)
    assert body_only not in found and own_title not in found and one_word not in found


def test_dismissed_finding_stays_away_until_the_fact_changes(store, vault):
    _, deploy, backup = _tree(store)
    wrong = _fact(store, deploy, "Nightly backup snapshot restore check",
                  "The backup snapshot is restored nightly.")
    key = _misrouted(store)[wrong]["key"]
    left = topo.memory_topology(store, "r1", now=NOW, dismiss=[key])
    assert all(f["key"] != key for f in left)
    assert wrong not in _misrouted(store)                                    # stays dismissed on later runs
    state = json.loads((store.state_dir / "topology-dismissed.json").read_text(encoding="utf-8"))
    assert state == {"r1": [key]}
    topo.memory_topology(store, "r1", now=NOW, dismiss=[key])                # idempotent
    assert json.loads((store.state_dir / "topology-dismissed.json").read_text(encoding="utf-8")) == {"r1": [key]}
    rev = mem.memory_get(store, wrong, touch=False)["rev"]
    mem.memory_update(store, wrong, "The backup snapshot is restored nightly, now at 02:00.\n\n**Why:** x", rev)
    back = _misrouted(store)
    assert wrong in back and back[wrong]["key"] != key                       # a changed fact re-surfaces
    assert validate(vault, include_dotpm=False, now=NOW)["errors"] == []


def test_dismiss_is_per_realm_and_quiets_the_schedule(store, vault):
    _, deploy, _ = _tree(store)
    wrong = _fact(store, deploy, "Nightly backup snapshot restore check",
                  "The backup snapshot is restored nightly.")
    keys = [f["key"] for f in topo.memory_topology(store, "r1", now=NOW)]
    assert keys and any(wrong in k for k in keys)
    topo.memory_topology(store, "r1", now=NOW, dismiss=keys)
    assert topo.memory_topology(store, "r1", now=NOW) == []
    assert "topology" not in {j["job"] for j in sch.upkeep_next(store, None, realm="r1", now=NOW)["jobs"]}
    assert "r2" not in json.loads((store.state_dir / "topology-dismissed.json").read_text(encoding="utf-8"))


def test_dismiss_rejects_malformed_keys(store, vault):
    with pytest.raises(TmError) as e:
        topo.memory_topology(store, "r1", now=NOW, dismiss=["not a key"])
    assert e.value.code == "E_SCHEMA"
    assert not (store.state_dir / "topology-dismissed.json").exists()


# ---- B2: a read that does not bump last_used -------------------------------------------------------------
LATER = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def test_memory_get_touch_false_changes_nothing(store, vault):
    _, deploy, _ = _tree(store)
    fact = _fact(store, deploy, "Release on Fridays is banned", "No release on a Friday.")
    path = vault / "TaskMem/r1/Memory" / f"{fact}.md"
    before = path.read_bytes()
    got = mem.memory_get(store, fact, now=LATER, touch=False)
    assert got["meta"]["last_used"] == "2026-11-20" and path.read_bytes() == before
    touched = mem.memory_get(store, fact, now=LATER)                       # default: touch (unchanged)
    assert touched["meta"]["last_used"] == "2026-12-20" and touched["rev"] == got["rev"] + 1


def test_cli_get_no_touch(store, vault, capsys, monkeypatch):
    from taskmem import cli
    _, deploy, _ = _tree(store)
    fact = _fact(store, deploy, "Release on Fridays is banned", "No release on a Friday.")
    path = vault / "TaskMem/r1/Memory" / f"{fact}.md"
    before = path.read_bytes()
    monkeypatch.setenv("TASKMEM_VAULT", str(vault))
    assert cli.main(["--json", "memory", "get", fact, "--no-touch"]) == 0
    assert json.loads(capsys.readouterr().out)["node"] == fact and path.read_bytes() == before


def test_upkeep_reads_are_told_not_to_touch(store, vault):
    from taskmem.core.ops import summarize as sm
    _, deploy, _ = _tree(store)
    _fact(store, deploy, "Release on Fridays is banned", "No release on a Friday.")
    plan = sm.memory_summarize(store, deploy, mode="plan", force=True, now=NOW)
    assert "memory_get(id, touch=false)" in plan["instructions"]
    assert "touch=false" in sch.STEPS["usage_plan"]
