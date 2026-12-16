import pytest
from conftest import NOW, build, common

from taskmem.core.ids import KINDS
from taskmem.core.ops.validate import validate


def run(root, **kw):
    return validate(root, now=NOW, **kw)


def rules(result, severity="errors"):
    return {f["rule"] for f in result[severity]}


def test_fixture_has_every_kind(spec):
    assert {m["kind"] for _, m, _ in spec.values()} == set(KINDS)


def test_valid_fixture_is_clean(vault):
    r = run(vault)
    assert r["errors"] == [] and r["warnings"] == [], r
    assert r["tm_notes"] == 10
    assert r["dotpm"] == []


# --- one invalid note per kind (schema) --------------------------------------
INVALID_PER_KIND = {
    "realm": ("realm-r1-aaaaaa", lambda m: m.pop("memory_core")),
    "core": ("core-memory-r1-bbbbbb", lambda m: m.update(scope="tasks")),
    "trunk": ("trunk-dev-cccccc", lambda m: m.pop("purpose")),
    "branch": ("branch-workflow-dddddd", lambda m: m.update(active_leaves=-1)),
    "fact": ("fact-use-dev-eeeeee", lambda m: m.update(type="opinion")),
    "summary": ("sum-workflow-gggggg", lambda m: m.update(source_hash="md5:x")),
    "tsummary": ("tsum-w01-hhhhhh", lambda m: m.update(covers=[])),
    "session": ("ses-prod-1120-iiiiii", lambda m: m.update(session_id="not-a-uuid")),
    "sub": ("sub-explore-jjjjjj", lambda m: m.pop("agent_id")),
}


@pytest.mark.parametrize("kind", sorted(INVALID_PER_KIND))
def test_invalid_note_per_kind(tmp_path, spec, kind):
    basename, mutate = INVALID_PER_KIND[kind]
    mutate(spec[basename][1])
    r = run(build(tmp_path / "v", spec))
    hits = [f for f in r["errors"] if f["rule"] == "schema" and basename in f["path"]]
    assert hits and hits[0]["code"] == "E_SCHEMA", r["errors"]


def test_unknown_key_reported_not_dropped(tmp_path, spec):
    spec["fact-use-dev-eeeeee"][1]["colour"] = "red"
    r = run(build(tmp_path / "v", spec))
    assert any("colour" in f["message"] for f in r["errors"])


# --- every invariant has a failing case --------------------------------------
def _dup_id(s):
    s["fact-use-dev-eeeeee"][1]["id"] = "cccccc"


def _bad_parent_kind(s):
    s["fact-use-dev-eeeeee"][1]["up"] = "[[core-memory-r1-bbbbbb]]"


def _caps(s):
    for i in range(13):
        id_ = f"t{chr(97 + i)}aaaa"
        s[f"trunk-x-{id_}"] = ["TaskMem/r1/Memory", {**common("trunk", id_, f"T {i}", "[[core-memory-r1-bbbbbb]]"),
                                                     "purpose": "p"}, ""]


def _orphan(s):
    m = {**common("branch", "oooooo", "Lonely", "[[trunk-dev-cccccc]]"), "purpose": "p"}
    m["created"] = "2026-11-17T00:00:00Z"
    s["branch-lonely-oooooo"] = ["TaskMem/r1/Memory", m, ""]


def _ended_holds_task(s):
    m = s["ses-prod-1120-iiiiii"][1]
    m.update(state="ended", g="ended-session", ended="2026-11-20T09:00:00Z")


def _summary_mismatch(s):
    s["sum-workflow-gggggg"][2] = "- forgot to cite\n"


def _archive_folder(s):
    s["fact-use-dev-eeeeee"][0] = "TaskMem/r1/Memory/Archive"


def _bad_name(s):
    s["fact-bad-kkkkkk"] = ["TaskMem/r1/Memory", {**common("fact", "kkkkkk", "Bad", "[[branch-workflow-dddddd]]"),
                            "type": "user", "source": "x", "last_used": "2026-11-20"}, ""]
    folder, meta, body = s.pop("fact-bad-kkkkkk")
    s["trunk-bad-kkkkkk"] = [folder, meta, body]  # prefix trunk- on a fact


def _graph_key(s):
    s["fact-use-dev-eeeeee"][1]["g"] = "archived-fact"


def _unresolved(s):
    s["fact-use-dev-eeeeee"][1]["supersedes"] = "[[fact-ghost-zzzzzz]]"


def _rev_time(s):
    s["fact-use-dev-eeeeee"][1].update(created="2026-11-20T09:00:00Z", updated="2026-11-20T08:00:00Z")


def _sub_older(s):
    s["sub-explore-jjjjjj"][1]["started"] = "2026-11-20T06:00:00Z"


INVARIANT_CASES = {
    "I1": _dup_id, "I2": _bad_parent_kind, "I3": _caps, "I4": _orphan, "I5": _ended_holds_task,
    "I6": _summary_mismatch, "I7": _archive_folder, "I8": _bad_name, "I9": _graph_key,
    "I10": _unresolved, "I11": _rev_time, "I12": _sub_older,
}


@pytest.mark.parametrize("rule", sorted(INVARIANT_CASES, key=lambda r: int(r[1:])))
def test_invariant_failing_case(tmp_path, spec, rule):
    INVARIANT_CASES[rule](spec)
    r = run(build(tmp_path / "v", spec))
    assert rule in rules(r), r["errors"]


def test_i2_cycle(tmp_path, spec):
    s = spec
    s["trunk-dev-cccccc"][1]["up"] = "[[trunk-two-tttttt]]"
    s["trunk-two-tttttt"] = ["TaskMem/r1/Memory", {**common("trunk", "tttttt", "Two", "[[trunk-dev-cccccc]]"),
                                                   "purpose": "p"}, ""]
    r = run(build(tmp_path / "v", s))
    assert any(f["code"] == "E_CYCLE" for f in r["errors"])


def test_i3_soft_cap_is_warning(tmp_path, spec):
    for i in range(9):
        id_ = f"t{chr(97 + i)}aaaa"
        spec[f"trunk-x-{id_}"] = ["TaskMem/r1/Memory", {**common("trunk", id_, f"T {i}", "[[core-memory-r1-bbbbbb]]"),
                                                        "purpose": "p"}, ""]
    r = run(build(tmp_path / "v", spec))
    assert "I3" in rules(r, "warnings") and "I3" not in rules(r)


def test_i5_finished_task(tmp_path, spec):
    spec["ses-prod-1120-iiiiii"][1].update(task="[[done-task]]", task_id="t2done")
    r = run(build(tmp_path / "v", spec))
    assert any(f["rule"] == "I5" and "finished" in f["message"] for f in r["errors"])


def test_i5_link_and_id_disagree(tmp_path, spec):
    spec["ses-prod-1120-iiiiii"][1].update(task_id="t2done")
    r = run(build(tmp_path / "v", spec))
    assert any(f["rule"] == "I5" and "!=" in f["message"] for f in r["errors"])


def test_i6_tsummary_missing_task(tmp_path, spec):
    spec["tsum-w01-hhhhhh"][1].update(covers=["[[gone-task]]"], covers_ids=["t9gone"])
    r = run(build(tmp_path / "v", spec))
    assert any(f["rule"] == "I6" for f in r["errors"])


def test_contract_version(tmp_path, spec):
    spec["fact-use-dev-eeeeee"][1]["tmv"] = 2
    r = run(build(tmp_path / "v", spec))
    assert any(f["code"] == "E_CONTRACT_VERSION" for f in r["errors"])


def test_scope_filters_by_realm(tmp_path, spec):
    _graph_key(spec)
    root = build(tmp_path / "v", spec)
    assert rules(run(root, scope="r1")) == {"I9"}
    assert run(root, scope="other")["errors"] == []


def test_fix_recomputes_graph_key(tmp_path, spec):
    _graph_key(spec)
    root = build(tmp_path / "v", spec)
    r = run(root, fix=True)
    assert r["fixed"] and r["errors"] == []
    assert run(root)["errors"] == []


def test_dotpm_findings(tmp_path, spec):
    root = build(tmp_path / "v", spec)
    tasks = root / "Projects/Core/W01 wave/_tasks"
    (tasks / "n1-#109.md").write_text('---\npm-task: true\nid: "t3hash"\ntitle: "N1 #109"\n---\n', encoding="utf-8")
    (tasks / "open-task 1.md").write_text('---\npm-task: true\nid: "t4copy"\ntitle: "Open task"\n---\n',
                                          encoding="utf-8")
    (tasks / "n1-.md").write_text("", encoding="utf-8")
    r = run(root)
    msgs = " | ".join(f["message"] for f in r["dotpm"])
    assert "'#'" in msgs and "collision" in msgs and "0-byte" in msgs
    assert r["errors"] == []  # dotpm findings never count as tm errors


def test_tm_note_inside_projects(tmp_path, spec):
    root = build(tmp_path / "v", spec)
    fact = root / "Projects/Core/W01 wave/_tasks/fact-x-qqqqqq.md"
    fact.write_text("---\ntmv: 1\nkind: fact\n---\n", encoding="utf-8")
    assert "I8" in rules(run(root))


@pytest.mark.parametrize("ai,ok", [("claude", True), ("gemini", True), (None, True), ("Bad AI!", False)])
def test_session_and_sub_ai_schema(tmp_path, spec, ai, ok):
    spec["ses-prod-1120-iiiiii"][1]["ai"] = ai
    spec["sub-explore-jjjjjj"][1]["ai"] = ai
    r = run(build(tmp_path / "v", spec))
    if ok:
        assert r["errors"] == []
    else:
        assert {f["code"] for f in r["errors"]} == {"E_SCHEMA"}
