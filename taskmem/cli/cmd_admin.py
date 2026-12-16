"""`tm validate`, `tm version`, `tm hook`, `tm hooks-config`, `tm doctor`, `tm graph`."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from .. import __version__, hooks
from ..core import CONTRACT_MAJOR, journal, vaultmeta
from ..core.ops import sweep as sw
from ..core.ops.graph import tm_graph
from ..core.ops.sync import stignore_check
from ..core.ops.upkeep import upkeep_plan
from ..core.ops.validate import validate
from .common import Ctx, emit, fail

DOTPM_SHOWN = 20


def _print_validate(result: dict, as_json: bool, verbose: bool):
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(f"vault {result['vault']} · scope {result['scope']} · {result['tm_notes']} tm notes · "
          f"{result['dotpm_notes']} task notes")
    for key in ("errors", "warnings"):
        for f in result[key]:
            print(f"{f['severity'].upper():7} {f['rule']:6} {f['code']:14} {f['path']}: {f['message']}")
            if f.get("detail") and verbose:
                print("        " + f["detail"].replace("\n", "\n        "))
    if result["dotpm"]:
        print(f"task-note name findings: {len(result['dotpm'])} (report only)")
        for f in result["dotpm"] if verbose else result["dotpm"][:DOTPM_SHOWN]:
            print(f"  {f['path']}: {f['message']}")
        if not verbose and len(result["dotpm"]) > DOTPM_SHOWN:
            print(f"  … {len(result['dotpm']) - DOTPM_SHOWN} more (use -v)")
    for line in result["fixed"]:
        print(f"FIXED   {line}")
    for line in result.get("not_fixed", []):
        print(f"NOTFIX  {line}")
    print(f"{len(result['errors'])} errors, {len(result['warnings'])} warnings")


def _validate(args, ctx: Ctx) -> int:
    result = validate(ctx.vault, scope=args.scope, fix=args.fix)
    _print_validate(result, args.json, args.verbose)
    return 2 if result["errors"] else 0


def _version(args, ctx: Ctx) -> int:
    print(json.dumps({"taskmem": __version__, "tmv": CONTRACT_MAJOR, **vaultmeta.versions()}))
    return 0


def _hook(args, ctx: Ctx) -> int:
    return hooks.run(args.event, args.vault, client=args.client)   # never raises, never needs a vault


def _hooks_config(args, ctx: Ctx) -> int:
    tm_bin = args.tm_bin or shutil.which("tm") or str(Path(sys.argv[0]).resolve())
    print(json.dumps(hooks.settings_snippet(str(ctx.vault), tm_bin, client=args.client), indent=2, ensure_ascii=False))
    return 0


def _print_stignore(res: dict):
    if res["exists"] and not res["missing"]:
        print(f"{res['path']}: has every TaskMem pattern")
        return
    print(res["template"], end="")
    print(f"\n{res['path']}: " + (f"missing {', '.join(res['missing'])}" if res["exists"] else "does not exist")
          + " (add the lines above; tm never writes it)")


def _agents(args, ctx: Ctx) -> int:
    """`tm doctor --agents`: per-agent setup check (read-only); exit 1 with --strict when steps are left."""
    from .. import agent_check as ac
    from .. import agent_fix as af
    fc = af.context(ac.host_for(ctx.vault))
    if args.fix_hint:
        if args.fix_hint not in af.FIX_IDS:
            return fail(f"tm doctor --fix-hint: unknown id {args.fix_hint!r} (one of {', '.join(af.FIX_IDS)})")
        f = af.fix(args.fix_hint, fc)
        if args.json:
            return emit(f)
        print(f["text"] + (f"\n\nOr by hand:\n{f['manual']}" if f.get("manual") else ""))
        return 0
    agents = ac.check_agents(ctx.vault, fc.host)
    if args.json:
        emit({"host": fc.host.name, "vault": str(ctx.vault), "os": ac.os_name(), "agents": af.with_fixes(agents, fc)})
    else:
        print(af.report(agents, fc))
    return 1 if args.strict and any(ac.steps_left(a) for a in agents) else 0


def _doctor(args, ctx: Ctx) -> int:
    if args.agents or args.fix_hint:
        return _agents(args, ctx)
    if args.fix:
        result = validate(ctx.vault, scope=args.scope, fix=True)
        _print_validate(result, args.json, args.verbose)
        return 2 if result["errors"] else 0
    if args.stignore:
        res = stignore_check(ctx.vault)
        return emit(res) if args.json else (_print_stignore(res) or 0)
    if args.roll_forward:
        return emit(journal.roll_forward(ctx.store) or {"journal": "none"})
    if args.plan_archive:
        return emit(upkeep_plan(ctx.store, ctx.client, args.realm))
    if not args.sweep:
        return fail("tm doctor: pass --fix, --sweep, --plan-archive, --roll-forward, --stignore or --agents")
    kw = dict(stale_after_min=args.stale_after_min, grace_min=args.grace_min, dry_run=args.dry_run)
    if args.quiet:
        sw.maybe_sweep(ctx.store, **kw)
        return 0
    return emit(sw.session_sweep(ctx.store, **kw))


def _print_graph(res: dict):
    for g in res["tm"]:
        flag = "  TOO LONG" if g["chars"] > 40 else ""
        print(f"{g['color']}  {g['chars']:2} chars  {g['notes']:3} notes  {g['query']}{flag}")
    print(f"then {len(res['dotpm'])} dotpm groups: {', '.join(res['dotpm'])}")
    if res["uncovered"]:
        print(f"uncovered graph keys: {res['uncovered']}")
    print(f"{res['total']} groups" + (f" written to {res['graph_json']}; Obsidian: {res['obsidian'] or 'not running'}"
                                     if res["applied"] else " (dry run; --apply writes them)"))


def _graph(args, ctx: Ctx) -> int:
    res = tm_graph(ctx.vault, ctx.client, apply=args.apply, dotpm_script=args.dotpm_script)
    if args.json:
        return emit(res)
    _print_graph(res)
    return 0


def register(sub) -> None:
    p = sub.add_parser("validate", help="check tm notes against the contract (I1–I12)")
    p.add_argument("--scope", default="all", help="all | <realm> | <vault-relative path>")
    p.add_argument("--fix", action="store_true", help="apply safe fixes")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=_validate)

    sub.add_parser("version", help="tool and contract version").set_defaults(func=_version)

    p = sub.add_parser("hook", help="Claude Code / Codex / Antigravity hook handler (payload on stdin; always exits 0)")
    p.add_argument("event", choices=hooks.EVENTS)
    p.add_argument("--client", choices=hooks.CLIENTS, default="claude", help="hook client schema (default: claude)")
    p.set_defaults(func=_hook)

    p = sub.add_parser("hooks-config", help="print the hooks block for Claude Code, Codex or Antigravity")
    p.add_argument("--tm-bin", help="path of the tm executable (default: this one)")
    p.add_argument("--client", choices=hooks.CLIENTS, default="claude", help="hook client schema (default: claude)")
    p.set_defaults(func=_hooks_config)

    p = sub.add_parser("doctor", help="repairs: --fix, --sweep, --plan-archive, --roll-forward, --stignore; "
                       "--agents checks each agent's TaskMem setup")
    p.add_argument("--fix", action="store_true", help="validate --fix: every safe repair of §9.4, then validate")
    p.add_argument("--scope", default="all", help="with --fix: all | <realm> | <vault-relative path>")
    p.add_argument("-v", "--verbose", action="store_true", help="with --fix: show diffs of conflicting versions")
    p.add_argument("--stignore", action="store_true", help="Syncthing ignore template + what the vault lacks")
    p.add_argument("--sweep", action="store_true", help="stale/ended session sweep (own host)")
    p.add_argument("--plan-archive", action="store_true",
                   help="branches/trunks due for memory_summarize, closed waves due for wave_archive (§5)")
    p.add_argument("--roll-forward", action="store_true", help="finish an interrupted multi-note commit")
    p.add_argument("--realm", help="with --plan-archive: one realm")
    p.add_argument("--agents", action="store_true", help="read-only: is TaskMem set up in each agent found here "
                   "(Claude Code, Codex, Antigravity): MCP server, hooks, Codex hook trust, skill, tool-lease hook; "
                   "prints the fix commands")
    p.add_argument("--fix-hint", metavar="ID", help="print the full command (or step) for one fix id of --agents, "
                   "e.g. codex.hooks")
    p.add_argument("--strict", action="store_true", help="with --agents: exit 1 when steps are left")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--quiet", action="store_true", help="throttled (once / 10 min), no output")
    p.add_argument("--stale-after-min", type=int, default=sw.STALE_AFTER_MIN)
    p.add_argument("--grace-min", type=int, default=sw.GRACE_MIN)
    p.set_defaults(func=_doctor)

    p = sub.add_parser("graph", help="graph colour groups: tm groups first, then dotpm's (§10)")
    p.add_argument("--apply", action="store_true", help="write .obsidian/graph.json and reload Obsidian")
    p.add_argument("--dotpm-script", help="path of the dotpm skill's graph_colors.py")
    p.set_defaults(func=_graph)
