"""`tm export graph`: the vault as one graph document (contract `tram.graph/1.5`, TRAM Kit's graph panel).

Read-only and files-only: one `vault.load()` (tm notes and task notes), no Store, lock, journal or task store,
and nothing bumps `last_used`. Note bodies are never read into the document: titles and a few frontmatter
fields only. Keys: a tm note's basename, `pm:<id>` for a project, wave or task note.

Edges come from every `x-link` field of the note's schema (tm kinds and task-family kinds). Each relation is
emitted once: `up`/`side` links always, a `down` link only when no `up`/`side` edge joins the same two nodes;
`superseded_by` is dropped (its pair is `supersedes`). Edges to notes that are not exported are dropped; links
that resolve to no note are counted in `stats.unresolved`. The forest is built by graph_tree.py.

Memory health (1.2, memory_health.py): a checked fact with problems gets a `health` list (code, severity, target,
detail: link targets and paths quoted from the body, no other body text), and `stats.health` counts them.

Agent setup (1.4, agent_check.py): `producer.os` and `producer.agents`, the per-agent setup check of the producing
host (statuses, closed detail codes and fix ids only; never paths, commands or hashes). `agents=False` leaves it out.

Wave groups (1.5, wave_groups.py): `work_kind` on a wave that has a usable kind, and `group` on every wave of a
project with more than 12 waves, worked out from all its waves, archived ones included, whatever is exported.
"""
from __future__ import annotations

import json
import socket
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from .. import schema, vaultmeta
from ..errors import TmError
from ..ids import KINDS
from ..links import LINK_RE
from ..schema import link_fields
from ..tasknotes import TASK_KINDS, kind_of
from ..vault import TaskItem, VaultIndex, load
from . import chain, memory_health
from . import claim as cl
from .graph_tree import build_tree
from .wave_groups import group_waves, stored_kind

# a minor only adds fields: 1.1 `host` (session/sub nodes, producer), 1.2 `health`, 1.3 task claims (`holder`,
# `holders`, `holder_active`, `lease_until`, `reserved_until` on task nodes; `lease_until` on session/sub nodes;
# later, optional: `producer.tool_lease_hook`, read-only from the producing host's Claude Code settings),
# 1.4 `producer.os` + `producer.agents` (agent setup check; absent with --no-agents, null when the check failed),
# 1.5 `work_kind` and `group` on wave nodes
CONTRACT = "tram.graph/1.5"
DROPPED = {"superseded_by"}
STRONG = {"up", "side"}
ROLE_TAGS = {"tm/branch": "branch", "tm/leaf": "leaf"}
SIZE_TAG = "tm/size-"


@lru_cache(maxsize=None)
def task_link_fields(kind: str) -> dict[str, dict]:
    """field -> x-link spec of a task-family kind (project, wave, task), from its v1 schema."""
    text = schema.schema_root().joinpath(f"{kind}.schema.json").read_text(encoding="utf-8")
    props = json.loads(text).get("properties", {})
    return {f: p["x-link"] for f, p in props.items() if isinstance(p, dict) and "x-link" in p}


def link_specs(kind: str) -> dict[str, dict]:
    if kind in TASK_KINDS:
        return task_link_fields(kind)
    return link_fields(kind) if kind in KINDS else {}


def _iso(value) -> str | None:
    if value in (None, ""):
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _values(value) -> list:
    return value if isinstance(value, list) else [value]


class _Export:
    """The nodes and raw links of one vault index (all notes; filtering comes after)."""

    def __init__(self, idx: VaultIndex):
        self.idx = idx
        self.nodes: dict[str, dict] = {}
        self.meta: dict[str, dict] = {}
        self.by_basename: dict[str, str] = {}
        self.warnings: list[dict] = []

    def warn(self, code: str, path: str) -> None:
        self.warnings.append({"code": code, "path": path})

    def warn_key(self, code: str, key: str) -> None:
        self.warn(code, self.nodes[key]["path"] if key in self.nodes else key)

    def resolve(self, value) -> tuple[bool, str | None]:
        """(is a link, node key or None). A path-form link resolves by its last part; `x.md` also as `x`."""
        m = LINK_RE.match(value.strip()) if isinstance(value, str) else None
        if not m:
            return False, None
        raw = m.group(1).strip().rsplit("/", 1)[-1]
        for name in (raw, raw[:-3] if raw.endswith(".md") else None):
            if name and name in self.by_basename:
                return True, self.by_basename[name]
        return True, None

    def add(self, key: str, basename: str, node: dict, meta: dict) -> None:
        if key in self.nodes:
            self.warn("W_DUPLICATE_KEY", node["path"])
            return
        if basename in self.by_basename:
            self.warn("W_BASENAME_COLLISION", node["path"])
        else:
            self.by_basename[basename] = key
        self.nodes[key], self.meta[key] = node, meta


def _base(key, kind, state, realm, title, path, created, updated, archived) -> dict:
    return {"key": key, "kind": kind, "state": state, "realm": realm, "title": title, "path": path,
            "created": _iso(created), "updated": _iso(updated), "archived": archived,
            "tree_parent": None, "depth": 0, "order": 0}


def _optional(node: dict, **fields) -> None:
    node.update({k: v for k, v in fields.items() if v not in (None, "", [])})


def _tm_nodes(ex: _Export) -> None:
    for note in ex.idx.tm.values():
        m, rel = note.meta, ex.idx.rel(note.path)
        archived = m.get("state") == "archived" or "Archive" in Path(rel).parts[:-1]
        realm = m.get("realm") if isinstance(m.get("realm"), str) else None
        node = _base(note.basename, str(m.get("kind")), str(m.get("state") or ""), realm, str(m.get("title") or ""),
                     rel, m.get("created"), m.get("updated"), archived)
        if m.get("kind") == "fact":
            _optional(node, type=m.get("type"))
        if m.get("kind") in ("session", "sub"):
            _optional(node, ai=m.get("ai"), client=m.get("client"), host=m.get("host"),
                      heartbeat=_iso(m.get("heartbeat")), session_id=m.get("session_id"), ended=_iso(m.get("ended")),
                      agent_type=m.get("agent_type"), lease_until=_iso(m.get("lease_until")))
        ex.add(note.basename, note.basename, node, m)


def _task_extras(node: dict, item: TaskItem) -> None:
    tags = [t for t in item.tags if isinstance(t, str)]
    role = next((ROLE_TAGS[t] for t in tags if t in ROLE_TAGS), None)
    size = next((t[len(SIZE_TAG):].upper() for t in tags if t.startswith(SIZE_TAG)), None)
    progress = item.meta.get("progress")
    _optional(node, role=role, progress=progress if isinstance(progress, (int, float)) else None,
              priority=item.meta.get("priority"), size=size)


def _task_nodes(ex: _Export) -> None:
    for item in ex.idx.task_files:
        if item.kind == "file":
            continue
        if not item.id:
            ex.warn("W_NO_ID", item.path)
            continue
        kind = item.tm_kind or kind_of(item.meta) or item.kind
        status = item.meta.get("status")
        state = str(status) if status else ("archived" if item.archived else "active")
        node = _base(f"pm:{item.id}", kind, state, None, item.title, item.path, item.meta.get("createdAt"),
                     item.meta.get("updatedAt"), item.archived)
        if kind == "task":
            _task_extras(node, item)
        ex.add(node["key"], item.basename, node, item.meta)


def _task_holders(ex: _Export) -> None:
    """1.3: who holds each task (live nodes with its task_id; the claim that stands first), their newest
    activity (heartbeat) and the latest lease end; `reserved_until` while a handoff reservation is recorded.
    Viewers compare the times with their own clock: an export is a snapshot."""
    held: dict[str, list] = {}
    for note in ex.idx.tm.values():
        m = note.meta
        if m.get("kind") in ("session", "sub") and m.get("state") == "live" and m.get("task_id"):
            held.setdefault(f"pm:{m['task_id']}", []).append(note)
    for key, node in ex.nodes.items():
        if node["kind"] != "task":
            continue
        resv = ex.meta[key].get(cl.RESERVE_KEY)
        if isinstance(resv, dict):
            _optional(node, reserved_until=_iso(resv.get("until")))
        group = held.get(key)
        if not group:
            continue
        first = cl.winner(group)
        leases = [_iso(n.meta.get("lease_until")) for n in group]
        _optional(node, holder=first.basename, holders=sorted(n.basename for n in group) if len(group) > 1 else None,
                  holder_active=max((_iso(n.meta.get("heartbeat")) or "" for n in group), default=None),
                  lease_until=max(leases) if all(leases) else None)


def _task_realms(ex: _Export) -> None:
    """A task note's realm: the realm of the realm note or active trunk listing its top project (task core)."""
    listed: dict[str, str] = {}
    for note in ex.idx.tm.values():
        m = note.meta
        if m.get("kind") == "realm" or (m.get("kind") == "trunk" and m.get("state") == "active"):
            for x in _values(m.get("task_cores") or []):
                _, key = ex.resolve(x)
                if key and isinstance(m.get("realm"), str):
                    listed.setdefault(key, m["realm"])
    projects = {i.basename: i for i in ex.idx.task_items.values() if i.kind == "project"}
    for item in ex.idx.task_files:
        key = f"pm:{item.id}"
        if item.kind == "file" or ex.nodes.get(key, {}).get("path") != item.path:
            continue
        start = item.basename if item.kind == "project" else item.project
        top = projects.get(chain.root(projects, start)) if start else None
        ex.nodes[key]["realm"] = listed.get(f"pm:{top.id}") if top else None


def _wave_fields(ex: _Export) -> None:
    """1.5: `work_kind` and `group` of the waves. Runs on all notes, before any filter: a group's name does not
    depend on what is exported."""
    for waves in chain.core_waves(ex.idx).values():
        kinds = {w.basename: stored_kind(w.meta.get("work_kind")) for w in waves}
        groups = group_waves(list(kinds.items()))
        for w in waves:
            node = ex.nodes.get(f"pm:{w.id}")
            if node and node["path"] == w.path:
                _optional(node, work_kind=kinds[w.basename], group=groups.get(w.basename))


def _task_order(ex: _Export) -> None:
    """A task's `order`: its index in the parent task's `subtaskIds` (else its project's `taskIds`); 0 if absent."""
    for key, node in ex.nodes.items():
        if node["kind"] != "task":
            continue
        m = ex.meta[key]
        holder = ex.resolve(m.get("parentId"))[1] or ex.resolve(m.get("projectId"))[1]
        if holder is None:
            continue
        field = "subtaskIds" if ex.resolve(m.get("parentId"))[1] else "taskIds"
        listed = [ex.resolve(x)[1] for x in _values(ex.meta[holder].get(field) or [])]
        node["order"] = listed.index(key) if key in listed else 0


def raw_links(ex: _Export) -> list[tuple[str, str | None, str, str]]:
    """(source, target key or None if unresolved, field, direction) of every link field of every node."""
    out = []
    for key, node in ex.nodes.items():
        for field, spec in link_specs(node["kind"]).items():
            if field in DROPPED:
                continue
            for value in _values(ex.meta[key].get(field)):
                is_link, target = ex.resolve(value)
                if is_link:
                    out.append((key, target, field, spec.get("direction", "down")))
    return out


def dedupe(links: list[tuple[str, str | None, str, str]], keep: set[str]) -> list[dict]:
    """Edges between kept nodes, one per relation: up/side first, then down links no up/side edge covers."""
    live = [x for x in links if x[1] is not None and x[0] in keep and x[1] in keep and x[0] != x[1]]
    strong = {frozenset((s, t)) for s, t, _, d in live if d in STRONG}
    seen, out = set(), []
    for s, t, f, d in sorted(live, key=lambda x: (x[3] not in STRONG, x[0], x[2], x[1])):
        if (s, t, f) in seen or (d not in STRONG and frozenset((s, t)) in strong):
            continue
        seen.add((s, t, f))
        out.append({"source": s, "target": t, "type": f, "tree": False})
    return out


def _index_warnings(ex: _Export) -> None:
    for _basename, path in ex.idx.tm_dupes:
        ex.warn("W_DUPLICATE_BASENAME", path)
    for path, _msg in ex.idx.parse_errors:
        ex.warn("W_PARSE_ERROR", path)
    for path, _original in ex.idx.conflicts:
        ex.warn("W_SYNC_CONFLICT", path)
    vf = vaultmeta.finding(ex.idx.root)
    if vf and vf[0] == "E_CONTRACT_VERSION":
        ex.warn("W_VAULT_NEWER", vaultmeta.RECORD.as_posix())   # read-only export keeps working (design §6.9)


def _producer(root: Path, agents: bool = True) -> dict:
    """Who made the document (an additive /1 field; required in the reserved tram.graph/2). `host` (1.1) is
    the machine the vault is read on, not TASKMEM_HOST: tm-route sets that to the agent's machine."""
    from ... import agent_check
    v = vaultmeta.versions(root)
    out = {"taskmem": v["taskmem"], "contract": v["contract"], "vault_version": v["vault_recorded"],
           "host": socket.gethostname(), "tool_lease_hook": _tool_lease_hook(), "os": agent_check.os_name()}
    if agents:
        out["agents"] = _agents(root)
    return out


def _agents(root: Path) -> list[dict] | None:
    """1.4: the per-agent setup check in its public form; None when it failed (the export never fails for it)."""
    from ... import agent_check
    try:
        return agent_check.public(agent_check.check_agents(root))
    except Exception:  # noqa: BLE001
        return None


def _tool_lease_hook() -> bool | None:
    """Optional in 1.3: is TaskMem's PreToolUse (tool-lease) hook in this host's Claude Code user settings?
    Read-only; None when the file cannot be read. Absent from older producers: TRAM shows "unknown"."""
    from ... import hookinstall
    return hookinstall.status(hookinstall.default_settings())["tool_lease"]


def _kept(ex: _Export, realms: list[str] | None, archived: bool) -> set[str]:
    want = set(realms) if realms is not None else None
    return {k for k, n in ex.nodes.items()
            if (archived or not n["archived"]) and (want is None or n["realm"] in want)}


def _health(ex: _Export, realms: list[str] | None) -> dict:
    """Puts each flagged fact's problems on its node (`health`, 1.2); returns the counts for `stats.health`."""
    found, stats = memory_health.check(ex.idx, realms)
    for key, problems in found.items():
        if key in ex.nodes:
            ex.nodes[key]["health"] = problems
    return stats


def export_graph(root: Path, realms: list[str] | None = None, archived: bool = False, health: bool = True,
                 agents: bool = True) -> dict:
    """The tram.graph/1.x document of a vault. `realms` keeps only those realms' nodes (None: every realm);
    `archived` also exports archived notes; `health` (1.2) runs the memory health check on active facts;
    `agents` (1.4) adds this host's agent setup check as `producer.agents`."""
    t0 = time.monotonic()
    root = Path(root)
    if not root.is_dir():
        raise TmError("E_NOT_FOUND", f"vault {root} is not a folder")
    ex = _Export(load(root, other_notes=health))   # other notes: wikilinks to them are not dead
    _tm_nodes(ex)
    _task_nodes(ex)
    _task_holders(ex)
    _task_realms(ex)
    _task_order(ex)
    _wave_fields(ex)
    _index_warnings(ex)
    health_stats = _health(ex, realms) if health else None
    keep = _kept(ex, realms, archived)
    links = raw_links(ex)
    edges = dedupe(links, keep)
    nodes = build_tree({k: ex.nodes[k] for k in keep}, edges, ex.warn_key)
    stats = {"nodes": len(nodes), "edges": len(edges),
             "unresolved": sum(1 for s, t, _, _ in links if t is None and s in keep),
             "ms": round((time.monotonic() - t0) * 1000)}
    if health_stats is not None:
        stats["health"] = health_stats
    return {
        "contract": CONTRACT,
        "producer": _producer(root, agents),
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scope": {"realms": sorted(set(realms)) if realms is not None else None, "archived": archived},
        "realms": sorted({n["realm"] for n in nodes if n["realm"]}),
        "nodes": nodes,
        "edges": edges,
        "stats": stats,
        "warnings": ex.warnings,
    }
