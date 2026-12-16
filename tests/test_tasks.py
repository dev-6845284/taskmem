"""B4: task scoping, splitting, create, brief, update, wave_open (Design.md §4, §6) over a fake dotpm."""
from __future__ import annotations

import copy
import json

import pytest
from conftest import NOW, make_client

from taskmem.core import notes
from taskmem.core.errors import TmError
from taskmem.core.ids import check_title
from taskmem.core.ops import realm as rl
from taskmem.core.ops import scope as sc
from taskmem.core.ops import task as tk
from taskmem.core.ops import wave as wv
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

STATUSES = [{"id": "todo", "complete": False}, {"id": "in-progress", "complete": False},
            {"id": "done", "complete": True}, {"id": "cancelled", "complete": True}]


class FakeClient:
    """In-memory stand-in for DotpmClient (same method names and result shapes)."""

    def __init__(self):
        self.projects, self.tasks, self.calls, self.n = {}, {}, [], 0
        self.fail_after = None

    def _id(self, prefix):
        self.n += 1
        return f"{prefix}{self.n:04d}"

    def add_project(self, title, parent=None, archived=False, description=""):
        pid = self._id("p")
        folder = f"Projects/{self.projects[parent]['title']}/{title}" if parent else f"Projects/{title}"
        self.projects[pid] = {"id": pid, "title": title, "parentId": parent, "archived": archived,
                              "path": f"{folder}/{title}.md", "description": description, "statuses": STATUSES}
        return self.projects[pid]

    def add_task(self, project_id, **f):
        tid = self._id("t")
        self.tasks[tid] = {"id": tid, "projectId": project_id, "parentId": None, "type": "task",
                           "status": "todo", "progress": 0, "tags": [], "dependencies": [],
                           "description": "", "archived": False, "updatedAt": "u0",
                           "path": f"Projects/x/_tasks/{f.get('title', tid).lower().replace(' ', '-')}.md", **f}
        return self.tasks[tid]

    # ---- DotpmClient surface ----
    def get_project(self, pid):
        if pid not in self.projects:
            raise TmError("E_NOT_FOUND", f"no project {pid}")
        return copy.deepcopy(self.projects[pid])

    def list_projects(self, include_archived=False):
        return [copy.deepcopy(p) for p in self.projects.values() if include_archived or not p["archived"]]

    def complete_statuses(self, pid):
        return {s["id"] for s in self.get_project(pid)["statuses"] if s["complete"]}

    def list_tasks(self, pid, include_archived=False):
        return [copy.deepcopy(t) for t in self.tasks.values() if t["projectId"] == pid
                and (include_archived or not t["archived"])]

    def get_task(self, tid):
        if tid not in self.tasks:
            raise TmError("E_NOT_FOUND", f"no task {tid}")
        return copy.deepcopy(self.tasks[tid])

    def create_task(self, pid, fields):
        self.calls.append(("create_task", pid, copy.deepcopy(fields)))
        if self.fail_after is not None and sum(c[0] == "create_task" for c in self.calls) > self.fail_after:
            raise TmError("E_DOTPM_DOWN", "dotpm went away")
        check_title(fields["title"])
        return copy.deepcopy(self.add_task(pid, **fields))

    def update_task(self, tid, fields, expected_updated_at=None):
        self.calls.append(("update_task", tid, copy.deepcopy(fields), expected_updated_at))
        t = self.tasks[tid]
        if expected_updated_at is not None and expected_updated_at != t["updatedAt"]:
            raise TmError("E_CONFLICT", "changed")
        t.update(fields)
        t["updatedAt"] += "x"
        return copy.deepcopy(t)

    def merge_list(self, tid, field, add=(), remove=()):
        t = self.get_task(tid)
        have = t.get(field) or []
        vals = [v for v in have if v not in set(remove)] + [v for v in add if v not in have]
        return self.update_task(tid, {field: vals}, t["updatedAt"])

    def update_project(self, pid, fields, expected_updated_at=None):
        self.calls.append(("update_project", pid, copy.deepcopy(fields)))
        self.get_project(pid)
        self.projects[pid].update({k: v for k, v in fields.items() if k in ("parentId", "description")})
        return self.get_project(pid)

    def create_project(self, fields):
        self.calls.append(("create_project", copy.deepcopy(fields)))
        check_title(fields["title"])
        return copy.deepcopy(self.add_project(fields["title"], fields.get("parentId"),
                                              description=fields.get("description", "")))


XL_SCOPE = {"deliverables": 2, "modules": ["features/facebook", "analysis/content_engine"],
            "external": ["apify-run ~40min, $3"], "unknowns": 1, "est_calls": 200, "est_hours": 4,
            "envs": ["dev", "prod"]}


@pytest.fixture
def dp(client_kind, tmp_path):
    c = make_client(client_kind, FakeClient, tmp_path / "pm")
    c.core = c.add_project("Core")
    c.wave = c.add_project("CO-W01 first", parent=c.core["id"])
    return c


@pytest.fixture
def store(vault):
    return Store(vault)


# ---- task_scope ------------------------------------------------------------------------------
@pytest.mark.parametrize("calls,hours,size", [(30, 0.5, "S"), (31, 0.2, "M"), (80, 1.5, "M"),
                                              (10, 1.6, "L"), (150, 3, "L"), (151, 1, "XL"), (None, 4, "XL")])
def test_size_classes(calls, hours, size):
    assert sc.size_of(calls, hours) == size


def test_scope_rules_each_fire():
    base = {"deliverables": 1, "modules": ["a/b"], "est_calls": 20, "est_hours": 0.4}
    assert sc.task_scope(base) | {} and not sc.task_scope(base)["split"]
    cases = {"R1": {"deliverables": 3}, "R2": {"est_calls": 121}, "R3": {"external": ["paid scan"]},
             "R4": {"unknowns": 2}, "R5": {"modules": ["a/b", "c/d", "e/f"]}, "R6": {"envs": ["dev", "prod"]}}
    for rule, extra in cases.items():
        res = sc.task_scope({**base, **extra})
        assert res["split"] and [r[:2] for r in res["reasons"]] == [rule], (rule, res["reasons"])
    both = sc.task_scope({**base, "modules": ["web/frontend/app", "api/server"]})
    assert any(r.startswith("R5: both backend and frontend") for r in both["reasons"])
    # R3 needs code work: an external step alone is no split reason
    assert not sc.task_scope({"deliverables": 1, "external": ["scan"], "est_calls": 5})["split"]


def test_scope_from_description_and_errors():
    desc = sc.render_description("x", "y", {"deliverables": 1, "est_calls": 40})
    assert "```tm-scope" in desc and "size: M" in desc
    assert sc.task_scope(desc)["size"] == "M"
    assert sc.parse_scope(desc)["est_calls"] == 40
    with pytest.raises(TmError) as e:
        sc.task_scope("no block here")
    assert e.value.code == "E_SCOPE"
    with pytest.raises(TmError) as e:
        sc.task_scope({"bogus": 1})
    assert e.value.code == "E_SCHEMA"
    # size is derived, never taken from the input
    assert sc.task_scope({"est_calls": 500, "size": "S"})["size"] == "XL"
    assert sc.task_scope({})["warnings"]


def test_template_shape_for_xl_draft():
    res = sc.task_scope(XL_SCOPE, title="Forum scan")
    assert res["size"] == "XL" and res["split"]
    assert {r[:2] for r in res["reasons"]} == {"R2", "R3", "R6"}
    kids = res["template"]
    assert [k["key"] for k in kids] == ["P", "B1", "B2", "W", "V", "R"]
    deps = {k["key"]: k["depends_on_local"] for k in kids}
    assert deps == {"P": [], "B1": ["P"], "B2": ["P"], "W": ["B2"], "V": ["B1", "B2", "W"], "R": ["V"]}
    assert kids[-1]["title"] == "R promote to PROD – Forum scan"


# ---- task_create -----------------------------------------------------------------------------
def test_create_branch_and_leaf(dp):
    br = tk.task_create(dp, "Forum scan", XL_SCOPE, "two scans", "both CSVs exist", wave_id=dp.wave["id"])
    t = dp.tasks[br["task"]["id"]]
    assert t["type"] == "task" and t["tags"] == ["tm/branch", "tm/size-xl"] and t["parentId"] is None
    assert t["description"].startswith("**Deliverable:** two scans\n\n**Acceptance:** both CSVs exist")
    assert br["split"]["template"] and br["size"] == "XL"
    leaf = tk.task_create(dp, "Leaf one", {"est_calls": 20}, "d", "a", parent_task_id=t["id"], kind="leaf")
    lt = dp.tasks[leaf["task"]["id"]]
    assert lt["type"] == "subtask" and lt["parentId"] == t["id"] and lt["tags"] == ["tm/leaf", "tm/size-s"]
    with pytest.raises(TmError) as e:
        tk.task_create(dp, "Too big", {"est_hours": 2}, "d", "a", parent_task_id=t["id"], kind="leaf")
    assert e.value.code == "E_SCOPE"
    with pytest.raises(TmError) as e:
        tk.task_create(dp, "No estimate", {}, "d", "a", parent_task_id=t["id"], kind="leaf")
    assert e.value.code == "E_SCOPE"
    with pytest.raises(TmError) as e:
        tk.task_create(dp, "Under a leaf", {"est_calls": 5}, "d", "a", parent_task_id=lt["id"], kind="leaf")
    assert e.value.code == "E_STATE"
    with pytest.raises(TmError) as e:
        tk.task_create(dp, "Bad #12 title", {"est_calls": 5}, "d", "a", wave_id=dp.wave["id"])
    assert e.value.code == "E_SCHEMA"


def test_create_wave_caps_and_deps(dp):
    for i in range(12):
        dp.add_task(dp.wave["id"], title=f"b{i}")
    dp.add_task(dp.wave["id"], title="finished", status="done")   # finished tasks count too (I3)
    res = tk.task_create(dp, "Thirteenth", {"est_calls": 5}, "d", "a", wave_id=dp.wave["id"],
                         depends_on=["t0003"])
    assert any(w.startswith("W_CAP") for w in res["warnings"])
    assert dp.tasks[res["task"]["id"]]["dependencies"] == ["t0003"]
    with pytest.raises(TmError) as e:
        tk.task_create(dp, "Dangling dep", {"est_calls": 5}, "d", "a", wave_id=dp.wave["id"], depends_on=["nope"])
    assert e.value.code == "E_NOT_FOUND"
    for i in range(7):
        dp.add_task(dp.wave["id"], title=f"c{i}")
    with pytest.raises(TmError) as e:
        tk.task_create(dp, "Twenty-first", {"est_calls": 5}, "d", "a", wave_id=dp.wave["id"])
    assert e.value.code == "E_CAP" and "wave_open" in e.value.message


# ---- task_split ------------------------------------------------------------------------------
def _filled(template):
    kids = copy.deepcopy(template)
    for k in kids:
        k["deliverable"] = f"deliverable of {k['key']}"
        k["acceptance"] = f"check of {k['key']}"
        if k["key"].startswith("B"):
            k["scope"]["est_calls"], k["scope"]["est_hours"] = 60, 1.25
    return kids


def test_split_xl_draft_into_p_b_w_v_r(dp):
    br = tk.task_create(dp, "Forum scan", XL_SCOPE, "two scans", "both CSVs exist", wave_id=dp.wave["id"])
    res = tk.task_split(dp, br["task"]["id"], _filled(br["split"]["template"]))
    kids = {c["key"]: dp.tasks[c["id"]] for c in res["children"]}
    assert list(kids) == ["P", "B1", "B2", "W", "V", "R"]
    for t in kids.values():
        assert t["parentId"] == br["task"]["id"] and t["type"] == "subtask"
        assert t["tags"][0] == "tm/leaf" and t["tags"][1] in ("tm/size-s", "tm/size-m")
        assert "```tm-scope" in t["description"]
    ids = {k: t["id"] for k, t in kids.items()}
    assert kids["P"]["dependencies"] == []
    assert kids["B1"]["dependencies"] == [ids["P"]] and kids["B2"]["dependencies"] == [ids["P"]]
    assert kids["W"]["dependencies"] == [ids["B2"]]
    assert kids["V"]["dependencies"] == [ids["B1"], ids["B2"], ids["W"]]
    assert kids["R"]["dependencies"] == [ids["V"]]
    # created in dependency order, so every dependency id existed when it was sent
    order = [c[2]["title"] for c in dp.calls if c[0] == "create_task"][1:]
    assert order.index(kids["P"]["title"]) < order.index(kids["B1"]["title"]) < order.index(kids["V"]["title"])
    # idempotent: a second run creates nothing new
    n = len(dp.tasks)
    again = tk.task_split(dp, br["task"]["id"], _filled(br["split"]["template"]))
    assert len(dp.tasks) == n and all(c["existing"] for c in again["children"])


def test_split_refusals_write_nothing(dp):
    parent = dp.add_task(dp.wave["id"], title="Parent", tags=["tm/branch"])
    good = {"title": "A", "deliverable": "d", "acceptance": "a", "scope": {"est_calls": 10}}
    cases = {
        "E_SCOPE": [good, {**good, "key": "big", "title": "B", "scope": {"est_hours": 2.5}}],
        "E_SCHEMA": [good, {**good, "key": "x", "title": "Bad # title"}],
        "E_CYCLE": [{**good, "key": "a", "depends_on_local": ["b"]},
                    {**good, "key": "b", "title": "B", "depends_on_local": ["a"]}],
    }
    for code, kids in cases.items():
        with pytest.raises(TmError) as e:
            tk.task_split(dp, parent["id"], kids)
        assert e.value.code == code, (code, e.value.to_dict())
    with pytest.raises(TmError) as e:
        tk.task_split(dp, parent["id"], [{**good, "acceptance": "…"}, {**good, "key": "y", "depends_on_local": ["zz"]}])
    assert e.value.code == "E_SCHEMA" and len(e.value.data["problems"]) == 3   # "…" acceptance, dup title, bad ref
    assert not [c for c in dp.calls if c[0] == "create_task"]
    leaf = dp.add_task(dp.wave["id"], title="Leaf", parentId=parent["id"], type="subtask", tags=["tm/leaf"])
    with pytest.raises(TmError) as e:
        tk.task_split(dp, leaf["id"], [good])
    assert e.value.code == "E_STATE"


def test_split_partial_failure_then_rerun(dp):
    parent = dp.add_task(dp.wave["id"], title="Parent")
    kids = [{"key": str(i), "title": f"K{i}", "deliverable": "d", "acceptance": "a", "scope": {"est_calls": 10},
             "depends_on_local": [str(i - 1)] if i else []} for i in range(4)]
    dp.fail_after = 2
    with pytest.raises(TmError) as e:
        tk.task_split(dp, parent["id"], kids)
    assert e.value.code == "E_DOTPM_DOWN" and len(e.value.data["created"]) == 2
    dp.fail_after = None
    res = tk.task_split(dp, parent["id"], kids)
    assert [c["existing"] for c in res["children"]] == [True, True, False, False]
    titles = [t["title"] for t in dp.tasks.values() if t["parentId"] == parent["id"]]
    assert sorted(titles) == ["K0", "K1", "K2", "K3"]
    k3 = next(t for t in dp.tasks.values() if t["title"] == "K3")
    k2 = next(t for t in dp.tasks.values() if t["title"] == "K2")
    assert k3["dependencies"] == [k2["id"]]
    assert "tm/branch" in dp.tasks[parent["id"]]["tags"]   # the split parent is marked a branch


# ---- task_brief ------------------------------------------------------------------------------
def test_brief_renders(store, dp):
    rl.link_core_to_realm(store, "r1", "Core")   # Core → realm r1 (already listed in the fixture)
    br = tk.task_create(dp, "Workflow change", XL_SCOPE, "dev workflow doc", "doc reviewed", wave_id=dp.wave["id"])
    kids = tk.task_split(dp, br["task"]["id"], _filled(br["split"]["template"]))["children"]
    p = dp.tasks[kids[0]["id"]]
    p["description"] += "\n## Findings (2026-11-19)\n- old finding\n\n## Summary (2026-11-20)\n- probe says use DEV\n"
    b1 = kids[1]["id"]
    out = tk.task_brief(store, dp, b1)
    md = out["markdown"]
    assert out["realm"] == "r1"
    assert "## Deliverable\ndeliverable of B1" in md and "## Acceptance\ncheck of B1" in md
    assert "## Out of scope (sibling tasks)" in md and "deliverable of B2" in md
    assert "deliverable of B1" not in md.split("## Out of scope")[1]
    dep_part = md.split("## Dependencies (summary first)")[1]
    assert "probe says use DEV" in dep_part and "old finding" not in dep_part
    assert "`features/facebook`" in md
    assert f'session_attach(node=<your node id>, task_id="{b1}")' in md and "task_done" in md
    assert "TASK LOCK" in md and "shared=true" in md and 'memory_recall(realm="r1", query="B1 build")' in md
    assert "## Open subtasks" not in md   # a leaf has no subtasks
    assert "## Memory (realm r1)" in md
    # no realm known → no memory section, still renders
    lonely = dp.add_project("Other")
    other = dp.add_task(lonely["id"], title="Lonely", description=sc.render_description("x", "y", {"est_calls": 5}))
    md2 = tk.task_brief(store, dp, other["id"])["markdown"]
    assert "## Memory" not in md2 and "## Deliverable\nx" in md2


def test_brief_lists_open_subtasks(store, dp):
    br = tk.task_create(dp, "Workflow change", XL_SCOPE, "dev workflow doc", "doc reviewed", wave_id=dp.wave["id"])
    kids = tk.task_split(dp, br["task"]["id"], _filled(br["split"]["template"]))["children"]
    dp.tasks[kids[0]["id"]]["status"] = "done"
    md = tk.task_brief(store, dp, br["task"]["id"])["markdown"]
    part = md.split("## Open subtasks")[1].split("\n## ")[0]
    assert "deliverable of B1" in part and f"`{kids[1]['id']}`" in part
    assert kids[0]["id"] not in part   # finished subtasks are left out


def test_brief_memory_hits(store, dp):
    t = dp.add_task(dp.wave["id"], title="Use DEV for code changes",
                    description=sc.render_description("edit src dev", "ok", {"est_calls": 5}))
    out = tk.task_brief(store, dp, t["id"], realm="r1")
    assert out["memory_hits"] and out["memory_hits"][0] == "fact-use-dev-eeeeee"


# ---- task_update -----------------------------------------------------------------------------
def test_update_sections_status_and_unowned(store, dp):
    t = dp.add_task(dp.wave["id"], title="Work", description="**Deliverable:** x")
    token = t["updatedAt"]
    res = tk.task_update(store, dp, t["id"], status="in-progress", progress=40, progress_md="half way",
                         findings_md="- found X", now=NOW)
    d = dp.tasks[t["id"]]
    assert d["status"] == "in-progress" and d["progress"] == 40
    assert "## Progress (2026-11-20 " in d["description"] and "## Findings (2026-11-20)\n- found X" in d["description"]
    assert res["warnings"] and res["warnings"][0].startswith("W_UNOWNED")
    assert dp.calls[-1][3] == token   # If-Match with the updatedAt that was read
    # the fixture session holds t1open
    dp.tasks["t1open"] = {**dp.add_task(dp.wave["id"], title="Held"), "id": "t1open"}
    assert tk.task_update(store, dp, "t1open", status="in-progress")["warnings"] == []
    for kw, code in [({"status": "done"}, "E_STATE"), ({"status": "nope"}, "E_SCHEMA"),
                     ({"progress": 101}, "E_SCHEMA"), ({}, "E_SCHEMA")]:
        with pytest.raises(TmError) as e:
            tk.task_update(store, dp, t["id"], **kw)
        assert e.value.code == code


# ---- wave_open -------------------------------------------------------------------------------
def test_wave_open_numbering_prev_and_realm_link(store, vault, dp):
    core = dp.add_project("Tylūs takai – pavyzdžių branduolys")
    w1 = wv.wave_open(store, dp, core["id"], "naktinis darbas")
    assert w1["project"]["title"] == "TT-W01 naktinis darbas" and w1["prev"] is None
    assert w1["project"]["parentId"] == core["id"]
    assert "description" not in dp.calls[-1][1]
    w2 = wv.wave_open(store, dp, core["id"], "antra banga", realm="r1")
    assert w2["project"]["title"] == "TT-W02 antra banga" and w2["prev"] == "TT-W01 naktinis darbas"
    created = next(c for c in reversed(dp.calls) if c[0] == "create_project")   # then the chain relink
    assert created[1]["description"].startswith("prev: [[TT-W01 naktinis darbas]]")
    assert w2["realm_linked"] is True
    realm = notes.read(vault / "TaskMem/r1/realm-r1-aaaaaa.md").meta
    assert "[[Tylūs takai – pavyzdžių branduolys]]" in realm["task_cores"]
    again = wv.wave_open(store, dp, core["id"], "antra  banga", realm="r1")
    assert again["existing"] and again["realm_linked"] is False and len(dp.projects) == 5
    dp.projects[w2["project"]["id"]]["archived"] = True       # archived waves still count for numbering
    assert wv.wave_open(store, dp, core["id"], "trecia")["project"]["title"] == "TT-W03 trecia"
    with pytest.raises(TmError) as e:
        wv.wave_open(store, dp, w1["project"]["id"], "nested")
    assert e.value.code == "E_STATE"
    with pytest.raises(TmError) as e:
        wv.wave_open(store, dp, core["id"], "x", code="tt")
    assert e.value.code == "E_SCHEMA"


def test_realm_link_keeps_vault_valid(store, vault, dp):
    rl.link_core_to_realm(store, "r1", "Core")
    res = validate(vault)
    assert res["errors"] == [], res["errors"]


# ---- CLI + MCP ---------------------------------------------------------------------------------
def test_cli_task_scope(tmp_path, capsys, vault):
    from taskmem import cli
    draft = tmp_path / "draft.json"
    draft.write_text(json.dumps(XL_SCOPE), encoding="utf-8")
    assert cli.main(["--vault", str(vault), "task", "scope", "--draft", str(draft), "--title", "Scan"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["size"] == "XL" and out["template"][0]["key"] == "P"


def test_mcp_lists_task_tools():
    import asyncio

    from taskmem.mcp_server import server
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"task_scope", "task_create", "task_split", "task_brief", "task_update", "wave_open"} <= names
