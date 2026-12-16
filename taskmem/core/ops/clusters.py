"""Cluster tags (B20): mark which subject a node belongs to, and use the marks to fix the topology.

A cluster tag is an Obsidian tag `tm/c/<slug>` (e.g. `tm/c/explainer-animations`). It goes on
  - memory trunks, branches and facts (frontmatter `tags`), and
  - dotpm tasks (their `tags` list; tagging a wave tags its top-level tasks).
dotpm projects take no tags: a task core takes the cluster of the memory trunk that lists it (B19), a wave
the cluster most of its tasks carry. Everything else inherits from its parent, so tagging a trunk tags
its whole subtree and only exceptions need their own tag.

cluster_topology(realm) reads the realm as one tree — realm → memory core → trunks → branches → facts, and
realm/trunk → task cores → waves → tasks — labels every node, and reports:
  split_cluster   one cluster hangs from more than one parent: its nodes should branch from one parent
                  (the cluster's trunk); each stray group comes with the tool that moves it
  mixed_node      a node whose children fall into ≥ 2 clusters: split it (the children of the minority
                  clusters move out)
  untagged_trunk  a trunk with no cluster: tag it so its subtree is labelled
cluster_suggest(realm) proposes tags for unlabelled trunks (their title) and for waves, from cluster_match
(B21: English and Lithuanian keyword sets per trunk); it writes nothing.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from ..errors import TmError
from ..ids import slugify
from ..store import Store
from .chain import api_waves
from .memory import find_memory, iter_memory
from .realm import core_listings, find_realm
from .task_records import basename

PREFIX = "tm/c/"
CLUSTER_RE = re.compile(r"^tm/c/[a-z0-9][a-z0-9-]{0,31}$")
TAGGABLE = ("trunk", "branch", "fact")
MAJORITY = 0.6        # a wave takes a cluster when ≥ 60 % of its labelled tasks carry it
MIN_GROUP = 2         # mixed_node: each cluster needs ≥ 2 children


def norm(cluster: str) -> str:
    raw = str(cluster or "").strip().lstrip("#")
    if not raw.strip("/ "):
        raise TmError("E_SCHEMA", "cluster name is empty")
    tag = raw if raw.startswith(PREFIX) else PREFIX + slugify(raw)[:32].rstrip("-")
    if not CLUSTER_RE.match(tag):
        raise TmError("E_SCHEMA", f"cluster {cluster!r} is not a tag of the form tm/c/<slug>")
    return tag


def own_cluster(tags) -> str | None:
    return next((t for t in (tags or []) if isinstance(t, str) and CLUSTER_RE.match(t)), None)


# ---- tagging ---------------------------------------------------------------------------------------------
def _retag(tags, tag: str, remove: bool) -> list[str]:
    rest = [t for t in (tags or []) if not (isinstance(t, str) and t.startswith(PREFIX))]
    return rest if remove else rest + [tag]           # one cluster per node: a new tag replaces the old


def _tag_memory(store: Store, note, tag: str, remove: bool) -> dict:
    with store.lock():
        n = store.read(note.path)
        tags = _retag(n.meta.get("tags"), tag, remove)
        meta = {k: v for k, v in n.meta.items() if k != "tags"} | ({"tags": tags} if tags else {})
        store.write(note.path, meta, n.body, expected_rev=n.meta.get("rev"))
    return {"target": note.basename, "kind": note.meta.get("kind"), "tags": tags}


def _tag_task(client, task: dict, tag: str, remove: bool) -> dict:
    old = [t for t in task.get("tags") or [] if t.startswith(PREFIX) and (remove or t != tag)]
    res = client.merge_list(task["id"], "tags", add=() if remove else [tag], remove=old)
    return {"target": task["id"], "kind": "task", "title": task.get("title"), "tags": res.get("tags")}


def _dotpm_target(client, target: str) -> tuple[dict | None, dict | None]:
    for get, slot in ((client.get_task, 0), (client.get_project, 1)):
        try:
            rec = get(target)
        except TmError:
            continue
        return (rec, None) if slot == 0 else (None, rec)
    return None, None


def cluster_tag(store: Store, client, target: str, cluster: str, remove: bool = False) -> dict:
    """Put cluster `cluster` on a memory trunk/branch/fact, a dotpm task, or every top-level task of a
    wave (remove=True takes it off). A node carries one cluster: the new tag replaces an old one."""
    tag = norm(cluster)
    try:
        return _tag_memory(store, find_memory(store, target, kinds=TAGGABLE), tag, remove)
    except TmError as e:
        if e.code != "E_NOT_FOUND":
            raise
    task, project = _dotpm_target(client, target)
    if task:
        return _tag_task(client, task, tag, remove)
    if not project:
        raise TmError("E_NOT_FOUND", f"no memory node, dotpm task or wave {target!r}")
    if not project.get("parentId"):
        raise TmError("E_SCHEMA", f"{project['title']!r} is a task core: it takes the cluster of the memory "
                                  "trunk that lists it (task_core_place), or tag its waves")
    tops = [t for t in client.list_tasks(project["id"]) or [] if not t.get("parentId")]
    return {"target": project["id"], "kind": "wave", "title": project["title"],
            "tasks": [_tag_task(client, t, tag, remove)["target"] for t in tops]}


# ---- the realm tree --------------------------------------------------------------------------------------
@dataclass
class Node:
    key: str
    kind: str
    title: str
    parent: str | None
    own: str | None = None
    ref: str | None = None                 # the id a fixing tool takes
    kids: list[str] = field(default_factory=list)
    label: str | None = None


def _memory_nodes(store: Store, realm: str, realm_bn: str) -> list[Node]:
    out = [Node(realm_bn, "realm", realm, None)]
    for n in iter_memory(store, realm, include_archive=False):
        m = n.meta
        if m.get("state") == "active" and m.get("kind") in ("core", "trunk", "branch", "fact"):
            up = m.get("up")
            out.append(Node(n.basename, m["kind"], m.get("title") or n.basename,
                            up[2:-2].split("|")[0] if up else realm_bn, own_cluster(m.get("tags")),
                            ref=n.basename))
    return out


def _task_nodes(store: Store, client, realm: str) -> list[Node]:
    listed = {c: p.stem for _, c, p in core_listings(store, realm)}
    projects = client.list_projects(include_archived=False) or []
    out = []
    for core in (p for p in projects if not p.get("parentId") and basename(p) in listed):
        out.append(Node(basename(core), "task_core", core["title"], listed[basename(core)], ref=core["id"]))
        for _, _, w in api_waves(projects, core["id"]):
            out.append(Node(basename(w), "wave", w["title"], basename(core), ref=w["id"]))
            for t in client.list_tasks(w["id"]) or []:
                parent = f"task:{t['parentId']}" if t.get("parentId") else basename(w)
                out.append(Node(f"task:{t['id']}", "task", t.get("title") or t["id"], parent,
                                own_cluster(t.get("tags")), ref=t["id"]))
    return out


def realm_tree(store: Store, client, realm: str) -> dict[str, Node]:
    p = find_realm(store, realm)
    if p is None:
        raise TmError("E_NOT_FOUND", f"realm {realm!r} has no realm note")
    nodes = {n.key: n for n in _memory_nodes(store, realm, p.stem) + _task_nodes(store, client, realm)}
    for n in nodes.values():
        if n.parent in nodes:
            nodes[n.parent].kids.append(n.key)
        elif n.kind != "realm":
            n.parent = p.stem
            nodes[p.stem].kids.append(n.key)
    _label(nodes, p.stem)
    return nodes


def _down(nodes: dict[str, Node], key: str, memo: dict) -> str | None:
    """A node's cluster from below: its own tag, else (waves) the majority of its tasks. A task core takes
    no majority: listed by a trunk it inherits the trunk's cluster; listed by the realm it has none, so a
    core holding two subjects shows up as mixed instead of hiding the minority."""
    if key in memo:
        return memo[key]
    n = nodes[key]
    memo[key] = n.own
    if n.own is None and n.kind == "wave":
        votes = Counter(c for c in (_down(nodes, k, memo) for k in n.kids) if c)
        if votes:
            top, k = votes.most_common(1)[0]
            memo[key] = top if k >= MAJORITY * sum(votes.values()) else None
    return memo[key]


def _label(nodes: dict[str, Node], root: str) -> None:
    memo: dict = {}
    stack = [(root, None)]
    while stack:
        key, inherited = stack.pop()
        n = nodes[key]
        n.label = _down(nodes, key, memo) or inherited
        stack.extend((k, n.label) for k in n.kids)


# ---- advisor ---------------------------------------------------------------------------------------------
def _move_action(n: Node, main: Node, nodes: dict[str, Node]) -> str:
    cores = [k for k in main.kids if nodes[k].kind == "task_core"]
    if n.kind == "task_core":
        return f"task_core_place({n.ref!r}, trunk={main.ref!r})"
    if n.kind == "wave":
        if cores:
            return f"wave_move({n.ref!r}, core_id={nodes[cores[0]].ref!r}) (moves the later waves too)"
        return (f"project_create a task core for the cluster, task_core_place(it, trunk={main.ref!r}), "
                f"then wave_move({n.ref!r}, core_id=…)")
    if n.kind == "task":
        return f"task_move({n.ref!r}, project_id=<a wave under {main.title!r}>)"
    if n.kind == "fact":
        return f"memory_move({n.ref!r}, branch=<a branch under {main.title!r}>)"
    return f"memory_move its facts to branches under {main.title!r}, then branch_archive({n.ref!r})"


def _splits(nodes: dict[str, Node]) -> list[dict]:
    roots: dict[str, dict[str, list[Node]]] = {}
    for n in nodes.values():
        p = nodes.get(n.parent or "")
        if n.label and p is not None and p.label != n.label and n.kind != "core":
            roots.setdefault(n.label, {}).setdefault(p.key, []).append(n)
    out = []
    for cluster, groups in sorted(roots.items()):
        if len(groups) < 2:
            continue
        rank = sorted(groups.values(), key=lambda g: (not any(x.kind == "trunk" for x in g), -len(g)))
        main = next((x for x in rank[0] if x.kind == "trunk"), rank[0][0])
        for g in rank[1:]:
            for n in g:
                out.append({"issue": "split_cluster", "cluster": cluster, "target": n.ref, "kind": n.kind,
                            "title": n.title, "detail": f"hangs from {nodes[n.parent].title!r}; the cluster's "
                            f"main node is {main.title!r}", "action": _move_action(n, main, nodes)})
    return out


def _mixed(nodes: dict[str, Node]) -> list[dict]:
    out = []
    for n in nodes.values():
        if n.kind in ("realm", "core") or len(n.kids) < 2 * MIN_GROUP:
            continue
        votes = Counter(nodes[k].label for k in n.kids if nodes[k].label)
        big = [c for c, k in votes.items() if k >= MIN_GROUP]
        if len(big) >= 2:
            out.append({"issue": "mixed_node", "target": n.ref, "kind": n.kind, "title": n.title,
                        "detail": ", ".join(f"{c} ×{votes[c]}" for c in big),
                        "action": "move the children of the minority cluster(s) under their cluster's node "
                                  "(see split_cluster)"})
    return out


def cluster_topology(store: Store, client, realm: str) -> list[dict]:
    """Cluster findings for one realm (read-only): split_cluster, mixed_node, untagged_trunk."""
    nodes = realm_tree(store, client, realm)
    untagged = [{"issue": "untagged_trunk", "target": n.ref, "kind": "trunk", "title": n.title,
                 "detail": "no cluster tag", "action": f"cluster_tag({n.ref!r}, {slugify(n.title)!r})"}
                for n in nodes.values() if n.kind == "trunk" and not n.label]
    return _splits(nodes) + _mixed(nodes) + untagged


def cluster_suggest(store: Store, client, realm: str) -> list[dict]:
    """Proposed cluster tags (writes nothing): untagged trunks by title, waves by cluster_match (the LT/EN
    keyword sets of the tagged trunks): untagged waves one trunk fits, and tagged waves another fits better."""
    from .cluster_match import cluster_match

    nodes = realm_tree(store, client, realm)
    out = [{"target": n.ref, "kind": "trunk", "title": n.title, "cluster": norm(n.title), "why": "trunk title"}
           for n in nodes.values() if n.kind == "trunk" and not n.label]
    for m in cluster_match(store, client, realm, nodes=nodes):
        if m["advice"] in ("tag", "retag"):
            b = m["best"]
            out.append({"target": m["wave_id"], "kind": "wave", "title": m["wave"], "cluster": m["cluster"],
                        "advice": m["advice"], "why": f"coverage {b['coverage']} with trunk {b['trunk']} "
                        f"(lt {', '.join(b['lt_hits']) or '-'}; en {', '.join(b['en_hits']) or '-'})"})
    return out
