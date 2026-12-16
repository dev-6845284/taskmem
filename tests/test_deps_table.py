"""scripts/deps_table.py: uv.lock parsing, runtime/dev split, OSV advisories (mocked), snapshot shape. No network."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# Not named uv.lock: GitHub's dependency graph would scan this deliberately vulnerable fixture
# and raise Dependabot alerts for it.
LOCK = ROOT / "tests" / "data" / "deps" / "fixture.uv-lock.toml"


def _load():
    spec = importlib.util.spec_from_file_location("deps_table", ROOT / "scripts" / "deps_table.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["deps_table"] = mod
    spec.loader.exec_module(mod)
    return mod


dt = _load()

VULN = {"id": "GHSA-8q59-q68h-6hv4", "summary": "Improper Input Validation in PyYAML",
        "aliases": ["CVE-2020-14343", "PYSEC-2021-142"],
        "affected": [{"package": {"name": "PyYAML", "ecosystem": "PyPI"},
                      "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "5.4"}]}]}]}
DEV_VULN = {"id": "GHSA-dev-0000", "summary": "Dev tool issue", "aliases": [], "affected": []}


def fake_fetch(vulnerable: dict[str, dict]):
    """A fetch() stand-in: PyPI JSON for any package, OSV results for the names in `vulnerable`."""
    calls = []

    def fetch(url, body=None, timeout=30):
        calls.append(url)
        if url == dt.OSV_BATCH:
            return {"results": [{"vulns": [{"id": vulnerable[q["package"]["name"]]["id"]}]}
                                if q["package"]["name"] in vulnerable else {} for q in body["queries"]]}
        if url.startswith(dt.OSV_VULN):
            vid = url.rsplit("/", 1)[1]
            return next(v for v in vulnerable.values() if v["id"] == vid)
        name = url.removeprefix(dt.PYPI + "/").split("/")[0]
        return {"info": {"version": "9.9.9" if name == "pyyaml" else "1.0.0", "license_expression": "MIT",
                         "classifiers": []}}
    fetch.calls = calls
    return fetch


def test_parse_fixture_lock():
    lock = dt.load_lock(LOCK)
    assert lock["version"] == 1
    pkgs = dt.classify(lock)
    assert "demo" not in pkgs
    assert pkgs["pyyaml"].version == "5.3.1"
    assert pkgs["web"].deps == ["idna"]


def test_runtime_and_dev_classification():
    pkgs = dt.classify(dt.load_lock(LOCK))
    scopes = {n: p.scope for n, p in pkgs.items()}
    # transitive runtime deps and requested extras count as runtime; a non-dev extra (cli) is runtime too
    assert {n for n, s in scopes.items() if s == "runtime"} == {"pyyaml", "web", "idna", "certifi", "click"}
    # idna is shared with pytest but stays runtime; dependency groups (lint) are dev
    assert {n for n, s in scopes.items() if s == "dev"} == {"pytest", "iniconfig", "colorama", "ruff"}
    assert pkgs["pyyaml"].direct and pkgs["pytest"].direct and pkgs["ruff"].direct
    assert not pkgs["idna"].direct and not pkgs["certifi"].direct


def test_osv_advisory_on_runtime_package_fails(tmp_path, capsys):
    out = tmp_path / "deps.md"
    fetch = fake_fetch({"pyyaml": VULN})
    assert dt.main(["--lock", str(LOCK), "--out", str(out)], fetch=fetch) == 1
    text = out.read_text(encoding="utf-8")
    assert "[GHSA-8q59-q68h-6hv4](https://osv.dev/vulnerability/GHSA-8q59-q68h-6hv4)" in text
    assert "Fixed in: 5.4." in text and "**9.9.9**" in text
    assert "Advisories: 1 runtime, 0 dev." in text
    assert "error: runtime advisory GHSA-8q59-q68h-6hv4" in capsys.readouterr().out
    assert sum(u == dt.OSV_BATCH for u in fetch.calls) == 1


def test_dev_advisory_is_only_a_warning(tmp_path, capsys):
    out = tmp_path / "deps.md"
    assert dt.main(["--lock", str(LOCK), "--out", str(out)], fetch=fake_fetch({"ruff": DEV_VULN})) == 0
    assert "warning: dev advisory GHSA-dev-0000" in capsys.readouterr().out
    assert "Advisories: 0 runtime, 1 dev." in out.read_text(encoding="utf-8")


def test_clean_lock_exits_zero(tmp_path):
    out = tmp_path / "deps.md"
    assert dt.main(["--lock", str(LOCK), "--out", str(out)], fetch=fake_fetch({})) == 0
    assert "| pyyaml | 5.3.1 | **9.9.9** | runtime | direct | MIT | none |" in out.read_text(encoding="utf-8")


def test_osv_failure_exits_two(tmp_path):
    def fetch(url, body=None, timeout=30):
        if url == dt.OSV_BATCH:
            raise OSError("offline")
        return {"info": {"version": "1", "license_expression": "MIT"}}
    assert dt.main(["--lock", str(LOCK), "--out", str(tmp_path / "d.md")], fetch=fetch) == 2


def test_snapshot_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    snap_path = tmp_path / "snap.json"

    def no_network(*a, **k):
        pytest.fail("--offline must not touch the network")
    assert dt.main(["--lock", str(LOCK), "--snapshot", str(snap_path), "--offline"], fetch=no_network) == 0
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap["version"] == 0 and snap["sha"] == "a" * 40 and snap["ref"] == "refs/heads/main"
    assert snap["job"] == {"correlator": "deps-table_uv-lock", "id": "42"}
    assert set(snap["detector"]) == {"name", "version", "url"} and snap["scanned"].endswith("Z")
    resolved = snap["manifests"]["uv.lock"]["resolved"]
    assert resolved["pyyaml"] == {"package_url": "pkg:pypi/pyyaml@5.3.1", "relationship": "direct",
                                  "scope": "runtime", "dependencies": []}
    assert resolved["idna"]["relationship"] == "indirect" and resolved["idna"]["scope"] == "runtime"
    assert resolved["pytest"]["scope"] == "development"
    assert resolved["pytest"]["dependencies"] == ["pkg:pypi/colorama@0.4.6", "pkg:pypi/idna@3.10",
                                                  "pkg:pypi/iniconfig@2.0.0"]


def test_purl_normalises_names():
    assert dt.purl("Typing_Extensions", "4.0") == "pkg:pypi/typing-extensions@4.0"
