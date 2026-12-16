"""MEMORY IMPORT B3: reference adapters (Markdown folder, JSON/JSONL export) on synthetic fixtures only.

Each fixture: dry run reports every item, apply gives 0 lost and validate 0 errors, a re-run changes
nothing (no backup), the source bytes are unchanged, and the backup restores the pre-import vault."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from conftest import NOW

from taskmem import cli
from taskmem.core import notes
from taskmem.core.errors import TmError
from taskmem.core.ops import adapters
from taskmem.core.ops import backup as bk
from taskmem.core.ops.adapters import json_export, markdown_folder
from taskmem.core.ops.import_doc import check_document
from taskmem.core.ops.import_run import import_source
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

DATA = Path(__file__).parent / "data" / "import"
TRUNK, BRANCH = "trunk-dev-cccccc", "branch-workflow-dddddd"
MEM0 = {"records": "results"}
CUSTOM = {"system": "kb-notes", "id": "ops-kb",
          "fields": {"source_id": "uid", "body": "text", "title": "meta.heading", "topic": "meta.area",
                     "type": "meta.kind", "links": "see", "created": None, "updated": None},
          "type_map": {"procedure": "feedback"}}


@pytest.fixture
def store(vault):
    (vault / "Projects/Core").mkdir(parents=True, exist_ok=True)
    (vault / "Projects/Core/Core.md").write_text("---\npm-project: true\n---\n# Core\n", encoding="utf-8")
    return Store(vault)


def _copy(name: str, tmp_path: Path) -> Path:
    dst = tmp_path / "src" / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if (DATA / name).is_dir():
        shutil.copytree(DATA / name, dst)
    else:
        shutil.copy(DATA / name, dst)
    return dst


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for top in ("TaskMem", "Projects")
            for p in sorted((root / top).rglob("*")) if p.is_file() and p.relative_to(root).as_posix() not in bk.SKIP}


def _plan(doc: dict) -> dict:
    """Every topic becomes a new branch under the Dev trunk; facts without a topic go to Workflow."""
    return {"topics": {t["source_id"]: {"create": TRUNK} for t in doc["topics"]},
            "facts": {f["source_id"]: BRANCH for f in doc["facts"] if not f.get("topic")}}


def _body(store, row) -> str:
    return notes.read(store.vault / f"TaskMem/r1/Memory/{row['fact']}.md").body


CASES = [("markdown-notes", "markdown", None, 5), ("mem0-export.json", "json-export", MEM0, 4),
         ("notes-export.jsonl", "json-export", CUSTOM, 3)]


@pytest.mark.parametrize(("name", "adapter", "cfg", "n_facts"), CASES)
def test_adapter_round_trip(store, tmp_path, name, adapter, cfg, n_facts):
    src = _copy(name, tmp_path)
    h0, before, dest = adapters.source_hash(src), _snapshot(store.vault), tmp_path / "backups"
    doc = check_document(adapters.get(adapter).to_document(src, cfg))
    assert len(doc["facts"]) == n_facts
    dry = import_source(store, src, adapter, "r1", config=cfg, backup_dir=dest)
    assert dry["lost"] == 0 and dry["counts"]["facts"] == {"new": n_facts}  # v2: default new branches
    assert _snapshot(store.vault) == before and not dest.exists()

    res = import_source(store, src, adapter, "r1", config=cfg, plan=_plan(doc), apply=True, backup_dir=dest,
                        now=NOW)
    assert res["lost"] == 0 and res["counts"]["facts"] == {"new": n_facts} and Path(res["backup"]).is_file()
    assert validate(store.vault, include_dotpm=False)["errors"] == []
    assert all("[[" not in _body(store, r) for r in res["facts"])  # no fact-to-fact graph edges

    again = import_source(store, src, adapter, "r1", config=cfg, plan=_plan(doc), apply=True, backup_dir=dest,
                          now=NOW)
    assert again["counts"]["facts"] == {"unchanged": n_facts} and again["backup"] is None
    assert set(again["counts"]["topics"]) <= {"mapped"}
    assert adapters.source_hash(src) == h0 == res["source_sha256"]

    bk.backup_restore(res["backup"], tmp_path / "restored")
    assert _snapshot(tmp_path / "restored") == before


def test_markdown_mapping(tmp_path):
    doc = check_document(markdown_folder.to_document(_copy("markdown-notes", tmp_path)))
    facts = {f["source_id"]: f for f in doc["facts"]}
    assert ".obsidian/workspace.md" not in facts  # hidden folders skipped
    rel = facts["Deploy/Release%20checklist.md"]
    assert rel["title"] == "Release checklist for the demo app" and rel["type"] == "reference"
    assert rel["description"] == "Steps before every demo release" and rel["topic"] == "Deploy"
    assert "Release checklist" in rel["aliases"] and rel["provenance"]["created"] == "2025-03-01"
    idea = facts["Inbox%20idea.md"]  # root file: H1 title (dropped from body), topic = first tag
    assert idea["title"] == "Try a weekly digest" and not idea["body"].startswith("#") and idea["topic"] == "ideas"
    assert facts["Team%20notes/Standup%20format.md"]["type"] == "feedback"
    broken = facts["Team%20notes/Broken%20front.md"]  # bad YAML: whole text kept, problem recorded
    assert "frontmatter_problem" in broken["provenance"] and broken["body"].startswith("---")
    assert {t["source_id"] for t in doc["topics"]} == {"Deploy", "ideas", "Team%20notes"}


def test_markdown_links_resolve(store, tmp_path):
    src = _copy("markdown-notes", tmp_path)
    doc = markdown_folder.to_document(src)
    res = import_source(store, src, "markdown", "r1", plan=_plan(doc), apply=True, backup_dir=tmp_path / "b",
                        now=NOW)
    rows = {r["source_id"]: r for r in res["facts"]}
    rel = _body(store, rows["Deploy/Release%20checklist.md"])
    assert f"how to roll back (`{rows['Deploy/Rollback.md']['fact']}`)" in rel and "`Nowhere note`" in rel
    assert f"`{rows['Deploy/Release%20checklist.md']['fact']}`" in _body(store, rows["Inbox%20idea.md"])


def test_markdown_split_by_heading(tmp_path):
    d = tmp_path / "log"
    d.mkdir()
    (d / "decisions.md").write_text("# Decisions\n\nIntro text.\n\n## Use SQLite\nSmall data.\n\n```\n## not a "
                                    "heading\n```\n\n## Drop the cache\nIt was stale.\n", encoding="utf-8")
    doc = check_document(markdown_folder.to_document(d, {"split_heading": 2, "id": "team log"}))
    assert doc["source"]["id"] == "team%20log"
    assert [f["title"] for f in doc["facts"]] == ["Decisions - intro", "Use SQLite", "Drop the cache"]
    assert "## not a heading" in doc["facts"][1]["body"]
    assert {f["topic"] for f in doc["facts"]} == {"decisions.md"} and doc["topics"][0]["title"] == "Decisions"
    assert doc["facts"][1]["source_id"] == "decisions.md#1-use-sqlite"


def test_json_mapping(tmp_path):
    doc = check_document(json_export.to_document(_copy("mem0-export.json", tmp_path), MEM0))
    f = {x["source_id"]: x for x in doc["facts"]}
    assert f["m-001"]["type"] == "user" and f["m-001"]["title"] == "Prefers dark mode in every editor"
    assert f["m-003"]["title"].endswith("…") and len(f["m-003"]["title"]) <= 81
    assert "topic" not in f["4"] and f["m-002"]["provenance"]["updated"] == "2025-02-01T09:00:00Z"
    doc = check_document(json_export.to_document(_copy("notes-export.jsonl", tmp_path), CUSTOM))
    f = {x["source_id"]: x for x in doc["facts"]}
    assert doc["source"] == {**doc["source"], "system": "kb-notes", "id": "ops-kb"}
    assert f["k%201"]["title"] == "Backups run nightly" and f["k2"]["type"] == "feedback"
    assert f["k3"]["type"] == "reference" and f["k3"]["title"] == "The runbook lives in the ops wiki under Backups"
    assert doc["links"] == [{"from": "k%201", "to": "k2", "kind": "related"},
                            {"from": "k2", "to": "k%201", "kind": "related"}]
    assert f["k2"]["provenance"]["dangling_links"] == 1


def test_json_refuses_records_without_id(tmp_path):
    p = tmp_path / "bad.jsonl"
    p.write_text('{"id": "a", "memory": "ok"}\n{"memory": "no id"}\n{"id": "c"}\n', encoding="utf-8")
    with pytest.raises(TmError) as e:
        json_export.to_document(p)
    assert e.value.code == "E_SCHEMA" and len(e.value.data["problems"]) == 2
    with pytest.raises(TmError):
        json_export.to_document(_copy("mem0-export.json", tmp_path))  # an object without the records path


def test_helpers():
    assert adapters.safe_id(" a b|c[d]%e ") == "a%20b%7Cc%5Bd%5D%25e" and adapters.safe_id(7) == "7"
    assert adapters.first_sentence("# Heading here. More.\nNext") == "Heading here"
    assert json_export.pick({"a": [{"b": 1}]}, "a.0.b") == 1 and json_export.pick({"a": []}, "a.0") is None
    with pytest.raises(TmError):
        adapters.get("nope")


def test_cli_adapter(store, tmp_path, capsys):
    src = _copy("mem0-export.json", tmp_path)
    cfg, saved = tmp_path / "cfg.json", tmp_path / "doc.json"
    cfg.write_text(json.dumps(MEM0), encoding="utf-8")
    base = ["--vault", str(store.vault), "import", str(src), "--realm", "r1", "--adapter", "json-export",
            "--adapter-config", str(cfg)]
    assert cli.main([*base, "--save-doc", str(saved)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["counts"]["facts"] == {"new": 4} and out["adapter"] == "json-export"
    assert json.loads(saved.read_text(encoding="utf-8"))["format"] == "taskmem.import/1"
    assert cli.main(["--vault", str(store.vault), "import", str(saved), "--realm", "r1"]) == 0  # saved doc imports
    assert json.loads(capsys.readouterr().out)["lost"] == 0
    assert cli.main(["--vault", str(store.vault), "import", str(saved), "--realm", "r1", "--save-doc", "x"]) == 2


def test_cli_claude_memory_adapter(store, tmp_path, capsys):
    d = tmp_path / "projects" / "-home-u-demo" / "memory"
    d.mkdir(parents=True)
    (d / "feedback-x.md").write_text("---\nname: feedback-x\ntype: feedback\n---\nAlways x.\n", encoding="utf-8")
    assert cli.main(["--vault", str(store.vault), "import", str(d), "--realm", "r1", "--adapter",
                     "claude-memory", "--plan", _write(tmp_path / "p.json", {"feedback-x.md": BRANCH}),
                     "--apply", "--backup-dir", str(tmp_path / "b")]) == 0
    row = json.loads(capsys.readouterr().out)["facts"][0]
    assert row["status"] == "new" and row["source"] == "claude-memory:-home-u-demo/feedback-x.md"


def _write(p: Path, obj) -> str:
    p.write_text(json.dumps(obj), encoding="utf-8")
    return str(p)
