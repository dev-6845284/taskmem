"""Migration P1→P2 (Design.md §11, §14.8): the W00 legacy plan. Read-only — it never writes.

For each task core (top-level dotpm project) it reports what P2/B9 would do:
  - the realm that lists the core in `task_cores` (or that none does yet);
  - the legacy wave `W00` = the core's top-level tasks, which stay where they are (§14.8);
  - the optional, user-approved step: move the finished legacy tasks into a `<CODE>-W00 Legacy`
    sub-project, then wave_archive it (tsummary). Finished tasks that an open task depends on are
    held back, so the move never hides a live dependency;
  - B9 work it can already see: open top-level tasks without `tm/branch`, titles that break links
    (file names with F9 characters such as `#`, F10 `name 1` collisions).
"""
from __future__ import annotations

import re

from ..ids import title_problems
from ..store import Store
from . import wave as wv
from .chain import api_waves
from .realm import realm_for_core
from .task_records import TAG_BRANCH, basename, is_finished

LEGACY_LABEL = "Legacy"
_COLLISION_RE = re.compile(r" \d+$")


def _title_issues(tasks: list[dict]) -> list[dict]:
    out = []
    for t in tasks:
        base = basename(t)   # links use the file name; dotpm already slugs `:` and `/` to `-`
        problems = [f"file name {base!r}: {pr}" for pr in title_problems(base)]
        if _COLLISION_RE.search(base):
            problems.append(f"file name {base!r} looks like a name collision (F10)")
        if problems:
            out.append({"id": t["id"], "title": t.get("title"), "problems": problems})
    return out


def _legacy(client, tasks: list[dict]) -> dict:
    cache: dict = {}
    top = [t for t in tasks if not t.get("parentId")]
    done = [t for t in top if is_finished(client, t, cache)]
    open_ = [t for t in top if t not in done]
    needed = {d for t in tasks if not is_finished(client, t, cache) for d in t.get("dependencies") or []}
    movable = [t for t in done if t["id"] not in needed]
    return {
        "top_level": len(top), "open": len(open_), "finished": len(done),
        "movable": [{"id": t["id"], "title": t.get("title"), "completed": t.get("completed") or ""}
                    for t in movable],
        "held_back": [{"id": t["id"], "title": t.get("title"), "why": "an open task depends on it"}
                      for t in done if t["id"] in needed],
        "untagged_open": [{"id": t["id"], "title": t.get("title")} for t in open_
                          if TAG_BRANCH not in (t.get("tags") or [])],
    }


def _core_plan(store: Store, client, core: dict, projects: list[dict]) -> dict:
    tasks = [t for t in client.list_tasks(core["id"]) or [] if not t.get("archived")]
    waves = [f"{code}-W{n:02d}" for n, code, _ in api_waves(projects, core["id"]) if code]
    code = waves[0].split("-W")[0] if waves else wv.core_code(core["title"])
    realm = realm_for_core(store, basename(core))
    legacy = _legacy(client, tasks)
    steps = [f"link the core to a realm: wave_open(…, realm=<realm>) or B9 (no realm lists {basename(core)!r})"
             ] if realm is None else []
    steps.append(f"W00 (default): the {legacy['top_level']} top-level tasks stay in place; nothing moves")
    if legacy["movable"]:
        steps.append(f"optional, needs approval: create sub-project '{code}-W00 {LEGACY_LABEL}', move the "
                     f"{len(legacy['movable'])} movable finished tasks into it, then wave_archive "
                     "(plan → bullets → commit, force=true)")
    if legacy["untagged_open"]:
        steps.append(f"B9: tag {len(legacy['untagged_open'])} open top-level tasks {TAG_BRANCH}")
    issues = _title_issues(tasks)
    if issues:
        steps.append(f"B9: fix {len(issues)} titles with dotpm update --title (F9/F10)")
    return {"core": core["title"], "core_id": core["id"], "code": code, "realm": realm, "waves": waves,
            "legacy": legacy, "title_issues": issues, "steps": steps}


def w00_plan(store: Store, client, project_id: str | None = None) -> list[dict]:
    """The W00 plan of one task core, or of every open top-level project. Dry run only."""
    projects = client.list_projects(include_archived=False) or []
    cores = [p for p in projects if not p.get("parentId") and (project_id is None or p["id"] == project_id)]
    return [_core_plan(store, client, c, projects) for c in cores]
