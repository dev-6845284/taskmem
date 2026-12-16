"""task_recall (Design.md §5 "Retrieval order"): summary-first search over a realm's task side.

Order: active tsummaries (with their matching bullets), then the realm's non-archived dotpm tasks
(open before finished), then — with expand — archived tasks (and archived tsummaries). An archived
task names the tsummary that covers it.
"""
from __future__ import annotations

from .. import links
from ..errors import TmError
from ..store import Store
from ..summaries import matching_bullets
from .chain import NUMBER_RE
from .memory import tokens
from .realm import core_listings, find_realm
from .task_records import basename, field, is_finished, sections
from .wave import iter_tsummaries


def _realm_projects(store: Store, client, realm: str, include_archived: bool) -> list[dict]:
    """The realm's task cores and every sub-project under them."""
    p = find_realm(store, realm)
    if p is None:
        raise TmError("E_NOT_FOUND", f"realm {realm!r} has no realm note")
    cores = {c for _, c, _ in core_listings(store, realm)}
    projects = client.list_projects(include_archived=True) or []
    by_parent: dict = {}
    for pr in projects:
        by_parent.setdefault(pr.get("parentId"), []).append(pr)
    out, stack = [], [pr for pr in projects if not pr.get("parentId") and basename(pr) in cores]
    while stack:
        pr = stack.pop()
        if include_archived or not pr.get("archived"):
            out.append(pr)
        stack.extend(by_parent.get(pr["id"], []))
    return out


def _wave_n(title: str | None) -> int:
    """The wave number of a project or wave title (0 for a core or a non-wave project)."""
    m = NUMBER_RE.match(title or "")
    return int(m.group("n")) if m else 0


def _score(want: set[str], title: str, text: str) -> int:
    tt = tokens(title)
    return 3 * len(want & tt) + len(want & (tokens(text) - tt))


def _tsummary_hits(store: Store, realm: str, want: set[str], expand: bool) -> tuple[list[dict], dict[str, str]]:
    hits, covered_by = [], {}
    for n in iter_tsummaries(store, realm, include_archive=expand):
        for c in n.meta.get("covers_ids") or []:
            covered_by[c] = n.basename
        prose = links.INLINE_LINK_RE.sub(" ", n.body)
        score = _score(want, " ".join([n.meta.get("title") or "", *(n.meta.get("aliases") or [])]), prose)
        if score > 0:
            hits.append({"node": n.basename, "kind": "tsummary", "state": n.meta.get("state"),
                         "title": n.meta.get("title"), "wave": links.target(n.meta.get("wave")),
                         "wave_n": _wave_n(links.target(n.meta.get("wave"))),
                         "score": score, "covers": len(n.meta.get("covers") or []),
                         "bullets": matching_bullets(n.body, want, tokens)})
    return hits, covered_by


def _task_hit(client, t: dict, pr: dict, score: int, archived: bool, cache: dict) -> dict:
    desc = t.get("description") or ""
    summ = sections(desc, "Summary")
    return {"task": basename(t), "kind": "task", "id": t["id"], "title": t.get("title"),
            "status": t.get("status"), "finished": is_finished(client, t, cache),
            "archived": archived, "project": pr.get("title"), "wave_n": _wave_n(pr.get("title")), "score": score,
            "_created": t.get("createdAt") or "",
            "first_line": (field(desc, "Deliverable") or (summ[-1].splitlines()[0] if summ else ""))[:200]}


def task_recall(store: Store, client, realm: str, query: str, expand: bool = False, k: int = 10) -> list[dict]:
    """Summary-first recall over a realm's task side: tsummaries, then tasks (archived only with expand)."""
    want = tokens(query)
    if not want:
        return []
    hits, covered_by = _tsummary_hits(store, realm, want, expand)
    cache: dict = {}
    for pr in _realm_projects(store, client, realm, include_archived=expand):
        for t in client.list_tasks(pr["id"], include_archived=expand) or []:
            archived = bool(t.get("archived") or pr.get("archived"))
            score = _score(want, t.get("title") or "", t.get("description") or "")
            if score <= 0 or (archived and not expand):
                continue
            hit = _task_hit(client, t, pr, score, archived, cache)
            if t["id"] in covered_by:
                hit["tsummary"] = covered_by[t["id"]]
            hits.append(hit)
    # tsummaries, open tasks, finished tasks, then archived (expand only); on equal scores the newer wave,
    # then the newer task first (the sort is stable: newest-created order first, then the main key)
    hits.sort(key=lambda h: h.get("node") or h.get("task"))
    hits.sort(key=lambda h: h.get("_created", ""), reverse=True)
    hits.sort(key=lambda h: (h.get("archived", False) or h.get("state") == "archived",
                             h["kind"] != "tsummary", h.get("finished", False), -h["score"], -h["wave_n"]))
    for h in hits:
        h.pop("_created", None)
    return hits[:k]
