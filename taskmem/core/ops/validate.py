"""`validate` op: schema + invariants over tm notes and task notes (I14), sync conflicts, plus the legacy
report-only findings on task-note shapes that break links (result key `dotpm`, §9.4).
`fix=True` first applies the safe repairs (ops/repair.py), then validates the result."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .. import invariants, taskinvariants
from ..conflicts import conflict_findings
from ..schema import Finding
from ..schema import check as schema_check
from ..vault import VaultIndex, load
from ..vaultmeta import RECORD, versions
from ..vaultmeta import finding as version_finding
from . import repair
from .reserve import double_claim_findings
from .sweep import stale_findings

_COPY_RE = re.compile(r"^(.*) (\d+)$")
# dotpm slugs `:` and `/` itself; these survive into the file name / link and break it (F9)
_LINK_BREAKING = set("#^[]|")


def dotpm_findings(idx: VaultIndex) -> list[Finding]:
    """Task-note shapes that break links (`#` names, ` 1.md` copies, empty files). Warnings, report only."""
    out = []
    by_folder = defaultdict(set)
    for item in idx.task_files:
        by_folder[str(Path(item.path).parent)].add(item.basename)
    for item in idx.task_files:
        if "#" in item.basename:
            out.append(Finding("dotpm", "E_SCHEMA", "warning", item.path,
                               "file name contains '#': wikilinks break on it (F9); "
                               f"suggest dotpm update {item.id or '<id>'} --title '<title without #>'"))
        elif item.kind in ("task", "project") and set(item.title) & _LINK_BREAKING:
            bad = " ".join(sorted(set(item.title) & _LINK_BREAKING))
            out.append(Finding("dotpm", "E_SCHEMA", "warning", item.path,
                               f"title {item.title!r} has link-breaking characters: {bad}"))
        m = _COPY_RE.match(item.basename)
        if m and m.group(1) in by_folder[str(Path(item.path).parent)]:
            out.append(Finding("dotpm", "E_SCHEMA", "warning", item.path,
                               f"slug collision with {m.group(1)}.md (F10); give the task a distinct title"))
        if item.size == 0:
            out.append(Finding("dotpm", "E_SCHEMA", "warning", item.path, "empty (0-byte) note"))
    return out


def _in_scope(path: str, scope: str) -> bool:
    if scope in ("all", "", None):
        return True
    if "/" in scope or scope.endswith(".md"):
        return path.startswith(scope.rstrip("/"))
    return path.startswith(f"TaskMem/{scope}/")


def validate(vault, scope: str = "all", fix: bool = False, now: datetime | None = None,
             include_dotpm: bool = True) -> dict:
    whole = scope in ("all", "", None)
    fixed, not_fixed = (repair.run(Path(vault), lambda rel: _in_scope(rel, scope), now, vault_wide=whole)
                        if fix else ([], []))
    idx = load(Path(vault))
    findings: list[Finding] = []
    for rel, msg in idx.parse_errors:
        findings.append(Finding("parse", "E_SCHEMA", "error", rel, msg))
    for note in idx.tm.values():
        findings.extend(schema_check(note.meta, idx.rel(note.path)))
    findings.extend(invariants.check(idx, now))
    findings.extend(taskinvariants.check(idx))
    findings.extend(stale_findings(idx, now))
    findings.extend(double_claim_findings(idx, now))
    tm_conflicts, dotpm_conflicts = conflict_findings(idx)
    vf = version_finding(Path(vault))
    if vf:
        findings.append(Finding("version", vf[0], vf[1], RECORD.as_posix(), vf[2]))
    findings = [f for f in findings + tm_conflicts if _in_scope(f.path, scope)]
    dotpm = dotpm_findings(idx) + dotpm_conflicts if include_dotpm and whole else []
    return {
        "vault": str(idx.root),
        "scope": scope,
        "tm_notes": sum(1 for n in idx.tm.values() if _in_scope(idx.rel(n.path), scope)),
        "dotpm_notes": len(idx.task_items),     # task notes (key kept for the result contract)
        "errors": [f.to_dict() for f in findings if f.severity == "error"],
        "warnings": [f.to_dict() for f in findings if f.severity == "warning"],
        "dotpm": [f.to_dict() for f in dotpm],
        "fixed": fixed,
        "not_fixed": not_fixed,
        "versions": versions(Path(vault)),
    }
