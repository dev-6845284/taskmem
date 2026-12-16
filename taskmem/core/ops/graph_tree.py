"""The hierarchy forest of `tm export graph` (contract tram.graph/1.x, section Tree). Pure.

Each exported node gets at most one `tree_parent`, picked from its links in a fixed order of preference
(`CANDIDATES`); a project with no `parent` hangs off the note whose `task_cores` lists it. A candidate that is
not exported is skipped, and a node without an exported candidate is a root. The edge joining a node to its
tree parent is flagged `tree`. Nodes come out in depth-first order, siblings by `order`, kind rank, title.
"""
from __future__ import annotations

KIND_RANK = ("realm", "core", "trunk", "branch", "fact", "summary", "tsummary", "session", "sub",
             "project", "wave", "task")
# kind -> link fields that may give the tree parent, most preferred first (the source holds the link)
CANDIDATES = {
    "core": ("up",), "trunk": ("up",), "branch": ("up",), "fact": ("up",), "summary": ("up",),
    "tsummary": ("up",), "session": ("task", "up"), "sub": ("parent", "up"),
    "project": ("parent",), "wave": ("parent",), "task": ("parentId", "projectId"),
}
LISTED_BY = "task_cores"   # a down link: the listed core's parent is the source of the link


def _links_by_source(edges: list[dict]) -> dict[str, dict[str, list[str]]]:
    out: dict[str, dict[str, list[str]]] = {}
    for e in edges:
        out.setdefault(e["source"], {}).setdefault(e["type"], []).append(e["target"])
    return out


def _listers(edges: list[dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for e in edges:
        if e["type"] == LISTED_BY:
            out.setdefault(e["target"], []).append(e["source"])
    return {k: sorted(v) for k, v in out.items()}


def _pick(node: dict, by_source: dict, listers: dict) -> tuple[str | None, tuple | None]:
    """(parent key, (source, target, type) of the joining edge) or (None, None)."""
    links = by_source.get(node["key"], {})
    for field in CANDIDATES.get(node["kind"], ()):
        for target in links.get(field, []):
            if target != node["key"]:
                return target, (node["key"], target, field)
    if node["kind"] == "project":
        for lister in listers.get(node["key"], []):
            if lister != node["key"]:
                return lister, (lister, node["key"], LISTED_BY)
    return None, None


def _break_cycles(parent: dict[str, str | None], warn) -> None:
    """Make a node a root where following tree parents would loop (a broken vault); warns with its key."""
    done: set[str] = set()
    for start in parent:
        path, seen, cur = [], set(), start
        while cur is not None and cur not in done and cur not in seen:
            seen.add(cur)
            path.append(cur)
            cur = parent.get(cur)
        if cur is not None and cur in seen:
            parent[cur] = None
            warn("W_TREE_CYCLE", cur)
        done.update(path)


def _depths(parent: dict[str, str | None]) -> dict[str, int]:
    depth: dict[str, int] = {}
    for start in parent:
        chain, cur = [], start
        while cur is not None and cur not in depth:
            chain.append(cur)
            cur = parent[cur]
        base = depth[cur] + 1 if cur is not None else 0
        for i, key in enumerate(reversed(chain)):
            depth[key] = base + i
    return depth


def _rank(kind: str) -> int:
    return KIND_RANK.index(kind) if kind in KIND_RANK else len(KIND_RANK)


def _dfs_order(nodes: dict[str, dict]) -> list[dict]:
    kids: dict[str | None, list[dict]] = {}
    for n in nodes.values():
        kids.setdefault(n["tree_parent"], []).append(n)
    for group in kids.values():
        group.sort(key=lambda n: (n["order"], _rank(n["kind"]), n["title"], n["key"]))
    out, stack = [], list(reversed(kids.get(None, [])))
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(reversed(kids.get(n["key"], [])))
    return out


def build_tree(nodes: dict[str, dict], edges: list[dict], warn) -> list[dict]:
    """Set tree_parent/depth on `nodes` and the `tree` flag on `edges`; returns the nodes in tree order.
    Every edge must join two exported nodes; `warn(code, key)` records a warning about a node."""
    by_source, listers = _links_by_source(edges), _listers(edges)
    parent: dict[str, str | None] = {}
    joining: dict[str, tuple] = {}
    for key, node in nodes.items():
        parent[key], edge = _pick(node, by_source, listers)
        if edge:
            joining[key] = edge
    _break_cycles(parent, warn)
    tree_edges = {joining[k] for k, p in parent.items() if p is not None}
    for e in edges:
        e["tree"] = (e["source"], e["target"], e["type"]) in tree_edges
        tree_edges.discard((e["source"], e["target"], e["type"]))   # at most one edge per relation
    depth = _depths(parent)
    for key, node in nodes.items():
        node["tree_parent"], node["depth"] = parent[key], depth[key]
    return _dfs_order(nodes)
