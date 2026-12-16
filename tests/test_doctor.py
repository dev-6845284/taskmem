"""B7: doctor repairs and sync hardening (Design.md §9.4, §9.5, §15.10).

Acceptance: a fixture with every §9.4 finding injected → each detected; the safe ones fixed, and a
second --fix run finds nothing left to do.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from conftest import NOW, T0, build, common, make_client
from test_tasks import FakeClient

from taskmem import cli
from taskmem.core import notes
from taskmem.core.ops import sync, upkeep
from taskmem.core.ops.repair import relink
from taskmem.core.ops.session import this_host
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.vault import load
from taskmem.hooks import _archive_hint

MEM = "TaskMem/r1/Memory"
ALPHA = "abcdefghijklmnopqrstuvwxyz234567"
CONFLICT = ".sync-conflict-20261120-101010-ABCDEFG"
EXTRA_DOTPM = {
    "Projects/Core/W01 wave/_tasks/Bad # title.md": '---\npm-task: true\nprojectId: "[[W01 wave|W01 wave]]"\n'
        'id: "t3bad"\ntitle: "Bad # title"\ntype: "task"\nstatus: "todo"\n---\n',
    "Projects/Core/W02 old/W02 old.md": '---\npm-project: true\nid: "p3old"\ntitle: "W02 old"\n'
                                        'taskIds: ["[[old-task|Old task]]"]\nparent: "[[Projects/Core/Core]]"\n'
                                        'createdAt: "2026-11-01T08:00:00.000Z"\nupdatedAt: "2026-11-01T08:00:00.000Z"\n'
                                        'archived: true\n---\n# W02\n',
    "Projects/Core/W02 old/_tasks/old-task.md": '---\npm-task: true\nprojectId: "[[W02 old|W02 old]]"\n'
        'id: "t4old"\ntitle: "Old task"\ntype: "task"\nstatus: "done"\n---\n',
    f"Projects/Core/Core{CONFLICT}.md": '---\npm-project: true\nid: "p1core"\ntitle: "Core"\n---\n# Core v2\n',
}


def _fact(id_, title, **extra):
    return {**common("fact", id_, title, "[[branch-workflow-dddddd]]"), "type": "project", "source": "x",
            "supersedes": None, "last_used": "2026-11-20", "summary": None, **extra}


def _inject(spec: dict) -> None:
    """Every §9.4 finding at once (the comment names the row)."""
    s = spec
    s["fact-use-dev-eeeeee"][0] = f"{MEM}/Archive"                     # active note inside Archive/
    s["fact-use-dev-eeeeee"][1]["g"] = "active-branch"                 # g ≠ state-kind
    s["fact-old-rule-ffffff"][0] = MEM                                 # archived note outside Archive/
    s["branch-workflow-dddddd"][1]["active_leaves"] = 5                # active_leaves cache wrong
    ses = s["ses-prod-1120-iiiiii"][1]
    ses.update(task="[[Done task v2]]", task_id="t2done")              # session task finished (missed hook)
    s["sub-explore-jjjjjj"][1].update(task="[[open-task-old]]", task_id="t1open")  # renamed dotpm task
    mine = copy.deepcopy(ses)                                          # stale session of this host (crash)
    mine.update(id="kkkkkk", title="ses mine 1120", aliases=["ses mine 1120"], host=this_host(),
                session_id="0d46c0d6-8ebc-42b0-b276-e2501e14e1dc", task=None, task_id=None, heartbeat=T0)
    s["ses-mine-1120-kkkkkk"] = ["TaskMem/r1/Sessions", mine, ""]
    for i in range(21):                                                # fan-out cap exceeded
        s[f"fact-cap-{i}-cap{ALPHA[i]}aa"] = [MEM, _fact(f"cap{ALPHA[i]}aa", f"Cap {i}"), "x\n"]
    s["fact-cap-0-capaaa"][1]["supersedes"] = "[[fact-missing-zzzzzz]]"  # unresolved link
    s["fact-cap-1-capbaa"][1]["colour"] = "red"                        # unknown key
    s["fact-dup-eeeeee"] = [MEM, _fact("eeeeee", "Dup"), "dup\n"]      # duplicate id
    s["trunk-lost-llllll"] = [MEM, {**common("trunk", "llllll", "Lost", None), "purpose": "p",
                                    "keywords": []}, ""]               # missing up
    s["trunk-a-mmmmmm"] = [MEM, {**common("trunk", "mmmmmm", "A", "[[trunk-b-nnnnnn]]"), "purpose": "p",
                                 "keywords": []}, ""]                  # cycle
    s["trunk-b-nnnnnn"] = [MEM, {**common("trunk", "nnnnnn", "B", "[[trunk-a-mmmmmm]]"), "purpose": "p",
                                 "keywords": []}, ""]
    s["sum-workflow-gggggg"][2] = "- the old rule" + " [[fact-old-rule-ffffff]]" * 4 + "\n"  # I6: > 3 cites of 1


def _faulty_vault(tmp_path, spec) -> Path:
    _inject(spec)
    root = build(tmp_path / "v", spec)
    for rel, text in EXTRA_DOTPM.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    tasks = root / "Projects/Core/W01 wave/_tasks"
    (tasks / "done-task.md").rename(tasks / "Done task v2.md")       # dotpm rename (F8)
    branch = root / MEM / "branch-workflow-dddddd.md"                  # Syncthing conflict copy
    (root / MEM / f"branch-workflow-dddddd{CONFLICT}.md").write_text(
        branch.read_text(encoding="utf-8").replace("purpose: workflow", "purpose: workflow (laptop)"), "utf-8")
    jmeta = _fact("jjjjj2", "From journal")                            # interrupted multi-note commit
    (root / "TaskMem/.tm").mkdir(parents=True, exist_ok=True)
    (root / "TaskMem/.tm/journal.json").write_text(json.dumps({"op": "test", "started": T0, "steps": [
        {"op": "create", "path": f"{MEM}/fact-from-journal-jjjjj2.md", "meta": jmeta, "body": "j\n"}]}), "utf-8")
    return root


def _has(result, key, rule, code, path_part):
    return any(f["rule"] == rule and f["code"] == code and path_part in f["path"] for f in result[key])


# (key, rule, code, path part) found before --fix; `safe` ones are gone after it
SAFE = [
    ("errors", "I9", "E_INVARIANT", "fact-use-dev-eeeeee"),
    ("errors", "I7", "E_INVARIANT", "fact-use-dev-eeeeee"),
    ("errors", "I7", "E_INVARIANT", "fact-old-rule-ffffff"),
    ("warnings", "I3", "W_CACHE", "branch-workflow-dddddd"),
    ("errors", "I5", "E_INVARIANT", "ses-prod-1120-iiiiii"),
    ("errors", "I5", "E_INVARIANT", "sub-explore-jjjjjj"),
    ("errors", "I10", "E_INVARIANT", "tsum-w01-hhhhhh"),
    ("errors", "I6", "E_SUMMARY", "tsum-w01-hhhhhh"),
    ("warnings", "sweep", "W_STALE", "ses-mine-1120-kkkkkk"),
]
REPORT_ONLY = [
    ("errors", "sync", "E_CONFLICT", f"branch-workflow-dddddd{CONFLICT}"),
    ("errors", "I1", "E_INVARIANT", "eeeeee"),          # either copy, whichever loads second
    ("errors", "I10", "E_INVARIANT", "fact-cap-0-capaaa"),
    ("errors", "I2", "E_INVARIANT", "trunk-lost-llllll"),
    ("errors", "I2", "E_CYCLE", "trunk-a-mmmmmm"),
    ("errors", "I6", "E_SUMMARY", "sum-workflow-gggggg"),
    ("warnings", "I3", "E_CAP", "branch-workflow-dddddd"),
    ("errors", "schema", "E_SCHEMA", "fact-cap-1-capbaa"),
    ("dotpm", "dotpm", "E_SCHEMA", "Bad # title"),
    ("errors", "sync", "E_CONFLICT", f"Core{CONFLICT}"),      # task notes are tm's now: an error
    ("warnings", "I6", "W_NO_TSUMMARY", "W02 old"),
]


def test_every_finding_detected_safe_ones_fixed_and_idempotent(tmp_path, spec):
    root = _faulty_vault(tmp_path, spec)
    before = validate(root, now=NOW)
    missing = [x for x in SAFE + REPORT_ONLY if not _has(before, *x)]
    assert missing == [], missing
    assert before["fixed"] == []

    fixed = validate(root, now=NOW, fix=True)
    assert [x for x in SAFE if _has(fixed, *x)] == [], fixed
    assert [x for x in REPORT_ONLY if not _has(fixed, *x)] == []
    text = "\n".join(fixed["fixed"])
    for expect in ("journal rolled forward", "sweep: ses-mine-1120-kkkkkk staled", "moved to",
                   "g 'active-branch' → 'active-fact'", "detached (task finished)",
                   "task link re-rendered → open-task", "covers done-task → Done task v2", "active_leaves 5 →"):
        assert expect in text, (expect, text)
    assert fixed["not_fixed"] == []

    again = validate(root, now=NOW, fix=True)
    assert again["fixed"] == [] and again["not_fixed"] == []
    assert again["errors"] == fixed["errors"] and again["warnings"] == fixed["warnings"]


def test_fixed_notes_are_consistent(tmp_path, spec):
    root = _faulty_vault(tmp_path, spec)
    validate(root, now=NOW, fix=True)
    idx = load(root)
    assert (root / MEM / "fact-use-dev-eeeeee.md").exists()
    assert (root / MEM / "Archive/fact-old-rule-ffffff.md").exists()
    assert (root / MEM / "fact-from-journal-jjjjj2.md").exists()
    ts = idx.tm["tsum-w01-hhhhhh"]
    assert ts.meta["covers"] == ["[[Done task v2]]"] and "[[Done task v2]]" in ts.body
    ses = idx.tm["ses-prod-1120-iiiiii"]
    assert ses.meta["task"] is None and "doctor: task finished" in ses.body
    assert idx.tm["sub-explore-jjjjjj"].meta["task"] == "[[open-task]]"
    active = sum(1 for n in idx.tm.values() if n.meta.get("kind") == "fact" and n.meta.get("state") == "active"
                 and n.meta.get("up") == "[[branch-workflow-dddddd]]")
    assert idx.tm["branch-workflow-dddddd"].meta["active_leaves"] == active
    assert idx.tm["ses-mine-1120-kkkkkk"].meta["state"] == "stale"
    assert not (root / "TaskMem/.tm/journal.json").exists()
    assert (root / MEM / f"branch-workflow-dddddd{CONFLICT}.md").exists()  # conflicts are never touched


def test_conflict_and_duplicate_findings_carry_a_diff(tmp_path, spec):
    root = _faulty_vault(tmp_path, spec)
    r = validate(root, now=NOW)
    conflict = next(f for f in r["errors"] if f["rule"] == "sync")
    assert "+purpose: workflow (laptop)" in conflict["detail"] and "-purpose: workflow" in conflict["detail"]
    dup = next(f for f in r["errors"] if f["rule"] == "I1")
    assert "also in" in dup["message"] and {"-dup", "+dup"} & set(dup["detail"].splitlines())


def test_fix_respects_scope(tmp_path, spec):
    spec["fact-use-dev-eeeeee"][1]["g"] = "active-branch"
    root = build(tmp_path / "v", spec)
    r = validate(root, now=NOW, fix=True, scope="TaskMem/r1/Sessions")
    assert r["fixed"] == [] and _has(validate(root, now=NOW), "errors", "I9", "E_INVARIANT", "fact-use-dev")


def test_relink_keeps_alias_and_heading():
    body = "- a [[old]] b [[Projects/x/old|Old]] c [[old#h]] d [[older]]"
    assert relink(body, "old", "new") == "- a [[new]] b [[new|Old]] c [[new#h]] d [[older]]"


# ---- closed-wave trigger (B5 leftover) ---------------------------------------------------------
def _waves_client(kind="fake", pm=None):
    c = make_client(kind, FakeClient, pm)
    core = c.add_project("Core")["id"]
    w1 = c.add_project("W01 wave", parent=core)["id"]
    c.add_task(w1, title="A", status="done", completed="2026-11-01")
    c.add_task(w1, title="B", status="cancelled", completed="2026-11-02")
    w2 = c.add_project("W02 open", parent=core)["id"]
    c.add_task(w2, title="C", status="todo")
    w3 = c.add_project("W03 recent", parent=core)["id"]
    c.add_task(w3, title="D", status="done", completed="2026-11-19")
    c.add_project("W04 empty", parent=core)
    other = c.add_project("Other")["id"]
    c.add_task(c.add_project("O-W01 x", parent=other)["id"], title="E", status="done", completed="2026-10-01")
    return c


def test_wave_archive_plan(vault, client_kind, tmp_path):
    c = _waves_client(client_kind, tmp_path / "pm")
    due = upkeep.wave_archive_plan(Store(vault), c, "r1", now=NOW)
    assert [(d["wave"], d["tasks"], d["last_completed"]) for d in due] == [("W01 wave", 2, "2026-11-02")]
    assert upkeep.wave_archive_plan(Store(vault), c, "nope", now=NOW) == []


def test_upkeep_plan_survives_dotpm_down(vault):
    class Down(FakeClient):
        def list_projects(self, include_archived=False):
            from taskmem.core.errors import TmError
            raise TmError("E_DOTPM_DOWN", "connection refused")
    r = upkeep.upkeep_plan(Store(vault), Down(), "r1", now=NOW)
    assert r["memory"] == [] and r["waves"] == [] and r["waves_error"].startswith("E_DOTPM_DOWN")


def test_session_start_hint_names_closed_waves(vault, client_kind, tmp_path):
    c = _waves_client(client_kind, tmp_path / "pm")
    text = _archive_hint(Store(vault), "r1", NOW, c)
    assert "Closed waves due" in text and "W01 wave" in text and "W03" not in text
    assert _archive_hint(Store(vault), "r1", NOW, c) == ""   # once a day


# ---- sync template ----------------------------------------------------------------------------
def test_stignore_check(vault):
    r = sync.stignore_check(vault)
    assert not r["exists"] and "/TaskMem/.tm" in r["missing"]
    (vault / ".stignore").write_text("/TaskMem/.tm\n// note\n", encoding="utf-8")
    r = sync.stignore_check(vault)
    assert r["exists"] and "/TaskMem/.tm" not in r["missing"] and r["missing"]
    (vault / ".stignore").write_text(sync.STIGNORE, encoding="utf-8")
    assert sync.stignore_check(vault)["missing"] == []


def test_cli_doctor_fix_and_stignore(tmp_path, spec, capsys):
    root = _faulty_vault(tmp_path, spec)
    assert cli.main(["--vault", str(root), "doctor", "--fix"]) == 2       # report-only errors remain
    out = capsys.readouterr().out
    assert "FIXED" in out and "E_CONFLICT" in out
    assert cli.main(["--vault", str(root), "doctor", "--stignore"]) == 0
    assert "/TaskMem/.tm" in capsys.readouterr().out
    note = notes.read(root / MEM / "fact-use-dev-eeeeee.md")
    assert note.meta["g"] == "active-fact"
