"""STALE SERVER: a running MCP server reloads changed schema files and warns about changed code."""
from __future__ import annotations

import asyncio
import itertools
import json
import os
import shutil
from pathlib import Path

import pytest
from conftest import build

from taskmem import freshness, mcp_server
from taskmem.core import schema
from taskmem.freshness import Freshness, with_warning
from taskmem.mcp_server import server

PKG = Path(freshness.__file__).parent
_TICK = itertools.count(1)


def _edit(p: Path, text: str) -> None:
    """Write and move the mtime on: Windows' coarse mtime tick can leave a quick same-size rewrite's stat unchanged."""
    p.write_text(text, encoding="utf-8")
    t = p.stat().st_mtime_ns + next(_TICK) * 1_000_000_000
    os.utime(p, ns=(t, t))


def _pkg(tmp_path) -> Path:
    root = tmp_path / "pkg"
    (root / "schema/v1").mkdir(parents=True)
    (root / "a.py").write_text("X = 1\n", encoding="utf-8")
    (root / "schema/v1/x.schema.json").write_text('{"type": "object"}', encoding="utf-8")
    return root


def test_schema_change_reloads_without_a_warning(tmp_path):
    root, calls = _pkg(tmp_path), []
    f = Freshness(root, interval_s=0, on_schema_change=lambda: calls.append(1))
    assert f.check() is None and calls == []
    (root / "schema/v1/x.schema.json").write_text('{"type": "object", "required": ["a"]}', encoding="utf-8")
    assert f.check() is None and calls == [1]
    assert f.check() is None and calls == [1]          # the new file is the baseline now


def test_code_change_warns_until_restored(tmp_path):
    root = _pkg(tmp_path)
    f = Freshness(root, interval_s=0, on_schema_change=lambda: None)
    _edit(root / "a.py", "X = 2\n")
    w = f.check()
    assert w and "a.py" in w and "/mcp" in w
    _edit(root / "a.py", "X = 1\n")   # same bytes as at start (new mtime): no change
    assert f.check() is None
    (root / "b.py").write_text("", encoding="utf-8")                      # a new module counts too
    assert "b.py" in f.check()
    (root / "b.py").unlink()
    (root / "a.py").unlink()                            # and a removed one
    assert "a.py" in f.check()


def test_pycache_and_other_files_are_ignored(tmp_path):
    root = _pkg(tmp_path)
    f = Freshness(root, interval_s=0, on_schema_change=lambda: None)
    (root / "__pycache__").mkdir()
    (root / "__pycache__/a.cpython-313.py").write_text("junk", encoding="utf-8")
    (root / "notes.txt").write_text("x", encoding="utf-8")
    assert f.check() is None


def test_check_is_rate_limited(tmp_path):
    root, now = _pkg(tmp_path), [0.0]
    f = Freshness(root, interval_s=5, on_schema_change=lambda: None, clock=lambda: now[0])
    _edit(root / "a.py", "X = 2\n")
    now[0] = 4.9
    assert f.check() is None                            # within the interval: no scan
    now[0] = 5.0
    assert f.check()


def test_with_warning_shapes():
    assert with_warning({"a": 1}, None) == {"a": 1}
    assert with_warning({"a": 1}, "w") == {"a": 1, "server_warning": "w"}
    assert with_warning([1], "w") == [1, {"server_warning": "w"}]
    assert with_warning("s", "w") == "s"


@pytest.fixture
def live(tmp_path, monkeypatch):
    """The real server object, watching a copy of the package's schema folder as if it were the checkout."""
    root = tmp_path / "pkg"
    shutil.copytree(PKG / "schema", root / "schema", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "mcp_server.py").write_text("# stand-in for the server code\n", encoding="utf-8")
    monkeypatch.setattr(schema, "schema_root", lambda: root / "schema" / "v1")
    schema.reload_schemas()
    monkeypatch.setattr(mcp_server, "_FRESH", Freshness(root, interval_s=0))
    yield root
    monkeypatch.undo()
    schema.reload_schemas()


def _call(name, args):
    res = asyncio.run(server.call_tool(name, args))
    payload = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
    if payload is None:
        payload = json.loads(res.content[0].text)
    return payload.get("result", payload) if isinstance(payload, dict) else payload


def test_running_server_picks_up_a_new_schema_field(live, tmp_path, spec, monkeypatch):
    spec["fact-use-dev-eeeeee"][1]["trunk_hint"] = "new field"      # written by newer code
    monkeypatch.setenv("TASKMEM_VAULT", str(build(tmp_path / "v", spec)))
    before = _call("validate", {"scope": "all"})
    assert any("trunk_hint" in e["message"] for e in before["errors"])
    fact = live / "schema/v1/fact.schema.json"
    doc = json.loads(fact.read_text(encoding="utf-8"))
    doc["properties"]["trunk_hint"] = {"type": "string"}           # the update adds it to the schema
    fact.write_text(json.dumps(doc), encoding="utf-8")
    after = _call("validate", {"scope": "all"})
    assert after["errors"] == [] and "server_warning" not in after


def test_running_server_warns_after_a_code_change(live, tmp_path, spec, monkeypatch):
    monkeypatch.setenv("TASKMEM_VAULT", str(build(tmp_path / "v", spec)))
    assert "server_warning" not in _call("validate", {"scope": "all"})
    (live / "mcp_server.py").write_text("# updated by git pull\n", encoding="utf-8")
    res = _call("validate", {"scope": "all"})
    assert "mcp_server.py" in res["server_warning"] and "/mcp" in res["server_warning"]
    listed = asyncio.run(server.call_tool("memory_tree", {"realm": "r1"}))   # a list gets one more item
    assert json.loads(listed.content[-1].text).keys() == {"server_warning"}
    with pytest.raises(Exception) as e:                               # and errors carry it in their JSON
        asyncio.run(server.call_tool("memory_get", {"id": "fact-nope-zzzzzz"}))
    assert "server_warning" in str(e.value)
