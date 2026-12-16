"""`tm session start|attach|detach|heartbeat|end|list`."""
from __future__ import annotations

from ..core.ops import session as ses
from .common import Ctx, emit


def _start(args, ctx: Ctx):
    return ses.session_start(ctx.store, args.session_id, host=args.host, cwd=args.cwd, transcript=args.transcript,
                             agent_id=args.agent_id, agent_type=args.agent_type,
                             parent_session_id=args.parent_session_id, ai=args.ai,
                             client=args.client)


VERBS = {
    "start": _start,
    "attach": lambda a, c: ses.session_attach(c.store, a.node, a.task_id, shared=a.shared, force=a.force,
                                              ticket=a.ticket),
    "detach": lambda a, c: ses.session_detach(c.store, a.node, note=a.note),
    "heartbeat": lambda a, c: ses.session_heartbeat(c.store, a.node, min_interval_s=0, ai=a.ai, client=a.client),
    "end": lambda a, c: ses.session_end(c.store, a.node, reason=a.reason),
    "list": lambda a, c: ses.session_list(c.store, live_only=a.live),
}


def _run(args, ctx: Ctx) -> int:
    return emit(VERBS[args.verb](args, ctx), args.json)


def register(sub) -> None:
    s = sub.add_parser("session", help="session nodes").add_subparsers(dest="verb", required=True)
    p = s.add_parser("start")
    p.add_argument("--session-id", required=True)
    for opt in ("--cwd", "--transcript", "--host", "--agent-id", "--agent-type", "--parent-session-id", "--ai",
                "--client"):
        p.add_argument(opt)
    p = s.add_parser("attach")
    p.add_argument("node")
    p.add_argument("task_id")
    p.add_argument("--shared", action="store_true", help="share with the holder's own lineage (a sub-agent)")
    p.add_argument("--force", action="store_true", help="take the task over from its holders (logged)")
    p.add_argument("--ticket", help="the one-time ticket of a `tm task reserve` reservation")
    p = s.add_parser("detach")
    p.add_argument("node")
    p.add_argument("--note")
    p = s.add_parser("heartbeat")
    p.add_argument("node")
    p.add_argument("--ai")
    p.add_argument("--client")
    p = s.add_parser("end")
    p.add_argument("node")
    p.add_argument("--reason", default="manual")
    s.add_parser("list").add_argument("--live", action="store_true")
    for p in s.choices.values():
        p.set_defaults(func=_run)
