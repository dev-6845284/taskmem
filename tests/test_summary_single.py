"""QUIET UPKEEP B3: one long fact can be summarised in up to 3 bullets (synthetic fixtures)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from taskmem.core.errors import TmError
from taskmem.core.ops import memory as mem
from taskmem.core.ops import summarize as sm
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store
from taskmem.core.summaries import check_bullets

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
LONG = ("Alpha step reads the input folder and checks every file name. " * 4
        + "Beta step writes the cleaned rows to the staging table in order. " * 4
        + "Gamma step publishes the report and keeps the last seven copies. " * 2)


@pytest.fixture
def store(vault):
    return Store(vault)


def _one_fact_branch(store):
    t = mem.trunk_create(store, "r1", "Pipeline", "Pipeline notes", ["pipeline"])["node"]
    b = mem.branch_create(store, t, "Steps", "Pipeline steps", ["step", "alpha", "beta"])["node"]
    f = mem.memory_add(store, "r1", "Pipeline runs alpha beta gamma steps", LONG + "\n\n**Why:** x", "project",
                       branch=b, now=NOW)["node"]
    return b, f


def _bullets(f, n):
    parts = ["Alpha reads the input folder and checks each file name",
             "Beta writes cleaned rows to the staging table in order",
             "Gamma publishes the report and keeps seven copies",
             "A fourth point that is one too many"]
    return "\n".join(f"- {p} [[{f}]]" for p in parts[:n])


def test_single_long_fact_takes_three_bullets(store, vault):
    b, f = _one_fact_branch(store)
    assert len(LONG) >= 600
    plan = sm.memory_summarize(store, b, mode="plan", force=True, now=NOW)
    assert plan["covers"] == [f] and plan["constraints"]["max_bullets"] == 3
    assert plan["constraints"]["cite_each_exactly_once"] is False
    with pytest.raises(TmError) as e:
        sm.memory_summarize(store, b, mode="commit", bullets_md=_bullets(f, 4), covers=[f], force=True, now=NOW)
    assert e.value.code == "E_SUMMARY" and "4 bullets (max 3" in str(e.value)
    res = sm.memory_summarize(store, b, mode="commit", bullets_md=_bullets(f, 3), covers=[f], force=True, now=NOW)
    assert res["bullets"] == 3 and res["covers"] == [f]
    assert validate(vault, include_dotpm=False, now=NOW)["errors"] == []


def test_many_covers_keep_the_cite_once_rule():
    _, problems = check_bullets("- one [[a]]\n- two [[a]] [[b]]", ["a", "b"])
    assert any("cited more than once" in p for p in problems)
    _, problems = check_bullets("- one [[a]]\n- two [[a]]\n- three [[a]]", ["a"])
    assert problems == []
