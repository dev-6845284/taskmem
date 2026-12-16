"""Read helpers over task and project records, shared by the task, wave and recall ops.

Records are the dicts the task client returns (TaskStore; core/taskrecords.py builds them). Nothing here
writes. `ops/dotpm_tasks.py` re-exports these names under the old module name.
"""
from __future__ import annotations

import re
from pathlib import Path

TAG_BRANCH, TAG_LEAF = "tm/branch", "tm/leaf"


def basename(obj: dict) -> str:
    """The note basename of a dotpm record (what [[links]] use), else its title."""
    return Path(obj.get("path") or "").stem or obj.get("title", "")


def field(description: str, name: str) -> str | None:
    m = re.search(rf"\*\*{name}:\*\*\s*(.+?)(?:\n\s*\n|\n\*\*|\n```|\n#|$)", description or "", re.S)
    if m:
        return " ".join(m.group(1).split())
    m = re.search(rf"(?im)^{name}:\s*(.+)$", description or "")   # legacy "Deliverable: …" lines
    return m.group(1).strip() if m else None


def sections(description: str, heading: str) -> list[str]:
    """Bodies of every `## <heading>…` section (e.g. 'Summary', 'Findings'), oldest first."""
    out = []
    for m in re.finditer(rf"(?m)^##\s+{heading}\b[^\n]*\n(.*?)(?=^##\s|\Z)", description or "", re.S):
        text = m.group(1).strip()
        if text:
            out.append(text)
    return out


def clip(text: str, lines: int = 12) -> str:
    rows = [ln for ln in text.strip().splitlines()]
    return "\n".join(rows[:lines]) + ("\n…" if len(rows) > lines else "")


def is_finished(client, task: dict, cache: dict) -> bool:
    """True when the task's status is a complete status of its project (`cache` keeps them per project)."""
    pid = task.get("projectId")
    if pid not in cache:
        cache[pid] = client.complete_statuses(pid) if pid else {"done", "cancelled"}
    return task.get("status") in cache[pid]


def children(client, project_id: str, parent_id: str | None) -> list[dict]:
    return [t for t in client.list_tasks(project_id) or []
            if t.get("parentId") == parent_id and not t.get("archived")]


def is_leaf(task: dict) -> bool:
    return TAG_LEAF in (task.get("tags") or []) or task.get("type") == "subtask"


def size_tag(size: str) -> str:
    return f"tm/size-{size.lower()}"


def brief_of(task: dict) -> dict:
    """The fields of a task record that op results return."""
    return {k: task.get(k) for k in ("id", "title", "type", "status", "progress", "parentId", "projectId",
                                     "tags", "dependencies", "path", "updatedAt") if k in task}


def project_chain(client, project_id: str) -> list[dict]:
    chain, seen = [], set()
    while project_id and project_id not in seen:
        seen.add(project_id)
        p = client.get_project(project_id)
        chain.append(p)
        project_id = p.get("parentId")
    return chain


def proj_ref(p: dict) -> dict:
    return {k: p.get(k) for k in ("id", "title", "path", "parentId", "archived") if k in p}
