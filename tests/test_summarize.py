"""B3: memory_summarize plan/commit, Archive moves, restore, roll-up, summary-first recall, journal."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from taskmem.core import clock, journal, links, notes
from taskmem.core.errors import TmError
from taskmem.core.ops import memory as mem
from taskmem.core.ops import summarize as sm
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.astimezone().replace(tzinfo=None)


@pytest.fixture
def frozen_clock(monkeypatch):
    """Pin the clock that stamps notes (core/clock.py) at NOW, so the tests' fixed `later` is always later."""
    monkeypatch.setattr(clock, "datetime", _FrozenDatetime)
OLD = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
MID = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)


def _clean(vault, allow=()):
    res = validate(vault, include_dotpm=False, now=NOW)
    assert res["errors"] == [], res["errors"]
    assert [w for w in res["warnings"] if w["code"] not in allow] == [], res["warnings"]
    return res


@pytest.fixture
def store(vault):
    return Store(vault)


def _branch(store, title="Ops", trunk="Infra"):
    t = mem.trunk_create(store, "r1", trunk, f"{trunk} notes", [trunk.lower()])["node"]
    return mem.branch_create(store, t, title, f"{title} facts", [title.lower()])["node"], t


def _facts(store, branch, n, when=OLD, prefix="Server rule"):
    return [mem.memory_add(store, "r1", f"{prefix} {i:02d}", f"Rule {i} about server deploys.\n\n**Why:** x",
                           "project", branch=branch, now=when)["node"] for i in range(n)]


def _bullets(covers, per=2, text="Condensed deploy point"):
    groups = [covers[i:i + per] for i in range(0, len(covers), per)]
    return "\n".join(f"- {text} {k}. " + " ".join(f"[[{c}]]" for c in g) for k, g in enumerate(groups)) + "\n"


def _snapshot(vault):
    return {p.relative_to(vault).as_posix(): p.read_text(encoding="utf-8") for p in (vault / "TaskMem").rglob("*.md")}


# ---- acceptance: 25 facts → plan → commit ------------------------------------------------------
def test_plan_and_commit_25(store, vault):
    br, _ = _branch(store)
    facts = _facts(store, br, 25)
    plan = sm.memory_summarize(store, br, now=NOW)
    assert plan["mode"] == "plan" and plan["count"] == 25 and sorted(plan["covers"]) == sorted(facts)
    item = plan["candidates"][0]
    assert {"node", "id", "title", "type", "lines"} <= set(item) and len(item["lines"]) <= 5
    res = sm.memory_summarize(store, br, mode="commit", bullets_md=_bullets(plan["covers"]),
                              covers=plan["covers"], now=NOW)
    assert res["kind"] == "summary" and res["bullets"] == 13 and res["up"] == br
    s = notes.read(vault / res["path"])
    assert len(s.meta["covers"]) == 25 and s.meta["source_hash"].startswith("sha1:")
    for f in facts:
        p = vault / f"TaskMem/r1/Memory/Archive/{f}.md"
        assert p.exists() and not (vault / f"TaskMem/r1/Memory/{f}.md").exists()
        m = notes.read(p).meta
        assert m["state"] == "archived" and links.target(m["up"]) == res["node"] == links.target(m["summary"])
        assert m["origin"] == br and m["g"] == "archived-fact" and m["rev"] == 2
    assert notes.read(vault / f"TaskMem/r1/Memory/{br}.md").meta["active_leaves"] == 0
    assert not (vault / "TaskMem/.tm/journal.json").exists()
    _clean(vault)  # I6 holds; the branch keeps the summary as its active child (no I4 orphan)


def test_age_rule_and_force(store, vault):
    br, _ = _branch(store)
    _facts(store, br, 3, when=NOW, prefix="Fresh")
    old = _facts(store, br, 2, when=OLD, prefix="Stale")
    plan = sm.memory_summarize(store, br, now=NOW)
    assert sorted(plan["covers"]) == sorted(old)  # fresh facts (last_used today) are not candidates
    assert sm.memory_summarize(store, br, force=True, now=NOW)["count"] == 5
    br2, _ = _branch(store, "Empty", "Other")
    _facts(store, br2, 1, when=NOW)
    with pytest.raises(TmError) as e:
        sm.memory_summarize(store, br2, now=NOW)
    assert e.value.code == "E_STATE"


# ---- bad bullets are refused (E_SUMMARY) and change nothing ------------------------------------
@pytest.mark.parametrize("case", ["missing", "twice", "uncovered", "no_cite", "too_many", "too_long",
                                  "mid_link", "not_bullet", "empty"])
def test_bad_bullets_refused(store, vault, case):
    br, _ = _branch(store)
    facts = _facts(store, br, 4)
    a, b, c, d = facts
    md = {
        "missing": f"- one [[{a}]] [[{b}]]\n- two [[{c}]]\n",
        "twice": f"- one [[{a}]] [[{b}]]\n- two [[{c}]] [[{d}]] [[{a}]]\n",
        "uncovered": f"- one [[{a}]] [[{b}]] [[fact-use-dev-eeeeee]]\n- two [[{c}]] [[{d}]]\n",
        "no_cite": f"- one [[{a}]] [[{b}]] [[{c}]] [[{d}]]\n- an invented extra fact\n",
        "too_many": "".join(f"- p{i} [[{facts[i % 4]}]]\n" for i in range(16)),
        "too_long": f"- {'x' * 201} [[{a}]] [[{b}]]\n- ok [[{c}]] [[{d}]]\n",
        "mid_link": f"- see [[{a}]] and more [[{b}]] [[{c}]] [[{d}]]\n",
        "not_bullet": f"Intro line\n- one [[{a}]] [[{b}]] [[{c}]] [[{d}]]\n",
        "empty": "",
    }[case]
    before = _snapshot(vault)
    with pytest.raises(TmError) as e:
        sm.memory_summarize(store, br, mode="commit", bullets_md=md, covers=facts, now=NOW)
    assert e.value.code == "E_SUMMARY" and e.value.data["problems"]
    assert _snapshot(vault) == before


def test_long_links_do_not_count_toward_200(store, vault):
    br, _ = _branch(store)
    facts = _facts(store, br, 4)
    md = "- " + "y" * 200 + " " + " ".join(f"[[{f}]]" for f in facts) + "\n"
    sm.memory_summarize(store, br, mode="commit", bullets_md=md, covers=facts, now=NOW)
    _clean(vault)


def test_bad_covers_refused(store, vault):
    br, _ = _branch(store)
    facts = _facts(store, br, 2)
    with pytest.raises(TmError) as e:  # a fact of another branch is not summarisable here
        sm.memory_summarize(store, br, mode="commit", covers=[*facts, "fact-use-dev-eeeeee"],
                            bullets_md=f"- x [[{facts[0]}]] [[{facts[1]}]] [[fact-use-dev-eeeeee]]\n", now=NOW)
    assert e.value.code == "E_SUMMARY"


# ---- recall: summary first, archived only with expand -----------------------------------------
def test_recall_summary_first(store, vault):
    br, _ = _branch(store)
    facts = _facts(store, br, 4)
    sm.memory_summarize(store, br, mode="commit", covers=facts, now=NOW,
                        bullets_md=f"- server deploys go through staging [[{facts[0]}]] [[{facts[1]}]]\n"
                                   f"- rollback rules [[{facts[2]}]] [[{facts[3]}]]\n")
    hits = mem.memory_recall(store, "r1", "server deploys")
    assert hits and hits[0]["kind"] == "summary" and all(h["state"] != "archived" for h in hits)
    assert hits[0]["bullets"] == [f"server deploys go through staging [[{facts[0]}]] [[{facts[1]}]]"]
    hits = mem.memory_recall(store, "r1", "server deploys", expand=True, k=20)
    kinds = [(h["kind"], h["state"]) for h in hits]
    assert kinds[0] == ("summary", "active") and ("fact", "archived") in kinds
    first_archived = next(i for i, h in enumerate(hits) if h["state"] == "archived")
    assert all(h["state"] != "archived" for h in hits[:first_archived])
    arch = next(h for h in hits if h["state"] == "archived")
    assert arch["summary"]
    # memory_get still opens an archived detail
    assert mem.memory_get(store, facts[0], now=NOW)["state"] == "archived"


# ---- restore -----------------------------------------------------------------------------------
def test_restore_and_stale(store, vault):
    br, _ = _branch(store)
    facts = _facts(store, br, 4)
    s = sm.memory_summarize(store, br, mode="commit", covers=facts, now=NOW,
                            bullets_md=f"- one [[{facts[0]}]] [[{facts[1]}]]\n- two [[{facts[2]}]] [[{facts[3]}]]\n")
    r = sm.memory_restore(store, facts[0], now=NOW)
    assert r["state"] == "active" and r["up"] == br and r["summary_deleted"] == []
    m = notes.read(vault / f"TaskMem/r1/Memory/{facts[0]}.md").meta
    assert m["summary"] is None and "origin" not in m and m["last_used"] == "2026-11-20"
    snote = notes.read(vault / s["path"])
    assert len(snote.meta["covers"]) == 3 and f"[[{facts[0]}]]" not in snote.body and "(restored:" in snote.body
    assert notes.read(vault / f"TaskMem/r1/Memory/{br}.md").meta["active_leaves"] == 1
    res = _clean(vault, allow=("W_SUMMARY_STALE",))
    assert [w["code"] for w in res["warnings"]] == ["W_SUMMARY_STALE"]
    with pytest.raises(TmError) as e:
        sm.memory_restore(store, facts[0])
    assert e.value.code == "E_STATE"
    # restoring the rest empties the summary: it is deleted, every fact is active again
    for f in facts[1:]:
        last = sm.memory_restore(store, f, now=NOW)
    assert last["summary_deleted"] == [s["node"]] and not (vault / s["path"]).exists()
    _clean(vault)


def test_superseded_fact_summarised_and_restored(store, vault, frozen_clock):
    br, _ = _branch(store)
    (old,) = _facts(store, br, 1)
    new = mem.memory_add(store, "r1", "Server rule new", "New rule.", "project", branch=br, supersedes=old)["node"]
    with pytest.raises(TmError):  # superseded just now: < 7 days, not a candidate yet
        sm.memory_summarize(store, br, now=NOW)
    later = datetime(2026, 12, 1, tzinfo=timezone.utc)
    plan = sm.memory_summarize(store, br, now=later)
    assert plan["covers"] == [old]  # the new fact was used today; only the superseded one goes
    assert [p["target"] for p in sm.archive_plan(store, "r1", now=later)] == [br]
    sm.memory_summarize(store, br, mode="commit", covers=plan["covers"], now=later,
                        bullets_md=f"- the old server rule, replaced [[{old}]]\n")
    r = sm.memory_restore(store, old, now=later)
    assert r["state"] == "superseded"
    assert notes.read(vault / f"TaskMem/r1/Memory/{new}.md").meta["state"] == "active"
    _clean(vault)


# ---- roll-up -----------------------------------------------------------------------------------
def test_rollup(store, vault):
    br, trunk = _branch(store)
    sums, all_facts = [], []
    for k in range(10):
        facts = _facts(store, br, 2, prefix=f"Batch {k} rule")
        all_facts += facts
        sums.append(sm.memory_summarize(store, br, mode="commit", covers=facts, now=NOW,
                                        bullets_md=f"- batch {k} points [[{facts[0]}]] [[{facts[1]}]]\n")["node"])
    plan_rows = sm.archive_plan(store, "r1", now=NOW)
    assert {"target": trunk, "kind": "trunk"}.items() <= next(p for p in plan_rows if p["target"] == trunk).items()
    plan = sm.memory_summarize(store, trunk, now=NOW)
    assert sorted(plan["covers"]) == sorted(sums)
    roll = sm.memory_summarize(store, trunk, mode="commit", covers=plan["covers"], now=NOW,
                               bullets_md=_bullets(plan["covers"], per=1, text="Batch digest"))
    assert roll["up"] == trunk
    for s in sums:
        m = notes.read(vault / f"TaskMem/r1/Memory/Archive/{s}.md").meta
        assert m["state"] == "archived" and links.target(m["up"]) == roll["node"] and m["origin"] == br
    _clean(vault)
    # a fact restored out of a rolled-up summary goes back to its branch
    sm.memory_restore(store, all_facts[0], now=NOW)
    _clean(vault, allow=("W_SUMMARY_STALE",))
    # restoring a summary out of the roll-up puts it back under its branch
    r = sm.memory_restore(store, sums[1], now=NOW)
    assert r["up"] == br and r["state"] == "active"
    _clean(vault, allow=("W_SUMMARY_STALE",))


def test_branch_trigger(store, vault):
    br, _ = _branch(store)
    _facts(store, br, 10, when=MID)
    _facts(store, br, 9, when=NOW, prefix="Fresh rule")
    assert sm.archive_plan(store, "r1", now=NOW) == []  # idle 20 d: below the 30-day old-fact trigger
    _facts(store, br, 1, when=NOW, prefix="Twentieth")
    (row,) = sm.archive_plan(store, "r1", now=NOW)
    assert row["target"] == br and row["candidates"] == 10


# ---- journal roll-forward ----------------------------------------------------------------------
def test_crash_mid_commit_rolls_forward(store, vault, monkeypatch):
    br, _ = _branch(store)
    facts = _facts(store, br, 6)
    real = journal.apply_step
    calls = {"n": 0}

    def flaky(st, step):
        calls["n"] += 1
        if calls["n"] == 4:
            raise RuntimeError("simulated crash")
        return real(st, step)

    monkeypatch.setattr(journal, "apply_step", flaky)
    with pytest.raises(RuntimeError):
        sm.memory_summarize(store, br, mode="commit", covers=facts, now=NOW, bullets_md=_bullets(facts, per=3))
    assert (vault / "TaskMem/.tm/journal.json").exists()
    assert validate(vault, include_dotpm=False, now=NOW)["errors"]  # half a commit: I6 broken
    monkeypatch.setattr(journal, "apply_step", real)
    done = journal.roll_forward(store)
    assert done["op"] == "memory_summarize" and done["steps"] == 7
    assert not (vault / "TaskMem/.tm/journal.json").exists()
    assert journal.roll_forward(store) is None
    mem.refresh_active_leaves(store, notes.read(vault / f"TaskMem/r1/Memory/{br}.md"))
    _clean(vault)


def test_crash_between_write_and_unlink(store, vault):
    """move_write wrote the Archive copy but died before removing the original."""
    br, _ = _branch(store)
    (f,) = _facts(store, br, 1)
    src = f"TaskMem/r1/Memory/{f}.md"
    n = notes.read(vault / src)
    step = {"op": "move_write", "src": src, "dst": f"TaskMem/r1/Memory/Archive/{f}.md",
            "expected_rev": n.meta["rev"], "meta": {**n.meta, "state": "archived"}, "body": n.body}
    # simulate: dst written with rev+1, src still there
    dst = vault / step["dst"]
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(notes.serialize({**n.meta, "state": "archived", "rev": n.meta["rev"] + 1}, n.body), encoding="utf-8")
    journal.apply_step(store, step)
    assert dst.exists() and not (vault / src).exists()
    journal.apply_step(store, step)  # idempotent


# ---- CLI / MCP / hook --------------------------------------------------------------------------
def test_cli_summarize_restore(store, vault, tmp_path, capsys):
    import json

    from taskmem import cli
    br, _ = _branch(store)
    facts = _facts(store, br, 3)
    base = ["--vault", str(vault), "--json"]
    assert cli.main([*base, "memory", "summarize", br]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert sorted(plan["covers"]) == sorted(facts)
    bad = tmp_path / "bad.md"
    bad.write_text(f"- only one [[{facts[0]}]]\n", encoding="utf-8")
    assert cli.main(["--vault", str(vault), "memory", "summarize", br, "--commit", "--bullets", str(bad),
                     "--covers", ",".join(facts)]) == 2
    assert "E_SUMMARY" in capsys.readouterr().err
    good = tmp_path / "good.md"
    good.write_text(_bullets(facts, per=3), encoding="utf-8")
    assert cli.main([*base, "memory", "summarize", br, "--commit", "--bullets", str(good),
                     "--covers", ",".join(facts)]) == 0
    s = json.loads(capsys.readouterr().out)
    assert s["kind"] == "summary"
    assert cli.main([*base, "memory", "restore", facts[0]]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "active"
    assert cli.main([*base, "doctor", "--plan-archive", "--realm", "r1"]) == 0
    assert json.loads(capsys.readouterr().out)["memory"] == []
    assert cli.main([*base, "doctor", "--roll-forward"]) == 0
    assert json.loads(capsys.readouterr().out) == {"journal": "none"}


def test_mcp_lists_b3_tools():
    import asyncio

    from taskmem.mcp_server import server
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"memory_summarize", "memory_restore", "memory_archive_plan"} <= names


def test_session_start_archive_hint(store, vault, frozen_clock):
    from taskmem import hooks
    br, _ = _branch(store)
    (old,) = _facts(store, br, 1)
    mem.memory_add(store, "r1", "Server rule new", "New.", "project", branch=br, supersedes=old)
    later = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    text = hooks._archive_hint(store, "r1", now=later)
    assert br in text and "memory_summarize" in text
    assert hooks._archive_hint(store, "r1", now=later) == ""  # once a day


def test_old_fact_trigger(store, vault):
    br, _ = _branch(store)
    _facts(store, br, 2, when=OLD)
    assert sm.archive_plan(store, "r1", now=NOW) == []  # 2 old facts: below OLD_MIN
    _facts(store, br, 1, when=OLD, prefix="Third")
    (row,) = sm.archive_plan(store, "r1", now=NOW)
    assert row["target"] == br and "idle ≥ 30 d" in row["reason"] and row["candidates"] == 3
