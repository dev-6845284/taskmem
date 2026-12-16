"""A JSON or JSONL export of memory records (Mem0-style by default) as a taskmem.import/1 document.

The export file is only read. Input: a `.jsonl` file (one record per line), or a `.json` file holding a
list of records or an object with the list under `config["records"]` (a dotted path, e.g. `results`).

The field mapping is configurable; every value is a dotted path into a record (`metadata.kind`,
`categories.0`), or null for "not in this export". Defaults fit Mem0 exports
(`{id, memory, categories, created_at, updated_at}`):

```json
{"system": "json-export", "id": "<file stem>", "records": null,
 "fields": {"source_id": "id", "body": "memory", "title": null, "description": null,
            "topic": "categories.0", "type": "categories.0", "aliases": null, "links": null,
            "created": "created_at", "updated": "updated_at"},
 "type_map": {"preference": "user", "preferences": "user", "personal": "user"},
 "default_type": "project", "title_max": 80}
```

* `source_id` must be present in every record (the re-run key; a missing id is an error, never invented).
* `title` falls back to the body's first sentence, cut to `title_max` characters.
* `type`: the mapped value through `type_map` (case-insensitive), a TaskMem fact type as is, else
  `default_type`.
* `topic`: one topic per distinct value (id = the value, whitespace percent-encoded).
* `links`: a list (or one value) of other records' ids → `links`; ids not in the export are dropped
  and counted in the fact's provenance (`dangling_links`).
"""
from __future__ import annotations

import json
from pathlib import Path

from ...errors import TmError
from .. import memory as mem
from . import first_sentence, run_main, safe_id

SYSTEM = "json-export"
ADAPTER = "json_export@1"
DEFAULT_FIELDS = {"source_id": "id", "body": "memory", "title": None, "description": None,
                  "topic": "categories.0", "type": "categories.0", "aliases": None, "links": None,
                  "created": "created_at", "updated": "updated_at"}
DEFAULT_TYPE_MAP = {"preference": "user", "preferences": "user", "personal": "user"}


def pick(record, path: str | None):
    """Value at a dotted path (`a.b.0`), or None when any step is missing."""
    if not path:
        return None
    cur = record
    for step in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(step)
        elif isinstance(cur, list) and step.lstrip("-").isdigit() and -len(cur) <= int(step) < len(cur):
            cur = cur[int(step)]
        else:
            return None
        if cur is None:
            return None
    return cur


def _records(src: Path, cfg: dict) -> list:
    text = src.read_text(encoding="utf-8")
    if src.suffix == ".jsonl":
        out = []
        for n, line in enumerate(text.splitlines(), start=1):
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise TmError("E_SCHEMA", f"{src.name} line {n} is not JSON: {exc}") from exc
        return out
    data = json.loads(text)
    if cfg.get("records"):
        data = pick(data, cfg["records"])
    if not isinstance(data, list):
        raise TmError("E_SCHEMA", f"{src.name}: no list of records (set config 'records' to its dotted path)")
    return data


def _text(value) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _type(value, cfg: dict) -> str:
    v = _text(value).strip().lower()
    tmap = {k.lower(): t for k, t in {**DEFAULT_TYPE_MAP, **(cfg.get("type_map") or {})}.items()}
    if v in tmap and tmap[v] in mem.FACT_TYPES:
        return tmap[v]
    return v if v in mem.FACT_TYPES else cfg.get("default_type", "project")


def _list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _fact(rec, n: int, fields: dict, cfg: dict, topics: dict) -> tuple[dict | None, list, str | None]:
    """(fact, raw link targets, problem) for one record; topics collects the topic it names."""
    if not isinstance(rec, dict):
        return None, [], f"record {n} is not an object"
    rid, body = pick(rec, fields["source_id"]), _text(pick(rec, fields["body"])).strip()
    if rid is None or str(rid).strip() == "":
        return None, [], f"record {n} has no {fields['source_id']!r} (a stable id is required)"
    if not body:
        return None, [], f"record {n} ({rid}) has no {fields['body']!r} text"
    title = _text(pick(rec, fields["title"])).strip() or first_sentence(body, int(cfg.get("title_max") or 80))
    fact = {"source_id": safe_id(rid), "title": mem.clean_title(title), "type": _type(pick(rec, fields["type"]), cfg),
            "body": body, "provenance": {"record": n}}
    desc = _text(pick(rec, fields["description"])).strip()
    if desc:
        fact["description"] = desc
    aliases = sorted({_text(a).strip() for a in _list(pick(rec, fields["aliases"])) if _text(a).strip()})
    if aliases:
        fact["aliases"] = aliases
    topic = _text(pick(rec, fields["topic"])).strip()
    if topic:
        fact["topic"] = tid = safe_id(topic)
        topics.setdefault(tid, {"source_id": tid, "title": mem.clean_title(topic),
                                "purpose": f"records tagged {topic}", "keywords": sorted(mem.tokens(topic))[:15]})
    for key in ("created", "updated"):
        v = pick(rec, fields[key])
        if isinstance(v, (str, int, float)):
            fact["provenance"][key] = v
    return fact, [safe_id(t) for t in _list(pick(rec, fields["links"])) if _text(t).strip()], None


def _links(facts: list[dict], raw: list[tuple[str, str]]) -> list[dict]:
    """Links between records of the export; the others are counted as dangling in the provenance."""
    ids = {f["source_id"]: f for f in facts}
    out = []
    for a, b in raw:
        if b in ids and a != b:
            out.append({"from": a, "to": b, "kind": "related"})
        else:
            prov = ids[a]["provenance"]
            prov["dangling_links"] = int(prov.get("dangling_links", 0)) + 1
    return out


def to_document(src: str | Path, config: dict | None = None) -> dict:
    src, cfg = Path(src).expanduser(), dict(config or {})
    fields = {**DEFAULT_FIELDS, **(cfg.get("fields") or {})}
    facts, topics, raw, problems = [], {}, [], []
    for n, rec in enumerate(_records(src, cfg), start=1):
        fact, targets, problem = _fact(rec, n, fields, cfg, topics)
        if problem:
            problems.append(problem)
            continue
        facts.append(fact)
        raw += [(fact["source_id"], t) for t in targets]
    if problems:
        raise TmError("E_SCHEMA", f"{src.name}: {len(problems)} records cannot be mapped", problems=problems[:20])
    sid = safe_id(cfg.get("id") or src.stem).replace("/", "-").replace(":", "-")[:120]
    return {"format": "taskmem.import/1",
            "source": {"system": cfg.get("system", SYSTEM), "id": sid, "adapter": ADAPTER, "location": str(src)},
            "topics": list(topics.values()), "facts": facts, "links": _links(facts, raw)}

if __name__ == "__main__":
    raise SystemExit(run_main(to_document))
