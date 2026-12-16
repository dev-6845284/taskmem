"""B11: the TaskMem usage log — notes from any agent about how taskmem itself works for them.

Every note is a fact in realm `taskmem`, trunk "TaskMem usage", branch "Usage log", tagged
usage/<kind>, sev/<severity>, from/<realm> and (optionally) tool/<tool>. This is the one sanctioned
cross-realm write: a note describes taskmem's behaviour (a tool, an error, the skill), never the
caller's project data.

usage_status() counts the open notes (active facts in the log) and says whether enough have
gathered to plan an improvement round (USAGE_PLAN_*); the upkeep schedule turns that into a job.
The planning job ends by summarising the notes it planned from, which archives them.
"""
from __future__ import annotations

from datetime import datetime

from .. import links
from ..errors import TmError
from ..store import Store
from . import memory as mem
from .realm import REALM_RE, ensure_realm, find_realm

USAGE_REALM = "taskmem"
USAGE_TRUNK = "TaskMem usage"
USAGE_BRANCH = "Usage log"
KINDS = ("bug", "friction", "idea", "win")
SEVERITIES = ("minor", "major", "critical")
USAGE_PLAN_MAJOR = 3   # ≥ 3 open major/critical bugs → plan an improvement round
USAGE_PLAN_TOTAL = 12  # … or ≥ 12 open notes of any kind
_TOOL_RE = REALM_RE  # same shape: lowercase, digits, dashes


def usage_branch(store: Store) -> str:
    """The Usage log branch basename, creating the realm, trunk and branch on first use (idempotent)."""
    ensure_realm(store, USAGE_REALM)
    core = mem.find_core(store, USAGE_REALM).basename
    trunk = mem.branch_create(store, core, USAGE_TRUNK, "How taskmem works for the agents that use it",
                              ["taskmem", "usage", "mcp", "skill"], kind="trunk")
    br = mem.branch_create(store, trunk["node"], USAGE_BRANCH,
                           "Bugs, friction, ideas and wins reported while using the taskmem tools and skill",
                           ["bug", "error", "friction", "idea", "tool", "skill"])
    return br["node"]


def usage_note(store: Store, kind: str, severity: str, title: str, body: str, from_realm: str = USAGE_REALM,
               tool: str | None = None, now: datetime | None = None) -> dict:
    if kind not in KINDS:
        raise TmError("E_SCHEMA", f"kind must be one of {', '.join(KINDS)}")
    if severity not in SEVERITIES:
        raise TmError("E_SCHEMA", f"severity must be one of {', '.join(SEVERITIES)}")
    if not REALM_RE.match(from_realm or ""):
        raise TmError("E_SCHEMA", f"bad from_realm {from_realm!r}")
    tool_tag = (tool or "").strip().lower().replace("_", "-")
    if tool_tag and not _TOOL_RE.match(tool_tag):
        raise TmError("E_SCHEMA", f"bad tool {tool!r}")
    tags = [f"usage/{kind}", f"sev/{severity}", f"from/{from_realm}"] + ([f"tool/{tool_tag}"] if tool_tag else [])
    branch = usage_branch(store)
    if "**Why" not in body:
        body = body.rstrip() + "\n\n**Why:** reported while using taskmem.\n**How to apply:** input for the next " \
                               "improvement round of the MCP tools and the skill.\n"
    return mem.memory_add(store, USAGE_REALM, title, body, "feedback", branch=branch,
                          source=f"usage:{from_realm}", now=now, tags=tags)


def _open_notes(store: Store) -> list:
    """Active usage facts (tagged usage/<kind>) in realm taskmem; summarised ones are archived."""
    if find_realm(store, USAGE_REALM) is None:
        return []
    return [n for n in mem.iter_memory(store, USAGE_REALM, include_archive=False)
            if n.meta.get("kind") == "fact" and n.meta.get("state") == "active"
            and any(t.startswith("usage/") for t in n.meta.get("tags") or [])]


def usage_status(store: Store) -> dict:
    """Open usage notes by kind and severity, and whether an improvement round is due."""
    notes_ = _open_notes(store)
    by_kind: dict[str, int] = {}
    major_bugs = 0
    for n in notes_:
        tags = set(n.meta.get("tags") or [])
        kind = next((t.split("/", 1)[1] for t in tags if t.startswith("usage/")), "other")
        by_kind[kind] = by_kind.get(kind, 0) + 1
        if kind == "bug" and tags & {"sev/major", "sev/critical"}:
            major_bugs += 1
    due = major_bugs >= USAGE_PLAN_MAJOR or len(notes_) >= USAGE_PLAN_TOTAL
    branch = links.target(notes_[0].meta.get("up")) if notes_ else None
    return {"open": len(notes_), "by_kind": by_kind, "major_bugs": major_bugs, "plan_due": due,
            "branch": branch, "notes": [{"node": n.basename, "title": n.meta.get("title"),
                                         "tags": n.meta.get("tags") or []} for n in notes_],
            "thresholds": {"major_bugs": USAGE_PLAN_MAJOR, "total": USAGE_PLAN_TOTAL}}
