"""`tm memory health` and the `health` block of `tm export graph` (tram.graph/1.2). Synthetic vaults only."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import taskworld as tw
from conftest import base_spec, build, common

from taskmem import cli
from taskmem.core.ops import health_paths
from taskmem.core.ops.graph_export import export_graph
from taskmem.core.ops.health_paths import body_paths, classify
from taskmem.core.ops.memory_health import check, memory_health
from taskmem.core.vault import load

UP = "[[branch-workflow-dddddd]]"
POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX path forms")


def fact(s: dict, basename: str, title: str, body: str, state: str = "active", **extra) -> None:
    id_ = basename.rsplit("-", 1)[-1]
    meta = {**common("fact", id_, title, UP, state), "type": "project", "source": "s", "supersedes": None,
            "last_used": "2026-11-20", "summary": None, **extra}
    s[basename] = ["TaskMem/r1/Memory", meta, body]


@pytest.fixture(autouse=True)
def no_ephemeral(monkeypatch):
    """pytest's tmp_path lives under /tmp, which the real check skips."""
    monkeypatch.setattr(health_paths, "EPHEMERAL", ())


@pytest.fixture
def world(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))   # no ~/ai here, as on CI: `~/ai/<repo>` must not count
    files = tmp_path / "files"
    (files / "My Vault").mkdir(parents=True)
    (files / "kept.txt").write_text("x", encoding="utf-8")
    s = base_spec()
    here = files.as_posix()
    fact(s, "fact-dead-links-aaaaa2", "Dead links",
         "See [[No such note]] and [[Design]] and ![[pic.png]] and `[[in code]]`.\n"
         "Older: `fact-gone-away-zzzzz2`. Branch: `branch-workflow-dddddd`.\n")
    fact(s, "fact-paths-bbbbb2", "Paths",
         f"Kept `{here}/kept.txt`, gone `{here}/gone.txt:12`, vault {here}/My Vault/ is fine,\n"
         f"`{here}/My Vault` too. Other host `/home/nobody-xyz-9/x`, `C:\\Users\\x\\y`, "
         "route /api/v1/chat, placeholder `~/ai/<repo>` and `<HERE>`.\n".replace("<HERE>", f"{here}/<name>"))
    fact(s, "fact-new-rule-ccccc2", "New rule", "New.\n", supersedes="[[fact-old-rule-ddddd2]]")
    fact(s, "fact-old-rule-ddddd2", "Old rule", "Old.\n", state="superseded",
         superseded_by="[[fact-new-rule-ccccc2]]")
    fact(s, "fact-cites-old-eeeee2", "Cites old", "Per `fact-old-rule-ddddd2` we do X.\n")
    fact(s, "fact-new-cites-old-fffff2", "New cites own", "Replaces `fact-old-rule-ddddd2`.\n")
    fact(s, "fact-twin-one-ggggg2", "Twin", "One.\n")
    fact(s, "fact-twin-two-hhhhh2", "twin!", "Two.\n")
    done, todo, gone = (tw.basename_of(k) for k in ("leaf1", "leaf2", "gone"))
    fact(s, "fact-closed-iiiii2", "Closed", f"Done in [[{done}]], open [[{todo}]], archived [[{gone}]].\n")
    fact(s, "fact-retired-jjjjj2", "Retired", "[[No such note]]\n", state="archived")
    root = build(tmp_path / "vault", s)
    tw.build(root)
    return root


def _codes(found: dict, key: str) -> list[tuple[str, str]]:
    return sorted((p["code"], p["target"]) for p in found.get(key, []))


def test_dead_links_skip_code_attachments_and_existing_notes(world):
    found, _ = check(load(world))
    assert _codes(found, "fact-dead-links-aaaaa2") == [("dead_link", "No such note"),
                                                     ("dead_link", "fact-gone-away-zzzzz2")]
    assert "fact-retired-jjjjj2" not in found       # archived facts are not checked


@POSIX_ONLY
def test_paths_missing_unchecked_and_spaces(world):
    found, stats = check(load(world))
    here = (world.parent / "files").as_posix()
    assert _codes(found, "fact-paths-bbbbb2") == [("missing_path", f"{here}/gone.txt")]
    assert stats["unchecked_paths"] == (2 if Path("/home").is_dir() else 1)   # another user's home; a drive path


def test_superseded_refs_except_from_the_replacement(world):
    found, _ = check(load(world))
    assert _codes(found, "fact-cites-old-eeeee2") == [("superseded_ref", "fact-old-rule-ddddd2")]
    assert "use fact-new-rule-ccccc2" in found["fact-cites-old-eeeee2"][0]["detail"]
    assert "fact-new-rule-ccccc2" not in found and "fact-old-rule-ddddd2" not in found   # superseded: not checked


def test_any_other_fact_citing_a_superseded_fact_is_flagged(world):
    found, _ = check(load(world))
    assert _codes(found, "fact-new-cites-old-fffff2") == [("superseded_ref", "fact-old-rule-ddddd2")]


def test_duplicates_and_closed_targets(world):
    found, stats = check(load(world))
    assert _codes(found, "fact-twin-one-ggggg2") == [("duplicate", "fact-twin-two-hhhhh2")]
    closed = found["fact-closed-iiiii2"]
    assert {p["code"] for p in closed} == {"closed_target"} and len(closed) == 2
    assert all(p["severity"] == "info" for p in closed)
    assert any("which is done" in p["detail"] for p in closed) and any("archived" in p["detail"] for p in closed)
    assert stats["by_code"]["closed_target"] == 2 and stats["problems"] == sum(stats["by_code"].values())


def test_realm_filter_and_counts_only(world):
    idx = load(world)
    assert memory_health(idx, ["nope"])["facts"] == 0
    res = memory_health(idx, counts_only=True)
    assert "items" not in res and res["flagged"] >= 5
    full = memory_health(idx)
    assert {i["node"] for i in full["items"]} >= {"fact-dead-links-aaaaa2", "fact-closed-iiiii2"}


def test_classify_own_form(tmp_path):
    (tmp_path / "a").mkdir()
    assert classify(str(tmp_path / "a")) == "ok"
    assert classify(str(tmp_path / "b")) == "missing"
    assert classify("~/" + "<x>") == "skip"
    other = "C:\\Users\\x\\y" if os.name != "nt" else "/home/x/y"
    assert classify(other) == "unchecked"


@POSIX_ONLY
def test_body_paths_extends_unquoted_paths_with_spaces(tmp_path):
    (tmp_path / "Two Words" / "f").mkdir(parents=True)
    here = tmp_path.as_posix()
    assert body_paths(f"look in {here}/Two Words/f now.") == ([], [])
    assert body_paths(f"see https://example.com{here}/nope and {here}/nope.") == ([f"{here}/nope"], [])


def test_cli_health_and_export_block(world, capsys):
    assert cli.main(["--vault", str(world), "memory", "health", "--counts"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["by_code"]["dead_link"] == 2 and "items" not in res
    doc = export_graph(world)
    nodes = {n["key"]: n for n in doc["nodes"]}
    assert doc["contract"] == "tram.graph/1.4"
    assert [p["code"] for p in nodes["fact-dead-links-aaaaa2"]["health"]] == ["dead_link", "dead_link"]
    assert "health" not in nodes["fact-use-dev-eeeeee"] and doc["stats"]["health"]["flagged"] == res["flagged"]
    bare = export_graph(world, health=False)
    assert "health" not in bare["stats"] and not any("health" in n for n in bare["nodes"])


def test_export_with_health_matches_json_schema(world):
    from importlib import resources

    from jsonschema import Draft202012Validator
    text = resources.files("taskmem.schema").joinpath("graph/v1/graph.schema.json").read_text(encoding="utf-8")
    validator = Draft202012Validator(json.loads(text))
    doc = export_graph(world)
    assert any("health" in n for n in doc["nodes"])
    assert [f"{list(e.absolute_path)}: {e.message}" for e in validator.iter_errors(doc)] == []
    bad = {**doc, "nodes": [{**doc["nodes"][0], "health": [{"code": "dead_link"}]}]}
    assert not validator.is_valid(bad)
