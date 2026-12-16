"""`tm backup …`: snapshot, verify, restore and rotate memory backups (B13)."""
from __future__ import annotations

from ..core.ops import backup as bk
from .common import Ctx, emit


def _status(args, ctx: Ctx) -> int:
    res = bk.backup_status(args.dest)
    if args.json:
        emit(res)
    else:
        age = f"{res['age_hours']} h old" if res["latest"] else "none"
        print(f"{res['count']} backups in {res['dir']} ({res['bytes'] // 1024} KiB); latest {res['latest']} ({age}); "
              f"fresh: {res['fresh']}")
        for b in res["bad"]:
            print(f"  quarantined: {b}")
    if args.require_fresh is not None:
        fresh = res["age_hours"] is not None and res["age_hours"] <= args.require_fresh
        return 0 if fresh else 1
    return 0


def _verify(args, ctx: Ctx) -> int:
    if args.archive:
        res = bk.backup_verify(args.archive, restore=not args.quick)
        emit(res)
        return 0 if res["ok"] else 9
    res = bk.backup_verify_all(args.dest, restore=not args.quick)
    emit(res)
    return 0 if not res["bad"] else 9


def _list(args, ctx: Ctx) -> int:
    d = bk.backup_dir(args.dest)
    rows = [{"archive": a.name, "bytes": a.stat().st_size} for a in bk.archives(d)] if d.is_dir() else []
    if args.json:
        return emit(rows)
    for r in rows:
        print(f"{r['archive']}  {r['bytes'] // 1024} KiB")
    return 0


def register(sub) -> None:
    g = sub.add_parser("backup", help="memory backups: create, verify, restore, rotate").add_subparsers(
        dest="verb", required=True)

    def parser(name, help_, func):
        p = g.add_parser(name, help=help_)
        p.add_argument("--dest", help="backup folder (else TASKMEM_BACKUP_DIR, else ~/.local/share/taskmem/backups)")
        p.set_defaults(func=func)
        return p

    parser("run", "scheduled job: create a verified backup, re-verify all, rotate",
           lambda a, c: emit(bk.backup_run(c.store, a.dest)))
    p = parser("create", "snapshot TaskMem/ + Projects/ and verify it (trial restore)",
               lambda a, c: emit(bk.backup_create(c.store, a.dest, restore_check=not a.quick)))
    p.add_argument("--quick", action="store_true", help="skip the trial restore")
    p = parser("verify", "check archives for corruption and do a trial restore (exit 9 if any is bad)", _verify)
    p.add_argument("archive", nargs="?", help="one archive (else every kept one; bad ones are quarantined)")
    p.add_argument("--quick", action="store_true", help="hashes only, no trial restore")
    parser("list", "kept archives, newest first", _list)
    p = parser("status", "latest backup and its age", _status)
    p.add_argument("--require-fresh", type=float, metavar="HOURS", help="exit 1 unless the latest is this recent")
    p = parser("prune", "apply the retention (daily/weekly/monthly)",
               lambda a, c: emit(bk.backup_prune(a.dest, apply=not a.dry_run)))
    p.add_argument("--dry-run", action="store_true")
    p = parser("restore", "verify an archive and extract it into a new, empty folder (never into the vault)",
               lambda a, c: emit(bk.backup_restore(a.archive, a.to)))
    p.add_argument("archive")
    p.add_argument("--to", required=True)
