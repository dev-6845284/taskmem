"""MEMORY IMPORT B1: `tm import` of a taskmem.import/1 document, on the synthetic fixture vault only."""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest
from conftest import NOW

from taskmem import cli
from taskmem.core import notes
from taskmem.core.errors import TmError
from taskmem.core.ops import backup as bk
from taskmem.core.ops.import_doc import file_sha256
from taskmem.core.ops.import_run import import_document, import_file
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

DATA = Path(__file__).parent / "data" / "import"
PLAN = {"topics": {"deploy": "branch-workflow-dddddd", "style": {"create": "trunk-dev-cccccc"}}}


@pytest.fixture
def world(vault, tmp_path):
    (vault / "Projects/Core").mkdir(parents=True, exist_ok=True)
    (vault / "Projects/Core/Core.md").write_text("---\npm-project: true\n---\n# Core\n", encoding="utf-8")
    src = tmp_path / "in" / "sample-notes.json"
    src.parent.mkdir()
    shutil.copy(DATA / "sample-notes.json", src)
    return Store(vault), src, tmp_path / "backups"


def _snapshot(root: Path) -> dict[str, bytes]:
    out = {}
    for top in ("TaskMem", "Projects"):
        for p in sorted((root / top).rglob("*")):
            rel = p.relative_to(root).as_posix()
            if p.is_file() and rel not in bk.SKIP:
                out[rel] = p.read_bytes()
    return out


def _clean(vault):
    res = validate(vault, include_dotpm=False)
    assert res["errors"] == [], res["errors"]


def _fact(vault, row) -> notes.Note:
    return notes.read(vault / f"TaskMem/r1/Memory/{row['fact']}.md")


def test_dry_run_reports_every_item_and_writes_nothing(world):
    store, src, dest = world
    before = _snapshot(store.vault)
    res = import_file(store, src, "r1", backup_dir=dest)
    assert res["lost"] == 0 and not res["applied"] and res["backup"] is None
    # MEMORY IMPORT v2: unplaced facts default to a new branch per topic under a new "Imported memory" trunk
    assert res["counts"] == {"topics": {"create": 2}, "facts": {"new": 3},
                             "tasks": {"skipped": 1}, "links": {"resolved": 1}}
    assert all(t["default"] and t["branch"] is None for t in res["topics"])
    assert res["new_branches"]["trunk"] == {"trunk": None, "title": "Imported memory", "status": "create"}
    assert [(b["title"], b["status"]) for b in res["new_branches"]["branches"]] == \
        [("Deploy steps", "create"), ("Report style", "create")]
    assert all(r["route"] == "new_branch" and r["new_branch"] for r in res["facts"])
    assert all(o["score"] > 0 for r in res["facts"] for o in r["options"])  # score-0 branches not offered
    assert _snapshot(store.vault) == before and not dest.exists()


def test_need_branch_mode_keeps_the_v1_rule(world):
    store, src, dest = world
    res = import_file(store, src, "r1", plan={"unplaced": "need_branch"}, apply=True, backup_dir=dest)
    assert res["counts"]["topics"] == {"unrouted": 2} and res["counts"]["facts"] == {"need_branch": 3}
    assert res["backup"] is None and res["new_branches"]["branches"] == [] and not dest.exists()
    assert all(c["score"] > 0 for r in res["facts"] for c in r["candidates"])
    with pytest.raises(TmError) as e:
        import_file(store, src, "r1", plan={"unplaced": "guess"})
    assert e.value.code == "E_SCHEMA"


def _with_loose_facts(src: Path) -> dict:
    """The sample plus two facts without a topic: one about dev/prod (matches Workflow), one about nothing."""
    doc = json.loads(src.read_text(encoding="utf-8"))
    doc["facts"] += [
        {"source_id": "n4", "title": "Deploy from the dev checkout to prod", "type": "project",
         "body": "Build in dev, then promote to prod."},
        {"source_id": "n5", "title": "Coffee machine is on floor three", "type": "reference", "body": "Floor 3."}]
    return doc


def test_default_new_branches_apply_and_rerun(world):
    store, src, dest = world
    doc = _with_loose_facts(src)
    res = import_document(store, doc, "r1", apply=True, backup_dir=dest, now=NOW)
    assert res["counts"]["facts"] == {"new": 5} and Path(res["backup"]).is_file()
    _clean(store.vault)
    trunk = res["new_branches"]["trunk"]["trunk"]
    assert trunk.startswith("trunk-imported-memory-")
    assert notes.read(store.vault / f"TaskMem/r1/Memory/{trunk}.md").meta["up"] == "[[core-memory-r1-bbbbbb]]"
    made = {b["title"]: b["branch"] for b in res["new_branches"]["branches"]}
    assert set(made) == {"Deploy steps", "Report style", "Imported from demo-notes acme-notes"}
    rows = {r["source_id"]: r for r in res["facts"]}
    assert rows["n1"]["branch"] == rows["n2"]["branch"] == made["Deploy steps"]
    assert rows["n4"]["branch"] == rows["n5"]["branch"] == made["Imported from demo-notes acme-notes"]
    assert [o["branch"] for o in rows["n4"]["options"]] == ["branch-workflow-dddddd"]  # selectable instead
    assert rows["n5"]["options"] == []
    for bn in made.values():
        assert notes.read(store.vault / f"TaskMem/r1/Memory/{bn}.md").meta["up"] == f"[[{trunk}]]"
    assert _fact(store.vault, rows["n1"]).meta["up"] == f"[[{made['Deploy steps']}]]"

    again = import_document(store, doc, "r1", apply=True, backup_dir=dest, now=NOW)
    assert again["counts"]["facts"] == {"unchanged": 5} and again["backup"] is None
    assert again["new_branches"]["branches"] == []

    doc["facts"].append({"source_id": "n6", "title": "Tag every release", "type": "project", "topic": "deploy",
                         "body": "Tag it."})
    more = import_document(store, doc, "r1", apply=True, backup_dir=dest, now=NOW.replace(hour=13))
    assert more["counts"]["facts"] == {"unchanged": 5, "new": 1}
    assert more["new_branches"]["trunk"]["status"] == "mapped"
    assert more["new_branches"]["branches"][0] | {"keys": None} == \
        {"title": "Deploy steps", "branch": made["Deploy steps"], "status": "mapped", "keys": None}
    assert more["facts"][-1]["branch"] == made["Deploy steps"]  # reused, not a second branch
    _clean(store.vault)


def test_override_selects_an_existing_branch(world):
    store, src, dest = world
    doc = _with_loose_facts(src)
    plan = {"facts": {"n4": "branch-workflow-dddddd"}, "topics": {"deploy": "branch-workflow-dddddd"},
            "new_branch_trunk": "trunk-dev-cccccc"}
    res = import_document(store, doc, "r1", plan=plan, apply=True, backup_dir=dest, now=NOW)
    rows = {r["source_id"]: r for r in res["facts"]}
    assert {rows[k]["branch"] for k in ("n1", "n2", "n4")} == {"branch-workflow-dddddd"}
    assert not any("route" in rows[k] for k in ("n1", "n2", "n4"))
    assert res["new_branches"]["trunk"] == {"trunk": "trunk-dev-cccccc", "title": "Dev", "status": "mapped"}
    assert {b["title"] for b in res["new_branches"]["branches"]} == {"Report style",
                                                                       "Imported from demo-notes acme-notes"}
    style = rows["n3"]["branch"]
    assert notes.read(store.vault / f"TaskMem/r1/Memory/{style}.md").meta["up"] == "[[trunk-dev-cccccc]]"
    assert not list((store.vault / "TaskMem/r1/Memory").glob("trunk-imported-memory-*"))
    _clean(store.vault)


def test_apply_rerun_update_and_restore(world, tmp_path):
    store, src, dest = world
    h0, before = file_sha256(src), _snapshot(store.vault)
    dry = import_file(store, src, "r1", plan=PLAN)
    assert dry["counts"]["facts"] == {"new": 3} and dry["counts"]["topics"] == {"mapped": 1, "create": 1}
    res = import_file(store, src, "r1", plan=PLAN, apply=True, backup_dir=dest, now=NOW)
    assert res["counts"]["facts"] == {"new": 3} and res["counts"]["links"] == {"resolved": 1}
    assert res["lost"] == 0 and Path(res["backup"]).is_file()
    _clean(store.vault)
    rows = {r["source_id"]: r for r in res["facts"]}
    n1, n2, n3 = (_fact(store.vault, rows[k]) for k in ("n1", "n2", "n3"))
    assert n1.meta["source"] == "demo-notes:acme-notes/n1" and n1.meta["type"] == "project"
    assert n1.meta["up"] == "[[branch-workflow-dddddd]]"
    assert n1.body.startswith("> Weekly release window\n\n") and f"`{rows['n2']['fact']}`" in n1.body
    assert n2.meta["tags"] == ["demo/import"]
    style = rows["n3"]["branch"]
    assert style.startswith("branch-report-style-") and n3.meta["up"] == f"[[{style}]]"
    assert "`elsewhere`" in n3.body and n3.body.endswith(f"Related: `{rows['n1']['fact']}`\n")
    assert "[[" not in n1.body + n3.body  # no fact-to-fact graph edges

    again = import_file(store, src, "r1", plan=PLAN, apply=True, backup_dir=dest, now=NOW)
    assert again["counts"]["facts"] == {"unchanged": 3} and again["counts"]["topics"] == {"mapped": 2}
    assert again["backup"] is None  # nothing to write: no backup, no change
    assert file_sha256(src) == h0  # the source is only read

    doc = json.loads(src.read_text(encoding="utf-8"))
    doc["facts"][2]["body"] = "Keep reports to short bullets. Updated."
    upd = import_document(store, doc, "r1", plan=PLAN, apply=True, backup_dir=dest,
                          now=NOW.replace(hour=13))
    assert upd["counts"]["facts"] == {"unchanged": 2, "update": 1}
    assert "Updated." in _fact(store.vault, rows["n3"]).body
    _clean(store.vault)

    bk.backup_restore(res["backup"], tmp_path / "restored")
    assert _snapshot(tmp_path / "restored") == before  # revert = restore: byte-identical pre-import vault


def test_jsonl_with_flat_plan(world):
    store, _, dest = world
    res = import_file(store, DATA / "sample-minimal.jsonl", "r1", plan={"a-1": "dddddd", "a-2": "dddddd"},
                      apply=True, backup_dir=dest, now=NOW)
    assert res["counts"]["facts"] == {"new": 2} and res["lost"] == 0
    a2 = _fact(store.vault, res["facts"][1])
    assert a2.meta["type"] == "reference" and f"`{res['facts'][0]['fact']}`" in a2.body
    _clean(store.vault)


def test_schema_and_reference_errors(world):
    store, src, _ = world
    good = json.loads(src.read_text(encoding="utf-8"))
    bad = copy.deepcopy(good)
    bad["format"] = "taskmem.import/9"
    bad["facts"][0]["type"] = "opinion"
    with pytest.raises(TmError) as e:
        import_document(store, bad, "r1")
    assert e.value.code == "E_SCHEMA" and len(e.value.data["problems"]) == 2
    bad = copy.deepcopy(good)
    bad["facts"][1]["source_id"] = "n1"
    bad["facts"][2]["topic"] = "nope"
    bad["links"][0]["to"] = "gone"
    with pytest.raises(TmError) as e:
        import_document(store, bad, "r1")
    assert len(e.value.data["problems"]) == 3  # duplicate id, unknown topic, link to an unknown fact
    jl = src.with_suffix(".jsonl")
    jl.write_text('{"format": "taskmem.import/1", "source": {"system": "x", "id": "y"}}\n{"item": "note"}\n',
                  encoding="utf-8")
    with pytest.raises(TmError) as e:
        import_file(store, jl, "r1")
    assert e.value.code == "E_SCHEMA"


def test_realms_stay_isolated(world):
    store, src, dest = world
    import_file(store, src, "r1", plan=PLAN, apply=True, backup_dir=dest, now=NOW)
    with pytest.raises(TmError) as e:
        import_file(store, src, "r2")
    assert e.value.code == "E_INVARIANT"
    doc = json.loads(src.read_text(encoding="utf-8"))
    doc["source"]["id"] = "other-export"
    with pytest.raises(TmError) as e:
        import_document(store, doc, "r2", plan=PLAN)
    assert e.value.code == "E_INVARIANT"  # a branch of r1 cannot route a fact into r2


def test_cli(world, capsys):
    store, src, dest = world
    plan = src.parent / "plan.json"
    plan.write_text(json.dumps(PLAN), encoding="utf-8")
    base = ["--vault", str(store.vault), "import", str(src), "--realm", "r1", "--plan", str(plan)]
    assert cli.main(base) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["facts"] == {"new": 3}
    assert cli.main([*base, "--apply", "--backup-dir", str(dest)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["applied"] and Path(out["backup"]).parent == dest
    _clean(store.vault)
