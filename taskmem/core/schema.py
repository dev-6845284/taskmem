"""JSON Schema (draft 2020-12) loading and per-note validation, plus x-link metadata."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from functools import lru_cache
from importlib import resources
from typing import TYPE_CHECKING

from . import CONTRACT_MAJOR
from .ids import KINDS

if TYPE_CHECKING:   # jsonschema costs ~40 ms to import: loaded on the first check, not at start-up
    from jsonschema import Draft202012Validator

BASE = "https://taskmem.local/schema/v1/"
FORBIDDEN_KEYS = ("status", "pm-task", "pm-project")   # dotpm keys a tm note must not carry


@dataclass
class Finding:
    rule: str          # "schema", "I1".."I12", "sync", "dotpm", "parse", "version"
    code: str          # contract error code, e.g. E_SCHEMA / E_INVARIANT
    severity: str      # "error" | "warning"
    path: str          # vault-relative path
    message: str
    detail: str | None = None   # e.g. a diff between two versions of a note

    def to_dict(self) -> dict:
        d = asdict(self)
        if d["detail"] is None:
            del d["detail"]
        return d


def schema_root():
    """The v1 schema folder (taskmem/schema/v1). One place, so a test can point it elsewhere."""
    return resources.files("taskmem.schema").joinpath("v1")


@lru_cache(maxsize=1)
def schemas() -> dict[str, dict]:
    root = schema_root()
    out = {}
    for name in ("common", *KINDS):
        out[name] = json.loads(root.joinpath(f"{name}.schema.json").read_text(encoding="utf-8"))
    return out


@lru_cache(maxsize=1)
def _validators() -> dict[str, Draft202012Validator]:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    all_schemas = schemas()
    registry = Registry().with_resources(
        (s["$id"], Resource.from_contents(s)) for s in all_schemas.values()
    )
    return {k: Draft202012Validator(all_schemas[k], registry=registry) for k in KINDS}


def reload_schemas() -> None:
    """Drop every cached schema and validator, so the next check reads the schema files again (a
    long-running MCP server after the checkout was updated: see taskmem/freshness.py)."""
    from . import tasknotes
    from .ops import graph_export
    for cached in (schemas, _validators, tasknotes._validators, graph_export.task_link_fields):
        cached.cache_clear()


def link_fields(kind: str) -> dict[str, dict]:
    """field -> x-link spec ({target_kinds, direction, cardinality}) for a kind."""
    props = schemas()[kind].get("properties", {})
    return {f: p["x-link"] for f, p in props.items() if isinstance(p, dict) and "x-link" in p}


def allowed_states(kind: str) -> list[str]:
    return schemas()[kind]["properties"]["state"]["enum"]


def check(meta: dict, path: str = "") -> list[Finding]:
    """Schema findings for one note's frontmatter (kind dispatch, contract version)."""
    tmv = meta.get("tmv")
    if isinstance(tmv, int) and tmv > CONTRACT_MAJOR:
        return [Finding("version", "E_CONTRACT_VERSION", "error", path,
                        f"tmv {tmv} is newer than this tool ({CONTRACT_MAJOR}); run a newer tm")]
    kind = meta.get("kind")
    if kind not in KINDS:
        return [Finding("schema", "E_SCHEMA", "error", path, f"unknown kind {kind!r}")]
    findings = []
    for err in sorted(_validators()[kind].iter_errors(meta), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in err.absolute_path) or "(root)"
        findings.append(Finding("schema", "E_SCHEMA", "error", path, f"{where}: {err.message}"))
    return findings
