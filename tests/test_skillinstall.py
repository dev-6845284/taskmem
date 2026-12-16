"""TaskMem's skills in a client's skills folder (`tm hooks install|remove|status`, skillinstall), on throwaway
folders only (conftest points CLAUDE_CONFIG_DIR and CODEX_HOME at tmp): symlink to the shipped skill, a marked
copy where symlinks fail, foreign folders and other links left alone, and the session-start warning for an
outdated copy."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from taskmem import cli, hooks
from taskmem import skillinstall as si


@pytest.fixture
def shipped(tmp_path) -> Path:
    root = tmp_path / "ship"
    for name in si.SKILLS:
        (root / name).mkdir(parents=True)
        (root / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\nv1\n", encoding="utf-8")
    return root


def _no_symlink(*_a, **_k):
    raise OSError("symlinks not permitted")


def test_shipped_root_is_the_repo_skill_folder():
    root = si.shipped_root()
    assert root is not None and (root / "taskmem" / "SKILL.md").is_file() and (root / "taskmem-import").is_dir()


def test_install_links_and_is_idempotent(tmp_path, shipped):
    d = tmp_path / "skills"
    assert [r["action"] for r in si.install(d, dry_run=True, root=shipped)] == ["link", "link"]
    assert not d.exists()
    assert [r["action"] for r in si.install(d, root=shipped)] == ["link", "link"]
    assert (d / "taskmem").is_symlink() and (d / "taskmem").resolve() == (shipped / "taskmem").resolve()
    assert {v["state"] for v in si.status(d, shipped).values()} == {"linked"}
    assert [r["action"] for r in si.install(d, root=shipped)] == ["none", "none"]


def test_copy_fallback_stamp_and_outdated_refresh(tmp_path, shipped, monkeypatch):
    d = tmp_path / "skills"
    monkeypatch.setattr(os, "symlink", _no_symlink)
    assert [r["action"] for r in si.install(d, root=shipped)] == ["copy", "copy"]
    mark = json.loads((d / "taskmem" / si.MARKER).read_text(encoding="utf-8"))
    assert mark["stamp"] == si.stamp(shipped / "taskmem") and not (d / "taskmem").is_symlink()
    assert si.status(d, shipped)["taskmem"]["label"] == "up to date (copy)"
    (shipped / "taskmem" / "SKILL.md").write_text("---\nname: taskmem\n---\nv2\n", encoding="utf-8")
    assert si.status(d, shipped)["taskmem"]["state"] == "copy-outdated"
    res = si.install(d, root=shipped)
    assert [r["action"] for r in res] == ["update", "none"]
    assert (d / "taskmem" / "SKILL.md").read_text(encoding="utf-8").endswith("v2\n")
    assert si.status(d, shipped)["taskmem"]["state"] == "copy-current"


def test_foreign_folder_and_other_links_are_left_alone(tmp_path, shipped):
    d = tmp_path / "skills"
    (d / "taskmem").mkdir(parents=True)
    (d / "taskmem" / "SKILL.md").write_text("my own skill\n", encoding="utf-8")
    other = tmp_path / "other-checkout" / "taskmem-import"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: taskmem-import\n---\nold\n", encoding="utf-8")
    (d / "taskmem-import").symlink_to(other, target_is_directory=True)
    st = si.status(d, shipped)
    assert st["taskmem"]["state"] == "foreign" and st["taskmem-import"]["state"] == "linked-elsewhere"
    assert [r["action"] for r in si.install(d, root=shipped)] == ["skip", "skip"]
    assert [r["action"] for r in si.remove(d, root=shipped)] == ["skip", "skip"]
    assert (d / "taskmem" / "SKILL.md").read_text(encoding="utf-8") == "my own skill\n"
    assert (d / "taskmem-import").resolve() == other.resolve()


def test_remove_takes_only_our_link_and_copy(tmp_path, shipped, monkeypatch):
    d = tmp_path / "skills"
    si.install(d, root=shipped)
    assert [r["action"] for r in si.remove(d, dry_run=True, root=shipped)] == ["remove", "remove"]
    assert (d / "taskmem").is_symlink()
    si.remove(d, root=shipped)
    assert not (d / "taskmem").exists() and not (d / "taskmem").is_symlink()
    assert (shipped / "taskmem" / "SKILL.md").is_file()          # the link went, never the shipped skill
    monkeypatch.setattr(os, "symlink", _no_symlink)
    si.install(d, root=shipped)
    si.remove(d, root=shipped)
    assert list(d.iterdir()) == []


def test_outdated_warning_only_for_an_outdated_copy(tmp_path, monkeypatch):
    base = si.user_skills_dir("codex")
    assert base == tmp_path / "codex-home" / "skills"
    assert si.outdated_warning("codex") == ""                    # nothing installed
    si.install(base)
    assert si.outdated_warning("codex") == ""                    # a link is never outdated
    si.remove(base)
    monkeypatch.setattr(os, "symlink", _no_symlink)
    si.install(base)
    assert si.outdated_warning("codex") == ""                    # a current copy
    mark = base / "taskmem" / si.MARKER
    mark.write_text(json.dumps({"stamp": "0000"}), encoding="utf-8")
    warn = si.outdated_warning("codex")
    assert "outdated" in warn and "tm hooks install --client codex" in warn and "taskmem" in warn
    assert si.outdated_warning("claude") == ""                   # the claude folder is separate


def test_session_start_context_carries_the_warning(tmp_path, monkeypatch, vault):
    base = si.user_skills_dir("claude")
    monkeypatch.setattr(os, "symlink", _no_symlink)
    si.install(base)
    (base / "taskmem" / si.MARKER).write_text(json.dumps({"stamp": "old"}), encoding="utf-8")
    out = hooks.handle("session-start", {"session_id": "11111111-2222-3333-4444-555555555555", "cwd": "/x"},
                       vault.resolve(), client="claude")
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "TaskMem session node:" in text and "tm hooks install --client claude" in text
    assert (base / "taskmem" / si.MARKER).read_text(encoding="utf-8") == json.dumps({"stamp": "old"})   # not fixed


def test_cli_install_status_remove_skills(tmp_path, capsys, vault):
    p = tmp_path / "cc" / "settings.json"
    assert cli.main(["hooks", "install", "--no-hooks", "--settings", str(p), "--dry-run"]) == 0
    assert "skill taskmem: linked" in capsys.readouterr().out and not (tmp_path / "cc" / "skills").exists()
    assert cli.main(["hooks", "install", "--no-hooks", "--settings", str(p)]) == 0
    assert (tmp_path / "cc" / "skills" / "taskmem").is_symlink() and not p.exists()   # --no-hooks: skills only
    capsys.readouterr()
    assert cli.main(["hooks", "status", "--settings", str(p)]) == 0
    assert "skill taskmem: linked" in capsys.readouterr().out
    assert cli.main(["--json", "hooks", "status", "--settings", str(p)]) == 0
    assert json.loads(capsys.readouterr().out)["skills"]["skills"]["taskmem-import"]["status"] == "linked"
    assert cli.main(["hooks", "install", "--no-skill", "--no-hooks", "--settings", str(p)]) == 2   # nothing to do
    assert cli.main(["hooks", "remove", "--no-hooks", "--settings", str(p)]) == 0
    assert not (tmp_path / "cc" / "skills" / "taskmem").exists() and not p.exists()


def test_cli_codex_install_links_skills_unless_no_skill(tmp_path, capsys, vault):
    p = tmp_path / "cx" / "hooks.json"
    assert cli.main(["--vault", str(vault), "hooks", "install", "--client", "codex", "--settings", str(p),
                     "--tm-bin", "/x/tm", "--no-skill"]) == 0
    assert not (tmp_path / "cx" / "skills").exists()
    assert cli.main(["--vault", str(vault), "hooks", "install", "--client", "codex", "--settings", str(p),
                     "--tm-bin", "/x/tm"]) == 0
    assert "skill taskmem: linked" in capsys.readouterr().out
    assert (tmp_path / "cx" / "skills" / "taskmem" / "SKILL.md").is_file()
    assert cli.main(["hooks", "status", "--client", "codex", "--settings", str(p)]) == 0
    assert "skill taskmem-import: linked" in capsys.readouterr().out
    assert cli.main(["hooks", "remove", "--client", "codex", "--settings", str(p), "--no-skill"]) == 0
    assert (tmp_path / "cx" / "skills" / "taskmem").is_symlink()
    assert cli.main(["hooks", "remove", "--client", "codex", "--settings", str(p)]) == 0
    assert not (tmp_path / "cx" / "skills" / "taskmem").is_symlink()


def test_skill_status_with_a_fake_home_and_skills_dir(tmp_path, shipped, monkeypatch):
    home = tmp_path / "home"
    st = si.skill_status("codex", home=home, root=shipped)
    assert st["status"] == "missing" and st["skills_dir"] == str(home / ".codex" / "skills")
    si.install(home / ".claude" / "skills", root=shipped)
    assert si.skill_status("claude", home=home, root=shipped)["status"] == "linked"
    d = tmp_path / "copies"
    monkeypatch.setattr(os, "symlink", _no_symlink)
    si.install(d, root=shipped)
    assert si.skill_status("codex", skills_dir=d, root=shipped)["status"] == "current_copy"
    (shipped / "taskmem" / "SKILL.md").write_text("---\nname: taskmem\n---\nv2\n", encoding="utf-8")
    st = si.skill_status("codex", skills_dir=d, root=shipped)
    assert st["status"] == "outdated_copy" and st["skills"]["taskmem-import"]["status"] == "current_copy"
    (tmp_path / "own" / "taskmem").mkdir(parents=True)
    assert si.skill_status("claude", skills_dir=tmp_path / "own", root=shipped)["status"] == "foreign"
    assert si.skill_status("codex")["skills_dir"] == str(tmp_path / "codex-home" / "skills")
