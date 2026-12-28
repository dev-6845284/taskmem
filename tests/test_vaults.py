"""The vault registry and its resolver (docs/vaults.md): schema and clear errors, resolution order, worktree
mapping, allow rules for private vaults, no registry = the old behaviour. Every registry lives in a tmp folder
(TASKMEM_ROUTE_HOME, set per test by conftest)."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from taskmem.core import vault_resolve as rs
from taskmem.core import vaults as vr
from taskmem.core.errors import TmError


@pytest.fixture
def tmp_path(tmp_path):
    """Resolved (Windows runners hand out 8.3 short names; the registry stores resolved paths)."""
    return tmp_path.resolve()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Two local vaults, one private, and two project folders; no TASKMEM_* vault variables."""
    for var in ("TASKMEM_VAULT", "DOTPM_VAULT", "TASKMEM_VAULT_NAME", "ORCA_WORKSPACE_ID", vr.LAUNCHED_BY):
        monkeypatch.delenv(var, raising=False)
    w = {k: tmp_path / k for k in ("main", "client", "proj", "other")}
    for p in w.values():
        p.mkdir()
    reg = vr.empty()
    vr.add_vault(reg, "main", {"path": str(w["main"])})
    vr.add_vault(reg, "client", {"path": str(w["client"]), "private": True, "allow": [str(w["proj"])]})
    w["reg"] = reg
    return w


def res(world, **kw):
    kw.setdefault("env", {})
    return rs.resolve(registry=world["reg"], **kw)


# ---- schema ---------------------------------------------------------------------------------
def test_problems_name_each_mistake():
    bad = {"version": 2, "default": "nope", "vaults": {"Bad Name": {}, "a": {"path": "/x", "backend": "ftp",
           "colour": 1, "allow": ["rel/dir", "orca-repo:"]}, "s": {"path": "/x", "backend": "ssh"}},
           "bind": {"/x": "ghost"}, "extra": 1}
    probs = vr.problems(bad)
    for want in ("unknown key 'extra'", "version must be 1", "default 'nope'", "vault name 'Bad Name'",
                 "backend must be one of", "unknown key 'colour'", "'rel/dir': the folder must be absolute",
                 "needs a repo id", "an ssh vault needs host", "bind '/x': 'ghost'"):
        assert any(want in p for p in probs), (want, probs)
    assert vr.problems(vr.empty()) == []


def test_load_missing_is_none_and_broken_is_a_clear_error(tmp_path):
    f = tmp_path / "vaults.json"
    assert vr.load(f) is None
    f.write_text("{not json", encoding="utf-8")
    with pytest.raises(TmError) as e:
        vr.load(f)
    assert e.value.code == "E_VAULT_REGISTRY" and "not valid JSON" in e.value.message
    f.write_text(json.dumps({"version": 1, "vaults": {"x": {}}}), encoding="utf-8")
    with pytest.raises(TmError) as e:
        vr.load(f)
    assert e.value.data["problems"] == ["vault 'x': path is required"]


def test_save_is_atomic_keeps_a_backup_and_mode_600(tmp_path, monkeypatch):
    monkeypatch.delenv(vr.LAUNCHED_BY, raising=False)
    f = tmp_path / "home" / "vaults.json"
    reg = vr.add_vault(vr.empty(), "main", {"path": str(tmp_path)})
    vr.save(reg, f)
    first = f.read_text(encoding="utf-8")
    vr.add_vault(reg, "two", {"path": str(tmp_path)})
    vr.save(reg, f)
    assert (f.parent / "vaults.json.bak").read_text(encoding="utf-8") == first
    assert vr.load(f)["vaults"].keys() == {"main", "two"}
    if sys.platform != "win32":
        assert f.stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in f.parent.iterdir()) == ["vaults.json", "vaults.json.bak"]   # no temp left


def test_save_refuses_invalid_and_inside_an_mcp_environment(tmp_path, monkeypatch):
    f = tmp_path / "vaults.json"
    with pytest.raises(TmError) as e:
        vr.save({**vr.empty(), "default": "ghost"}, f)
    assert e.value.code == "E_VAULT_REGISTRY" and not f.exists()
    monkeypatch.setenv(vr.LAUNCHED_BY, "orca-tram")
    with pytest.raises(TmError) as e:
        vr.save(vr.empty(), f)
    assert e.value.code == "E_STATE" and not f.exists()


# ---- resolution order -----------------------------------------------------------------------
def test_order_explicit_name_pin_bind_env_default(world):
    world["reg"]["bind"][str(world["proj"])] = "client"
    cwd = world["proj"] / "sub"
    cwd.mkdir()
    env = {"TASKMEM_VAULT": str(world["main"]), "TASKMEM_VAULT_NAME": "main"}
    assert (r := res(world, explicit="client", cwd=cwd, env=env)).rule == "explicit" and r.name == "client"
    assert (r := res(world, cwd=cwd, env=env, pinned="client")).rule == "env-name" and r.name == "main"
    assert (r := res(world, cwd=cwd, env={"TASKMEM_VAULT": str(world["main"])}, pinned="main")).rule == "pin"
    r = res(world, cwd=cwd, env={"TASKMEM_VAULT": str(world["main"])})
    assert (r.rule, r.name, r.source, r.allowed) == ("bind", "client", str(world["proj"]), True)
    r = res(world, cwd=world["other"], env={"TASKMEM_VAULT": str(world["client"])})
    assert (r.rule, r.name, r.source, r.allowed) == ("env", "client", "TASKMEM_VAULT", False)   # still checked
    r = res(world, cwd=world["other"])
    assert (r.rule, r.name, r.path) == ("default", "main", str(world["main"]))


def test_bind_beats_taskmem_vault_only_with_a_registry(world, tmp_path):
    """Owner decision: a bind wins over TASKMEM_VAULT (an MCP entry with a fixed TASKMEM_VAULT follows the
    registry); with no registry TASKMEM_VAULT is used as is."""
    world["reg"]["bind"][str(world["proj"])] = "client"
    env = {"TASKMEM_VAULT": str(world["main"])}
    r = res(world, cwd=world["proj"], env=env)
    assert (r.name, r.rule, r.allowed) == ("client", "bind", True)
    r = rs.resolve(cwd=world["proj"], env=env, registry_file=tmp_path / "absent.json")
    assert (r.name, r.path, r.rule, r.allowed) == (None, str(world["main"]), "env", True)


def test_longest_bind_prefix_wins_and_matches_whole_parts(world, tmp_path):
    inner = world["proj"] / "inner"
    inner.mkdir()
    (tmp_path / "proj-x").mkdir()
    world["reg"]["bind"] = {str(world["proj"]): "client", str(inner): "main"}
    assert res(world, cwd=inner).name == "main"
    assert res(world, cwd=world["proj"]).name == "client"
    assert res(world, cwd=tmp_path / "proj-x").rule == "default"   # proj is not a prefix of proj-x


def test_explicit_path_maps_to_its_registry_name(world):
    r = res(world, explicit=str(world["client"]), cwd=world["other"])
    assert (r.name, r.registered, r.private, r.allowed) == ("client", True, True, False)


def test_unknown_name_is_an_error(world):
    with pytest.raises(TmError) as e:
        res(world, env={"TASKMEM_VAULT_NAME": "ghost"})
    assert e.value.code == "E_VAULT_UNKNOWN" and "known: client, main" in e.value.message


def test_no_registry_is_the_old_behaviour(tmp_path):
    f = tmp_path / "absent.json"
    r = rs.resolve(env={"TASKMEM_VAULT": str(tmp_path)}, registry_file=f, cwd=tmp_path)
    assert (r.name, r.path, r.rule, r.allowed, r.registry["exists"]) == (None, str(tmp_path), "env", True, False)
    assert rs.resolve(explicit=str(tmp_path), env={"TASKMEM_VAULT": "/elsewhere"}, registry_file=f).rule == "explicit"
    r = rs.resolve(env={}, registry_file=f)
    assert r.path is None and not r.allowed and "no vault" in r.reason
    with pytest.raises(TmError) as e:
        rs.resolve(env={"TASKMEM_VAULT_NAME": "main"}, registry_file=f)
    assert e.value.code == "E_VAULT_UNKNOWN"


def test_broken_registry_falls_back_to_the_env_path_only(tmp_path):
    f = tmp_path / "vaults.json"
    f.write_text("[]", encoding="utf-8")
    r = rs.resolve(env={"TASKMEM_VAULT": str(tmp_path)}, registry_file=f)
    assert r.path == str(tmp_path) and r.allowed and r.registry["error"]["code"] == "E_VAULT_REGISTRY"
    with pytest.raises(TmError) as e:
        rs.resolve(env={}, registry_file=f)
    assert e.value.code == "E_VAULT_REGISTRY"


# ---- allow rules ----------------------------------------------------------------------------
def test_private_vault_allowed_by_folder_prefix_only(world):
    sub = world["proj"] / "deep" / "er"
    sub.mkdir(parents=True)
    assert res(world, explicit="client", cwd=sub).allowed
    r = res(world, explicit="client", cwd=world["other"])
    assert not r.allowed and f"tm vault allow client {world['other']}" in r.reason
    with pytest.raises(TmError) as e:
        r.require()
    assert e.value.code == "E_VAULT_DENIED"
    assert res(world, explicit="main", cwd=world["other"]).require() == world["main"]


def test_private_vault_allowed_by_orca_repo_id(world):
    world["reg"]["vaults"]["client"]["allow"].append("orca-repo:abc-123")
    env = {"ORCA_WORKSPACE_ID": f"abc-123::{world['other']}"}
    r = res(world, explicit="client", cwd=world["other"], env=env)
    assert r.allowed and r.reason == "private; allowed by orca-repo:abc-123" and r.context.orca_repo == "abc-123"
    assert not res(world, explicit="client", cwd=world["other"], env={"ORCA_WORKSPACE_ID": "zzz::/x"}).allowed


def test_bot_entry_and_home_or_root_never_match_a_folder_entry(world, tmp_path, monkeypatch):
    bot = tmp_path / "bots" / "b1"
    bot.mkdir(parents=True)
    world["reg"]["vaults"]["client"]["allow"] += [f"bot:{bot}", str(tmp_path)]
    assert res(world, explicit="client", cwd=bot).reason == f"private; allowed by bot:{bot}"
    monkeypatch.setenv("HOME", str(tmp_path))      # an allow entry holding home does not let home itself in
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert not res(world, explicit="client", cwd=tmp_path).allowed
    assert not res(world, explicit="client", cwd="/").allowed


def test_unregistered_path_allowed_unless_strict(world, tmp_path):
    stray = tmp_path / "stray"
    stray.mkdir()
    r = res(world, explicit=str(stray))
    assert (r.name, r.registered, r.allowed) == (None, False, True)
    world["reg"]["strict"] = True
    assert not res(world, explicit=str(stray)).allowed


# ---- worktrees ------------------------------------------------------------------------------
def _git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                   check=True, capture_output=True)


def test_worktree_maps_to_its_main_repo(world, tmp_path):
    repo, wt = world["proj"], tmp_path / "wt"
    _git("init", "-q", cwd=repo)
    _git("commit", "-q", "--allow-empty", "-m", "x", cwd=repo)
    _git("worktree", "add", "-q", "-b", "side", str(wt), cwd=repo)
    (wt / "pkg").mkdir()
    ctx = rs.context(wt / "pkg", env={})
    assert ctx.worktree and ctx.repo_folder == str(repo.resolve() / "pkg")
    assert rs.context(repo, env={}).worktree is False
    world["reg"]["bind"][str(repo)] = "client"
    r = res(world, cwd=wt / "pkg")
    assert (r.rule, r.name, r.allowed) == ("bind", "client", True)


def test_not_a_repo_has_no_mapping(tmp_path):
    assert rs.main_repo_folder(tmp_path) is None
