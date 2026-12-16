"""Code rules (Design.md §15.8) that ruff cannot check: module and function size."""
from __future__ import annotations

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "taskmem"
MAX_MODULE_LINES = 400
MAX_FUNCTION_LINES = 50


def _sources():
    return sorted(PKG.rglob("*.py"))


def test_modules_are_small():
    big = {p.relative_to(PKG).as_posix(): n for p in _sources()
           if (n := len(p.read_text(encoding="utf-8").splitlines())) > MAX_MODULE_LINES}
    assert big == {}, f"modules over {MAX_MODULE_LINES} lines: split them by responsibility"


def test_functions_are_short():
    long = []
    for p in _sources():
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                n = node.end_lineno - node.lineno + 1
                if n > MAX_FUNCTION_LINES:
                    long.append(f"{p.relative_to(PKG).as_posix()}:{node.lineno} {node.name} ({n} lines)")
    assert long == [], f"functions over {MAX_FUNCTION_LINES} lines: {long}"


# ops that write files other than notes, without Store/TaskStore: backup archives, .obsidian/graph.json, .tm state
RAW_WRITERS = {"backup.py", "graph.py", "schedule.py", "topology_dismiss.py"}
RAW_WRITE = ("write_text(", "write_bytes(", "os.replace(", ".rename(", "mkstemp(")


def test_ops_write_notes_only_through_the_stores():
    """B2: notes (tm and task notes) are written by Store / TaskStore only, never by an op directly."""
    bad = [f"{p.name}: {call}" for p in sorted((PKG / "core" / "ops").glob("*.py")) if p.name not in RAW_WRITERS
           for call in RAW_WRITE if call in p.read_text(encoding="utf-8")]
    assert bad == []


DOTPM_IMPORTERS = {"core/ops/migrate_dotpm.py"}   # B4: the read-only snapshot for `tm migrate dotpm`


def test_only_the_migration_imports_the_dotpm_client():
    """B3: everything runs on the task store; core/dotpm.py (DotpmClient) is kept for the migration only."""
    bad = []
    for p in _sources():
        rel = p.relative_to(PKG).as_posix()
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and rel not in DOTPM_IMPORTERS | {"core/dotpm.py"}:
                names = {a.name for a in node.names}
                if (node.module or "").split(".")[-1] == "dotpm" or {"dotpm", "DotpmClient"} & names:
                    bad.append(f"{rel}:{node.lineno}")
    assert bad == []
