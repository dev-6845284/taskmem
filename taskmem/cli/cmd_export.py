"""`tm export graph`: the vault as one tram.graph/1.x JSON document on stdout (read-only, for TRAM Kit)."""
from __future__ import annotations

import json

from ..core.ops.graph_export import export_graph
from .common import Ctx


def _graph(args, ctx: Ctx) -> int:
    doc = export_graph(ctx.vault, realms=args.realm, archived=args.archived, health=not args.no_health,
                       agents=not args.no_agents)
    if args.pretty:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    return 0


def register(sub) -> None:
    g = sub.add_parser("export", help="read-only exports of the vault").add_subparsers(dest="verb", required=True)
    p = g.add_parser("graph", help="nodes, edges and tree of the vault as tram.graph/1.x JSON (no note bodies)")
    p.add_argument("--realm", action="append", metavar="R", help="keep only this realm's nodes (repeatable)")
    p.add_argument("--archived", action="store_true", help="also export archived notes")
    p.add_argument("--pretty", action="store_true", help="indented JSON")
    p.add_argument("--no-health", action="store_true", help="skip the memory health check (no `health` fields)")
    p.add_argument("--no-agents", action="store_true", help="skip the agent setup check (no `producer.agents`)")
    p.set_defaults(func=_graph)
