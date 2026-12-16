"""REALM HINT: which realm a task's memory belongs to, named by session_attach.

A node's realm comes from its working directory; a task's realm is the realm whose realm note or memory
trunk lists the task's core. When they differ, session_attach names the task's realm (`write_realm`) and
adds a `hint`, but never switches the node's realm: realm isolation stays explicit.
"""
from __future__ import annotations

from ..store import Store
from .chain import root as core_root
from .realm import realm_for_core


def task_realm(store: Store, idx, item) -> str | None:
    """The realm whose realm note or memory trunk lists the task's core (top project); None if unlisted."""
    if not item.project:
        return None
    projects = {i.basename: i for i in idx.task_items.values() if i.kind == "project"}
    return realm_for_core(store, core_root(projects, item.project))


def with_write_realm(summary: dict, task_realm_: str | None) -> dict:
    """REALM HINT: name the realm memory writes for this task belong to. The node's own realm is never
    switched (realm isolation stays explicit); a task listed in another realm adds a `hint` line."""
    node_realm = summary.get("realm")
    write_realm = task_realm_ or node_realm
    out = {**summary, "write_realm": write_realm}
    if task_realm_ and task_realm_ != node_realm:
        out["hint"] = (f"This task belongs to realm {task_realm_!r}, your node is in realm {node_realm!r}: "
                       f"write memory for this task to realm {task_realm_!r} (memory_add/memory_recall "
                       f"realm={task_realm_!r}); the node's realm is not changed.")
    return out
