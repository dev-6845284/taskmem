"""Shared pieces of the `tm` commands: the lazy command context and input/output helpers."""
from __future__ import annotations

import json
import sys
from functools import cached_property
from pathlib import Path

from ..core.store import Store
from ..core.taskstore import TaskStore
from ..core.vault import vault_path


class Ctx:
    """What a command handler needs, built on first use (`tm version` never resolves a vault)."""

    def __init__(self, args):
        self.args = args

    @cached_property
    def vault(self) -> Path:
        return vault_path(self.args.vault)

    @cached_property
    def store(self) -> Store:
        return Store(self.vault)

    @cached_property
    def client(self) -> TaskStore:
        """The task store, on the same Store (one lock owner per process)."""
        return TaskStore(self.store)


def emit(obj, as_json: bool = True) -> int:
    """Print a result (JSON, or one line per session node in plain mode). Returns exit code 0."""
    if as_json or not isinstance(obj, (dict, list)):
        print(json.dumps(obj, ensure_ascii=False, indent=2) if not isinstance(obj, str) else obj)
        return 0
    for r in obj if isinstance(obj, list) else [obj]:
        if "node" in r:
            extra = f" parent={r['parent']}" if r.get("parent") else ""
            print(f"{r['node']:44} {r.get('state', ''):6} task={r.get('task_id') or '-'}{extra}")
        else:
            print(json.dumps(r, ensure_ascii=False))
    return 0


def fail(message: str) -> int:
    """A usage error the parser cannot express: print it and return exit code 2."""
    print(message, file=sys.stderr)
    return 2


def read_text(value: str | None) -> str | None:
    """Markdown argument: '-' reads stdin; None stays None."""
    if value is None:
        return None
    return sys.stdin.read() if value == "-" else value


def read_file_arg(value: str | None) -> str | None:
    """A file path, or '-' for stdin."""
    if value is None:
        return None
    return sys.stdin.read() if value == "-" else Path(value).read_text(encoding="utf-8")


def json_arg(value: str):
    """JSON from stdin (-), a file path, or an inline JSON string."""
    if value == "-":
        return json.loads(sys.stdin.read())
    path = Path(value)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return json.loads(value)


def csv_arg(value: str | None) -> list[str]:
    return [x.strip() for x in (value or "").split(",") if x.strip()]
