"""`tm upgrade`: vault version, pending upgrade steps, apply with a verified backup, revert (design §5).

Dry run unless --apply. Exit 0 when the vault is current and clean, 1 when something is pending or a problem
was found (dry run), 0 after a clean apply or revert."""
from __future__ import annotations

from ..core.ops import upgrade as up
from .common import Ctx, emit


def _print_plan(p: dict) -> None:
    rec = p["recorded"] if p["recorded"] is not None else "none"
    print(f"vault {p['vault']}: version {p['current']} (recorded {rec}, inferred {p['inferred']}); "
          f"this tool writes {p['target']} ({p['tool']['contract']}, taskmem {p['tool']['taskmem']})")
    for s in p["steps"]:
        print(f"  step {s['id']} ({s['from']} -> {s['to']}): {s['title']}; {s['changes']} change(s)")
        for prob in s["problems"]:
            print(f"    problem: {prob}")
    print(f"  record: {p['record_action']}")
    for prob in p["problems"]:
        print(f"  PROBLEM: {prob}")


def _report(res: dict, as_json: bool) -> int:
    if as_json:
        return emit(res)
    mode = res.get("mode", "dry-run")
    if mode.startswith("revert"):
        print(f"{mode}: step {res['step']['id']} -> vault version {res['to_version']}")
        if res.get("backup"):
            print(f"  backup: {res['backup']}")
        return 0
    _print_plan(res)
    if mode == "apply":
        print(f"  backup: {res['backup'] or 'none (nothing to do)'}; applied: "
              f"{', '.join(a['id'] for a in res['applied']) or ('record' if res['changed'] else 'nothing')}")
    elif res["pending"]:
        print("Dry run: nothing was changed. Run `tm upgrade --apply` to upgrade (a verified backup is taken first).")
    return 0


def _upgrade(args, ctx: Ctx) -> int:
    if args.revert:
        return _report(up.revert(ctx.store, apply=args.apply, backup_dest=args.backup_dest), args.json)
    if args.apply:
        return _report(up.apply(ctx.store, backup_dest=args.backup_dest), args.json)
    res = {**up.plan(ctx.vault), "mode": "dry-run"}
    _report(res, args.json)
    return 1 if res["pending"] or res["problems"] else 0


def register(sub) -> None:
    p = sub.add_parser("upgrade", help="vault version and upgrade steps (dry run unless --apply)")
    p.add_argument("--apply", action="store_true", help="write: verified backup first, then every pending step")
    p.add_argument("--revert", action="store_true", help="undo the last recorded step (dry run unless --apply)")
    p.add_argument("--backup-dest", metavar="DIR", help="backup folder (else TASKMEM_BACKUP_DIR, else the default)")
    p.set_defaults(func=_upgrade)

