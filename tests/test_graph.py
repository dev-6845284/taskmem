"""B6: `tm graph` colour groups (Design.md §10, §15.9)."""
from __future__ import annotations

import json

import pytest
from test_tasks import FakeClient

from taskmem import cli
from taskmem.core.errors import TmError
from taskmem.core.ops import graph as gr

# a stand-in with the dotpm script's interface, so the tests do not depend on the installed skill
FAKE_SCRIPT = '''
import json
def group(query, hexcolor):
    return {"query": query, "color": {"a": 1, "rgb": int(hexcolor.lstrip("#"), 16)}}
def color_groups(st):
    return [group("[pm-project:true]", "#8b72be")] + [group(f"[status:{s}]", "#34c070") for s in sorted(st)]
def reload_js(gs):
    return "groups " + str(len(gs))
'''


@pytest.fixture
def script(tmp_path):
    p = tmp_path / "graph_colors.py"
    p.write_text(FAKE_SCRIPT, encoding="utf-8")
    return str(p)


@pytest.fixture
def client():
    c = FakeClient()
    c.add_project("Core")
    return c


def test_every_query_is_short_and_every_key_is_coloured():
    assert all(len(q) <= gr.MAX_QUERY_CHARS for q, _ in gr.TM_GROUPS)
    assert [g for g in gr.g_values() if gr.first_group(g) is None] == []
    by = {g: gr.TM_GROUPS[gr.first_group(g)][1] for g in gr.g_values()}
    assert by["live-session"] == "#ff3d8b" and by["live-sub"] == "#ff8cc0"
    assert by["active-fact"] == "#14b8a6" and by["superseded-fact"] == "#7fb8b0"
    assert by["active-summary"] == by["active-tsummary"] == "#22d3ee"
    archived = {by[g] for g in gr.g_values() if g.startswith("archived-")}
    assert archived == {"#6b7280"}
    assert by["active-core"] == by["active-realm"] == "#1e293b"
    assert by["stale-sub"] == "#b0003a" and by["ended-session"] == "#c9b3bd"
    assert gr.TM_GROUPS[gr.first_group("live-session", "claude")][1] == "#ff3d8b"
    assert gr.TM_GROUPS[gr.first_group("live-sub", "claude")][1] == "#ff8cc0"
    assert gr.TM_GROUPS[gr.first_group("live-session", "gemini")][1] == "#a3e635"
    assert gr.TM_GROUPS[gr.first_group("live-sub", "gemini")][1] == "#d9f99d"
    assert gr.TM_GROUPS[gr.first_group("live-session", None)][1] == "#ff3d8b"
    assert gr.TM_GROUPS[gr.first_group("live-sub", None)][1] == "#ff8cc0"
    assert gr.TM_GROUPS[gr.first_group("live-session", "claude", "claude-code")][1] == "#ff3d8b"
    assert gr.TM_GROUPS[gr.first_group("live-session", "claude", "antigravity")][1] == "#f59e0b"
    assert gr.TM_GROUPS[gr.first_group("live-session", "gpt", "codex")][1] == "#3b82f6"
    assert gr.TM_GROUPS[gr.first_group("live-sub", "gpt", "codex")][1] == "#93c5fd"
    assert gr.TM_GROUPS[gr.first_group("live-sub", "claude", "antigravity")][1] == "#fcd34d"
    assert gr.TM_GROUPS[gr.first_group("live-session", "gemini", "antigravity")][1] == "#a3e635"
    assert gr.TM_GROUPS[gr.first_group("ended-session", "claude", "antigravity")][1] == "#c9b3bd"


def test_dry_run_counts_notes_and_writes_nothing(vault, client, script):
    res = gr.tm_graph(vault, client, dotpm_script=script, evaluator=lambda v, js: pytest.fail("no eval"))
    assert not res["applied"] and res["too_long"] == [] and res["uncovered"] == []
    counts = {g["query"]: g["notes"] for g in res["tm"]}
    assert counts["[g:active-fact]"] >= 1 and counts["[g:active-core] OR [g:active-realm]"] >= 2
    assert res["dotpm"] == ["[pm-project:true]", "[status:cancelled]", "[status:done]", "[status:in-progress]",
                            "[status:todo]"]
    assert res["total"] == len(gr.TM_GROUPS) + 5
    assert not (vault / ".obsidian" / "graph.json").exists()


def test_apply_prepends_tm_groups_and_keeps_other_settings(vault, client, script):
    path = vault / ".obsidian" / "graph.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"showTags": True, "colorGroups": [{"query": "old"}]}), encoding="utf-8")
    seen = []
    res = gr.tm_graph(vault, client, apply=True, dotpm_script=script, evaluator=lambda v, js: seen.append(js) or "ok")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert cfg["showTags"] is True and res["applied"] and res["obsidian"] == "ok"
    queries = [g["query"] for g in cfg["colorGroups"]]
    n = len(gr.TM_GROUPS)
    assert queries[:n] == [q for q, _ in gr.TM_GROUPS] and queries[n] == "[pm-project:true]"
    assert cfg["colorGroups"][0]["color"] == {"a": 1, "rgb": int(gr.TM_GROUPS[0][1][1:], 16)}
    assert seen == [f"groups {len(queries)}"]


def test_apply_refuses_bad_groups(vault, client, script, monkeypatch):
    monkeypatch.setattr(gr, "TM_GROUPS", [*gr.TM_GROUPS, ("[g:active-summary] OR [g:active-tsummary]", "#000000")])
    with pytest.raises(TmError) as e:
        gr.tm_graph(vault, client, apply=True, dotpm_script=script, evaluator=lambda v, js: "")
    assert e.value.code == "E_STATE" and "active-tsummary" in e.value.message
    monkeypatch.setattr(gr, "TM_GROUPS", gr.TM_GROUPS[:2])
    assert "active-fact" in gr.tm_graph(vault, client, dotpm_script=script)["uncovered"]


def test_missing_or_changed_script(tmp_path, client, vault):
    with pytest.raises(TmError) as e:
        gr.tm_graph(vault, client, dotpm_script=str(tmp_path / "nope.py"))
    assert e.value.code == "E_NOT_FOUND"
    bad = tmp_path / "old.py"
    bad.write_text("def group(q, c):\n    return {}\n", encoding="utf-8")
    with pytest.raises(TmError) as e:
        gr.tm_graph(vault, client, dotpm_script=str(bad))
    assert e.value.code == "E_STATE" and "color_groups" in e.value.message


def test_real_dotpm_script_interface(vault):
    path = gr.DOTPM_SCRIPT.expanduser()
    if not path.is_file():
        pytest.skip("dotpm skill not installed")
    mod = gr.load_dotpm_script(path)
    groups = mod.color_groups(gr.task_statuses(vault))
    assert groups[0]["query"] == "[pm-project:true]" and all("rgb" in g["color"] for g in groups)


def test_cli_graph_dry_run(vault, script, monkeypatch, capsys):
    monkeypatch.setattr("taskmem.cli.common.TaskStore", lambda s: FakeClient())
    assert cli.main(["--vault", str(vault), "graph", "--dotpm-script", script]) == 0
    out = capsys.readouterr().out
    assert "[g:live-session]" in out and "dry run" in out and "TOO LONG" not in out


def test_dry_run_counts_claude_and_gemini_sessions(vault, client, script):
    from taskmem.core.ops import session as ses
    from taskmem.core.store import Store

    st = Store(vault)
    ses.session_start(st, "11111111-2222-4333-8444-555555555555", host="h", ai="claude")
    ses.session_start(st, "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", host="h", ai="gemini")
    res = gr.tm_graph(vault, client, dotpm_script=script, evaluator=lambda v, js: pytest.fail("no eval"))
    counts = {g["query"]: g["notes"] for g in res["tm"]}
    assert "[g:live-session] [ai:claude]" not in counts        # Claude uses the generic live colours
    assert counts["[g:live-session] [ai:gemini]"] == 1
    assert counts["[g:live-session]"] >= 1                     # the Claude session (and fixture nodes)
