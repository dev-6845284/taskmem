"""`tm cluster …`: cluster tags and the cluster advisor (B20), trunk-owned task cores and wave moves (B19)."""
from __future__ import annotations

from ..core.ops import cluster_match as cm
from ..core.ops import clusters as cl
from ..core.ops import realm as rl
from ..core.ops import realm_move as rmv
from ..core.ops import wave_move as wm
from .common import emit


def register(sub) -> None:
    g = sub.add_parser("cluster", help="cluster tags, the cluster advisor, task core placement, wave moves") \
        .add_subparsers(dest="verb", required=True)
    p = g.add_parser("tag", help="put a tm/c/<slug> tag on a trunk/branch/fact, a task or a wave's tasks")
    p.add_argument("target")
    p.add_argument("cluster")
    p.add_argument("--remove", action="store_true")
    p.set_defaults(func=lambda a, c: emit(cl.cluster_tag(c.store, c.client, a.target, a.cluster, a.remove)))
    for verb, fn, text in (("topology", cl.cluster_topology, "cluster findings for a realm (read-only)"),
                           ("suggest", cl.cluster_suggest, "proposed cluster tags (writes nothing)"),
                           ("match", cm.cluster_match, "match waves to trunks by LT/EN keyword sets")):
        p = g.add_parser(verb, help=text)
        p.add_argument("--realm", required=True)
        p.set_defaults(func=lambda a, c, fn=fn: emit(fn(c.store, c.client, a.realm)))
    p = g.add_parser("keywords", help="add a trunk's/branch's English and Lithuanian keyword sets")
    p.add_argument("target")
    p.add_argument("--en", help="comma-separated English words")
    p.add_argument("--lt", help="comma-separated Lithuanian words")
    p.add_argument("--replace", action="store_true")
    p.set_defaults(func=lambda a, c: emit(cm.cluster_keywords(
        c.store, a.target, en=a.en.split(",") if a.en else None, lt=a.lt.split(",") if a.lt else None,
        replace=a.replace)))
    p = g.add_parser("core-place", help="list a task core under a memory trunk (or back under the realm)")
    p.add_argument("core", help="task core basename")
    p.add_argument("--trunk")
    p.add_argument("--realm")
    p.set_defaults(func=lambda a, c: emit(rl.place_core(c.store, a.core, trunk=a.trunk, realm=a.realm)))
    p = g.add_parser("core-realm", help="move a task core to another realm (its waves follow)")
    p.add_argument("core", help="task core basename")
    p.add_argument("--realm", required=True)
    p.set_defaults(func=lambda a, c: emit(rmv.core_move_realm(c.store, a.core, a.realm)))
    p = g.add_parser("wave-move", help="move a wave and the later waves of its core to another core")
    p.add_argument("wave_id")
    p.add_argument("core_id")
    p.set_defaults(func=lambda a, c: emit(wm.wave_move(c.store, c.client, a.wave_id, a.core_id)))
