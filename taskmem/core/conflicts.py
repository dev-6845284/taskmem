"""Sync conflicts (Design.md §9.4, §9.5): Syncthing conflict copies and duplicate ids are reported
with a diff of the two versions, never merged; a human or an agent decides which one stays."""
from __future__ import annotations

import difflib
from pathlib import Path

from .schema import Finding
from .tasknotes import PROJECTS_DIR
from .vault import TM_DIR, VaultIndex

MAX_DIFF_LINES = 60


def diff(root: Path, a: str, b: str) -> str:
    """Unified diff of two vault-relative files (clipped); '' when one is missing or unreadable."""
    try:
        ta = (root / a).read_text(encoding="utf-8").splitlines()
        tb = (root / b).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return ""
    lines = list(difflib.unified_diff(ta, tb, a, b, lineterm="", n=1))
    if len(lines) > MAX_DIFF_LINES:
        lines = lines[:MAX_DIFF_LINES] + [f"… {len(lines) - MAX_DIFF_LINES} more diff lines"]
    return "\n".join(lines)


def conflict_findings(idx: VaultIndex) -> tuple[list[Finding], list[Finding]]:
    """(findings, legacy) for every `*.sync-conflict-*` copy: copies under TaskMem/ and Projects/ (task notes,
    which tm owns now) are errors; `legacy` (warnings) stays for copies elsewhere and is empty today."""
    tm, dotpm = [], []
    for copy, original in idx.conflicts:
        exists = (idx.root / original).exists()
        msg = (f"sync conflict copy of {original}; compare, keep one version, delete the other"
               if exists else f"sync conflict copy; the original {original} is missing (rename the copy back)")
        is_tm = copy.startswith((f"{TM_DIR}/", f"{PROJECTS_DIR}/"))
        f = Finding("sync", "E_CONFLICT", "error" if is_tm else "warning", copy, msg,
                    diff(idx.root, original, copy) if exists else None)
        (tm if is_tm else dotpm).append(f)
    return tm, dotpm
