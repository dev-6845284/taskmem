"""Synthetic Projects/ tree with every real dotpm note shape (titles, ids and text are invented).

Shapes: a core with teamMembers and no tasks; a second core; open, archived and chained waves; a branch
with leaves, a depth-2 child and a milestone; an empty description (single-newline footer); a
timeEstimate float; dependencies; an archived task in _tasks/Archive; a title ending in `.md`; a
title with `:`; block-style YAML frontmatter; a stale checkbox; Lithuanian letters and an en dash.
"""
from __future__ import annotations

from pathlib import Path

from taskmem.core import taskbody, taskfront

CORE = "Aušrinė – bandymų sistema"
CORE2 = "Plain core"
W1, W2, W3 = "AB-W01 Pirmoji banga", "AB-W02 Senoji banga", "AB-W03 Trečioji banga"
STAMP = "2026-11-02T08:00:00.000Z"

# key: (title, wave, parent key or None, type, status, extra meta)
TASKS = {
    "branch": ("Šaknų užduotis – pirma", W1, None, "task", "in-progress",
               {"tags": ["tm/branch", "tm/size-l"], "progress": 40}),
    "leaf1": ("Lapas: pirmas", W1, "branch", "subtask", "done", {"tags": ["tm/leaf", "tm/size-s"], "progress": 100}),
    "leaf2": ("Lapas antras", W1, "branch", "subtask", "todo", {"tags": ["tm/leaf"], "timeEstimate": 0.5}),
    "deep": ("Gilus vaikas", W1, "leaf1", "task", "done", {"progress": 100}),
    "mile": ("Etapas baigtas", W1, None, "milestone", "done", {"progress": 100, "tags": ["tm/branch"]}),
    "empty": ("Tuščias aprašas", W1, None, "task", "todo", {}),
    "dotmd": ("Notes file.md", W1, None, "task", "cancelled", {"priority": "low"}),
    "old": ("Senas darbas", W2, None, "task", "cancelled", {}),
    "gone": ("Atšauktas darbas", W2, None, "task", "cancelled", {}),
}
IDS = {k: f"{k[:4]:a<4}{i:04d}zzzzzzzz".replace(" ", "a")[:16] for i, k in enumerate(TASKS)}
PIDS = {CORE: "corea000zzzzzzzz", CORE2: "coreb000zzzzzzzz", W1: "wavea001zzzzzzzz", W2: "waveb002zzzzzzzz",
        W3: "wavec003zzzzzzzz"}
DESC = {"branch": "**Deliverable:** pirmas rezultatas\n\n**Acceptance:** testai žali\n\n```tm-scope\n"
                  "deliverables: 2\nsize: L\n```\n\n## Progress (2026-11-02 10:00)\nPradėta.",
        "leaf1": "**Deliverable:** x\n\n```tm-scope\n{deliverables: 1, size: S}\n```\n\n"
                 "## Summary (2026-11-03)\n- done",
        "empty": ""}


def basename_of(key: str) -> str:
    from taskmem.core.tasknotes import slug_basename
    return slug_basename(TASKS[key][0])


def link(key: str) -> str:
    return f"[[{basename_of(key)}|{TASKS[key][0]}]]"


def _folder(project: str) -> str:
    return f"Projects/{CORE}/{project}" if project in (W1, W2, W3) else f"Projects/{project}"


def _project_meta(title: str, parent: str | None, extra: dict) -> dict:
    meta = {"pm-project": True, "id": PIDS[title], "title": title, "color": "#8b72be",
            "icon": "🧪" if parent is None else "📋", "taskIds": [], **({"parent": f"[[{_folder(parent)}/{parent}]]"}
                                                                      if parent else {})}
    meta.update({"customFields": [], "teamMembers": [], "savedViews": [], "createdAt": STAMP, "updatedAt": STAMP})
    meta.update(extra)
    return meta


def _task_meta(key: str) -> dict:
    title, wave, parent, type_, status, extra = TASKS[key]
    meta = {"pm-task": True, "projectId": f"[[{wave}|{wave}]]", "parentId": link(parent) if parent else None,
            "id": IDS[key], "title": title, "type": type_, "status": status, "priority": "medium",
            "start": "2026-11-02", "due": "", "progress": 0, "assignees": [], "tags": [],
            "subtaskIds": [link(k) for k, v in TASKS.items() if v[2] == key],
            "dependencies": [link("leaf1")] if key == "leaf2" else [], "createdAt": STAMP, "updatedAt": STAMP}
    meta.update({k: v for k, v in extra.items() if k in meta})
    if status in ("done", "cancelled"):
        meta["completed"] = "2026-11-03"
    if "timeEstimate" in extra:
        meta["timeEstimate"] = extra["timeEstimate"]
    return meta


def _done(key: str) -> bool:
    return TASKS[key][4] in ("done", "cancelled")


def _write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _projects(root: Path) -> None:
    tops = {w: [k for k, v in TASKS.items() if v[1] == w and v[2] is None] for w in (W1, W2, W3)}
    specs = [(CORE, None, {"teamMembers": ["Vardenis", "Pavardenis"]}, "Bandymų branduolys.\n"),
             (CORE2, None, {}, ""), (W1, CORE, {}, "prev: nėra\n\nPirmoji banga.\n"),
             (W2, CORE, {"archived": True}, ""), (W3, W2, {}, "prev: [[AB-W02 Senoji banga]]\n")]
    for title, parent, extra, desc in specs:
        meta = _project_meta(title, parent, extra)
        meta["taskIds"] = [link(k) for k in tops.get(title, [])]
        items = [(basename_of(k), TASKS[k][0], _done(k)) for k in tops.get(title, [])]
        _write(root, f"{_folder(title)}/{title}.md",
               taskfront.serialize(meta, taskbody.render_project(meta["icon"], title, desc, items)))


def _tasks(root: Path) -> None:
    for key, (_title, wave, parent, *_rest) in TASKS.items():
        meta = _task_meta(key)
        kids = [(basename_of(k), TASKS[k][0], _done(k)) for k, v in TASKS.items() if v[2] == key]
        foot = ("Parent", link(parent)) if parent else ("Project", f"[[{wave}|{wave}]]")
        body = taskbody.render_task(DESC.get(key, f"Aprašas: {key}."), foot[0], foot[1], kids)
        if key == "branch":       # stale checkbox: leaf1 is done but its line still says [ ]
            body = body.replace(f"- [x] {link('leaf1')}", f"- [ ] {link('leaf1')}")
        folder = f"{_folder(wave)}/_tasks" + ("/Archive" if key == "gone" else "")
        text = taskfront.serialize(meta, body)
        if key == "mile":         # block-style YAML written by another editor
            text = text.replace('tags: ["tm/branch"]\n', "tags:\n  - tm/branch\n").replace(
                'title: "Etapas baigtas"', "title: Etapas baigtas")
        _write(root, f"{folder}/{basename_of(key)}.md", text)


def build(root: Path) -> Path:
    _projects(root)
    _tasks(root)
    return root
