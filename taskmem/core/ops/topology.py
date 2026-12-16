"""B11: memory topology — a read-only report of tree-shape problems, and the two ops that fix them.

memory_topology(realm) lists findings, each with the action that resolves it:
  oversize_branch  a branch above the fact soft cap      → split: branch_create a sibling, memory_move facts
  crowded_trunk    a trunk above the branch soft cap     → a sub-trunk, or merge small branches
  empty_node       a branch/trunk with no active children, ≥ EMPTY_DAYS old → branch_archive
  tiny_branch      a branch with ≤ 1 active fact, ≥ TINY_DAYS old          → memory_move it, then branch_archive
  misrouted_fact   another branch's title/keywords clearly fit the fact's title better → memory_move
Every finding has a `key`; memory_topology(dismiss=[key, …]) records reviewed findings so they are not
offered again until the target note changes (topology_dismiss).
Old facts are not listed here: summarize.archive_plan owns age (its old-branch trigger).

memory_move re-parents one fact within its realm. branch_archive moves an empty branch or trunk to
Memory/Archive/; a branch's active summaries move up to its trunk first, so nothing active is orphaned.
"""
from __future__ import annotations

from datetime import datetime

from .. import journal, links, notes
from ..clock import local_days_ago, utc_now
from ..errors import TmError
from ..invariants import CAPS
from ..notes import Note
from ..store import Store
from ..vault import TM_DIR
from .memory import cap_check, find_memory, iter_memory, refresh_active_leaves, summary, tokens
from .topology_dismiss import dismiss as record_dismissed
from .topology_dismiss import dismissed, finding_key

EMPTY_DAYS = 7
TINY_DAYS = 30
MISROUTE_MARGIN = 3  # best other branch must beat the own branch by ≥ 3 points and by 2×
MISROUTE_TITLE_MARGIN = 2  # …and by ≥ 2 fact-title words on its title/keywords; the own title shares none
MAX_FINDINGS = 25


def _date(v) -> str:
    return str(v or "")[:10]


def _kids(nodes: list[Note]) -> dict[str, list[Note]]:
    out: dict[str, list[Note]] = {}
    for n in nodes:
        if n.meta.get("state") == "active":
            out.setdefault(links.target(n.meta.get("up")) or "", []).append(n)
    return out


def _finding(issue: str, n: Note, detail: str, action: str, **extra) -> dict:
    return {"issue": issue, "target": n.basename, "kind": n.meta.get("kind"), "title": n.meta.get("title"),
            "detail": detail, "action": action, **extra, "key": finding_key(issue, n, extra.get("to"))}


def _shape(n: Note, kids: list[Note], empty_cut: str, tiny_cut: str) -> list[dict]:
    kind = n.meta.get("kind")
    facts = [k for k in kids if k.meta.get("kind") == "fact"]
    subs = [k for k in kids if k.meta.get("kind") in ("branch", "trunk")]
    created = _date(n.meta.get("created"))
    out = []
    soft = CAPS[("branch", "fact")][0] if kind == "branch" else CAPS[("trunk", "branch")][0]
    if kind == "branch" and len(facts) > soft:
        out.append(_finding("oversize_branch", n, f"{len(facts)} active facts > soft cap {soft}",
                            "branch_create a sibling branch for one sub-topic, then memory_move its facts"))
    if kind == "trunk" and len([s for s in subs if s.meta.get("kind") == "branch"]) > soft:
        out.append(_finding("crowded_trunk", n, f"more than {soft} active branches",
                            "branch_create(kind='trunk') a sub-trunk, or merge tiny branches"))
    if not kids and created <= empty_cut:
        out.append(_finding("empty_node", n, f"no active children since {created}", "branch_archive"))
    elif kind == "branch" and len(facts) == 1 and len(kids) == 1 and created <= tiny_cut:
        out.append(_finding("tiny_branch", n, f"1 active fact, created {created}",
                            "memory_move the fact to a fitting sibling branch, then branch_archive",
                            facts=[facts[0].basename]))
    return out


def _branch_tokens(nodes: list[Note]) -> dict[str, tuple[set, set, set]]:
    """branch → (keyword tokens, title/purpose/trunk tokens, own title tokens)."""
    by_bn = {n.basename: n for n in nodes}
    out = {}
    for n in nodes:
        if n.meta.get("kind") != "branch" or n.meta.get("state") != "active":
            continue
        kw = tokens(" ".join(n.meta.get("keywords") or []))
        title = tokens(str(n.meta.get("title") or ""))
        other = title | tokens(str(n.meta.get("purpose") or ""))
        trunk = by_bn.get(links.target(n.meta.get("up")) or "")
        if trunk is not None:
            other |= tokens(f"{trunk.meta.get('title')} {' '.join(trunk.meta.get('keywords') or [])}")
        out[n.basename] = (kw, other, title)
    return out


def _misrouted(fact: Note, btoks: dict[str, tuple[set, set, set]]) -> dict | None:
    """A fact is misrouted only when another branch wins on both counts:
    - score (title + first body line vs keywords ×2, title/purpose/trunk ×1): ≥ MISROUTE_MARGIN ahead and 2×;
    - fact-title words on the branch's own title and keywords: ≥ MISROUTE_TITLE_MARGIN ahead, while the
      current branch's title shares no word with the fact's title.
    Body words alone, or a match through the trunk or purpose, never move a fact (usage note: 7 of 7
    such findings were rejected on review)."""
    title = tokens(str(fact.meta.get("title") or ""))
    lead = next((ln for ln in fact.body.splitlines() if ln.strip()), "")
    want = title | tokens(lead)  # title + first line: long bodies drift to keyword-rich branches
    scores = {bn: 2 * len(want & kw) + len(want & (other - kw)) for bn, (kw, other, _) in btoks.items()}
    hits = {bn: len(title & (kw | t)) for bn, (kw, _, t) in btoks.items()}
    own = links.target(fact.meta.get("up"))
    own_score, own_hits = scores.get(own, 0), hits.get(own, 0)
    if own in btoks and title & btoks[own][2]:
        return None
    fits = [bn for bn in scores if bn != own and scores[bn] >= own_score + MISROUTE_MARGIN
            and scores[bn] >= 2 * max(own_score, 1) and hits[bn] >= own_hits + MISROUTE_TITLE_MARGIN]
    best = max(fits, key=lambda bn: (hits[bn], scores[bn], bn), default=None)
    if best:
        return _finding("misrouted_fact", fact, f"in {own} (score {own_score}, title hits {own_hits}); "
                        f"{best} scores {scores[best]}, title hits {hits[best]}",
                        f"memory_move to {best} if its title fits the fact", to=best)
    return None


def memory_topology(store: Store, realm: str, now: datetime | None = None, misroute: bool = True,
                    dismiss: list[str] | None = None) -> list[dict]:
    """Tree-shape findings for one realm, most structural first, at most MAX_FINDINGS. Read-only except
    `dismiss`: those finding keys are recorded as reviewed, and every recorded key is left out."""
    now = utc_now(now)
    gone = record_dismissed(store, realm, list(dismiss)) if dismiss else dismissed(store, realm)
    empty_cut, tiny_cut = local_days_ago(now, EMPTY_DAYS), local_days_ago(now, TINY_DAYS)
    nodes = list(iter_memory(store, realm, include_archive=False))
    kids = _kids(nodes)
    out = []
    for n in nodes:
        if n.meta.get("state") == "active" and n.meta.get("kind") in ("branch", "trunk"):
            out += _shape(n, kids.get(n.basename, []), empty_cut, tiny_cut)
    if misroute:
        btoks = _branch_tokens(nodes)
        for n in nodes:
            if n.meta.get("kind") == "fact" and n.meta.get("state") == "active":
                f = _misrouted(n, btoks)
                if f:
                    out.append(f)
    return [f for f in out if f["key"] not in gone][:MAX_FINDINGS]


def memory_move(store: Store, ref: str, branch: str) -> dict:
    """Move an active or superseded fact to another active branch of the same realm."""
    with store.lock():
        fact = find_memory(store, ref, kinds=("fact",))
        if fact.meta.get("state") not in ("active", "superseded"):
            raise TmError("E_STATE", f"{fact.basename} is {fact.meta.get('state')}; restore it first")
        dest = find_memory(store, branch, kinds=("branch",))
        if dest.meta.get("realm") != fact.meta.get("realm"):
            raise TmError("E_INVARIANT", "a fact moves only within its realm (realms are isolated)")
        if dest.meta.get("state") != "active":
            raise TmError("E_STATE", f"branch {dest.basename} is {dest.meta.get('state')}")
        old = links.target(fact.meta.get("up"))
        if old == dest.basename:
            return summary(fact, store, moved=False)
        warnings = cap_check(store, dest, "fact")
        moved = store.write(fact.path, {**fact.meta, "up": links.render(dest.basename)}, fact.body,
                            expected_rev=fact.meta["rev"])
        refresh_active_leaves(store, notes.read(dest.path))
        try:
            refresh_active_leaves(store, find_memory(store, old, kinds=("branch",)))
        except TmError:
            pass
        return summary(moved, store, moved=True, origin=old, warnings=warnings)


def _archive_steps(store: Store, node: Note, kids: list[Note]) -> list[dict]:
    """Journal steps: active summaries of a branch go up to its trunk; then the node goes to Archive/."""
    steps = []
    trunk = node.meta.get("up")
    for k in kids:
        steps.append({"op": "update", "path": k.path.relative_to(store.vault).as_posix(),
                      "expected_rev": k.meta["rev"], "meta": {**k.meta, "up": trunk}, "body": k.body})
    mem_dir = f"{TM_DIR}/{node.meta['realm']}/Memory"
    meta = {**node.meta, "state": "archived"}
    if node.meta.get("kind") == "branch":
        meta["active_leaves"] = 0
    steps.append({"op": "move_write", "src": node.path.relative_to(store.vault).as_posix(),
                  "dst": f"{mem_dir}/Archive/{node.path.name}", "expected_rev": node.meta["rev"],
                  "meta": meta, "body": node.body})
    return steps


def branch_archive(store: Store, ref: str) -> dict:
    """Archive an empty branch or trunk. E_STATE while it still has active facts, branches or trunks."""
    with store.lock():
        node = find_memory(store, ref, kinds=("branch", "trunk"))
        if node.meta.get("state") != "active":
            raise TmError("E_STATE", f"{node.basename} is {node.meta.get('state')}")
        kids = [n for n in iter_memory(store, node.meta["realm"], include_archive=False)
                if links.target(n.meta.get("up")) == node.basename
                and n.meta.get("state") in ("active", "superseded")]
        blocking = [k.basename for k in kids if k.meta.get("kind") != "summary"]
        if blocking:
            raise TmError("E_STATE", f"{node.basename} still has {len(blocking)} active children: move or "
                                     "summarise them first", children=blocking[:10])
        summaries = [k for k in kids if k.meta.get("kind") == "summary"]
        if summaries and node.meta.get("kind") == "trunk":
            raise TmError("E_STATE", f"{node.basename} holds {len(summaries)} active summaries: roll them up "
                                     "(memory_summarize on the trunk) or archive them first")
        steps = _archive_steps(store, node, summaries)
        journal.run(store, "branch_archive", steps)
        archived = notes.read(store.vault / steps[-1]["dst"])
        return summary(archived, store, archived=True, summaries_moved=[s.basename for s in summaries])


def memory_delink(store: Store, realm: str, apply: bool = False) -> dict:
    """Rewrite [[fact-…]]/[[sum-…]] wikilinks in the realm's fact bodies as plain ids (dry run unless apply)."""
    rows = []
    with store.lock():
        for n in iter_memory(store, realm):
            if n.meta.get("kind") != "fact":
                continue
            body, count = links.delink_memory(n.body)
            if count:
                rows.append({"fact": n.basename, "links": count})
                if apply:
                    store.write(n.path, dict(n.meta), body, expected_rev=n.meta["rev"])
    return {"realm": realm, "applied": apply, "facts": len(rows), "links": sum(r["links"] for r in rows),
            "rows": rows}
