"""`tm migrate …`: migration helpers. `w00` (Design.md §11) is a dry run; `dotpm`
writes only with --apply or --revert."""
from __future__ import annotations

import json
import os
from pathlib import Path

from ..core.errors import TmError
from ..core.ops import migrate as mg
from ..core.ops import migrate_dotpm as md
from .common import Ctx, emit, fail


def _print_plan(plans: list[dict]) -> None:
    for p in plans:
        lg = p["legacy"]
        print(f"## {p['core']}  ({p['core_id']}, code {p['code']}, realm {p['realm'] or '-'})")
        print(f"   waves: {', '.join(p['waves']) or 'none'}; top-level tasks: {lg['top_level']} "
              f"({lg['open']} open, {lg['finished']} finished)")
        for i, step in enumerate(p["steps"], 1):
            print(f"   {i}. {step}")
        for t in lg["movable"]:
            print(f"      move: {t['title']} (done {t['completed'] or '?'})")
        for t in lg["held_back"]:
            print(f"      keep: {t['title']} ({t['why']})")
        for t in p["title_issues"]:
            print(f"      title: {t['title']!r}: {'; '.join(t['problems'])}")
        print()


def _w00(args, ctx: Ctx) -> int:
    plans = mg.w00_plan(ctx.store, ctx.client, project_id=args.project)
    if args.json:
        return emit(plans)
    _print_plan(plans)
    print("Dry run: nothing was changed. The apply step is B9, after the user approves the plan.")
    return 0


def _save_snapshot(ctx: Ctx, file: str) -> int:
    out = Path(file).expanduser().resolve()
    if out.is_relative_to(ctx.vault):
        return fail("tm migrate dotpm --snapshot: write the snapshot outside the vault")
    snap = md.snapshot(ctx.vault)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # never overwrite a snapshot
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(snap, fh, ensure_ascii=False)
    n_tasks = sum(len(t) for t in snap["tasks"].values())
    return emit({"snapshot": str(out), "projects": len(snap["projects"]), "tasks": n_tasks, "taken": snap["taken"]})


def _print_report(rep: dict) -> None:
    pl = rep["plan"]
    print(f"tm migrate dotpm ({rep['mode']}): {pl['notes']} task notes, {pl['migrate']} to migrate, "
          f"{pl['already']} already migrated; task-settings.md: {pl['settings_note']} ({pl['settings_source']})")
    if rep.get("applied"):
        print(f"  applied: {rep['applied']['migrated']} notes, lock held {rep['applied']['lock_held_ms']} ms")
    print(f"  counts before: {json.dumps(rep['counts']['before'])}")
    print(f"  counts after:  {json.dumps(rep['counts']['after'])}")
    print(f"  links: {rep['links']['before']} → {rep['links']['after']}; validate: {rep['validate']}")
    if "parity" in rep:
        pa = rep["parity"]
        print(f"  API parity: {pa['projects']} projects, {pa['tasks']} tasks, {len(pa['diffs'])} diffs; "
              f"known normalisations: {pa['known']}")
    print("  CLEAN" if rep["clean"] else "  PROBLEMS: " + "; ".join(rep["problems"]))


def _dotpm(args, ctx: Ctx) -> int:
    if args.snapshot and (args.apply or args.revert or args.against):
        return fail("tm migrate dotpm: --snapshot goes alone")
    if args.apply and args.revert:
        return fail("tm migrate dotpm: --apply or --revert, not both")
    if args.snapshot:
        return _save_snapshot(ctx, args.snapshot)
    if args.revert:
        return emit(md.revert(ctx.store))
    snap = json.loads(Path(args.against).read_text(encoding="utf-8")) if args.against else None
    p, rep = md.dry_run(ctx.vault)
    if args.apply:
        pre = md.finish(dict(rep), ctx.store, None)["problems"]
        if pre:
            raise TmError("E_STATE", "the dry run is not clean; nothing was written", problems=pre)
        rep = md.after_apply(ctx.vault, rep, md.apply(ctx.store, p))
    rep = md.finish(rep, ctx.store, snap)
    if args.json:
        emit(rep)
    else:
        _print_report(rep)
    return 0 if rep["clean"] else 1


def register(sub) -> None:
    m = sub.add_parser("migrate", help="migration helpers").add_subparsers(dest="verb", required=True)
    p = m.add_parser("dotpm", help="give the dotpm task notes the tm envelope (dry run unless --apply)")
    p.add_argument("--apply", action="store_true", help="write (refused while dotpm runs or a journal is pending)")
    p.add_argument("--snapshot", metavar="FILE", help="dump the running dotpm API to FILE (read-only)")
    p.add_argument("--against", metavar="FILE", help="compare the task store with a --snapshot FILE")
    p.add_argument("--revert", action="store_true", help="remove the envelope lines and task-settings.md")
    p.set_defaults(func=_dotpm)
    p = m.add_parser("w00", help="plan the W00 legacy wave of each task core (read-only)")
    p.add_argument("--project", help="one task core id (default: every open top-level project)")
    p.set_defaults(func=_w00)
