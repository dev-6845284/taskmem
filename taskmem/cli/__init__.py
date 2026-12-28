"""`tm` command line. Hooks and humans use it; it calls the same core ops as the MCP server.

Each command group lives in a `cmd_*` module whose `register(sub)` adds its parsers and sets
`func(args, ctx) -> exit code` on each; `main` only parses, dispatches and reports TmErrors.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import sys

from ..core.errors import TmError
from .common import Ctx

GROUP_NAMES = ("cmd_admin", "cmd_session", "cmd_memory", "cmd_task", "cmd_migrate", "cmd_upkeep", "cmd_backup",
               "cmd_cluster", "cmd_export", "cmd_import", "cmd_upgrade", "cmd_hooks",
               "cmd_vault")


def groups() -> list:
    """The command group modules, imported on first use: `tm hook` (before every tool call) skips them."""
    return [importlib.import_module(f"{__name__}.{name}") for name in GROUP_NAMES]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tm", description="TaskMem tool")
    parser.add_argument("--vault", help="vault path (else TASKMEM_VAULT, then DOTPM_VAULT)")
    parser.add_argument("--json", action="store_true", help="print JSON")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for group in groups():
        group.register(sub)
    return parser


def _report(exc: TmError, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"error": exc.to_dict()}), file=sys.stderr)
        return exc.exit_code
    print(f"tm: {exc.code}: {exc.message}", file=sys.stderr)
    for prob in exc.data.get("problems") or []:
        print(f"  - {prob}", file=sys.stderr)
    for c in exc.data.get("candidates") or []:
        print(f"  candidate {c['branch']} (score {c['score']}): {c['title']}", file=sys.stderr)
    return exc.exit_code


def _utf8_stdio() -> None:
    """JSON output keeps non-ASCII text (ensure_ascii=False); a Windows pipe would otherwise encode it with
    the ANSI code page and fail on characters outside it."""
    for stream in (sys.stdout, sys.stderr):
        if (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
            with contextlib.suppress(AttributeError, ValueError, OSError):
                stream.reconfigure(encoding="utf-8")


def _hook_fast(argv: list[str]) -> int | None:
    """`tm hook [--client C] <event>` without the full parser (it imports every command group, ~50 ms);
    None when the arguments need the full parser (help, an unknown event or option)."""
    from .. import hooks
    rest, client = list(argv), "claude"
    if rest[:1] == ["--client"] and len(rest) >= 2:
        client, rest = rest[1], rest[2:]
    if len(rest) != 1 or rest[0] not in hooks.EVENTS or client not in hooks.CLIENTS:
        return None
    return hooks.run(rest[0], None, client=client)


def main(argv=None) -> int:
    if argv is None:   # the `tm` entry point; in-process callers (tests) keep their own streams
        _utf8_stdio()
    raw = sys.argv[1:] if argv is None else list(argv)
    if raw[:1] == ["hook"] and (code := _hook_fast(raw[1:])) is not None:
        return code
    args = build_parser().parse_args(argv)
    try:
        return args.func(args, Ctx(args))
    except TmError as exc:
        return _report(exc, args.json)


if __name__ == "__main__":
    sys.exit(main())
