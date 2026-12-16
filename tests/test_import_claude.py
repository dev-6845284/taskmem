"""MEMORY IMPORT B2: the Claude auto-memory adapter + generic importer give the same result as the
pre-B2 `tm memory import` (frozen copy in tests/memory_import_ref.py) on synthetic fixtures."""
from __future__ import annotations

import shutil
from itertools import count

import memory_import_ref as ref
import pytest

from taskmem.core import notes
from taskmem.core.errors import TmError
from taskmem.core.ids import ID_ALPHABET
from taskmem.core.ops import import_run
from taskmem.core.ops.adapters.claude_memory import to_document
from taskmem.core.ops.import_doc import check_document
from taskmem.core.ops.memory_import import memory_import
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

FILES = {
    "MEMORY.md": "# Index\n- [Deploy: only from main](feedback-deploy.md) - release rule\n"
                 "- [Staging host](reference-staging.md) - where staging lives\n",
    "feedback-deploy.md": "---\nname: feedback-deploy\ndescription: \"Deploy from main only\"\nmetadata:\n"
                          "  type: feedback\n---\n\nShip from main.\n\n**Why:** audits.\n\n"
                          "See [[reference-staging|the staging note]], [[project-notes#part]], [[a-skill]].\n",
    "reference-staging.md": "---\nname: reference-staging\ndescription: Staging on port 8081\ntype: reference\n---\n"
                            "Staging is on port 8081. Back to [[feedback-deploy.md]].\n",
    "project-notes.md": "---\nname: project-notes\n---\nNo type key: the name prefix gives project.\n",
    "odd-kind.md": "---\nname: renamed-entry\ntype: opinion\n---\n\nUnknown type falls back to project.\n",
}


def _src(root):
    d = root / "projects" / "-home-u-demo" / "memory"
    d.mkdir(parents=True)
    for name, text in FILES.items():
        (d / name).write_text(text, encoding="utf-8")
    return d


def _ids(monkeypatch, module):
    seq = count()

    def fake(taken=None):
        n = next(seq)
        return "zz" + "".join(ID_ALPHABET[(n >> (5 * i)) % 32] for i in range(4))
    monkeypatch.setattr(module, "new_id", fake)


def _memory(vault) -> dict:
    out = {}
    for p in sorted((vault / "TaskMem/r1/Memory").glob("*.md")):
        n = notes.read(p)
        out[p.name] = ({k: v for k, v in n.meta.items() if k not in ("created", "updated")}, n.body)
    return out


STEPS = [({}, False), ({"feedback-deploy.md": "dddddd", "reference-staging.md": "dddddd"}, True),
         ({f: "branch-workflow-dddddd" for f in FILES if f != "MEMORY.md"}, True), ({}, True), ("edit", True)]


def _run(fn, vault, src) -> list:
    store, reports = Store(vault), []
    for plan, apply in STEPS:
        if plan == "edit":
            (src / "project-notes.md").write_text("---\nname: project-notes\n---\nEdited body.\n", encoding="utf-8")
            plan = {}
        res = fn(store, src, "r1", plan=plan, apply=apply)
        reports.append({k: v for k, v in res.items() if k != "source"})
    return reports


def test_parity_with_pre_adapter_import(vault, tmp_path, monkeypatch):
    other = tmp_path / "vault2"
    shutil.copytree(vault, other)
    src_a, src_b = _src(tmp_path / "a"), _src(tmp_path / "b")
    _ids(monkeypatch, ref)
    old = _run(ref.memory_import, vault, src_a)
    _ids(monkeypatch, import_run)
    new = _run(memory_import, other, src_b)
    assert new == old  # counts, statuses, fact basenames, branches, candidates, source hashes
    assert _memory(other) == _memory(vault)  # same notes: meta (bar timestamps) and bodies
    assert [r["counts"] for r in new] == [{"need_branch": 4}, {"new": 2, "need_branch": 2},
                                          {"unchanged": 1, "update": 1, "new": 2}, {"unchanged": 4},
                                          {"unchanged": 3, "update": 1}]
    # step 3 updates feedback-deploy too: its [[project-notes]] link now resolves to a fact id
    assert validate(other, include_dotpm=False)["errors"] == []


def test_adapter_document(tmp_path):
    src = _src(tmp_path)
    doc = check_document(to_document(src))
    assert doc["source"]["system"] == "claude-memory" and doc["source"]["id"] == "-home-u-demo"
    facts = {f["source_id"]: f for f in doc["facts"]}
    assert sorted(facts) == ["feedback-deploy.md", "odd-kind.md", "project-notes.md", "reference-staging.md"]
    assert facts["feedback-deploy.md"]["title"] == "Deploy only from main"
    assert facts["feedback-deploy.md"]["description"] == "Deploy from main only"
    assert facts["odd-kind.md"] == {"source_id": "odd-kind.md", "title": "Renamed entry", "type": "project",
                                    "body": "Unknown type falls back to project.", "aliases": ["renamed-entry"],
                                    "provenance": {"path": "odd-kind.md"}}
    assert facts["project-notes.md"]["type"] == "project" and "description" not in facts["project-notes.md"]


def test_missing_directory(vault, tmp_path):
    with pytest.raises(TmError) as e:
        memory_import(Store(vault), tmp_path / "nope", "r1")
    assert e.value.code == "E_NOT_FOUND"
