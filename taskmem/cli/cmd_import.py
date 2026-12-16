"""`tm import <file>`: bring another memory system's export (taskmem.import/1 JSON or JSONL) into a realm.

Dry run by default; `--apply` takes a verified backup first. See docs/memory-import-design.md.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..core.ops.adapters import load_config
from ..core.ops.import_run import import_file, import_source
from .common import Ctx, emit, fail


def _saver(path: str):
    def save(doc: dict) -> None:
        Path(path).expanduser().write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return save


def _import(args, ctx: Ctx) -> int:
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8")) if args.plan else None
    if args.adapter:
        return emit(import_source(ctx.store, args.file, args.adapter, args.realm,
                                  config=load_config(args.adapter_config), plan=plan, apply=args.apply,
                                  backup_dir=args.backup_dir,
                                  on_document=_saver(args.save_doc) if args.save_doc else None))
    if args.adapter_config or args.save_doc:
        return fail("--adapter-config and --save-doc need --adapter")
    return emit(import_file(ctx.store, args.file, args.realm, plan=plan, apply=args.apply,
                            backup_dir=args.backup_dir))


def register(sub) -> None:
    p = sub.add_parser("import", help="import a taskmem.import/1 document (dry run unless --apply)")
    p.add_argument("file", help="interchange document (.json, or .jsonl: header line + one item per line); "
                                "with --adapter: the source folder or export file")
    p.add_argument("--realm", required=True, help="realm to import into (never taken from the file)")
    p.add_argument("--plan", help='routing plan JSON: {"facts": {source_id: branch}, '
                                  '"topics": {source_id: branch | {"create": trunk}}, "new_branch_trunk": '
                                  'trunk, "unplaced": "new_branch" | "need_branch"}; unplaced facts default '
                                  'to a new branch')
    p.add_argument("--apply", action="store_true", help="write (after a verified backup); default is a dry run")
    p.add_argument("--adapter", choices=["claude-memory", "markdown", "json-export"],
                   help="build the document from the source with a reference adapter (source only read)")
    p.add_argument("--adapter-config", help="adapter config JSON (json-export field mapping, markdown options)")
    p.add_argument("--save-doc", help="with --adapter: also write the emitted document here for review")
    p.add_argument("--backup-dir", help="where the pre-import backup goes (default: tm backup's directory)")
    p.set_defaults(func=_import)
