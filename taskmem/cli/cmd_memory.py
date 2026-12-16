"""`tm memory …` (facts, recall, summaries, import) and `tm branch create`."""
from __future__ import annotations

import json
from pathlib import Path

from ..core.ops import memory as mem
from ..core.ops.memory_health import memory_health
from ..core.ops.memory_import import memory_import
from ..core.ops.realm_move import memory_move_realm
from ..core.ops.summarize import memory_restore, memory_summarize
from ..core.ops.topology import branch_archive, memory_delink, memory_move
from ..core.vault import load
from .common import Ctx, csv_arg, emit, fail, read_file_arg, read_text


def _tree(args, ctx: Ctx):
    res = mem.memory_tree(ctx.store, args.realm)
    if args.json:
        return res
    for r in res:
        print(f"{'  ' * r['depth']}{r['node']}  [{r['state']}] {r['title']}")
    return None


def _summarize(args, ctx: Ctx):
    return memory_summarize(ctx.store, args.target, mode="commit" if args.commit else "plan",
                            bullets_md=read_file_arg(args.bullets), covers=csv_arg(args.covers) or None,
                            title=args.title, force=args.force)


def _import(args, ctx: Ctx):
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8")) if args.plan else None
    return memory_import(ctx.store, args.src, args.realm, plan=plan, apply=args.apply)


NODE_HELP = "the writing session node: refused when its task claim is no longer current"

VERBS = {
    "add": lambda a, c: mem.memory_add(c.store, a.realm, a.title, read_text(a.body), a.type, branch=a.branch,
                                       supersedes=a.supersedes, source=a.source, node=a.node),
    "get": lambda a, c: mem.memory_get(c.store, a.ref, touch=not a.no_touch),
    "recall": lambda a, c: mem.memory_recall(c.store, a.realm, a.query, expand=a.expand, k=a.k),
    "update": lambda a, c: mem.memory_update(c.store, a.ref, read_text(a.body), a.rev, title=a.title,
                                             node=a.node),
    "tree": _tree,
    "summarize": _summarize,
    "restore": lambda a, c: memory_restore(c.store, a.ref, branch=a.branch),
    "import": _import,
    "move": lambda a, c: memory_move(c.store, a.ref, a.branch),
    "move-realm": lambda a, c: memory_move_realm(c.store, a.ref, a.realm, a.branch),
    "delink": lambda a, c: memory_delink(c.store, a.realm, apply=a.apply),
    "health": lambda a, c: memory_health(load(c.vault), a.realm, counts_only=a.counts),
}


def _run(args, ctx: Ctx) -> int:
    res = VERBS[args.verb](args, ctx)
    return 0 if res is None else emit(res)


def _branch_create(args, ctx: Ctx) -> int:
    up = args.up
    if not up:
        if not (args.trunk and args.realm):
            return fail("tm branch create: --up is required (or --trunk --realm for a trunk under the core)")
        up = mem.find_core(ctx.store, args.realm).basename
    return emit(mem.branch_create(ctx.store, up, args.title, args.purpose, csv_arg(args.keywords),
                                  kind="trunk" if args.trunk else "branch"))


def _register_memory(mm) -> None:
    p = mm.add_parser("add")
    p.add_argument("--realm", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--type", required=True, choices=mem.FACT_TYPES)
    p.add_argument("--branch", help="branch basename or id (omit to get E_NEED_BRANCH candidates)")
    p.add_argument("--supersedes")
    p.add_argument("--source")
    p.add_argument("--body", required=True, help="Markdown, or - for stdin")
    p = mm.add_parser("get")
    p.add_argument("ref")
    p.add_argument("--no-touch", action="store_true", help="read without bumping a fact's last_used")
    p = mm.add_parser("recall")
    p.add_argument("query")
    p.add_argument("--realm", required=True)
    p.add_argument("--expand", action="store_true")
    p.add_argument("-k", type=int, default=10)
    p = mm.add_parser("update")
    p.add_argument("ref")
    p.add_argument("--rev", type=int, required=True)
    p.add_argument("--title")
    p.add_argument("--body", required=True, help="Markdown, or - for stdin")
    mm.add_parser("tree").add_argument("--realm", required=True)
    p = mm.add_parser("summarize", help="summarise a branch's facts (or roll up a trunk's summaries)")
    p.add_argument("target", help="branch or trunk basename/id")
    p.add_argument("--commit", action="store_true", help="commit (default: print the plan packet)")
    p.add_argument("--bullets", help="Markdown bullets file, or - for stdin (with --commit)")
    p.add_argument("--covers", help="comma-separated basenames from the plan (default: re-plan)")
    p.add_argument("--title")
    p.add_argument("--force", action="store_true", help="ignore the idle-age rule")
    p = mm.add_parser("restore", help="bring an archived fact/summary back")
    p.add_argument("ref")
    p.add_argument("--branch", help="restore under this branch instead of its origin")
    p = mm.add_parser("import", help="one-way import of ~/.claude/projects/<p>/memory (dry run unless --apply)")
    p.add_argument("--src", required=True)
    p.add_argument("--realm", required=True)
    p.add_argument("--plan", help="JSON file: {source file name: branch}")
    p.add_argument("--apply", action="store_true")
    p = mm.add_parser("move", help="move a fact to another branch of its realm")
    p.add_argument("ref")
    p.add_argument("--branch", required=True)
    p = mm.add_parser("move-realm", help="move a fact to a branch of another realm (the old one is superseded)")
    p.add_argument("ref")
    p.add_argument("--realm", required=True)
    p.add_argument("--branch", required=True)
    p = mm.add_parser("delink", help="fact-body wikilinks to memory notes → plain ids (dry run unless --apply)")
    p.add_argument("--realm", required=True)
    p.add_argument("--apply", action="store_true")
    _register_health(mm)


def _register_health(mm) -> None:
    p = mm.add_parser("health", help="active facts with dead links, missing paths, superseded or closed targets "
                                     "(read-only)")
    p.add_argument("--realm", action="append", metavar="R", help="check only this realm's facts (repeatable)")
    p.add_argument("--counts", action="store_true", help="numbers only: no fact titles, paths or targets")


def register(sub) -> None:
    mm = sub.add_parser("memory", help="memory facts").add_subparsers(dest="verb", required=True)
    _register_memory(mm)
    for verb in ("add", "update"):                        # TASK LOCK: fenced writes
        mm.choices[verb].add_argument("--node", help=NODE_HELP)
    for p in mm.choices.values():
        p.set_defaults(func=_run)

    b = sub.add_parser("branch", help="memory trunks/branches").add_subparsers(dest="verb", required=True)
    p = b.add_parser("create")
    p.add_argument("--up", help="parent: a trunk (branch) or the core/a trunk (trunk); default core with --realm")
    p.add_argument("--realm")
    p.add_argument("--title", required=True)
    p.add_argument("--purpose", required=True)
    p.add_argument("--keywords", default="", help="comma-separated")
    p.add_argument("--trunk", action="store_true", help="create a trunk instead of a branch")
    p.set_defaults(func=_branch_create)
    p = b.add_parser("archive", help="archive an empty branch or trunk")
    p.add_argument("ref")
    p.set_defaults(func=lambda a, c: emit(branch_archive(c.store, a.ref)))
