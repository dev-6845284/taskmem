"""Cross-note invariants I1–I13 (Design.md §9.2) over tm notes; task notes: taskinvariants.py (I14)."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from . import links
from .clock import parse_dt
from .conflicts import diff
from .ids import ALLOWED_PREFIX, BASENAME_RE, title_problems
from .notes import Note
from .ops import chain
from .schema import FORBIDDEN_KEYS, Finding, link_fields
from .summaries import SINGLE_MAX_BULLETS, source_hash
from .vault import VaultIndex

MAX_DEPTH = 8  # §9.2 said 6; a fact under a roll-up in a 3-deep trunk is 8 deep (§15.5)
# (parent kind, child kind, counts only active children?) -> (soft, hard)
CAPS = {("core", "trunk"): (8, 12), ("trunk", "branch"): (12, 18), ("branch", "fact"): (20, 30)}
DOTPM_CAPS = {"wave": (12, 20), "branch": (10, 15)}
TARGETS = {"project": {"dotpm-project", "project", "wave"}, "task": {"dotpm-task", "task"}}  # x-link names
ACTIVE_STATES = {"active", "live"}


class _Ctx:
    def __init__(self, idx: VaultIndex, now: datetime):
        self.idx = idx
        self.now = now
        self.out: list[Finding] = []
        self.children: dict[str, list[Note]] = defaultdict(list)
        for note in idx.tm.values():
            parent = links.target(note.meta.get("up"))
            if parent:
                self.children[parent].append(note)

    def rel(self, note: Note) -> str:
        return self.idx.rel(note.path)

    def err(self, rule, note_or_path, msg, code="E_INVARIANT", severity="error", detail=None):
        path = note_or_path if isinstance(note_or_path, str) else self.rel(note_or_path)
        self.out.append(Finding(rule, code, severity, path, msg, detail))


def _kind(note: Note):
    return note.meta.get("kind")


def i1_ids(c: _Ctx):
    for basename, path in c.idx.tm_dupes:
        first = c.rel(c.idx.tm[basename])
        c.err("I1", path, f"duplicate basename {basename!r}, also at {first} (basenames must be unique "
                          "vault-wide); keep one version", detail=diff(c.idx.root, first, path))
    by_id = defaultdict(list)
    for note in c.idx.tm.values():
        id_ = note.meta.get("id")
        by_id[id_].append(note)
        parsed = BASENAME_RE.match(note.basename)
        if parsed and parsed.group(3) != id_:
            c.err("I1", note, f"basename id {parsed.group(3)!r} != id {id_!r}")
    for id_, group in by_id.items():
        if id_ and len(group) > 1:
            first = c.rel(group[0])
            for note in group[1:]:
                c.err("I1", note, f"duplicate id {id_!r}, also in {first}; keep one version",
                      detail=diff(c.idx.root, first, c.rel(note)))


def i2_up(c: _Ctx):
    for note in c.idx.tm.values():
        kind = _kind(note)
        up = note.meta.get("up")
        if kind == "realm":
            if up is not None:
                c.err("I2", note, "realm must have up: null")
            continue
        parent = links.target(up)
        if not parent:
            c.err("I2", note, "missing or malformed up link")
            continue
        allowed = link_fields(kind).get("up", {}).get("target_kinds", []) if kind else []
        if parent in c.idx.tm:
            pkind = _kind(c.idx.tm[parent])
            if pkind not in allowed:
                c.err("I2", note, f"up → {parent} is a {pkind}; allowed: {', '.join(allowed)}")
        elif set(allowed) & TARGETS["project"] and parent in c.idx.task_items \
                and c.idx.task_items[parent].kind == "project":
            pass
        else:
            continue  # unresolved: reported by I10
        # cycle / depth walk
        seen, cur, depth = {note.basename}, parent, 1
        while cur and cur in c.idx.tm:
            if cur in seen:
                c.err("I2", note, f"cycle in up chain at {cur}", code="E_CYCLE")
                break
            seen.add(cur)
            depth += 1
            if depth > MAX_DEPTH:
                c.err("I2", note, f"depth > {MAX_DEPTH}")
                break
            cur = links.target(c.idx.tm[cur].meta.get("up"))


def _cap_finding(c: _Ctx, where, n: int, caps: tuple[int, int], what: str):
    soft, hard = caps
    if n > hard:
        c.err("I3", where, f"{n} {what} > hard cap {hard}", code="E_CAP")
    elif n > soft:
        c.err("I3", where, f"{n} {what} > soft cap {soft}", code="E_CAP", severity="warning")


def i3_caps(c: _Ctx):
    for parent, kids in c.children.items():
        pnote = c.idx.tm.get(parent)
        if not pnote:
            continue
        for (pk, ck), caps in CAPS.items():
            if _kind(pnote) == pk:
                n = sum(1 for k in kids if _kind(k) == ck and k.meta.get("state") == "active")
                _cap_finding(c, pnote, n, caps, f"active {ck} children")
    # dotpm side: only tm-tagged tasks
    per_wave, per_branch = Counter(), Counter()
    for item in c.idx.task_items.values():
        if item.kind != "task" or item.archived:
            continue
        if "tm/branch" in item.tags and item.project:
            per_wave[item.project] += 1
        if "tm/leaf" in item.tags and item.parent_id:
            per_branch[item.parent_id] += 1
    for counter, caps, what in ((per_wave, DOTPM_CAPS["wave"], "branch tasks"),
                                (per_branch, DOTPM_CAPS["branch"], "leaf subtasks")):
        for owner, n in counter.items():
            _cap_finding(c, c.idx.task_items[owner].path if owner in c.idx.task_items else owner, n, caps, what)


def i3_leaf_cache(c: _Ctx):
    """`active_leaves` on a branch is a cache of its active fact count (§3.3); doctor --fix recomputes it."""
    for note in c.idx.tm.values():
        if _kind(note) != "branch" or note.meta.get("state") != "active":
            continue
        n = sum(1 for k in c.children.get(note.basename, [])
                if _kind(k) == "fact" and k.meta.get("state") == "active")
        if note.meta.get("active_leaves", 0) != n:
            c.err("I3", note, f"active_leaves={note.meta.get('active_leaves')!r}, counted {n}",
                  code="W_CACHE", severity="warning")


def i4_orphans(c: _Ctx):
    for note in c.idx.tm.values():
        if _kind(note) not in ("trunk", "branch") or note.meta.get("state") != "active":
            continue
        active = [k for k in c.children.get(note.basename, []) if k.meta.get("state") in ACTIVE_STATES]
        created = parse_dt(note.meta.get("created"))
        if not active and created and c.now - created >= timedelta(hours=24):
            c.err("I4", note, f"{_kind(note)} has no active child and is older than 24 h")


def _task_open(c: _Ctx, item) -> bool:
    return not item.archived and item.status not in c.idx.complete_statuses


def i5_sessions(c: _Ctx):
    for note in c.idx.tm.values():
        kind = _kind(note)
        if kind not in ("session", "sub"):
            continue
        m = note.meta
        task, task_id, state = m.get("task"), m.get("task_id"), m.get("state")
        if task is not None and state != "live":
            c.err("I5", note, f"task link held while state={state} (only live nodes hold a task)")
        if (task is None) != (task_id is None):
            c.err("I5", note, "task and task_id disagree (one is null)")
        if task is not None and task_id is not None:
            item = c.idx.task_by_id.get(task_id)
            if not item or item.kind != "task":
                c.err("I5", note, f"task_id {task_id} not found in dotpm")
            else:
                if links.target(task) != item.basename:
                    c.err("I5", note, f"task link {task} != dotpm note {item.basename} for {task_id}")
                if not _task_open(c, item):
                    c.err("I5", note, f"task {task_id} is finished or archived ({item.status})")
        if kind == "sub":
            if links.target(m.get("parent")) != links.target(m.get("up")):
                c.err("I5", note, "sub: up must equal parent")
            parent = c.idx.tm.get(links.target(m.get("parent")) or "")
            if parent is not None and state == "live" and parent.meta.get("state") == "ended":
                c.err("I5", note, f"live sub's parent {parent.basename} has ended")


def _i6_summary(c: _Ctx, note: Note):
    covers = [links.target(x) for x in note.meta.get("covers") or []]
    cover_set = set(covers)
    if len(covers) != len(cover_set):
        c.err("I6", note, "covers lists a node more than once", code="E_SUMMARY")
    children = {k.basename for k in c.children.get(note.basename, []) if k.meta.get("state") == "archived"}
    cites = Counter(t for t in links.body_links(note.body) if t in c.idx.tm)
    if cover_set != children:
        c.err("I6", note, f"covers != archived children (missing {sorted(children - cover_set)}, "
                          f"extra {sorted(cover_set - children)})", code="E_SUMMARY")
    if set(cites) != cover_set:
        c.err("I6", note, f"body citations != covers (missing {sorted(cover_set - set(cites))}, "
                          f"extra {sorted(set(cites) - cover_set)})", code="E_SUMMARY")
    twice = sorted(t for t, n in cites.items() if n > (SINGLE_MAX_BULLETS if len(cover_set) == 1 else 1))
    if twice:  # one covered fact may be cited by up to SINGLE_MAX_BULLETS bullets
        c.err("I6", note, f"cited more than once: {twice}", code="E_SUMMARY")
    covered = [c.idx.tm[t] for t in cover_set if t in c.idx.tm]
    if covered and len(covered) == len(cover_set) and note.meta.get("source_hash") != source_hash(covered):
        c.err("I6", note, "covered notes changed since the summary was written (restore or edit); "
                          "re-summarise if the bullets no longer hold", code="W_SUMMARY_STALE", severity="warning")


def _i6_tsummary(c: _Ctx, note: Note):
    covers = [links.target(x) for x in note.meta.get("covers") or []]
    for t in covers:
        item = c.idx.task_items.get(t)
        if not item or item.kind != "task":
            c.err("I6", note, f"covered task {t} does not exist", code="E_SUMMARY")
    extra = sorted(set(links.body_links(note.body)) - set(covers) - {links.target(note.meta.get("wave"))})
    if extra:
        c.err("I6", note, f"body cites notes that are not covered tasks: {extra}", code="E_SUMMARY")
    ids = note.meta.get("covers_ids")
    if ids is None:
        return
    if len(ids) != len(covers):
        c.err("I6", note, "covers_ids and covers differ in length", code="E_SUMMARY")
        return
    for t, tid in zip(covers, ids, strict=True):
        item = c.idx.task_by_id.get(tid)
        if item and item.basename != t:
            c.err("I6", note, f"covers link {t} != dotpm note {item.basename} for {tid} "
                              "(renamed; doctor --fix re-renders)", severity="warning")


def i6_summaries(c: _Ctx):
    for note in c.idx.tm.values():
        kind = _kind(note)
        if kind == "summary":
            _i6_summary(c, note)
        elif kind == "tsummary":
            _i6_tsummary(c, note)
        elif kind == "fact" and note.meta.get("state") == "archived":
            if links.target(note.meta.get("summary")) != links.target(note.meta.get("up")):
                c.err("I6", note, "archived fact: summary must equal up", code="E_SUMMARY")


def i6_waves(c: _Ctx):
    """An archived wave (sub-project of a task core listed by a realm) with tasks needs a tsummary (§5)."""
    cores = set(_core_listers(c))
    summarised = {links.target(n.meta.get("wave")) for n in c.idx.tm.values() if _kind(n) == "tsummary"}
    tasks = Counter(i.project for i in c.idx.task_items.values() if i.kind == "task")
    waves = {w.basename: core for core, ws in chain.core_waves(c.idx).items() for w in ws}
    for item in c.idx.task_items.values():
        if item.kind == "project" and item.archived and waves.get(item.basename) in cores and tasks[item.basename] \
                and item.basename not in summarised:
            c.err("I6", item.path, f"archived wave {item.basename!r} ({tasks[item.basename]} tasks) has no "
                                   "tsummary; run wave_archive(mode='plan') and commit one",
                  code="W_NO_TSUMMARY", severity="warning")


def _core_listers(c: _Ctx) -> dict[str, list[str]]:
    """{task core basename: the realm/trunk notes listing it} (B19: a trunk may own its subject's core)."""
    out: dict[str, list[str]] = defaultdict(list)
    for n in c.idx.tm.values():
        if _kind(n) == "realm" or (_kind(n) == "trunk" and n.meta.get("state") == "active"):
            for x in n.meta.get("task_cores") or []:
                out[links.target(x)].append(n.basename)
    return out


def i6_core_listing(c: _Ctx):
    """One note lists a task core: its realm or one memory trunk. Two listings close a loop in the graph."""
    for core, by in _core_listers(c).items():
        if len(by) > 1:
            c.err("I6", c.idx.tm[by[0]], f"task core {core!r} is listed by {len(by)} notes ({', '.join(by)}); "
                                         "keep one (task_core_place)", code="E_INVARIANT")


def i6_wave_chain(c: _Ctx):
    """Waves link as a chain, not a star around the core (chain.py); doctor --fix relinks."""
    for f in chain.findings(c.idx):
        c.err("I6", f["path"], f"wave {f['wave']!r} has parent {f['parent']!r}; the wave chain wants "
                               f"{f['want']!r} (tm doctor --fix relinks)", code="W_WAVE_CHAIN", severity="warning")


def i7_archive(c: _Ctx):
    for note in c.idx.tm.values():
        in_archive = "Archive" in note.path.relative_to(c.idx.root).parts[:-1]
        archived = note.meta.get("state") == "archived"
        if archived != in_archive:
            c.err("I7", note, f"state={note.meta.get('state')} but file is "
                              f"{'inside' if in_archive else 'outside'} an Archive/ folder")


def i8_naming(c: _Ctx):
    for note in c.idx.tm.values():
        kind = _kind(note)
        m = BASENAME_RE.match(note.basename)
        if not m:
            c.err("I8", note, f"basename {note.basename!r} is not <prefix>-<slug>-<id> (slug [a-z0-9-] ≤ 48)",
                  code="E_SCHEMA")
        elif kind in ALLOWED_PREFIX and m.group(1) not in ALLOWED_PREFIX[kind]:
            c.err("I8", note, f"prefix {m.group(1)!r} does not match kind {kind!r}", code="E_SCHEMA")
        elif len(m.group(2)) > 48:
            c.err("I8", note, "slug longer than 48 chars", code="E_SCHEMA")
        problems = title_problems(str(note.meta.get("title") or ""))
        if problems:
            c.err("I8", note, "title: " + "; ".join(problems), code="E_SCHEMA")
        for key in FORBIDDEN_KEYS:
            if key in note.meta:
                c.err("I8", note, f"forbidden key {key!r} on a tm note", code="E_SCHEMA")
    for rel in c.idx.tm_misplaced:
        c.err("I8", rel, "memory or session note inside Projects/ (only task notes live there)", code="E_SCHEMA")


def i9_graph_key(c: _Ctx):
    for note in c.idx.tm.values():
        want = f"{note.meta.get('state')}-{_kind(note)}"
        if note.meta.get("g") != want:
            c.err("I9", note, f"g={note.meta.get('g')!r}, expected {want!r}")


def _resolve(c: _Ctx, basename: str, kinds: list[str]) -> str | None:
    """None if it resolves to an allowed kind, else a reason."""
    if basename in c.idx.tm:
        k = _kind(c.idx.tm[basename])
        return None if k in kinds else f"is a {k}, expected {'/'.join(kinds)}"
    item = c.idx.task_items.get(basename)
    if item:
        ok = item.kind != "file" and bool(TARGETS[item.kind] & set(kinds))
        return None if ok else f"is a {item.kind}, expected {'/'.join(kinds)}"
    return "does not resolve"


def i10_links(c: _Ctx):
    for note in c.idx.tm.values():
        kind = _kind(note)
        if not kind:
            continue
        for fname, spec in link_fields(kind).items():
            if fname == "up":
                if kind != "realm" and links.target(note.meta.get("up")) and \
                        _resolve(c, links.target(note.meta.get("up")), spec["target_kinds"]) == "does not resolve":
                    c.err("I10", note, f"up → {links.target(note.meta.get('up'))} does not resolve")
                continue
            value = note.meta.get(fname)
            values = value if isinstance(value, list) else [value]
            for v in values:
                if v is None:
                    continue
                t = links.target(v)
                if not t:
                    continue  # malformed: schema reports it
                reason = _resolve(c, t, spec["target_kinds"])
                if reason:
                    c.err("I10", note, f"{fname} → {t} {reason}")


def i13_fact_links(c: _Ctx):
    """B12: a fact body references other memory notes by plain id; a wikilink there turns the tree into a net."""
    for note in c.idx.tm.values():
        if _kind(note) == "fact" and links.FACT_LINK_RE.search(note.body or ""):
            n = len(links.FACT_LINK_RE.findall(note.body))
            c.err("I13", note, f"{n} wikilink(s) to memory notes in the body; run memory_delink",
                  code="W_FACT_LINK", severity="warning")


def i11_rev(c: _Ctx):
    for note in c.idx.tm.values():
        rev = note.meta.get("rev")
        if not isinstance(rev, int) or isinstance(rev, bool) or rev < 1:
            c.err("I11", note, f"rev must be an integer ≥ 1 (got {rev!r})")
        created, updated = parse_dt(note.meta.get("created")), parse_dt(note.meta.get("updated"))
        if created and updated and updated < created:
            c.err("I11", note, "updated is earlier than created")


def i12_sub_age(c: _Ctx):
    for note in c.idx.tm.values():
        if _kind(note) != "sub":
            continue
        parent = c.idx.tm.get(links.target(note.meta.get("parent")) or "")
        if not parent:
            continue
        started, pstarted = parse_dt(note.meta.get("started")), parse_dt(parent.meta.get("started"))
        pended = parse_dt(parent.meta.get("ended"))
        if started and pstarted and started < pstarted:
            c.err("I12", note, f"sub started before its parent {parent.basename}")
        if started and pended and started > pended:
            c.err("I12", note, f"sub started after its parent {parent.basename} ended")


RULES = (i1_ids, i2_up, i3_caps, i3_leaf_cache, i4_orphans, i5_sessions, i6_summaries, i6_waves, i6_core_listing,
         i6_wave_chain, i7_archive, i8_naming, i9_graph_key, i10_links, i11_rev, i12_sub_age, i13_fact_links)


def check(idx: VaultIndex, now: datetime | None = None) -> list[Finding]:
    c = _Ctx(idx, now or datetime.now(timezone.utc))
    for rule in RULES:
        rule(c)
    return c.out
