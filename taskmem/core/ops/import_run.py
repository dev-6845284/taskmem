"""MEMORY IMPORT: write a checked `taskmem.import/1` document into a realm (docs/memory-import-design.md §3).

Dry run by default. A new fact goes to the branch the plan names for it or for its topic. A fact the plan
does not place goes, by default, to a new branch (one per source topic, else one per import source) under
the plan's `new_branch_trunk` or the realm's "Imported memory" trunk; its report row lists `options`,
existing branches that share words with it, to pick in the plan instead. Plan `"unplaced": "need_branch"`
restores the v1 rule (report `need_branch`, write nothing for it). `apply=True` takes a verified backup
before the first write, creates the planned trunk and branches, adds new facts and updates changed ones;
it never deletes.
Facts are matched to earlier imports by their source tag, so a re-run changes nothing. Tasks are reported
`skipped` (v1). Every input item appears once in the report; `lost` counts the ones that do not (always 0).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path

from .. import links
from ..errors import TmError
from ..ids import make_basename, new_id
from ..store import Store
from . import import_doc as idoc
from . import memory as mem
from .backup import backup_create
from .realm import ensure_realm, taken_ids


def _in_realm(note, realm: str):
    if note.meta.get("realm") != realm:
        raise TmError("E_INVARIANT", f"{note.basename} is in realm {note.meta.get('realm')}, not {realm} "
                                     "(realms are isolated)")
    return note


IMPORT_TRUNK = "Imported memory"
IMPORT_TRUNK_PURPOSE = "Facts brought in by tm import that matched no existing branch"


def _default_trunk(store: Store, realm: str, plan: dict) -> dict:
    """Where default new branches go: the plan's trunk, else the realm's IMPORT_TRUNK (made on apply)."""
    if plan["new_branch_trunk"]:
        tr = _in_realm(mem.find_memory(store, plan["new_branch_trunk"], kinds=("trunk",)), realm)
        return {"trunk": tr.basename, "title": tr.meta["title"], "status": "mapped"}
    core = next((n for n in mem.iter_memory(store, realm, include_archive=False)
                 if n.meta.get("kind") == "core"), None)
    same = [n for n in mem.children(store, realm, core.basename, "trunk")
            if n.meta["title"] == IMPORT_TRUNK] if core else []
    return {"trunk": same[0].basename if same else None, "title": IMPORT_TRUNK,
            "status": "mapped" if same else "create"}


def _route_topics(store: Store, realm: str, doc: dict, plan: dict) -> list[dict]:
    rows = []
    for t in doc["topics"]:
        row = {"source_id": t["source_id"], "title": mem.clean_title(t["title"])}
        entry = plan["topics"].get(t["source_id"])
        if isinstance(entry, dict) and entry.get("create"):
            trunk = _in_realm(mem.find_memory(store, entry["create"], kinds=("trunk",)), realm)
            same = [n for n in mem.children(store, realm, trunk.basename, "branch") if n.meta["title"] == row["title"]]
            row.update(trunk=trunk.basename, status="mapped" if same else "create",
                       branch=same[0].basename if same else None)
        elif isinstance(entry, str) and entry:
            br = _in_realm(mem.find_memory(store, entry, kinds=("branch",)), realm)
            row.update(status="mapped", branch=br.basename)
        else:
            row.update(status="unrouted", branch=None)
        rows.append(row)
    return rows


def _fact_row(store: Store, realm: str, doc: dict, f: dict, ctx: dict) -> dict:
    tag = idoc.source_tag(doc, f["source_id"])
    row = {"source_id": f["source_id"], "title": mem.clean_title(f["title"]), "type": f["type"], "source": tag}
    old = ctx["existing"].get(tag)
    if old is not None:
        if old.meta.get("realm") != realm:
            raise TmError("E_INVARIANT", f"{tag} is already imported into realm {old.meta.get('realm')}")
        return {**row, "fact": old.basename, "branch": links.target(old.meta.get("up")), "_old": old}
    topic = ctx["topics"].get(f.get("topic") or "")
    if f["source_id"] in ctx["plan"]["facts"]:
        branch = _in_realm(mem.find_memory(store, ctx["plan"]["facts"][f["source_id"]], kinds=("branch",)), realm)
        row["branch"] = branch.basename
    elif topic and topic["status"] != "unrouted":
        row.update(branch=topic["branch"], topic=topic["source_id"])
    else:
        text = f"{row['title']}\n{f.get('description', '').strip()}\n{f['body']}"
        options = mem.branch_candidates(store, realm, text, min_score=ctx["min_score"])
        if ctx["plan"]["unplaced"] == "need_branch":
            return {**row, "status": "need_branch", "candidates": options}
        row.update(route="new_branch", options=options, _key=topic["source_id"] if topic else "")
    id_ = new_id(ctx["taken"])
    ctx["taken"].add(id_)
    return {**row, "fact": make_basename("fact", row["title"], id_)}


def _plan(store: Store, realm: str, doc: dict, plan: dict, min_score: int = 1) -> tuple[list, list, dict, dict]:
    """Topic rows, (fact, row) pairs and the rendered body of every routed fact."""
    topic_rows = _route_topics(store, realm, doc, plan)
    tags = {idoc.source_tag(doc, f["source_id"]) for f in doc["facts"]}
    ctx = {"plan": plan, "min_score": min_score, "taken": taken_ids(store),
           "topics": {r["source_id"]: r for r in topic_rows},
           "existing": {n.meta.get("source"): n for n in mem.iter_memory(store)
                        if n.meta.get("kind") == "fact" and n.meta.get("source") in tags}}
    pairs = [(f, _fact_row(store, realm, doc, f, ctx)) for f in doc["facts"]]
    new_branches = _default_branches(store, realm, doc, plan, topic_rows, pairs)
    ref_to_bn = {}
    for f, row in pairs:
        if row.get("fact"):
            for key in idoc.ref_keys(f):
                ref_to_bn.setdefault(key, row["fact"])
    by_sid = {f["source_id"]: row.get("fact") for f, row in pairs}
    related: dict[str, list[str]] = {}
    for ln in doc["links"]:
        if by_sid[ln["from"]] and by_sid[ln["to"]]:
            related.setdefault(ln["from"], []).append(by_sid[ln["to"]])
    bodies = {f["source_id"]: idoc.render_body(f, ref_to_bn, related.get(f["source_id"], []))
              for f, row in pairs if row.get("fact")}
    return topic_rows, pairs, bodies, new_branches


def _default_branches(store: Store, realm: str, doc: dict, plan: dict, topic_rows: list, pairs: list) -> dict:
    """The default new branches for unplaced facts: one per unrouted topic, one for topicless facts.

    Returns {"trunk": {...}, "branches": [...]} (empty branches when nothing is unplaced). A branch of the
    same title already under the trunk is reused (`mapped`), so a re-run never makes a second one."""
    keys = list(dict.fromkeys(row["_key"] for _, row in pairs if row.get("route") == "new_branch"))
    if not keys:
        return {"trunk": None, "branches": []}
    trunk = _default_trunk(store, realm, plan)
    have = {n.meta["title"]: n.basename for n in mem.children(store, realm, trunk["trunk"], "branch")} \
        if trunk["trunk"] else {}
    topics = {t["source_id"]: t for t in doc["topics"]}
    rows = {t["source_id"]: t for t in topic_rows}
    src = doc["source"]
    branches = {}
    for key in keys:
        t = topics.get(key)
        title = mem.clean_title(t["title"] if t else f"Imported from {src['system']} {src['id']}")
        spec = branches.setdefault(title, {
            "title": title, "branch": have.get(title), "status": "mapped" if title in have else "create",
            "purpose": (t or {}).get("purpose") or f"Facts imported from {src['system']} {src['id']}",
            "keywords": (t or {}).get("keywords") or [], "keys": []})
        spec["keys"].append(key)
        if t:
            rows[key].update(status=spec["status"], default=True, branch=spec["branch"], trunk=trunk["trunk"])
    by_key = {k: b for b in branches.values() for k in b["keys"]}
    for _, row in pairs:
        if row.get("route") == "new_branch":
            spec = by_key[row["_key"]]
            row.update(branch=spec["branch"], new_branch=spec["title"])
            if row["_key"]:
                row["topic"] = row["_key"]
    return {"trunk": trunk, "branches": list(branches.values())}


def _status(row: dict, body: str) -> str:
    old = row.get("_old")
    if old is None:
        return "new"
    return "unchanged" if old.body == body and old.meta.get("title") == row["title"] else "update"


def _write(store: Store, realm: str, topic_rows: list, pairs: list, bodies: dict, doc: dict, new_branches: dict):
    topics = {t["source_id"]: t for t in doc["topics"]}
    made, made_new = {}, {}
    if any(b["status"] == "create" for b in new_branches["branches"]):
        trunk = new_branches["trunk"]
        if trunk["status"] == "create":
            trunk["trunk"] = mem.trunk_create(store, realm, trunk["title"], IMPORT_TRUNK_PURPOSE, ["import"])["node"]
        for b in new_branches["branches"]:
            if b["status"] == "create":
                b["branch"] = mem.branch_create(store, trunk["trunk"], b["title"], b["purpose"], b["keywords"])["node"]
    for b in new_branches["branches"]:
        made_new[b["title"]] = b["branch"]
    for t in topic_rows:
        if t.get("default"):
            t["branch"], t["trunk"] = made_new[mem.clean_title(t["title"])], new_branches["trunk"]["trunk"]
        elif t["status"] == "create":
            src = topics[t["source_id"]]
            res = mem.branch_create(store, t["trunk"], t["title"], src.get("purpose") or t["title"],
                                    src.get("keywords"))
            made[t["source_id"]] = t["branch"] = res["node"]
    for f, row in pairs:
        if row["status"] == "new":
            branch = row["branch"] or (made_new[row["new_branch"]] if row.get("new_branch") else made[row["topic"]])
            mem.memory_add(store, realm, row["title"], bodies[f["source_id"]], f["type"], branch=branch,
                           source=row["source"], _basename=row["fact"], tags=f.get("tags"))
            row["branch"] = branch
        elif row["status"] == "update":
            old = row["_old"]
            mem.memory_update(store, old.basename, bodies[f["source_id"]], old.meta["rev"], title=row["title"])


def _report(doc: dict, realm: str, topic_rows: list, pairs: list, apply: bool, backup, new_branches: dict) -> dict:
    facts = [{k: v for k, v in row.items() if not k.startswith("_")} for _, row in pairs]
    by_sid = {r["source_id"]: r.get("fact") for r in facts}
    link_rows = [{**ln, "status": "resolved" if by_sid[ln["from"]] and by_sid[ln["to"]] else "dangling"}
                 for ln in doc["links"]]
    task_rows = [{"source_id": t["source_id"], "title": t["title"], "status": "skipped",
                  "reason": "tasks are not imported in taskmem.import/1 v1"} for t in doc["tasks"]]
    out = {"topics": topic_rows, "facts": facts, "tasks": task_rows, "links": link_rows}
    lost = sum(len(doc[s]) for s in idoc.SECTIONS) - sum(len(out[s]) for s in idoc.SECTIONS)
    counts = {s: dict(Counter(r["status"] for r in out[s])) for s in idoc.SECTIONS}
    nb = [{k: v for k, v in b.items() if k not in ("purpose", "keywords")} for b in new_branches["branches"]]
    return {"format": idoc.FORMAT, "source": doc["source"], "realm": realm, "applied": apply, "backup": backup,
            "counts": counts, "lost": lost, **out,
            "new_branches": {"trunk": new_branches["trunk"], "branches": nb}}


def import_document(store: Store, doc: dict, realm: str, plan: dict | None = None, apply: bool = False,
                    backup: bool = True, backup_dir=None, now: datetime | None = None,
                    min_score: int = 1) -> dict:
    """Dry run (default) or apply one interchange document into `realm`. `min_score` is the least
    branch_candidates score an offered branch needs (0 only for the legacy `tm memory import` report)."""
    doc, plan = idoc.check_document(doc), idoc.normalize_plan(plan)
    if apply:
        ensure_realm(store, realm)
    archive = None
    with store.lock():
        topic_rows, pairs, bodies, new_branches = _plan(store, realm, doc, plan, min_score)
        for f, row in pairs:
            if row.get("status") != "need_branch":
                row["status"] = _status(row, bodies[f["source_id"]])
        writes = any(r["status"] in ("new", "update") for _, r in pairs) or \
            any(t["status"] == "create" for t in topic_rows)
        if apply and writes:
            if backup:
                archive = backup_create(store, backup_dir, now=now)["archive"]
            _write(store, realm, topic_rows, pairs, bodies, doc, new_branches)
    res = _report(doc, realm, topic_rows, pairs, apply, archive, new_branches)
    if res["lost"]:
        raise TmError("E_INVARIANT", f"{res['lost']} input items missing from the import report")
    return res


def import_file(store: Store, path: str | Path, realm: str, plan: dict | None = None, apply: bool = False,
                backup_dir=None, now: datetime | None = None) -> dict:
    """`tm import`: load + check the file, import it, prove the file was not changed."""
    path = Path(path).expanduser()
    doc = idoc.load_document(path)
    before = idoc.file_sha256(path)
    res = import_document(store, doc, realm, plan=plan, apply=apply, backup_dir=backup_dir, now=now)
    if idoc.file_sha256(path) != before:  # never expected: the import only reads
        raise TmError("E_INVARIANT", f"import file {path} changed during import")
    return {**res, "file": str(path), "file_sha256": before}


def import_source(store: Store, src: str | Path, adapter: str, realm: str, config: dict | None = None,
                  plan: dict | None = None, apply: bool = False, backup_dir=None, on_document=None,
                  now: datetime | None = None) -> dict:
    """`tm import <src> --adapter NAME`: run a reference adapter on the source (read-only), hand the checked
    document to `on_document` (the CLI saves it with --save-doc), import it, prove the source is unchanged."""
    from . import adapters

    src = Path(src).expanduser()
    if not src.exists():
        raise TmError("E_NOT_FOUND", f"no import source {src}")
    mod = adapters.get(adapter)
    before = adapters.source_hash(src)
    doc = idoc.check_document(mod.to_document(src, config))
    if on_document:
        on_document(doc)
    res = import_document(store, doc, realm, plan=plan, apply=apply, backup_dir=backup_dir, now=now)
    if adapters.source_hash(src) != before:  # never expected: adapters only read
        raise TmError("E_INVARIANT", f"import source {src} changed during import")
    return {**res, "file": str(src), "adapter": adapter, "source_sha256": before}
