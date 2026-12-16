"""B5: wave_archive plan/commit (tsummary) and task_recall (Design.md §5 "Task waves")."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from conftest import make_client
from test_tasks import FakeClient

from taskmem.core import notes
from taskmem.core.errors import TmError
from taskmem.core.ops import task_recall as tr
from taskmem.core.ops import wave as wv
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.summaries import check_tbullets

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
TITLES = ["Probe the API", "Build the parser", "Build the exporter", "Verify end to end"]


class ArchClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.fail_archive = False

    def archive_project(self, pid, archived=True):
        self.calls.append(("archive_project", pid))
        if self.fail_archive:
            raise TmError("E_DOTPM_DOWN", "dotpm went away")
        self.projects[pid]["archived"] = archived
        return self.get_project(pid)


def _slug(title):
    return title.lower().replace(" ", "-")


@pytest.fixture
def dp(vault, client_kind, tmp_path):
    c = make_client(client_kind, ArchClient, tmp_path / "pm")
    c.core = c.add_project("Core")
    c.wave = c.add_project("CO-W02 parser", parent=c.core["id"])
    c.tids = []
    for i, title in enumerate(TITLES):
        folder = "Projects/Core/CO-W02 parser/_tasks"
        t = c.add_task(c.wave["id"], title=title, status="done", completed="2026-11-20", position=i,
                       start="2026-11-18", path=f"{folder}/{_slug(title)}.md",
                       description=f"**Deliverable:** {title.lower()}.\n\n## Findings (2026-11-20)\n"
                                   f"- {title} found the csv dialect quirk\n")
        c.tids.append(t["id"])
        # mirror the dotpm note in the fixture vault so validate can resolve the links
        p = vault / folder / f"{_slug(title)}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'---\npm-task: true\nid: "{t["id"]}"\ntitle: "{title}"\ntype: "task"\nstatus: "done"\n'
                     f'projectId: "[[CO-W02 parser]]"\n---\n', encoding="utf-8")
    wp = vault / "Projects/Core/CO-W02 parser/CO-W02 parser.md"
    wp.write_text(f'---\npm-project: true\nid: "{c.wave["id"]}"\ntitle: "CO-W02 parser"\n'
                  'parent: "[[Projects/Core/Core]]"\n---\n', encoding="utf-8")
    return c


@pytest.fixture
def store(vault):
    return Store(vault)


def good_bullets(extra=""):
    b = [_slug(t) for t in TITLES]
    return ("## Outcomes\n"
            f"- The parser and exporter shipped [[{b[1]}]] [[{b[2]}]]\n"
            "## Decisions\n"
            f"- Probe settled the csv dialect first [[{b[0]}]]\n"
            f"- End-to-end check passed on real data [[{b[3]}]]\n" + extra)


def tsums(vault):
    return sorted(p for p in (vault / "TaskMem/r1/Summaries").glob("tsum-*.md") if "hhhhhh" not in p.stem)


# ---- bullets ---------------------------------------------------------------------------------
def test_tbullets_rules():
    covers, req = ["a", "b", "c"], ["a", "b"]
    _, probs = check_tbullets("- did a [[a]]\n- did b [[b]]\n- and the sub [[c]]", covers, req)
    assert probs == []
    _, probs = check_tbullets("- did a [[a]]\nplain line\n- no cite\n- x [[zzz]]\n- [[a]] mid text", covers, req)
    text = " ".join(probs)
    assert "neither" in text and "cites no task" in text and "not tasks of this wave" in text
    assert "top-level tasks not cited: ['b']" in text and "citations must come at the end" in text
    _, probs = check_tbullets("## Head [[a]]\n- x [[a]] [[b]]", covers, req)
    assert any("headings carry no links" in p for p in probs)


# ---- plan ------------------------------------------------------------------------------------
def test_plan_packet(store, dp):
    plan = wv.wave_archive(store, dp, dp.wave["id"], now=NOW)
    assert plan["count"] == 4 and plan["realm"] == "r1" and plan["core"] == "Core"
    assert plan["must_cite"] == [_slug(t) for t in TITLES]
    item = plan["tasks"][0]
    assert item["deliverable"] == "probe the api." and "csv dialect" in item["findings"][0]


def test_plan_refuses_open_tasks(store, dp):
    dp.tasks[dp.tids[2]]["status"] = "in-progress"
    with pytest.raises(TmError) as e:
        wv.wave_archive(store, dp, dp.wave["id"], now=NOW)
    assert e.value.code == "E_STATE" and "open task" in e.value.message


def test_plan_age_rule_and_force(store, dp):
    recent = datetime(2026, 11, 22, tzinfo=timezone.utc)
    with pytest.raises(TmError) as e:
        wv.wave_archive(store, dp, dp.wave["id"], now=recent)
    assert e.value.code == "E_STATE" and "7 days" in e.value.message
    assert wv.wave_archive(store, dp, dp.wave["id"], now=recent, force=True)["count"] == 4


def test_refuses_core_and_unknown_realm(store, dp, vault):
    with pytest.raises(TmError) as e:
        wv.wave_archive(store, dp, dp.core["id"], now=NOW)
    assert e.value.code == "E_STATE"
    other = dp.add_project("Elsewhere")
    w = dp.add_project("EL-W01 x", parent=other["id"])
    with pytest.raises(TmError) as e:
        wv.wave_archive(store, dp, w["id"], now=NOW)
    assert e.value.code == "E_NOT_FOUND" and "realm=" in e.value.message


# ---- commit ----------------------------------------------------------------------------------
def test_commit_bad_bullets_writes_nothing(store, dp, vault):
    bad = good_bullets().replace(f" [[{_slug(TITLES[3])}]]", "")
    with pytest.raises(TmError) as e:
        wv.wave_archive(store, dp, dp.wave["id"], mode="commit", bullets_md=bad, now=NOW)
    assert e.value.code == "E_SUMMARY"
    assert tsums(vault) == [] and not dp.projects[dp.wave["id"]]["archived"]
    assert not any(c[0] == "archive_project" for c in dp.calls)


def test_commit_writes_tsummary_then_archives(store, dp, vault):
    res = wv.wave_archive(store, dp, dp.wave["id"], mode="commit", bullets_md=good_bullets(), now=NOW)
    assert res["archived"] and not res["existing"] and res["bullets"] == 3
    assert dp.projects[dp.wave["id"]]["archived"]
    [p] = tsums(vault)
    n = notes.read(p)
    assert n.meta["kind"] == "tsummary" and n.meta["up"] == "[[Core]]" and n.meta["wave"] == "[[CO-W02 parser]]"
    assert n.meta["covers"] == [f"[[{_slug(t)}]]" for t in TITLES] and n.meta["covers_ids"] == dp.tids
    assert n.meta["g"] == "active-tsummary" and "## Decisions" in n.body
    assert res["period"] == "2026-11-18..2026-11-20"
    rep = validate(vault, include_dotpm=False)
    assert [e for e in rep["errors"] if p.stem in e.get("path", "") or "I6" == e.get("rule")] == []


def test_commit_is_idempotent_and_retries_archive(store, dp, vault):
    dp.fail_archive = True
    with pytest.raises(TmError) as e:
        wv.wave_archive(store, dp, dp.wave["id"], mode="commit", bullets_md=good_bullets(), now=NOW)
    assert e.value.code == "E_DOTPM_DOWN" and "Re-run" in e.value.message
    assert len(tsums(vault)) == 1 and not dp.projects[dp.wave["id"]]["archived"]
    dp.fail_archive = False
    res = wv.wave_archive(store, dp, dp.wave["id"], mode="commit", now=NOW)
    assert res["existing"] and res["archived"] and dp.projects[dp.wave["id"]]["archived"]
    again = wv.wave_archive(store, dp, dp.wave["id"], mode="commit", now=NOW)
    assert again["existing"] and len(tsums(vault)) == 1


def test_existing_tsummary_with_drifted_tasks_refused(store, dp, vault):
    dp.fail_archive = True
    with pytest.raises(TmError):
        wv.wave_archive(store, dp, dp.wave["id"], mode="commit", bullets_md=good_bullets(), now=NOW)
    dp.fail_archive = False
    dp.add_task(dp.wave["id"], title="Late addition", status="done", completed="2026-11-21")
    with pytest.raises(TmError) as e:
        wv.wave_archive(store, dp, dp.wave["id"], mode="commit", now=NOW)
    assert e.value.code == "E_STATE" and "late-addition" in e.value.message


def test_archived_wave_without_tsummary(store, dp):
    dp.projects[dp.wave["id"]]["archived"] = True
    with pytest.raises(TmError) as e:
        wv.wave_archive(store, dp, dp.wave["id"], now=NOW)
    assert e.value.code == "E_STATE" and "legacy" in e.value.message


def test_validate_flags_foreign_citation(store, dp, vault):
    wv.wave_archive(store, dp, dp.wave["id"], mode="commit", bullets_md=good_bullets(), now=NOW)
    [p] = tsums(vault)
    n = notes.read(p)
    p.write_text(notes.serialize(n.meta, n.body + "- stray [[open-task]]\n"), encoding="utf-8")
    rep = validate(vault, include_dotpm=False)
    assert any(e["rule"] == "I6" and "not covered tasks" in e["message"] for e in rep["errors"])


# ---- task_recall -----------------------------------------------------------------------------
def test_task_recall_summary_first(store, dp, vault):
    other = dp.add_project("CO-W03 next", parent=dp.core["id"])
    dp.add_task(other["id"], title="Parser speedups", status="todo",
                description="**Deliverable:** make the parser faster.\n")
    dp.add_task(other["id"], title="Parser docs", status="done", description="**Deliverable:** docs.\n")
    before = tr.task_recall(store, dp, "r1", "parser")
    assert before[0]["kind"] == "task" and before[0]["title"] == "Parser speedups"   # open before finished
    wv.wave_archive(store, dp, dp.wave["id"], mode="commit", bullets_md=good_bullets(), now=NOW)
    hits = tr.task_recall(store, dp, "r1", "parser")
    assert hits[0]["kind"] == "tsummary" and hits[0]["bullets"]
    assert all(not h.get("archived") for h in hits)
    assert "build-the-parser" not in {h.get("task") for h in hits}
    open_idx = [i for i, h in enumerate(hits) if h.get("title") == "Parser speedups"][0]
    done_idx = [i for i, h in enumerate(hits) if h.get("title") == "Parser docs"][0]
    assert open_idx < done_idx
    exp = tr.task_recall(store, dp, "r1", "parser", expand=True)
    arch = [h for h in exp if h.get("task") == "build-the-parser"]
    assert arch and arch[0]["archived"] and arch[0]["tsummary"] == hits[0]["node"]
    assert exp.index(arch[0]) > max(open_idx, done_idx)
    assert tr.task_recall(store, dp, "r1", "the") == []
