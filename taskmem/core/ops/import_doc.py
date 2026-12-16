"""MEMORY IMPORT: read and check a `taskmem.import/1` interchange document (docs/memory-import-design.md §2).

An adapter turns another memory system into this document; `import_run` writes it into a realm. This
module only reads: it parses JSON or JSONL, checks the schema and the cross references, normalises the
routing plan and renders fact bodies (links to facts of the batch become plain `fact-…` ids, B12).
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from importlib import resources
from pathlib import Path

from jsonschema import Draft202012Validator

from .. import links
from ..errors import TmError

FORMAT = "taskmem.import/1"
SECTIONS = ("topics", "facts", "tasks", "links")
MAX_PROBLEMS = 20
_LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    raw = resources.files("taskmem.schema").joinpath("import/v1/import.schema.json").read_text(encoding="utf-8")
    return Draft202012Validator(json.loads(raw))


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _from_jsonl(text: str) -> dict:
    lines = [json.loads(x) for x in text.splitlines() if x.strip()]
    if not lines or not isinstance(lines[0], dict):
        raise TmError("E_SCHEMA", "a .jsonl import starts with a {format, source} header line")
    doc = {**lines[0], "facts": []}
    for n, item in enumerate(lines[1:], start=2):
        kind = item.pop("item", None) if isinstance(item, dict) else None
        if f"{kind}s" not in SECTIONS:
            raise TmError("E_SCHEMA", f"line {n}: item must be one of topic, fact, task, link")
        doc.setdefault(f"{kind}s", []).append(item)
    return doc


def load_document(path: str | Path) -> dict:
    """Parse a .json or .jsonl interchange file and check it (E_SCHEMA lists the problems)."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise TmError("E_NOT_FOUND", f"no import file {path}")
    text = path.read_text(encoding="utf-8")
    try:
        doc = _from_jsonl(text) if path.suffix == ".jsonl" else json.loads(text)
    except json.JSONDecodeError as exc:
        raise TmError("E_SCHEMA", f"{path.name} is not valid JSON: {exc}") from exc
    return check_document(doc)


def _cross_problems(doc: dict) -> list[str]:
    out = []
    for sec in SECTIONS[:3]:
        seen = set()
        for it in doc.get(sec, []):
            if it["source_id"] in seen:
                out.append(f"{sec}: duplicate source_id {it['source_id']!r}")
            seen.add(it["source_id"])
    topics = {t["source_id"] for t in doc.get("topics", [])}
    facts = {f["source_id"] for f in doc["facts"]}
    out += [f"facts: {f['source_id']!r} names unknown topic {f['topic']!r}"
            for f in doc["facts"] if f.get("topic") and f["topic"] not in topics]
    out += [f"links: {ln['from']!r} -> {ln['to']!r} names a fact not in this document"
            for ln in doc.get("links", []) if ln["from"] not in facts or ln["to"] not in facts]
    return out


def check_document(doc) -> dict:
    """The document with empty sections filled in; E_SCHEMA with up to 20 problems if it is not valid."""
    errs = sorted(_validator().iter_errors(doc), key=lambda e: list(e.absolute_path))
    problems = [f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}" for e in errs]
    if not problems:
        doc = {**doc, **{s: list(doc.get(s) or []) for s in SECTIONS}}
        problems = _cross_problems(doc)
    if problems:
        raise TmError("E_SCHEMA", f"not a valid {FORMAT} document ({len(problems)} problems)",
                      problems=problems[:MAX_PROBLEMS])
    return doc


def source_tag(doc: dict, source_id: str) -> str:
    """`<system>:<id>/<source_id>`: the fact's `source` field and the re-run key."""
    return f"{doc['source']['system']}:{doc['source']['id']}/{source_id}"


PLAN_KEYS = {"facts", "topics", "unplaced", "new_branch_trunk"}
UNPLACED = ("new_branch", "need_branch")


def normalize_plan(plan: dict | None) -> dict:
    """{"facts": {sid: branch}, "topics": {sid: branch | {"create": trunk}}, "unplaced": "new_branch" |
    "need_branch", "new_branch_trunk": trunk | None}; a flat {sid: branch} is facts."""
    plan = plan or {}
    if not isinstance(plan, dict):
        raise TmError("E_SCHEMA", "the plan must be a JSON object")
    if not set(plan) <= PLAN_KEYS:
        plan = {"facts": plan}
    unplaced = plan.get("unplaced") or "new_branch"
    if unplaced not in UNPLACED:
        raise TmError("E_SCHEMA", f"plan unplaced must be one of {', '.join(UNPLACED)}, not {unplaced!r}")
    return {"facts": dict(plan.get("facts") or {}), "topics": dict(plan.get("topics") or {}),
            "unplaced": unplaced, "new_branch_trunk": plan.get("new_branch_trunk") or None}


def ref_keys(fact: dict) -> list[str]:
    """Names a body link may use for a fact: its source_id (with and without .md) and its aliases."""
    sid = fact["source_id"]
    return [sid, sid.removesuffix(".md"), *fact.get("aliases", [])]


def render_body(fact: dict, ref_to_bn: dict[str, str], related: list[str] = ()) -> str:
    """Lead line, body with links rewritten, and a Related line for the document's `links`."""
    def sub(m):
        target, alias = m.group(1).strip(), m.group(2)
        bn = ref_to_bn.get(target) or ref_to_bn.get(target.removesuffix(".md"))
        return links.plain_ref(bn, alias) if bn else f"`{alias or target}`"
    body = _LINK_RE.sub(sub, fact["body"].rstrip("\n"))
    lead = f"> {fact['description'].strip()}\n\n" if fact.get("description", "").strip() else ""
    tail = "\n\nRelated: " + ", ".join(f"`{bn}`" for bn in related) if related else ""
    return f"{lead}{body}{tail}\n"
