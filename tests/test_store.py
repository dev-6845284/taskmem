import os

import pytest
from conftest import common

from taskmem.core.errors import TmError
from taskmem.core.store import Store, _try_lock, _unlock

FACT = "TaskMem/r1/Memory/fact-use-dev-eeeeee.md"


def new_fact_meta(id_="mmmmmm"):
    return {**common("fact", id_, "New fact", "[[branch-workflow-dddddd]]"), "type": "user",
            "source": "test", "supersedes": None, "last_used": "2026-11-20", "summary": None}


def test_create_sets_rev_and_g(vault):
    st = Store(vault)
    meta = new_fact_meta()
    meta["g"] = "wrong"
    n = st.write("TaskMem/r1/Memory/fact-new-fact-mmmmmm.md", meta, "Body\n", create=True)
    assert n.meta["rev"] == 1 and n.meta["g"] == "active-fact"
    with pytest.raises(TmError) as e:
        st.write("TaskMem/r1/Memory/fact-new-fact-mmmmmm.md", meta, "x", create=True)
    assert e.value.code == "E_CONFLICT"


def test_update_bumps_rev_and_keeps_body(vault):
    st = Store(vault)
    n = st.read(FACT)
    n2 = st.write(FACT, {**n.meta, "title": "Use DEV always", "aliases": ["Use DEV always"]}, n.body)
    assert n2.meta["rev"] == n.meta["rev"] + 1
    assert n2.body == n.body and n2.meta["created"] == n.meta["created"]


def test_stale_rev_conflicts(vault):
    st = Store(vault)
    n = st.read(FACT)
    st.write(FACT, n.meta, n.body)  # rev 1 -> 2
    with pytest.raises(TmError) as e:
        st.write(FACT, n.meta, "lost update")  # still says rev 1
    assert e.value.code == "E_CONFLICT" and e.value.exit_code == 4
    assert "lost update" not in (vault / FACT).read_text(encoding="utf-8")


def test_id_is_immutable(vault):
    st = Store(vault)
    n = st.read(FACT)
    with pytest.raises(TmError) as e:
        st.write(FACT, {**n.meta, "id": "zzzzzz"}, n.body)
    assert e.value.code == "E_INVARIANT"


def test_invalid_meta_refused_and_file_unchanged(vault):
    st = Store(vault)
    before = (vault / FACT).read_text(encoding="utf-8")
    n = st.read(FACT)
    with pytest.raises(TmError) as e:
        st.write(FACT, {**n.meta, "type": "opinion"}, n.body)
    assert e.value.code == "E_SCHEMA"
    assert (vault / FACT).read_text(encoding="utf-8") == before
    assert not [p for p in (vault / FACT).parent.iterdir() if p.name.endswith(".tmp")]


def test_bad_title_and_forbidden_key(vault):
    st = Store(vault)
    n = st.read(FACT)
    for meta in ({**n.meta, "title": "N1 #109"}, {**n.meta, "status": "todo"}):
        with pytest.raises(TmError) as e:
            st.write(FACT, meta, n.body)
        assert e.value.code == "E_SCHEMA"


def test_archived_state_requires_archive_folder(vault):
    st = Store(vault)
    n = st.read(FACT)
    with pytest.raises(TmError) as e:
        st.write(FACT, {**n.meta, "state": "archived"}, n.body)
    assert e.value.code == "E_INVARIANT"


def test_writes_only_under_taskmem(vault):
    st = Store(vault)
    for bad in ("Projects/Core/x.md", "TaskMem/.tm/x.md", "../outside.md"):
        with pytest.raises(TmError) as e:
            st.write(bad, new_fact_meta(), "", create=True)
        assert e.value.code == "E_SCHEMA"


def test_newer_contract_refused(vault):
    st = Store(vault)
    n = st.read(FACT)
    with pytest.raises(TmError) as e:
        st.write(FACT, {**n.meta, "tmv": 2}, n.body)
    assert e.value.code == "E_CONTRACT_VERSION" and e.value.exit_code == 7


def test_lock_timeout(vault):
    st = Store(vault, lock_timeout=0.2)
    st.state_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(st.state_dir / "lock", os.O_RDWR | os.O_CREAT)
    _try_lock(fd)  # another holder (separate open file: flock on POSIX, msvcrt byte lock on Windows)
    try:
        n = st.read(FACT)
        with pytest.raises(TmError) as e:
            st.write(FACT, n.meta, n.body)
        assert e.value.code == "E_LOCKED" and e.value.exit_code == 5
    finally:
        _unlock(fd)
        os.close(fd)
    st.write(FACT, n.meta, n.body)  # free again


def test_move_keeps_basename(vault):
    st = Store(vault)
    with pytest.raises(TmError):
        st.move(FACT, "TaskMem/r1/Memory/Archive/fact-other-eeeeee.md")
    dst = st.move(FACT, "TaskMem/r1/Memory/Archive/fact-use-dev-eeeeee.md")
    assert dst.exists() and not (vault / FACT).exists()


def test_delete_with_rev(vault):
    st = Store(vault)
    with pytest.raises(TmError):
        st.delete(FACT, expected_rev=99)
    st.delete(FACT, expected_rev=1)
    assert not (vault / FACT).exists()
