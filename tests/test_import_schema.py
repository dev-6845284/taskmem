"""MEMORY IMPORT P: the taskmem.import/1 schema draft accepts the hand-written synthetic samples."""
from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

from jsonschema import Draft202012Validator

DATA = Path(__file__).parent / "data" / "import"


def _schema() -> dict:
    path = resources.files("taskmem.schema").joinpath("import/v1/import.schema.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _jsonl(path: Path) -> dict:
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    doc = {**lines[0], "facts": []}
    for item in lines[1:]:
        kind = item.pop("item")
        doc.setdefault(f"{kind}s", []).append(item)
    return doc


def test_schema_is_valid_draft():
    Draft202012Validator.check_schema(_schema())


def test_samples_validate():
    v = Draft202012Validator(_schema())
    for doc in (json.loads((DATA / "sample-notes.json").read_text(encoding="utf-8")),
                _jsonl(DATA / "sample-minimal.jsonl")):
        assert sorted(e.message for e in v.iter_errors(doc)) == []


def test_schema_rejects_bad_items():
    v = Draft202012Validator(_schema())
    bad = {"format": "taskmem.import/1", "source": {"system": "x", "id": "y"},
           "facts": [{"source_id": "a b", "title": "", "type": "opinion", "body": "x", "extra": 1}]}
    assert len(list(v.iter_errors(bad))) >= 4
