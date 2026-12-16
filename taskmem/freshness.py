"""Stale-server check for the long-running MCP server (stdio, started once by the client).

The server keeps the code and JSON schemas it imported at start. After the checkout is updated (git pull,
a merge into the live checkout) an old server would reject notes written by the new code with stale
E_SCHEMA errors until the user reconnects. Freshness notices that on the next tool call:

  - schema files changed (taskmem/schema/**.json): the schema caches are dropped, so the next check reads
    the new files. The server keeps working; nothing to tell the user.
  - code changed (taskmem/**.py added, removed or edited): Python cannot safely swap the imported modules,
    so every tool result carries `server_warning` until the server is restarted (reconnect with /mcp).
    The server does not exit on its own: Claude Code does not restart a stdio server that exits, its tools
    would simply be gone until /mcp.

The check is cheap (one stat per file, ~100 files) and rate-limited; a file whose stat changed is hashed,
so a checkout that rewrites a file with the same content (a branch switch and back) is not a change.
"""
from __future__ import annotations

import hashlib
import sys
import time
from collections.abc import Callable
from pathlib import Path

WARNING = ("TaskMem code changed since this MCP server started ({files}); results may use the old code. "
           "Reconnect the taskmem server with /mcp.")
INTERVAL_S = 5.0
_SKIP_DIRS = {"__pycache__"}


def _watched(root: Path) -> dict[str, Path]:
    out = {}
    for p in root.rglob("*"):
        if p.suffix not in (".py", ".json") or _SKIP_DIRS & set(p.parts) or not p.is_file():
            continue
        out[p.relative_to(root).as_posix()] = p
    return out


def _digest(p: Path) -> str | None:
    try:
        return hashlib.sha1(p.read_bytes()).hexdigest()
    except OSError:
        return None


def _stat(p: Path) -> tuple[int, int] | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _is_schema(rel: str) -> bool:
    return rel.endswith(".json") and rel.startswith("schema/")


def _default_reload() -> None:
    from .core.schema import reload_schemas
    reload_schemas()


class Freshness:
    """Fingerprint of the package at start; check() compares, reloads schemas, returns the code warning."""

    def __init__(self, root: Path, interval_s: float = INTERVAL_S,
                 on_schema_change: Callable[[], None] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.root, self.interval_s, self.clock = Path(root), interval_s, clock
        self.on_schema_change = on_schema_change or _default_reload
        self.stats: dict[str, tuple[int, int] | None] = {}
        self.hashes: dict[str, str | None] = {}
        for rel, p in _watched(self.root).items():
            self.stats[rel], self.hashes[rel] = _stat(p), _digest(p)
        self.code_changed: list[str] = []
        self.schema_reloads = 0
        self._last = clock()

    def check(self, force: bool = False) -> str | None:
        """The warning for tool results (None while the code is unchanged). Never raises."""
        now = self.clock()
        if force or now - self._last >= self.interval_s:
            self._last = now
            try:
                self._scan()
            except Exception as exc:  # noqa: BLE001 - a failed check must never break a tool call
                print(f"taskmem: freshness check failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        if not self.code_changed:
            return None
        shown = ", ".join(self.code_changed[:3]) + (" …" if len(self.code_changed) > 3 else "")
        return WARNING.format(files=shown)

    def _scan(self) -> None:
        now = _watched(self.root)
        changed = []
        for rel in sorted(set(now) | set(self.stats)):
            p = now.get(rel)
            st = _stat(p) if p else None
            if st == self.stats.get(rel) and rel in now:
                continue
            h = _digest(p) if p else None
            if h != self.hashes.get(rel):
                changed.append(rel)
            else:   # same content as the baseline (rewritten, or put back): remember the new stat
                self.stats[rel] = st
        schema = [r for r in changed if _is_schema(r)]
        if schema:
            self.on_schema_change()
            self.schema_reloads += 1
            for rel in schema:   # the server now runs on these: they are the new baseline
                if p := now.get(rel):
                    self.stats[rel], self.hashes[rel] = _stat(p), _digest(p)
                else:
                    self.stats.pop(rel, None), self.hashes.pop(rel, None)
            print(f"taskmem: schema files changed, reloaded: {', '.join(schema)}", file=sys.stderr)
        # code: compared against the start, so the warning clears if the files go back to what was loaded
        self.code_changed = [r for r in changed if not _is_schema(r)]


def with_warning(result, warning: str | None):
    """Attach the warning to a tool result: a dict gets `server_warning`, a list one more item."""
    if not warning:
        return result
    if isinstance(result, dict):
        return {**result, "server_warning": warning}
    if isinstance(result, list):
        return [*result, {"server_warning": warning}]
    return result
