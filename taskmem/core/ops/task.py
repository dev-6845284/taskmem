"""Task ops over the task client (Design.md §4 caps, §6 split/brief, §9.3 task_create/split/brief/update).

Every task write goes through `client` (TaskStore, or a test fake with the same methods); the ops never
edit task notes themselves. tm metadata on tasks travels only in tags (`tm/branch`, `tm/leaf`,
`tm/size-<s>`) and in a fenced `tm-scope` block in the description (§3.1, §15 item 7; see scope.py).

`task_split` validates every child (size ≤ M, local dependencies acyclic, caps) before the first
write, and is idempotent by child title under the parent, so a re-run after a failed write reuses what
was already created instead of duplicating it.
"""
from __future__ import annotations

import re

from ..errors import TmError
from ..ids import check_title
from ..store import Store
from .memory import memory_recall
from .realm import realm_for_core
from .scope import SIZES, parse_scope, render_description, task_scope
from .task_records import (
    TAG_BRANCH,
    TAG_LEAF,
    basename,
    brief_of,
    children,
    clip,
    field,
    is_finished,
    is_leaf,
    project_chain,
    sections,
    size_tag,
)
from .task_update import task_update  # noqa: F401  (re-exported: tk.task_update)
from .wave_fit import crowded_after, wave_advice

WAVE_CAPS = (12, 20)          # wave → branch tasks: soft, hard (§4)
BRANCH_CAPS = (10, 15)        # branch task → subtasks
_PLACEHOLDERS = ("", "…", "...")


def _cap(n_after: int, caps: tuple[int, int], what: str, hint: str) -> list[str]:
    soft, hard = caps
    if n_after > hard:
        raise TmError("E_CAP", f"{what}: {n_after} > hard cap {hard}; {hint}", count=n_after, cap=hard)
    return [f"W_CAP {what}: {n_after} > soft cap {soft}; {hint}"] if n_after > soft else []


def _leaf_size_ok(sc: dict, title: str):
    if sc["signals"]["C"] is None and sc["signals"]["H"] is None:
        raise TmError("E_SCOPE", f"{title!r}: a leaf needs est_calls or est_hours")
    if SIZES.index(sc["size"]) > SIZES.index("M"):
        raise TmError("E_SCOPE", f"{title!r} is size {sc['size']} (a leaf must be ≤ M); split it further")


def _open_parent(client, task_id: str, what: str) -> dict:
    """The branch task that leaves go under: not a leaf itself, not finished."""
    parent = client.get_task(task_id)
    if is_leaf(parent):
        raise TmError("E_STATE", f"{parent['title']!r} is a leaf; {what}")
    if is_finished(client, parent, {}):
        raise TmError("E_STATE", f"parent task {parent['title']!r} is finished ({parent.get('status')})")
    return parent


# ---- task_create -----------------------------------------------------------------------------
def _leaf_target(client, parent_task_id: str | None, sc: dict, title: str) -> tuple[str, dict, list[str]]:
    if not parent_task_id:
        raise TmError("E_SCHEMA", "a leaf needs parent_task_id (its branch task)")
    _leaf_size_ok(sc, title)
    parent = _open_parent(client, parent_task_id, "leaves go under a branch task")
    n = len(children(client, parent["projectId"], parent["id"])) + 1   # finished ones count too (I3)
    warnings = _cap(n, BRANCH_CAPS, f"branch {parent['title']!r} subtasks", "split the branch (task_split)")
    fields = {"title": title, "type": "subtask", "parentId": parent["id"], "tags": [TAG_LEAF, size_tag(sc["size"])]}
    return parent["projectId"], fields, warnings


def _branch_target(client, wave_id: str | None, sc: dict, title: str) -> tuple[str, dict, list[str]]:
    if not wave_id:
        raise TmError("E_SCHEMA", "a branch task needs wave_id (the wave sub-project)")
    wave = client.get_project(wave_id)
    if wave.get("archived"):
        raise TmError("E_STATE", f"wave {wave.get('title')!r} is archived")
    warnings = []
    if not wave.get("parentId"):
        warnings.append(f"W_NOT_WAVE {wave.get('title')!r} is a top-level project, not a wave (use wave_open)")
    n = len(children(client, wave["id"], None)) + 1   # finished tasks count too: the wave note lists them all (I3)
    warnings += _cap(n, WAVE_CAPS, f"wave {wave.get('title')!r} branch tasks", "open the next wave (wave_open)")
    return wave["id"], {"title": title, "type": "task", "tags": [TAG_BRANCH, size_tag(sc["size"])]}, warnings


def task_create(client, title: str, scope: dict, deliverable: str, acceptance: str, *,
                wave_id: str | None = None, parent_task_id: str | None = None,
                depends_on: list[str] | None = None, kind: str = "branch") -> dict:
    """A branch task (top level in a wave, tag tm/branch) or a leaf (subtask of a branch, tag
    tm/leaf). A leaf must be ≤ M (E_SCOPE); a branch may be larger and then gets a split hint."""
    if kind not in ("branch", "leaf"):
        raise TmError("E_SCHEMA", f"kind must be branch or leaf, not {kind!r}")
    check_title(title)
    if not (deliverable or "").strip() or not (acceptance or "").strip():
        raise TmError("E_SCHEMA", "deliverable and acceptance are required")
    sc = task_scope(scope, title=title)
    advice = {"suggest": None}
    if kind == "leaf":
        project_id, fields, warnings = _leaf_target(client, parent_task_id, sc, title)
        warnings += crowded_after(client, project_id, 1)
    else:
        project_id, fields, warnings = _branch_target(client, wave_id, sc, title)
        wave = client.get_project(project_id)
        if wave.get("parentId"):     # advice on waves only (W_WAVE_FULL / W_WAVE_FIT / W_WAVE_DONE)
            advice = wave_advice(client, wave, title)
            warnings += advice["warnings"]
    deps = list(dict.fromkeys(depends_on or []))
    for dep in deps:
        client.get_task(dep)  # E_NOT_FOUND for a bad id; a new task cannot close a loop
    if deps:
        fields["dependencies"] = deps
    fields["description"] = render_description(deliverable, acceptance, sc["scope"])
    task = client.create_task(project_id, fields)
    out = {"task": brief_of(task), "size": sc["size"], "warnings": sc["warnings"] + warnings}
    if advice["suggest"]:
        out["suggest"] = advice["suggest"]
    if kind == "branch" and sc["split"]:
        out["split"] = {"reasons": sc["reasons"], "template": sc["template"],
                        "next": "fill the template and call task_split before any sub-agent works on it"}
    return out


# ---- task_split ------------------------------------------------------------------------------
def _topo(keys: list[str], deps: dict[str, list[str]]) -> list[str]:
    order, state = [], {}

    def visit(k, path):
        if state.get(k) == 2:
            return
        if state.get(k) == 1:
            cyc = path[path.index(k):] + [k]
            raise TmError("E_CYCLE", f"dependency loop: {' → '.join(cyc)}", cycle=cyc)
        state[k] = 1
        for d in deps[k]:
            visit(d, path + [k])
        state[k] = 2
        order.append(k)

    for k in keys:
        visit(k, [])
    return order


def _check_child(key: str, ch: dict, titles: list[str], problems: list[str]) -> dict | None:
    """Problems of one child go to `problems`; returns its task_scope result (None if unusable)."""
    title = (ch.get("title") or "").strip()
    if title and title in titles:
        problems.append(f"child {key}: duplicate title {title!r}")
    titles.append(title)
    try:
        check_title(title)
    except TmError as exc:
        problems.append(f"child {key}: {exc.message}")
    for f in ("deliverable", "acceptance"):
        if (ch.get(f) or "").strip() in _PLACEHOLDERS:
            problems.append(f"child {key}: {f} is empty")
    try:
        sc = task_scope(ch.get("scope") or {}, title=title)
        _leaf_size_ok(sc, title or key)
        return sc
    except TmError as exc:
        problems.append(f"child {key}: {exc.message}")
        return None


def _local_deps(prepared: list[tuple[str, dict, dict]], keys: list[str], problems: list[str]) -> dict:
    local = {}
    for key, ch, _ in prepared:
        refs = [str(r) for r in ch.get("depends_on_local") or []]
        bad = [r for r in refs if r not in keys]
        if bad:
            problems.append(f"child {key}: depends_on_local {bad} name no child (keys: {keys})")
        if key in refs:
            problems.append(f"child {key} depends on itself")
        local[key] = [r for r in refs if r in keys and r != key]
    return local


def _prepare_children(kids: list[dict]) -> tuple[list[str], list[tuple[str, dict, dict]], dict]:
    """Check every child before any write. Returns (keys, [(key, child, scope)], local deps);
    raises E_SCOPE / E_SCHEMA listing every problem, or E_CYCLE."""
    keys, titles, problems, prepared = [], [], [], []
    for i, ch in enumerate(kids):
        key = str(ch.get("key") or i)
        if key in keys:
            problems.append(f"child {i}: duplicate key {key!r}")
        keys.append(key)
        prepared.append((key, ch, _check_child(key, ch, titles, problems)))
    local = _local_deps(prepared, keys, problems)
    if problems:
        scope_problems = [p for p in problems if "size" in p or "est_" in p]
        raise TmError("E_SCOPE" if scope_problems else "E_SCHEMA",
                      f"task_split refused: {len(problems)} problem(s)", problems=problems)
    _topo(keys, local)   # E_CYCLE
    return keys, prepared, local


def _create_children(client, parent: dict, keys: list[str], prepared: list, local: dict,
                     existing: dict[str, dict]) -> list[dict]:
    """Create the children in dependency order; ones already there (same title) are reused."""
    by_key = {k: (ch, sc) for k, ch, sc in prepared}
    ids, created = {}, []
    for key in _topo(keys, local):
        ch, sc = by_key[key]
        title = ch["title"].strip()
        if title in existing:
            ids[key] = existing[title]["id"]
            created.append({"key": key, "existing": True, **brief_of(existing[title])})
            continue
        deps = [ids[r] for r in local[key]] + list(ch.get("depends_on") or [])
        fields = {"title": title, "type": "subtask", "parentId": parent["id"],
                  "tags": [TAG_LEAF, size_tag(sc["size"])],
                  "description": render_description(ch["deliverable"], ch["acceptance"], sc["scope"]),
                  **({"dependencies": list(dict.fromkeys(deps))} if deps else {})}
        try:
            t = client.create_task(parent["projectId"], fields)
        except TmError as exc:
            exc.data["created"] = created
            exc.message += f" (created before the failure: {[c['title'] for c in created]}; re-run to finish)"
            raise
        ids[key] = t["id"]
        created.append({"key": key, "existing": False, **brief_of(t)})
    created.sort(key=lambda c: keys.index(c["key"]))
    return created


def task_split(client, task_id: str, children_spec: list[dict]) -> dict:
    """§6: create the children of a branch task as dotpm subtasks with dependencies. Every child
    is checked first (title, deliverable, acceptance, size ≤ M, local deps known and acyclic, caps);
    nothing is created when any check fails. Idempotent by title under the parent."""
    if not children_spec:
        raise TmError("E_SCHEMA", "children is empty")
    parent = _open_parent(client, task_id, "split its branch instead, or add sibling leaves")
    keys, prepared, local = _prepare_children(children_spec)
    existing = {t["title"]: t for t in children(client, parent["projectId"], parent["id"])}
    n_new = sum(1 for _, ch, _ in prepared if ch["title"].strip() not in existing)
    warnings = _cap(len(existing) + n_new, BRANCH_CAPS, f"branch {parent['title']!r} subtasks",
                    "split into two branch tasks instead")
    warnings += crowded_after(client, parent["projectId"], n_new)
    for dep in dict.fromkeys(d for _, ch, _ in prepared for d in ch.get("depends_on") or []):
        client.get_task(dep)
    created = _create_children(client, parent, keys, prepared, local, existing)
    if TAG_BRANCH not in (parent.get("tags") or []) and not parent.get("parentId"):
        client.merge_list(parent["id"], "tags", add=[TAG_BRANCH])
    return {"parent": brief_of(parent), "children": created, "warnings": warnings}


# ---- task_brief ------------------------------------------------------------------------------
def _scope_lines(sc: dict) -> list[str]:
    mods, ext = sc["signals"]["F"], sc["signals"]["X"]
    if isinstance(mods, int):
        mod_text = f" Modules: {mods}." if mods else ""
    else:
        mod_text = f" Modules: {', '.join(f'`{m}`' for m in mods)}." if mods else ""
    lines = ["## Scope", f"Size {sc['size']}.{mod_text}"]
    if ext:
        lines.append(f"External steps: {ext if isinstance(ext, int) else ', '.join(ext)}.")
    if sc["split"]:
        lines.append(f"**Warning:** this task should be split first ({'; '.join(sc['reasons'])}).")
    return lines + [""]


def _sibling_lines(client, task: dict) -> list[str]:
    if not task.get("projectId"):
        return []
    sibs = [t for t in children(client, task["projectId"], task.get("parentId")) if t["id"] != task["id"]]
    if not sibs:
        return []
    lines = ["## Out of scope (sibling tasks)"]
    for t in sibs:
        d = field(client.get_task(t["id"]).get("description") or "", "Deliverable")
        lines.append(f"- {t['title']}" + (f": {d}" if d else "") + f" ({t.get('status')})")
    return lines + [""]


def _subtask_lines(client, task: dict) -> list[str]:
    """The task's own subtasks that are not finished yet (a branch task's remaining work)."""
    if not task.get("projectId"):
        return []
    cache: dict = {}
    kids = [t for t in children(client, task["projectId"], task["id"]) if not is_finished(client, t, cache)]
    if not kids:
        return []
    lines = ["## Open subtasks"]
    for t in kids:
        d = field(client.get_task(t["id"]).get("description") or "", "Deliverable")
        lines.append(f"- {t['title']}" + (f": {d}" if d else "") + f" ({t.get('status')}, `{t['id']}`)")
    return lines + [""]


def _session_lines(task_id: str, title: str, realm: str | None) -> list[str]:
    """How a fresh agent attaches, recalls, reports and finishes (TASK LOCK: one holder at a time)."""
    query = (re.split(r" [-–] ", title, maxsplit=1)[0].strip() or title).replace('"', "'")
    recall = (f"Recall first: `memory_recall(realm=\"{realm}\", query=\"{query}\")`; write lessons to realm `{realm}`."
              if realm else "Recall first with `memory_recall(realm, query)` in your project's realm.")
    return ["## TaskMem",
            f"Attach before you change anything: `session_attach(node=<your node id>, task_id=\"{task_id}\")` "
            "(your node id is injected at start). TASK LOCK: the call fails with E_CONFLICT while another node "
            "holds the task; a sub-agent of the holding session retries with `shared=true`; use `force=true` only "
            "when told to take the task over.",
            recall,
            "Pass `node=<your node id>` on `task_update` (progress_md / findings_md), `memory_add` and `task_done`. "
            "Record durable lessons with `memory_add`; finish with `task_done(task_id, summary_md)`."]


def _dependency_lines(client, task: dict) -> list[str]:
    if not task.get("dependencies"):
        return []
    lines = ["## Dependencies (summary first)"]
    for dep_id in task["dependencies"]:
        try:
            dep = client.get_task(dep_id)
        except TmError:
            lines.append(f"- `{dep_id}`: not found")
            continue
        dd = dep.get("description") or ""
        lines.append(f"### {dep['title']} ({dep.get('status')})")
        summ, finds = sections(dd, "Summary"), sections(dd, "Findings")
        if summ or finds:
            lines.append(clip((summ or finds)[-1]))
        else:
            lines.append(f"No summary yet. Deliverable: {field(dd, 'Deliverable') or '?'}")
    return lines + [""]


def _memory_lines(store: Store, realm: str, query: str, k: int) -> tuple[list[str], list[dict]]:
    hits = memory_recall(store, realm, query, k=k)
    lines = [f"## Memory (realm {realm})"]
    for h in hits:
        lines.append(f"- [{h['kind']}] {h['title']} (`{h['node']}`): {h['first_line'][:160]}")
        lines += [f"  - {b[:200]}" for b in (h.get("bullets") or [])[:3]]
    lines.append("Read a hit with taskmem memory_get(id) when you need the detail." if hits else "No matching memory.")
    return lines + [""], hits


def task_brief(store: Store, client, task_id: str, realm: str | None = None, k: int = 5) -> dict:
    """§6 sub-agent brief, rendered from the task. Read-only."""
    task = client.get_task(task_id)
    desc = task.get("description") or ""
    scope = parse_scope(desc)
    sc = task_scope(scope, title=task["title"]) if scope is not None else None
    deliverable = field(desc, "Deliverable") or "(not stated in the task)"
    acceptance = field(desc, "Acceptance") or "(not stated in the task)"
    chain = project_chain(client, task["projectId"]) if task.get("projectId") else []
    if realm is None and chain:
        realm = realm_for_core(store, basename(chain[-1]))
    where = f" · project {' / '.join(p['title'] for p in reversed(chain))}" if chain else ""
    lines = [f"# Brief: {task['title']}", "", f"Task id `{task['id']}`{where}", "",
             "## Goal", f"{task['title']}.", "", "## Deliverable", deliverable, "", "## Acceptance", acceptance, ""]
    lines += (_scope_lines(sc) if sc else []) + _subtask_lines(client, task) + _sibling_lines(client, task)
    lines += _dependency_lines(client, task)
    hits = []
    if realm:
        mods = (sc or {}).get("signals", {}).get("F") or []
        query = " ".join([task["title"], deliverable, *(mods if isinstance(mods, list) else [])])
        mem_lines, hits = _memory_lines(store, realm, query, k)
        lines += mem_lines
    lines += _session_lines(task["id"], task["title"], realm)
    return {"task_id": task["id"], "title": task["title"], "realm": realm,
            "memory_hits": [h["node"] for h in hits], "markdown": "\n".join(lines) + "\n"}
