"""`tm task …` and `tm wave …` (tasks and waves, through the task store)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from ..core.errors import TmError
from ..core.ops import rebalance as rb
from ..core.ops import reserve as rv
from ..core.ops import schedule as sch
from ..core.ops import scope as sc
from ..core.ops import session as ses
from ..core.ops import task as tk
from ..core.ops import task_recall as tr
from ..core.ops import wave as wv
from ..core.ops import wave_kind as wk
from ..core.ops import wave_list as wl
from .common import Ctx, csv_arg, emit, fail, json_arg, read_text


def _scope(args, ctx: Ctx):
    if not args.task_id:
        if not args.draft:
            return fail("tm task scope: give a task id or --draft")
        return sc.task_scope(json_arg(args.draft), title=args.title)
    t = ctx.client.get_task(args.task_id)
    return sc.task_scope(description=t.get("description") or "", title=args.title or t["title"])


def _create(args, ctx: Ctx):
    return tk.task_create(ctx.client, args.title, json_arg(args.scope), args.deliverable, args.acceptance,
                          wave_id=args.wave, parent_task_id=args.parent, depends_on=csv_arg(args.depends_on),
                          kind="leaf" if args.parent else "branch")


def _brief(args, ctx: Ctx):
    res = tk.task_brief(ctx.store, ctx.client, args.task_id, realm=args.realm)
    if args.json:
        return res
    print(res["markdown"], end="")
    return 0


def _update(args, ctx: Ctx):
    return tk.task_update(ctx.store, ctx.client, args.task_id, status=args.status, progress=args.progress,
                          findings_md=read_text(args.findings), progress_md=read_text(args.progress_md),
                          title=args.title, depends_on=None if args.depends_on is None else
                          [d.strip() for d in args.depends_on.split(",") if d.strip()], node=args.node)


TASK_VERBS = {
    "done": lambda a, c: ses.task_done(c.store, c.client, a.task_id, read_text(a.summary), a.status, node=a.node),
    "reserve": lambda a, c: rv.task_reserve(c.store, a.task_id, ttl=a.ttl, by=a.by),
    "release": lambda a, c: rv.task_release(c.store, a.task_id, node=a.node, reason=a.reason),
    "scope": _scope,
    "create": _create,
    "split": lambda a, c: tk.task_split(c.client, a.task_id, json_arg(a.children)),
    "brief": _brief,
    "update": _update,
    "recall": lambda a, c: tr.task_recall(c.store, c.client, a.realm, a.query, expand=a.expand, k=a.k),
}

def _rebalance(a, c):
    mode = "commit" if a.commit else "plan"
    if not a.all:
        if not a.wave_id:
            return fail("tm wave rebalance: give a wave_id or --all")
        return rb.wave_rebalance(c.store, c.client, a.wave_id, mode=mode)
    waves = rb.overfull_waves(c.store, c.client)
    res = {"waves": [rb.wave_rebalance(c.store, c.client, w["wave_id"], mode=mode) for w in waves]}
    if a.commit:
        res["upkeep"] = sch.upkeep_done(c.store, "wave_rebalance", note=f"rebalanced {len(waves)} wave(s)")
    return res


def _unique_keys(pairs: list[tuple]) -> dict:
    out = {}
    for key, value in pairs:
        if key in out:
            raise TmError("E_SCHEMA", f"key {key!r} is in the batch file twice")
        out[key] = value
    return out


def _batch_file(source: str):
    """The JSON of `tm wave kind --from` (a UTF-8 file, with or without BOM, or - for stdin)."""
    try:
        text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8-sig")
        return json.loads(text.removeprefix("\ufeff"), object_pairs_hook=_unique_keys)
    except OSError as exc:
        raise TmError("E_NOT_FOUND", f"cannot read {source}: {exc.strerror}") from None
    except ValueError as exc:   # malformed JSON, or bytes that are not UTF-8
        raise TmError("E_SCHEMA", f"{source} is not a UTF-8 JSON file: {exc}") from None


def _kind(a, c):
    one, many = [a.wave_id, a.kind], [a.core, a.from_file]
    if None not in one and many == [None, None] and not a.commit:
        return wk.wave_kind(c.client, a.wave_id, a.kind)
    if None not in many and one == [None, None]:
        return wk.set_kinds(c.client, a.core, _batch_file(a.from_file), commit=a.commit)
    return fail("tm wave kind: give <wave_id> <kind>, or --core C --from FILE [--commit]")


WAVE_VERBS = {
    "kind": _kind,
    "list": lambda a, c: wl.wave_list(c.store, c.client, core=a.core, realm=a.realm),
    "rebalance": _rebalance,
    "open": lambda a, c: wv.wave_open(c.store, c.client, a.core_id, a.label, code=a.code, realm=a.realm,
                                      description=a.description, work_kind=a.kind),
    "archive": lambda a, c: wv.wave_archive(c.store, c.client, a.wave_id, mode="commit" if a.commit else "plan",
                                            bullets_md=read_text(a.bullets), title=a.title, realm=a.realm,
                                            force=a.force),
}


def _run(table: dict):
    def run(args, ctx: Ctx) -> int:
        res = table[args.verb](args, ctx)
        return res if isinstance(res, int) else emit(res)   # an int is an exit code already printed
    return run


def _register_task(t) -> None:
    p = t.add_parser("done", help="finish a task and detach every node holding it")
    p.add_argument("task_id")
    p.add_argument("--summary", default="", help="Markdown summary, or - for stdin")
    p.add_argument("--status", default="done")
    p.add_argument("--node", help="the writing session node: refused when its claim is no longer current")
    p = t.add_parser("reserve", help="reserve a free task with a one-time handoff ticket (prints the ticket)")
    p.add_argument("task_id")
    p.add_argument("--ttl", default="10m", help="how long the reservation holds: minutes, or 30s/10m/2h")
    p.add_argument("--by", help="who the reservation is for (shown to others in E_CONFLICT)")
    p = t.add_parser("release", help="free a task's lock: detach its holders and drop its reservation")
    p.add_argument("task_id")
    p.add_argument("--node", help="release only this node's claim")
    p.add_argument("--reason", default="", help="logged in the released nodes")
    p = t.add_parser("scope", help="size class + split rules R1–R6 (§6); pure")
    p.add_argument("task_id", nargs="?", help="read the tm-scope block of this task")
    p.add_argument("--draft", help="scope draft JSON: file, - or inline")
    p.add_argument("--title", help="title used in the split template")
    p = t.add_parser("create", help="create a branch task in a wave, or a leaf under a branch")
    for opt in ("--title", "--deliverable", "--acceptance"):
        p.add_argument(opt, required=True)
    p.add_argument("--scope", required=True, help="scope JSON: file, - or inline")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--wave", help="wave project id (branch)")
    g.add_argument("--parent", help="branch task id (leaf)")
    p.add_argument("--depends-on", default="", help="comma-separated task ids")
    p = t.add_parser("split", help="create a branch's children (P/Bk/W/V/R) with dependencies")
    p.add_argument("task_id")
    p.add_argument("--children", required=True, help="children JSON list: file, - or inline")
    p = t.add_parser("brief", help="render the sub-agent brief of a task")
    p.add_argument("task_id")
    p.add_argument("--realm", help="memory realm (default: the realm listing the task core)")
    p = t.add_parser("update", help="status/progress, append ## Progress / ## Findings, rename, set dependencies")
    p.add_argument("task_id")
    p.add_argument("--status")
    p.add_argument("--progress", type=int)
    p.add_argument("--findings", help="Markdown, or - for stdin")
    p.add_argument("--progress-md", help="Markdown, or - for stdin")
    p.add_argument("--title", help="new title (the file name stays; aliases are re-rendered)")
    p.add_argument("--depends-on", help="comma-separated task ids; replaces the list ('' clears it)")
    p.add_argument("--node", help="the writing session node: refused when its claim is no longer current")
    p = t.add_parser("recall", help="tsummaries first, then the realm's tasks (archived with --expand)")
    p.add_argument("realm")
    p.add_argument("query")
    p.add_argument("--expand", action="store_true")
    p.add_argument("-k", type=int, default=10)


def _register_wave(w) -> None:
    p = w.add_parser("list", help="a core's waves in order, with the newest wave and the pivot")
    p.add_argument("--core", help="task core id, title or basename (default: every realm-listed core)")
    p.add_argument("--realm", help="only this realm's cores")
    p = w.add_parser("open", help="open the next wave <CODE>-W<nn> <label> under a task core")
    p.add_argument("core_id")
    p.add_argument("--label", required=True)
    p.add_argument("--code", help="wave code (default: the last wave's, else the core title's initials)")
    p.add_argument("--realm", help="also list the core in this realm's task_cores")
    p.add_argument("--description")
    p.add_argument("--kind", help="kind of work (reuse one already in use)")
    p = w.add_parser("kind", help="set the kind of work of one wave, or of many from a file")
    p.add_argument("wave_id", nargs="?")
    p.add_argument("kind", nargs="?", help="kind of work ('' clears it)")
    p.add_argument("--core", help="task core id, title or basename (with --from)")
    p.add_argument("--from", dest="from_file", metavar="FILE",
                   help="UTF-8 JSON object {wave id or code: kind}, or - for stdin")
    p.add_argument("--commit", action="store_true", help="write the batch (default: preview)")
    p = w.add_parser("rebalance", help="move a wave's branch tasks above the soft cap (12) into overflow waves")
    p.add_argument("wave_id", nargs="?")
    p.add_argument("--all", action="store_true", help="every over-cap wave of every realm (the nightly job)")
    p.add_argument("--commit", action="store_true", help="open the waves and move the tasks (default: plan)")
    p = w.add_parser("archive", help="plan / commit a wave summary (tsummary), then archive the wave")
    p.add_argument("wave_id")
    p.add_argument("--commit", action="store_true", help="commit (default: plan)")
    p.add_argument("--bullets", help="bullets Markdown, or - for stdin")
    p.add_argument("--title")
    p.add_argument("--realm")
    p.add_argument("--force", action="store_true", help="ignore the 7-days-closed rule")


def register(sub) -> None:
    t = sub.add_parser("task", help="tasks").add_subparsers(dest="verb", required=True)
    _register_task(t)
    for p in t.choices.values():
        p.set_defaults(func=_run(TASK_VERBS))
    w = sub.add_parser("wave", help="task waves (sub-projects of a core)").add_subparsers(dest="verb", required=True)
    _register_wave(w)
    for p in w.choices.values():
        p.set_defaults(func=_run(WAVE_VERBS))
