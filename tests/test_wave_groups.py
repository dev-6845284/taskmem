"""Wave group rules: kind names, matching, groups of at most 12."""
from __future__ import annotations

from collections import Counter

import pytest

from taskmem.core.errors import TmError
from taskmem.core.ops.wave_groups import clean_kind, group_waves, kind_counts, match_kind, stored_kind


def ws(*kinds):
    return [(f"w{i:02d}", k) for i, k in enumerate(kinds, 1)]


def test_twelve_waves_are_not_grouped_thirteen_are():
    assert group_waves(ws(*["Looks"] * 12)) == {}
    assert set(group_waves(ws(*["Looks"] * 13)).values()) == {"Looks 1", "Looks 2"}


def test_one_run_has_no_number_and_runs_hold_twelve():
    got = group_waves(ws(*["Cases"] * 25, *["Looks"] * 3))
    assert Counter(got.values()) == {"Cases 1": 12, "Cases 2": 12, "Cases 3": 1, "Looks": 3}
    assert got["w12"] == "Cases 1" and got["w13"] == "Cases 2"


def test_unsorted_waves_form_their_own_groups():
    got = group_waves(ws(*[None] * 13, "Looks"))
    assert Counter(got.values()) == {"Not sorted yet 1": 12, "Not sorted yet 2": 1, "Looks": 1}


def test_case_does_not_split_a_group():
    got = group_waves(ws("Kite repairs", "kite REPAIRS", *["Looks"] * 11))
    assert got["w01"] == got["w02"] == "Kite repairs"


def test_clean_and_match():
    assert clean_kind("  Kite   repairs ") == "Kite repairs" and clean_kind(" ") is None and clean_kind(None) is None
    assert match_kind("kite REPAIRS", ["Looks", "Kite repairs"]) == "Kite repairs"
    assert match_kind("Sound", ["Looks"]) == "Sound"


@pytest.mark.parametrize("bad", ["x" * 41, "not sorted YET", "Kite repairs 2"])
def test_bad_kinds_are_refused(bad):
    with pytest.raises(TmError) as e:
        clean_kind(bad)
    assert e.value.code == "E_SCHEMA"


def test_hand_edited_kinds_are_tidied_or_count_as_unsorted():
    got = group_waves(ws("Kite repairs", "Kite  repairs ", " ", "Cases 1", "Not sorted yet", 7, *["Looks"] * 7))
    assert got["w01"] == got["w02"] == "Kite repairs"
    assert {got[w] for w in ("w03", "w04", "w05", "w06")} == {"Not sorted yet"}
    assert kind_counts([" Kite  repairs", "kite repairs", " ", "Cases 1", 7]) == {"Kite repairs": 2}
    assert stored_kind(" Looks ") == "Looks" and stored_kind("Cases 1") is None and stored_kind(["a"]) is None


def test_kind_counts():
    assert kind_counts(["Looks", "looks", None, "Cases"]) == {"Looks": 2, "Cases": 1}
