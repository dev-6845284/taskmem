"""A folder of Markdown notes (plain or an Obsidian vault) as a taskmem.import/1 document.

The folder is only read. Hidden folders (`.obsidian`, `.git`, `.trash` ...) are skipped.

* One fact per `.md` file; `source_id` = the path relative to the folder (whitespace, `[ ] | %`
  percent-encoded), so it stays stable while the file is not moved or renamed.
* title = frontmatter `title`, else the first `# ` heading (that line is then dropped from the body),
  else the file stem.
* type = frontmatter `type` when it is a TaskMem fact type, else `config["default_type"]` (`project`).
* description = frontmatter `description` or `summary`.
* topic = the top-level folder; a file in the root uses its first frontmatter tag, else has no topic.
* aliases = the file stem and the relative path without `.md`, so `[[Note]]` and `[[folder/Note]]`
  links between notes resolve to plain fact ids on import.
* frontmatter tags are not carried as TaskMem tags (they would mix with `tm/` tags); they appear in the
  provenance and in the topic keywords.

`config["split_heading"] = 2` (or 3) splits each file at that heading level instead: every section is a
fact (`source_id` = `<path>#<n>-<heading slug>`), the file becomes the topic, and text before the first
such heading becomes a fact of its own when it is not empty.
"""
from __future__ import annotations

import re
from pathlib import Path

from ... import notes
from .. import memory as mem
from . import run_main, safe_id

SYSTEM = "markdown"
ADAPTER = "markdown_folder@1"
_H1_RE = re.compile(r"^#\s+(.+?)\s*#*\s*$")
_TAG_RE = re.compile(r"[^a-z0-9/_-]+")


def _files(src: Path) -> list[Path]:
    return sorted(p for p in src.rglob("*.md")
                  if p.is_file() and not any(part.startswith(".") for part in p.relative_to(src).parts))


def _parse(text: str) -> tuple[dict, str, str | None]:
    """(frontmatter, body, problem): bad frontmatter keeps the whole text as the body."""
    try:
        note = notes.parse(text)
    except notes.FrontmatterError as exc:
        return {}, text, str(exc)
    meta = note.meta if isinstance(note.meta, dict) else {}
    return meta, note.body, None


def _tags(meta: dict) -> list[str]:
    raw = meta.get("tags") or meta.get("tag") or []
    if isinstance(raw, str):
        raw = re.split(r"[,\s]+", raw)
    return [t for t in (str(x).strip().lstrip("#") for x in raw) if t]


def _title_from_body(body: str) -> tuple[str | None, str]:
    lines = body.lstrip("\n").splitlines()
    if lines:
        m = _H1_RE.match(lines[0])
        if m:
            return m.group(1), "\n".join(lines[1:]).strip("\n")
    return None, body.strip("\n")


def _type(meta: dict, cfg: dict) -> str:
    t = str(meta.get("type") or "").strip().lower()
    return t if t in mem.FACT_TYPES else cfg.get("default_type", "project")


def _sections(body: str, level: int) -> list[tuple[str | None, str]]:
    """[(heading or None for the preamble, text)] at `level` (code fences respected)."""
    head = re.compile(rf"^{'#' * level}\s+(.+?)\s*#*\s*$")
    out, cur, buf, fence = [], None, [], False
    for line in body.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        m = None if fence else head.match(line)
        if m:
            out.append((cur, "\n".join(buf).strip("\n")))
            cur, buf = m.group(1), []
        else:
            buf.append(line)
    out.append((cur, "\n".join(buf).strip("\n")))
    return [(h, t) for h, t in out if h is not None or t.strip()]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "section"


def _topic(sid: str, title: str, keywords: list[str], purpose: str) -> dict:
    kw = sorted({w for w in (_TAG_RE.sub("-", k.lower()).strip("-") for k in keywords) if len(w) > 2})[:15]
    return {"source_id": sid, "title": mem.clean_title(title), "purpose": purpose, "keywords": kw}


def to_document(src: str | Path, config: dict | None = None) -> dict:
    src, cfg = Path(src).expanduser(), dict(config or {})
    if not src.is_dir():
        raise FileNotFoundError(f"no Markdown folder {src}")
    topics: dict[str, dict] = {}
    facts: list[dict] = []
    level = int(cfg.get("split_heading") or 0)
    for p in _files(src):
        rel = p.relative_to(src).as_posix()
        meta, body, problem = _parse(p.read_text(encoding="utf-8"))
        tags = _tags(meta)
        h1, rest = _title_from_body(body)
        title = str(meta.get("title") or h1 or p.stem)
        prov = {"path": rel, **({"tags": ", ".join(tags)} if tags else {}),
                **({"frontmatter_problem": problem} if problem else {})}
        for key in ("created", "updated", "date"):
            if isinstance(meta.get(key), (str, int, float)):
                prov[key] = meta[key]
        desc = str(meta.get("description") or meta.get("summary") or "").strip()
        if level:
            tid = safe_id(rel)
            topics[tid] = _topic(tid, title, [*tags, *re.split(r"\W+", title)], f"notes from {rel}")
            for n, (head, text) in enumerate(_sections(rest, level)):
                sid = safe_id(f"{rel}#{n}-{_slug(head or 'intro')}")
                fact = {"source_id": sid, "title": mem.clean_title(head or f"{title} - intro"),
                        "type": _type(meta, cfg), "topic": tid, "body": text or "(empty section)",
                        "provenance": {**prov, "section": head or ""}}
                facts.append(fact)
            continue
        parts = rel.split("/")
        tname = parts[0] if len(parts) > 1 else (tags[0] if tags else None)
        fact = {"source_id": safe_id(rel), "title": mem.clean_title(title),
                "type": _type(meta, cfg), "body": rest or "(empty note)",
                "aliases": sorted({p.stem, rel.removesuffix(".md")}), "provenance": prov}
        if desc:
            fact["description"] = desc
        if tname:
            tid = safe_id(tname)
            t = topics.setdefault(tid, _topic(tid, tname, [tname], f"notes filed under {tname}"))
            t["keywords"] = _topic(tid, tname, [*t["keywords"], *tags], "")["keywords"]
            fact["topic"] = tid
        facts.append(fact)
    sid = safe_id(cfg.get("id") or src.name).replace("/", "-").replace(":", "-")[:120]
    return {"format": "taskmem.import/1",
            "source": {"system": cfg.get("system", SYSTEM), "id": sid, "adapter": ADAPTER, "location": str(src)},
            "topics": list(topics.values()), "facts": facts}


if __name__ == "__main__":
    raise SystemExit(run_main(to_document))
