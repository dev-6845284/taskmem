#!/usr/bin/env python3
# ruff: noqa
# Written by a fresh agent that had only skill/taskmem-import/SKILL.md (MEMORY IMPORT B4 test run,
# 2026-12-12) for a never-seen synthetic SQLite format; kept verbatim as the skill test fixture.
"""Zettl (SQLite) export -> taskmem.import/1 (read-only). Usage: adapter.py zettl.db > doc.json"""
import json, re, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

UNSAFE = re.compile(r"[\s\[\]|%]")
REF = re.compile(r"\(\(([^()\s]+)\)\)")          # Zettl inline link syntax: ((uuid))

TYPE_MAP = {"procedure": "project", "idea": "project",
            "snippet": "reference", "contact": "reference",
            "preference": "user"}
SKIP_KINDS = {"template"}                       # templates are not memory


def safe_id(v) -> str:
    return UNSAFE.sub(lambda m: quote(m.group(), safe=""), str(v).strip()) or "_"


def first_sentence(text: str, limit: int = 80) -> str:
    line = next((x.strip() for x in text.splitlines() if x.strip()), "Untitled")
    s = re.split(r"(?<=[.!?])\s", line, maxsplit=1)[0].rstrip(".")
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0] + "…"


def iso(ms):
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_document(src: Path) -> dict:
    con = sqlite3.connect(f"file:{src}?mode=ro&immutable=1", uri=True)
    notebooks = {i: (n, p) for i, n, p in con.execute("SELECT id, name, parent_id FROM notebooks ORDER BY id")}

    def nb_path(i):
        parts = []
        while i is not None and i in notebooks:
            parts.append(notebooks[i][0])
            i = notebooks[i][1]
        return " - ".join(reversed(parts))

    skips = {"trashed": 0, "template": 0, "link_to_skipped_or_missing": 0}
    cards = con.execute("SELECT uuid, heading, content, kind, notebook_id, created_ms, edited_ms, trashed "
                        "FROM cards ORDER BY uuid").fetchall()
    kept = []
    for c in cards:
        if c[7]:
            skips["trashed"] += 1
        elif (c[3] or "").strip().lower() in SKIP_KINDS:
            skips["template"] += 1
        else:
            kept.append(c)
    kept_ids = {c[0] for c in kept}

    topics, facts = {}, []
    for uuid, heading, content, kind, nb, created, edited, _ in kept:
        sid = safe_id(uuid)
        text = content or ""
        body = REF.sub(lambda m: f"[[{safe_id(m.group(1))}]]", text) if text.strip() else "(empty note)"
        title = (heading or "").strip() or first_sentence(text)
        k = (kind or "").strip().lower()
        fact = {"source_id": sid, "title": title[:200], "type": TYPE_MAP.get(k, "project"), "body": body}
        if nb is not None and nb in notebooks:
            tid, path = f"nb-{nb}", nb_path(nb)
            purpose = f"Zettl notebook '{path}'"
        else:                                   # card in no notebook -> synthetic topic so it can be routed
            tid, path, purpose = "nb-none", "Zettl unfiled", "Zettl cards that were in no notebook"
        fact["topic"] = tid
        if tid not in topics:
            topics[tid] = {"source_id": tid, "title": path[:120], "purpose": purpose,
                           "keywords": sorted({w.lower() for w in re.findall(r"\w+", path)})[:15]}
        prov = {"kind": kind, "notebook": nb_path(nb) if nb is not None else None,
                "created": iso(created), "updated": iso(edited), "zettl_id": uuid}
        fact["provenance"] = {k2: v for k2, v in prov.items() if v is not None}
        facts.append(fact)

    links, seen = [], set()
    for s, d in con.execute("SELECT src, dst FROM refs ORDER BY src, dst"):
        if s in kept_ids and d in kept_ids and (s, d) not in seen:
            seen.add((s, d))
            links.append({"from": safe_id(s), "to": safe_id(d), "kind": "related"})
        else:
            skips["link_to_skipped_or_missing"] += 1
    skips["app_settings_rows"] = con.execute("SELECT count(*) FROM app_settings").fetchone()[0]
    print(f"cards={len(cards)} facts={len(facts)} topics={len(topics)} links={len(links)} skipped={skips}",
          file=sys.stderr)
    return {"format": "taskmem.import/1",
            "source": {"system": "zettl", "id": "zettl",          # pinned: must not depend on the export file name
                       "adapter": "zettl_sqlite@1"},
            "topics": [topics[k] for k in sorted(topics)], "facts": facts, "links": links}


if __name__ == "__main__":
    json.dump(to_document(Path(sys.argv[1])), sys.stdout, ensure_ascii=False, indent=1)
