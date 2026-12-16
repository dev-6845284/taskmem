"""`tm upkeep …` (idle-upkeep schedule, topology) and `tm usage …` (the taskmem usage log)."""
from __future__ import annotations

import argparse

from ..core.ops import schedule as sch
from ..core.ops import usage as us
from ..core.ops.topology import memory_topology
from .common import Ctx, emit, read_text


def _next(args, ctx: Ctx) -> int:
    res = sch.upkeep_next(ctx.store, ctx.client, realm=args.realm, limit=args.limit)
    if args.json:
        return emit(res)
    for j in res["jobs"]:
        print(f"{j['job']:<17} {j['realm']:<16} {j['reason']}")
    for k, v in (res.get("errors") or {}).items():
        print(f"  error {k}: {v}")
    if not res["jobs"]:
        print("nothing due")
    return 0


def _usage_status(args, ctx: Ctx) -> int:
    res = us.usage_status(ctx.store)
    if args.json:
        return emit(res)
    print(f"open usage notes: {res['open']} {res['by_kind']}; major bugs {res['major_bugs']}; "
          f"plan due: {res['plan_due']}")
    for n in res["notes"]:
        print(f"  {n['node']}  {' '.join(n['tags'])}  {n['title']}")
    return 0


def register(sub) -> None:
    u = sub.add_parser("upkeep", help="idle-upkeep schedule").add_subparsers(dest="verb", required=True)
    p = u.add_parser("next", help="due upkeep jobs in priority order (read-only)")
    p.add_argument("--realm")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--no-dotpm", action="store_true", help=argparse.SUPPRESS)   # no-op since the task store
    p.set_defaults(func=_next)
    p = u.add_parser("done", help="record that a job ran (starts its cadence)")
    p.add_argument("job", choices=sch.JOBS)
    p.add_argument("--realm", default=sch.VAULT)
    p.add_argument("--note")
    p.set_defaults(func=lambda a, c: emit(sch.upkeep_done(c.store, a.job, a.realm, a.note)))
    p = u.add_parser("topology", help="memory tree-shape findings for a realm (read-only)")
    p.add_argument("--realm", required=True)
    p.add_argument("--dismiss", action="append", metavar="KEY",
                   help="record a reviewed finding's key so it is not listed again until its note changes")
    p.set_defaults(func=lambda a, c: emit(memory_topology(c.store, a.realm, dismiss=a.dismiss)))

    g = sub.add_parser("usage", help="the taskmem usage log").add_subparsers(dest="verb", required=True)
    p = g.add_parser("note", help="record a bug, friction, idea or win about taskmem itself")
    p.add_argument("--kind", required=True, choices=us.KINDS)
    p.add_argument("--severity", default="minor", choices=us.SEVERITIES)
    p.add_argument("--title", required=True)
    p.add_argument("--body", required=True, help="Markdown, or - for stdin")
    p.add_argument("--from-realm", default=us.USAGE_REALM)
    p.add_argument("--tool")
    p.set_defaults(func=lambda a, c: emit(us.usage_note(c.store, a.kind, a.severity, a.title, read_text(a.body),
                                                        from_realm=a.from_realm, tool=a.tool)))
    g.add_parser("status", help="open notes and whether an improvement round is due").set_defaults(
        func=_usage_status)
