"""TRUNK SCHEMA: a trunk carrying the fields the cluster tools write (keywords_lt from cluster_keywords,
tags from cluster_tag, task_cores from task_core_place) passes validate via the ops call, the CLI and the
MCP tool. Regression for a usage report of E_SCHEMA "unevaluated properties" on those fields, which came
from a server process started before the fields were added to trunk.schema.json (schemas are cached per
process): reconnecting the MCP server fixes it."""
from __future__ import annotations

import asyncio
import json

from conftest import build

from taskmem import cli
from taskmem.core.ops.validate import validate
from taskmem.mcp_server import server

TRUNK = "trunk-dev-cccccc"


def _cluster_trunk(spec) -> dict:
    spec[TRUNK][1].update({"keywords_lt": ["kūrimas", "kodas"], "tags": ["tm/c/dev-work"],
                           "task_cores": ["[[Core]]"]})
    spec["realm-r1-aaaaaa"][1]["task_cores"] = []       # one note lists a core: the trunk now
    return spec


def _payload(res) -> dict:
    payload = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
    if payload is None:
        payload = json.loads(res.content[0].text)
    return payload.get("result", payload) if "errors" not in payload else payload


def test_trunk_cluster_fields_pass_ops_validate(tmp_path, spec):
    root = build(tmp_path / "v", _cluster_trunk(spec))
    res = validate(root)
    assert res["errors"] == [] and not [w for w in res["warnings"] if TRUNK in w["path"]]


def test_trunk_cluster_fields_pass_cli_validate(tmp_path, spec):
    root = build(tmp_path / "v", _cluster_trunk(spec))
    assert cli.main(["--vault", str(root), "validate"]) == 0


def test_trunk_cluster_fields_pass_mcp_validate(tmp_path, spec, monkeypatch):
    root = build(tmp_path / "v", _cluster_trunk(spec))
    monkeypatch.setenv("TASKMEM_VAULT", str(root))
    payload = _payload(asyncio.run(server.call_tool("validate", {"scope": "all"})))
    assert payload["errors"] == [] and not [w for w in payload["warnings"] if TRUNK in w["path"]]


def test_trunk_unknown_field_still_rejected(tmp_path, spec):
    spec[TRUNK][1]["colour"] = "red"
    root = build(tmp_path / "v", spec)
    errs = validate(root)["errors"]
    assert any(e["code"] == "E_SCHEMA" and "colour" in e["message"] for e in errs)
