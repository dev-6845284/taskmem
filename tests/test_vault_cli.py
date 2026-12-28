"""`tm vault …` (docs/vaults.md): every write goes to the tmp registry only, never to a vault folder; `resolve
--json` is the shape TRAM Kit reads."""
from __future__ import annotations

import json
import os

import pytest

from taskmem import cli
from taskmem.core import vaults as vr


@pytest.fixture
def tmp_path(tmp_path):
    """Resolved (Windows runners hand out 8.3 short names; the registry stores resolved paths)."""
    return tmp_path.resolve()


@pytest.fixture
def tm(tmp_path, monkeypatch, capsys):
    for var in ("TASKMEM_VAULT", "DOTPM_VAULT", "TASKMEM_VAULT_NAME", "ORCA_WORKSPACE_ID", vr.LAUNCHED_BY):
        monkeypatch.delenv(var, raising=False)

    def run(*argv, code=0):
        got = cli.main(list(argv))
        out = capsys.readouterr()
        assert got == code, out
        return json.loads(out.out) if "--json" in argv and out.out.strip() else out
    return run


def _folders(tmp_path, *names):
    out = []
    for n in names:
        (tmp_path / n).mkdir()
        out.append(str(tmp_path / n))
    return out


def test_add_list_bind_allow_deny_rm(tm, tmp_path):
    main, client, proj = _folders(tmp_path, "main", "client", "proj")
    (tmp_path / "client" / "note.md").write_text("keep", encoding="utf-8")
    assert tm("vault", "list", "--json")["exists"] is False
    assert tm("vault", "add", "main", main, "--json")["default"] == "main"
    tm("vault", "add", "client", client, "--private")
    assert tm("vault", "bind", proj, "client", "--json")["allow_added"] is True
    tm("vault", "allow", "client", "orca-repo:r1")
    listed = {v["name"]: v for v in tm("vault", "list", "--cwd", main, "--json")["vaults"]}
    assert listed["client"]["allow"] == [proj, "orca-repo:r1"] and listed["client"]["bound"] == [proj]
    assert listed["client"]["allowed_here"] is False and listed["main"]["default"] is True
    assert tm("vault", "deny", "client", "orca-repo:r1", "--json")["allow"] == [proj]
    tm("vault", "deny", "client", "orca-repo:r1", code=3)
    res = tm("vault", "rm", "client", "--json")
    assert res["unbound"] == [proj]
    assert (tmp_path / "client" / "note.md").read_text(encoding="utf-8") == "keep"   # rm never touches the folder
    assert set(vr.load()["vaults"]) == {"main"} and vr.load()["bind"] == {}


def test_global_json_flag_works_too(tm, tmp_path):
    (main,) = _folders(tmp_path, "main")
    tm("vault", "add", "main", main)
    assert tm("--json", "vault", "list")["default"] == "main"


def test_add_errors(tm, tmp_path):
    (main,) = _folders(tmp_path, "main")
    tm("vault", "add", "main", str(tmp_path / "missing"), code=3)
    tm("vault", "add", "Bad", main, code=2)
    tm("vault", "add", "main", main)
    tm("vault", "add", "main", main, code=2)
    tm("vault", "allow", "ghost", main, code=3)
    tm("vault", "allow", "main", "relative/dir", code=0)   # made absolute: the current folder + relative/dir
    tm("vault", "bind", main, code=2)                       # neither a name nor --clear


def test_ssh_vault_and_default(tm, tmp_path):
    (main,) = _folders(tmp_path, "main")
    tm("vault", "add", "main", main)
    v = tm("vault", "add", "far", "~/vaults/main", "--ssh", "me@pc", "--tm", "~/tm", "--json")["vault"]
    assert v == {"backend": "ssh", "host": "me@pc", "path": "~/vaults/main", "tm": "~/tm"}
    tm("vault", "default", "far")
    r = tm("vault", "resolve", "--cwd", main, "--json")
    assert (r["name"], r["backend"], r["path"], r["remote"]) == (
        "far", "ssh", "~/vaults/main", {"host": "me@pc", "tm": "~/tm", "mcp": None})


def test_resolve_json_shape(tm, tmp_path, monkeypatch):
    main, client, proj = _folders(tmp_path, "main", "client", "proj")
    tm("vault", "add", "main", main)
    tm("vault", "add", "client", client, "--private")
    tm("vault", "bind", proj, "client")
    monkeypatch.setenv("ORCA_WORKSPACE_ID", f"repo-9::{proj}")
    r = tm("vault", "resolve", "--cwd", proj, "--json")
    assert set(r) == {"name", "path", "private", "backend", "remote", "registered", "rule", "source", "allowed",
                      "reason", "context", "registry"}
    assert (r["name"], r["path"], r["private"], r["rule"], r["source"], r["allowed"]) == (
        "client", client, True, "bind", proj, True)
    assert r["context"]["orca_repo"] == "repo-9" and r["registry"]["exists"] is True
    denied = tm("vault", "resolve", "--cwd", main, "--vault", "client", "--json")
    assert (denied["rule"], denied["allowed"]) == ("explicit", False) and "tm vault allow client" in denied["reason"]
    assert "DENIED" in tm("vault", "resolve", "--cwd", main, "--vault", "client").out


def test_resolve_without_registry_reports_the_env_vault(tm, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKMEM_VAULT", str(tmp_path))
    r = tm("vault", "resolve", "--json")
    assert (r["name"], r["path"], r["rule"], r["allowed"]) == (None, str(tmp_path), "env", True)
    assert not (tmp_path / "route-home" / "vaults.json").exists()


def test_import_route(tm, tmp_path):
    (local,) = _folders(tmp_path, "local")
    home = tmp_path / "route-home"
    home.mkdir(exist_ok=True)
    (home / "route.json").write_text(json.dumps({"mode": "remote", "local": {"vault": local}, "remote": {
        "host": "me@pc", "vault": "~/v", "tm": "~/tm", "mcp": "~/mcp"}}), encoding="utf-8")
    r = tm("vault", "import-route", "--json")
    assert (r["added"], r["default"]) == (["main", "remote"], "remote")
    reg = vr.load()
    assert reg["vaults"]["remote"] == {"backend": "ssh", "host": "me@pc", "path": "~/v", "tm": "~/tm", "mcp": "~/mcp"}
    assert tm("vault", "import-route", "--json")["skipped"] == ["main", "remote"]


def test_writes_refused_inside_mcp_env(tm, tmp_path, monkeypatch):
    (main,) = _folders(tmp_path, "main")
    monkeypatch.setenv(vr.LAUNCHED_BY, "orca-tram")
    tm("vault", "add", "main", main, code=2)
    assert not os.path.exists(tmp_path / "route-home" / "vaults.json")
