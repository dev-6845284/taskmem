"""B2: trunks/branches, memory_add routing + caps, get/update/recall, one-way auto-memory import."""
from __future__ import annotations

import pytest

from taskmem.core import links, notes
from taskmem.core.errors import TmError
from taskmem.core.ops import memory as mem
from taskmem.core.ops.memory_import import dir_hash, memory_import
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store


def _clean(vault):
    res = validate(vault, include_dotpm=False)
    assert res["errors"] == [], res["errors"]
    return res


@pytest.fixture
def store(vault):
    return Store(vault)


def test_branch_and_trunk_create(store, vault):
    t = mem.trunk_create(store, "r1", "Research", "how research is run", ["research", "targets"])
    assert t["kind"] == "trunk" and t["up"] == "core-memory-r1-bbbbbb" and t["created"]
    b = mem.branch_create(store, t["node"], "Targets", "who is a research target", ["targets", "against"])
    assert b["kind"] == "branch" and b["up"] == t["node"]
    again = mem.branch_create(store, t["node"], "Targets", "dup")
    assert again["node"] == b["node"] and not again["created"]
    with pytest.raises(TmError) as e:  # a branch cannot hang off the core
        mem.branch_create(store, "core-memory-r1-bbbbbb", "Bad", "x")
    assert e.value.code == "E_NOT_FOUND"
    # the new trunk/branch have no fact yet, but are < 24 h old: no I4 orphan error
    _clean(vault)


def test_trunk_depth_limit(store):
    up = "core-memory-r1-bbbbbb"
    for i in range(3):
        up = mem.branch_create(store, up, f"T{i}", "nest", kind="trunk")["node"]
    with pytest.raises(TmError) as e:
        mem.branch_create(store, up, "T3", "too deep", kind="trunk")
    assert e.value.code == "E_INVARIANT"


def test_branch_hard_cap(store):
    t = mem.trunk_create(store, "r1", "Many", "cap test")["node"]
    warned = []
    for i in range(18):
        warned += mem.branch_create(store, t, f"B{i}", "x")["warnings"]
    assert warned and "soft cap 12" in warned[0]
    with pytest.raises(TmError) as e:
        mem.branch_create(store, t, "B18", "x")
    assert e.value.code == "E_CAP" and e.value.data["hard_cap"] == 18


def test_memory_add_routing_and_leaves(store, vault):
    with pytest.raises(TmError) as e:
        mem.memory_add(store, "r1", "Deploy via dev first", "Use the dev checkout before prod.", "feedback")
    assert e.value.code == "E_NEED_BRANCH"
    cands = e.value.data["candidates"]
    assert cands[0]["branch"] == "branch-workflow-dddddd" and cands[0]["score"] > 0
    f = mem.memory_add(store, "r1", "Deploy via dev: first", "Use dev.\n\n**Why:** x\n\n**How to apply:** y",
                       "feedback", branch="dddddd")
    assert f["title"] == "Deploy via dev first" and f["node"].startswith("fact-deploy-via-dev-first-")
    br = notes.read(vault / "TaskMem/r1/Memory/branch-workflow-dddddd.md")
    assert br.meta["active_leaves"] == 2
    _clean(vault)


def test_branch_candidates_min_score(store):
    # the shared default keeps score-0 branches (memory_add's E_NEED_BRANCH list is unchanged);
    # tm import passes min_score=1 so a branch sharing no word is not offered as a match
    assert [c["score"] for c in mem.branch_candidates(store, "r1", "coffee on floor three")] == [0]
    assert mem.branch_candidates(store, "r1", "coffee on floor three", min_score=1) == []
    assert mem.branch_candidates(store, "r1", "dev and prod", min_score=1)[0]["branch"] == "branch-workflow-dddddd"


def test_realm_isolation(store):
    with pytest.raises(TmError) as e:
        mem.memory_add(store, "other", "x", "y", "project", branch="branch-workflow-dddddd")
    assert e.value.code == "E_INVARIANT"


def test_supersede(store, vault):
    new = mem.memory_add(store, "r1", "Use DEV always", "Always DEV.", "feedback",
                         branch="branch-workflow-dddddd", supersedes="eeeeee")
    old = notes.read(vault / "TaskMem/r1/Memory/fact-use-dev-eeeeee.md").meta
    assert old["state"] == "superseded" and old["superseded_by"] == links.render(new["node"])
    assert notes.read(vault / f"TaskMem/r1/Memory/{new['node']}.md").meta["supersedes"] == "[[fact-use-dev-eeeeee]]"
    assert notes.read(vault / "TaskMem/r1/Memory/branch-workflow-dddddd.md").meta["active_leaves"] == 1
    with pytest.raises(TmError) as e:  # already superseded
        mem.memory_add(store, "r1", "Again", "x", "feedback", branch="dddddd", supersedes="eeeeee")
    assert e.value.code == "E_STATE"
    _clean(vault)


def test_fact_hard_cap(store):
    for i in range(29):  # the fixture branch already holds 1 active fact
        mem.memory_add(store, "r1", f"Fact {i}", "x", "project", branch="dddddd")
    with pytest.raises(TmError) as e:
        mem.memory_add(store, "r1", "Fact 30", "x", "project", branch="dddddd")
    assert e.value.code == "E_CAP"


def test_get_bumps_last_used_and_update_cas(store, vault):
    got = mem.memory_get(store, "eeeeee")
    assert got["meta"]["last_used"] == mem.today() and "Use DEV" in got["body"]
    rev = got["meta"]["rev"]
    upd = mem.memory_update(store, "eeeeee", "New body.", rev)
    assert upd["rev"] == rev + 1
    with pytest.raises(TmError) as e:
        mem.memory_update(store, "eeeeee", "Stale write.", rev)
    assert e.value.code == "E_CONFLICT"
    _clean(vault)


def test_recall(store, vault):
    hits = mem.memory_recall(store, "r1", "which checkout for code changes: DEV?")
    assert hits[0]["node"] == "fact-use-dev-eeeeee"
    assert all(h["state"] == "active" for h in hits)
    assert mem.memory_recall(store, "r1", "old rule") == [] or \
        all(h["node"] != "fact-old-rule-ffffff" for h in mem.memory_recall(store, "r1", "old rule"))
    expanded = mem.memory_recall(store, "r1", "old rule", expand=True)
    assert expanded[0]["kind"] == "summary"  # summary first
    assert "fact-old-rule-ffffff" in {h["node"] for h in expanded}
    # global realm is searched too; another realm is not
    g = mem.trunk_create(store, "global", "Prefs", "user prefs")["node"]
    gb = mem.branch_create(store, g, "Style", "report style")["node"]
    mem.memory_add(store, "global", "Short reports with links", "Link every entity.", "feedback", branch=gb)
    assert any(h["realm"] == "global" for h in mem.memory_recall(store, "r1", "reports links"))
    assert not any(h["realm"] == "r1" for h in mem.memory_recall(store, "zz", "dev code changes"))


# ---- import --------------------------------------------------------------------------------
def _src(tmp_path):
    d = tmp_path / "projects" / "-home-u-ai-app-src-prod" / "memory"
    d.mkdir(parents=True)
    (d / "MEMORY.md").write_text(
        "- [Use DEV for code changes](feedback-use-dev.md) — fix in dev\n"
        "- [Reviews: tests first](feedback-targets.md) — then the code\n", encoding="utf-8")
    (d / "feedback-use-dev.md").write_text(
        "---\nname: feedback-use-dev\ndescription: \"Fix in the DEV checkout, not PROD\"\nmetadata:\n"
        "  type: feedback\n---\n\nMake code changes in DEV.\n\n**Why:** reloads.\n\n"
        "**How to apply:** src/dev. Related: [[feedback-targets]], [[some-skill]].\n", encoding="utf-8")
    (d / "feedback-targets.md").write_text(
        "---\nname: feedback-targets\ndescription: Reviews start with the tests\nmetadata:\n"
        "  type: feedback\n---\n\nRead the tests before the code.\n", encoding="utf-8")
    (d / "project-thing.md").write_text("---\nname: project-thing\ndescription: d\ntype: project\n---\nBody.\n",
                                        encoding="utf-8")
    return d


def test_import_dry_run_then_apply(store, vault, tmp_path):
    src = _src(tmp_path)
    h0 = dir_hash(src)
    dry = memory_import(store, src, "r1")
    assert dry["counts"] == {"need_branch": 3} and not dry["applied"]
    assert all(r["candidates"] for r in dry["files"])
    assert not list((vault / "TaskMem/r1/Memory").glob("fact-use-dev-for-code*"))  # dry run wrote nothing

    plan = {"feedback-use-dev.md": "branch-workflow-dddddd", "feedback-targets.md": "dddddd"}
    part = memory_import(store, src, "r1", plan=plan, apply=True)
    assert part["counts"] == {"new": 2, "need_branch": 1}
    rows = {r["file"]: r for r in part["files"]}
    dev = notes.read(vault / f"TaskMem/r1/Memory/{rows['feedback-use-dev.md']['fact']}.md")
    assert dev.meta["title"] == "Use DEV for code changes"
    assert dev.meta["source"] == "claude-memory:-home-u-ai-app-src-prod/feedback-use-dev.md"
    assert dev.meta["type"] == "feedback" and dev.meta["up"] == "[[branch-workflow-dddddd]]"
    assert dev.body.startswith("> Fix in the DEV checkout, not PROD\n\n")
    assert f"`{rows['feedback-targets.md']['fact']}`" in dev.body  # link → plain fact id (B12: no edge)
    assert "`some-skill`" in dev.body and "[[some-skill]]" not in dev.body  # outside the batch: plain text
    assert notes.read(vault / f"TaskMem/r1/Memory/{rows['feedback-targets.md']['fact']}.md").meta["title"] == \
        "Reviews tests first"
    _clean(vault)

    plan["project-thing.md"] = "dddddd"
    rest = memory_import(store, src, "r1", plan=plan, apply=True)
    assert rest["counts"] == {"unchanged": 2, "new": 1}
    again = memory_import(store, src, "r1", apply=True)
    assert again["counts"] == {"unchanged": 3}

    (src / "feedback-targets.md").write_text(
        "---\nname: feedback-targets\ndescription: Reviews start with the tests\nmetadata:\n"
        "  type: feedback\n---\n\nOnly against accounts. Updated.\n", encoding="utf-8")
    h1 = dir_hash(src)
    upd = memory_import(store, src, "r1", apply=True)
    assert upd["counts"] == {"unchanged": 2, "update": 1}
    assert dir_hash(src) == h1 != h0  # import itself never writes the source
    recall = mem.memory_recall(store, "r1", "DEV code changes")
    assert rows["feedback-use-dev.md"]["fact"] in {h["node"] for h in recall[:2]}  # the fixture has a twin
    _clean(vault)


def test_import_refuses_other_realm(store, tmp_path):
    src = _src(tmp_path)
    memory_import(store, src, "r1", plan={"feedback-use-dev.md": "dddddd"}, apply=True)
    with pytest.raises(TmError) as e:
        memory_import(store, src, "global", apply=True)
    assert e.value.code == "E_INVARIANT"
