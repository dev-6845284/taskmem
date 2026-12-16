"""Task-family notes: frontmatter and body round-trip, ids, basenames, schemas, settings, change log."""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

import pytest
import taskworld as tw

from taskmem.core import changes, notes, taskbody, taskfront, tasknotes, tasksettings


@pytest.fixture
def world(tmp_path):
    return tw.build(tmp_path)


def _notes(root: Path):
    return sorted((root / "Projects").rglob("*.md"))


def test_frontmatter_round_trip_is_byte_identical(world):
    for p in _notes(world):
        text = p.read_text(encoding="utf-8")
        n = notes.parse(text)
        assert taskfront.serialize(n.meta, n.body, text) == text, p.name


def test_block_style_frontmatter_is_kept_and_changed_keys_use_dotpm_style(world):
    p = world / f"Projects/{tw.CORE}/{tw.W1}/_tasks/{tw.basename_of('mile')}.md"
    text = p.read_text(encoding="utf-8")
    assert "tags:\n  - tm/branch\n" in text and "title: Etapas baigtas\n" in text
    n = notes.parse(text)
    out = taskfront.serialize({**n.meta, "status": "cancelled", "tmv": 1}, n.body, text)
    assert "tags:\n  - tm/branch\n" in out and "title: Etapas baigtas\n" in out
    assert 'status: "cancelled"\n' in out and out.count("\n") == text.count("\n") + 1


def test_envelope_is_a_textual_insert(world):
    for p in _notes(world):
        text = p.read_text(encoding="utf-8")
        n = notes.parse(text)
        env = tasknotes.with_envelope(n.meta) | {"rev": 1}
        fm, body = notes.split(text)
        kind = tasknotes.kind_of(n.meta)
        assert taskfront.serialize(env, n.body, text) == f'---\n{fm}tmv: 1\nkind: "{kind}"\nrev: 1\n---\n{body}'


def test_fresh_emit_parses_back_to_the_same_values(world):
    for p in _notes(world):
        n = notes.read(p)
        assert notes.parse(taskfront.serialize(n.meta, n.body)).meta == n.meta
    assert taskfront.emit_line("parentId", None) == "parentId:\n"
    assert taskfront.emit_line("tags", ["a", "ž"]) == 'tags: ["a", "ž"]\n'
    assert taskfront.emit_line("timeEstimate", 0.5) == "timeEstimate: 0.5\n"


def _children(meta: dict, statuses: dict) -> list:
    out = []
    for link in meta.get("subtaskIds") or meta.get("taskIds") or []:
        bn, title = re.match(r"\[\[([^|]+)\|([^\]]+)\]\]", link).groups()
        out.append((bn, title, statuses[bn] in ("done", "cancelled")))
    return out


def test_body_round_trip_and_stale_checkbox(world):
    statuses = {p.stem: notes.read(p).meta.get("status") for p in _notes(world)}
    stale = []
    for p in _notes(world):
        n = notes.read(p)
        m, kids = n.meta, _children(n.meta, statuses)
        if m.get("pm-task"):
            foot = ("Parent", m["parentId"]) if m["parentId"] else ("Project", m["projectId"])
            out = taskbody.render_task(taskbody.task_description(n.body), *foot, kids)
        else:
            out = taskbody.render_project(m.get("icon"), m["title"], taskbody.project_description(n.body), kids)
        if out != n.body:
            stale.append(p.stem)
            assert out.replace("[x]", "[ ]") == n.body.replace("[x]", "[ ]")
    assert stale == [tw.basename_of("branch")]      # the next write of the branch fixes its checkbox


def test_descriptions():
    assert taskbody.task_description("\nAbc\n\nProject: [[w|w]]") == "Abc"
    assert taskbody.task_description("\nParent: [[p|P]]") == ""
    assert taskbody.task_description("\nAbc\n\nParent: [[p|P]]\n\n## Subtasks\n- [x] [[a|A]]\n- [ ] [[b|B]]") == "Abc"
    assert taskbody.task_description("\nhand written, no footer\n") == "hand written, no footer"
    assert taskbody.render_task("", "Parent", "[[p|P]]", []) == "\nParent: [[p|P]]"
    body = "\n# 📋 X\n\nprev: [[Y]]\n\n## Tasks\n- [ ] [[a|A]]\n"
    assert taskbody.project_description(body) == "prev: [[Y]]"
    assert taskbody.render_project("📋", "X", "prev: [[Y]]", [("a", "A", False)]) == body
    assert taskbody.render_project("", "X", "", []) == "\n# X\n"


@pytest.mark.parametrize("title,want", [
    ("A: dizainas", "a--dizainas"), ("Ką #12 daryti?", "ką-12-daryti"), ("Notes file.md", "notes-file.md"),
    ("Run 1 – watch (T2/T5)", "run-1-–-watch-(t2-t5)"), ("x" * 70, "x" * 60)])
def test_slug_basename(title, want):
    assert tasknotes.slug_basename(title) == want


def test_slug_collision_suffix():
    assert tasknotes.slug_basename("Same", {"same"}) == "same-2"
    assert tasknotes.slug_basename("Same", {"same", "same-2"}) == "same-3"
    long = "y" * 60
    assert tasknotes.slug_basename(long, {long}) == "y" * 58 + "-2"


def test_new_task_id_scheme():
    ms = 1796976024441
    tid = tasknotes.new_task_id(ms)
    assert tasknotes.TASK_ID_RE.match(tid) and tid.endswith("mxip4mex")
    assert tasknotes.new_task_id(ms, {tid}) != tid


def test_kinds_and_schemas(world):
    seen = {}
    for p in _notes(world):
        meta = tasknotes.with_envelope(notes.read(p).meta) | {"rev": 1}
        seen[meta["kind"]] = seen.get(meta["kind"], 0) + 1
        rel = PurePosixPath(p.relative_to(world).as_posix())
        assert tasknotes.schema_findings(meta, str(rel)) == [], p.name
        assert tasknotes.layout_problems(rel, meta) == [], p.name
    assert seen == {"project": 2, "wave": 3, "task": 9}


def test_schema_and_layout_refusals(world):
    p = next(q for q in _notes(world) if q.stem == tw.basename_of("leaf2"))
    meta = tasknotes.with_envelope(notes.read(p).meta) | {"rev": 1}
    assert tasknotes.schema_findings({**meta, "id": "SHORT"})
    assert tasknotes.schema_findings({**meta, "type": "epic"})
    assert tasknotes.schema_findings({**meta, "progress": 101})
    assert tasknotes.layout_problems(PurePosixPath("Projects/x/y.md"), meta)
    assert tasknotes.layout_problems(PurePosixPath("Projects/c/w/_tasks/a.md"), {**meta, "kind": "wave"})
    wave = {"pm-project": True, "title": "AB-W09 x", "parent": "[[Projects/c/c]]", "kind": "wave"}
    assert tasknotes.layout_problems(PurePosixPath("Projects/c/AB-W09 x/AB-W09 x.md"), wave) == []
    assert tasknotes.layout_problems(PurePosixPath("Projects/c/AB-W09 x/other.md"), wave)


def test_settings_sources(tmp_path):
    assert tasksettings.load(tmp_path)["source"] == "default"
    data = tmp_path / tasksettings.DOTPM_DATA
    data.parent.mkdir(parents=True)
    data.write_text(json.dumps({"statuses": [{"id": "open"}, {"id": "shut", "complete": True}],
                                "localApiToken": "secret-value"}), encoding="utf-8")
    got = tasksettings.load(tmp_path)
    assert got["source"] == "dotpm" and tasksettings.complete_ids(got) == {"shut"}
    assert "secret-value" not in json.dumps(got) and got["priorities"] == tasksettings.DEFAULT_PRIORITIES
    note = tmp_path / tasksettings.SETTINGS_NOTE
    note.parent.mkdir(parents=True)
    note.write_text(tasksettings.settings_note_text(tasksettings.load(tmp_path / "none")), encoding="utf-8")
    got = tasksettings.load(tmp_path)
    assert got["source"] == "note" and tasksettings.complete_ids(got) == {"done", "cancelled"}


def test_change_log_seq_and_rotation(tmp_path, monkeypatch):
    assert changes.last_seq(tmp_path) == 0
    for i in range(3):
        assert changes.append(tmp_path, "write", {"kind": "task", "id": f"t{i}", "rev": 1}, f"Projects/{i}.md") == i + 1
    monkeypatch.setattr(changes, "ROTATE_BYTES", 10)
    assert changes.append(tmp_path, "write", {"kind": "fact", "id": "f", "rev": 2}, "TaskMem/x.md") == 4
    assert (tmp_path / changes.OLD).exists() and changes.last_seq(tmp_path) == 4
    line = json.loads((tmp_path / changes.LOG).read_text(encoding="utf-8").splitlines()[-1])
    assert line["seq"] == 4 and line["path"] == "TaskMem/x.md"
