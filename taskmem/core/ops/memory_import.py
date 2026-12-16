"""`tm memory import`: Claude Code auto-memory into a realm (Design.md §11 P1, §15 item 5).

A thin wrapper since MEMORY IMPORT B2: the claude_memory adapter turns the directory into a
taskmem.import/1 document and `import_run.import_document` writes it; this module keeps the old call
and report shape. Routing is explicit (`plan` maps file name → branch; without it a new file is
`need_branch` with candidates); re-running updates changed files and skips the rest; the source is
only read. Unlike `tm import --apply`, no backup is taken (unchanged behaviour). MEMORY IMPORT v2 left this
wrapper on the v1 rules on purpose: unplaced files stay `need_branch` (no default new branch) and the
candidates are the unfiltered top 3, so its report is unchanged.
"""
from __future__ import annotations

from pathlib import Path

from ..errors import TmError
from ..store import Store
from .adapters.claude_memory import dir_hash, to_document
from .import_run import import_document

__all__ = ["dir_hash", "memory_import"]
_ROW_KEYS = ("title", "type", "source", "fact", "branch", "status", "candidates")


def memory_import(store: Store, src: str | Path, realm: str, plan: dict[str, str] | None = None,
                  apply: bool = False) -> dict:
    """Dry run (default) or apply. `plan` maps source file name → branch (basename or id)."""
    src = Path(src).expanduser()
    if not src.is_dir():
        raise TmError("E_NOT_FOUND", f"no memory directory {src}")
    before = dir_hash(src)
    res = import_document(store, to_document(src), realm, plan={"facts": plan or {}, "unplaced": "need_branch"},
                          apply=apply, backup=False, min_score=0)
    if dir_hash(src) != before:  # never expected: the import only reads
        raise TmError("E_INVARIANT", f"source directory {src} changed during import")
    rows = [{"file": r["source_id"], **{k: r[k] for k in _ROW_KEYS if k in r}} for r in res["facts"]]
    return {"source": str(src), "realm": realm, "applied": apply, "source_sha1": before,
            "counts": res["counts"]["facts"], "files": rows}
