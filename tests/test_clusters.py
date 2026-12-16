"""B19 trunk-owned task cores + wave_move, B20 cluster tags and the cluster advisor."""
from __future__ import annotations

import re

import pytest
from storeclient import StoreClient
from test_tasks import FakeClient

from taskmem.core import notes
from taskmem.core.errors import TmError
from taskmem.core.ops import clusters as cl
from taskmem.core.ops import memory as mem
from taskmem.core.ops import realm as rl
from taskmem.core.ops import task_recall as tr
from taskmem.core.ops import upkeep as up
from taskmem.core.ops import wave_move as wm
from taskmem.core.ops.validate import validate
from taskmem.core.store import Store

ANIM = "tm/c/motion-graphics"


class FileClient(FakeClient):
    """Projects also exist as vault notes; parentId is read back from the note, as dotpm does."""

    def __init__(self, root):
        super().__init__()
        self.root = root

    def add_project(self, title, parent=None, archived=False, description=""):
        p = super().add_project(title, parent, archived, description or ("prev: [[x]]" if parent else ""))
        if parent:      # keep every folder directly under its core, as dotpm does
            core = self.projects[parent]
            while core["parentId"]:
                core = self.projects[core["parentId"]]
            p["path"] = f"Projects/{core['title']}/{title}/{title}.md"
        self._write(p)
        return p

    def _write(self, p):
        f = self.root / p["path"]
        f.parent.mkdir(parents=True, exist_ok=True)
        parent = f'parent: "[[{self.projects[p["parentId"]]["path"][:-3]}]]"\n' if p["parentId"] else ""
        arch = "archived: true\n" if p["archived"] else ""
        desc = f"{p['description']}\n" if p["description"] else ""
        f.write_text(f'---\npm-project: true\nid: "{p["id"]}"\ntitle: "{p["title"]}"\n{parent}{arch}---\n\n'
                     f"# {p['title']}\n\n{desc}", encoding="utf-8")

    def update_project(self, pid, fields, expected_updated_at=None):
        self.calls.append(("update_project", pid, dict(fields)))
        self._sync(self.projects[pid])
        self.projects[pid].update({k: v for k, v in fields.items() if k in ("parentId", "description")})
        self._write(self.projects[pid])
        return self.get_project(pid)

    def _sync(self, p):
        text = (self.root / p["path"]).read_text(encoding="utf-8")
        m = re.search(r'(?m)^parent: "\[\[(.+)\]\]"', text)
        by_path = {q["path"][:-3]: q["id"] for q in self.projects.values()}
        p["parentId"] = by_path.get(m.group(1)) if m else None

    def get_project(self, pid):
        if pid in self.projects:
            self._sync(self.projects[pid])
        return super().get_project(pid)

    def list_projects(self, include_archived=False):
        for p in self.projects.values():
            self._sync(p)
        return super().list_projects(include_archived)


@pytest.fixture
def store(vault):
    return Store(vault)


@pytest.fixture
def world(store, vault, client_kind):
    """Realm r1: trunk 'Motion graphics' (one branch); core Survey with waves TR-W01 (survey work) and
    TR-W02/W03 (animation work); core Anim with no waves, listed by the realm."""
    c = FileClient(vault) if client_kind == "fake" else StoreClient(vault)   # the store: the same vault
    t = mem.trunk_create(store, "r1", "Motion graphics", "animation clips", ["animation", "render", "fx"])
    b = mem.branch_create(store, t["node"], "Video effects", "fx clips", ["fx", "render"])
    c.survey, c.anim = c.add_project("Survey"), c.add_project("Anim")
    c.w1 = c.add_project("TR-W01 comments", parent=c.survey["id"])
    c.w2 = c.add_project("TR-W02 animations", parent=c.w1["id"])
    c.w3 = c.add_project("TR-W03 fx render", parent=c.w2["id"])
    if client_kind == "store":                       # FileClient gives every wave this description itself
        for w in (c.w1, c.w2, c.w3):
            c.projects[w["id"]]["description"] = "prev: [[x]]"
    for w, tag, title in ((c.w1, "tm/c/survey", "collect comments"), (c.w2, ANIM, "render animation"),
                          (c.w3, ANIM, "fx render pass")):
        for i in range(2):
            c.add_task(w["id"], title=f"{title} {i}", tags=[tag])
    for core in ("Survey", "Anim"):
        rl.link_core_to_realm(store, "r1", core)
    c.trunk, c.branch = t["node"], b["node"]
    return c


def _realm_cores(store):
    return notes.read(rl.find_realm(store, "r1")).meta["task_cores"]


def test_place_core_under_trunk_and_back(store, world):
    res = rl.place_core(store, "Anim", trunk="Motion graphics")
    assert res == {"core": "Anim", "realm": "r1", "listed_by": world.trunk, "changed": True}
    assert "[[Anim]]" not in _realm_cores(store)
    assert notes.read(mem.find_memory(store, world.trunk).path).meta["task_cores"] == ["[[Anim]]"]
    assert rl.realm_for_core(store, "Anim") == "r1" and ("r1", "Anim") in up.realm_cores(store)
    assert rl.link_core_to_realm(store, "r1", "Anim") is False            # wave_open(realm=) adds no loop
    assert not [e for e in validate(store.vault)["errors"] if "listed by" in e["message"]]
    rl.place_core(store, "Anim")                                             # back under the realm
    assert "[[Anim]]" in _realm_cores(store)
    assert notes.read(mem.find_memory(store, world.trunk).path).meta["task_cores"] == []
    with pytest.raises(TmError):
        rl.place_core(store, "Anim", trunk="nope")


def test_core_listed_twice_is_an_error(store, world):
    rl.place_core(store, "Anim", trunk=world.trunk)
    p = rl.find_realm(store, "r1")
    n = store.read(p)
    store.write(p, {**n.meta, "task_cores": n.meta["task_cores"] + ["[[Anim]]"]}, n.body,
                expected_rev=n.meta["rev"])
    errs = [e for e in validate(store.vault)["errors"] if "listed by 2 notes" in e["message"]]
    assert len(errs) == 1


def test_recall_sees_trunk_listed_core(store, world):
    rl.place_core(store, "Anim", trunk=world.trunk)
    w = world.add_project("AN-W01 gallery", parent=world.anim["id"])
    world.add_task(w["id"], title="Gallery index page")
    assert [h["title"] for h in tr.task_recall(store, world, "r1", "gallery index")][:1] == ["Gallery index page"]


def test_wave_move_moves_the_later_waves(store, world):
    res = wm.wave_move(store, world, world.w2["id"], world.anim["id"])
    assert res["moved"] == ["TR-W02 animations", "TR-W03 fx render"] and res["to"] == "Anim"
    assert world.get_project(world.w2["id"])["parentId"] == world.anim["id"]
    assert world.get_project(world.w3["id"])["parentId"] == world.w2["id"]
    assert world.get_project(world.w1["id"])["parentId"] == world.survey["id"]
    body = (store.vault / world.w2["path"]).read_text(encoding="utf-8")
    assert "prev: x (core Survey, before wave_move" in body and "[[x]]" not in body
    with pytest.raises(TmError) as e:                    # Anim now holds W02: a second move collides
        wm.wave_move(store, world, world.w2["id"], world.anim["id"])
    assert e.value.code == "E_STATE"


def test_wave_move_needs_same_realm(store, world):
    other = world.add_project("Elsewhere")
    with pytest.raises(TmError) as e:
        wm.wave_move(store, world, world.w2["id"], other["id"])
    assert e.value.code == "E_INVARIANT"


def test_cluster_tag_memory_task_and_wave(store, world):
    res = cl.cluster_tag(store, world, world.trunk, "Motion graphics")
    assert res["tags"] == [ANIM]
    assert cl.cluster_tag(store, world, world.trunk, "other")["tags"] == ["tm/c/other"]   # one cluster per node
    assert cl.cluster_tag(store, world, world.trunk, "other", remove=True)["tags"] == []
    t = world.add_task(world.w1["id"], title="x", tags=["tm/branch"])
    assert cl.cluster_tag(store, world, t["id"], "survey")["tags"] == ["tm/branch", "tm/c/survey"]
    wave = cl.cluster_tag(store, world, world.w3["id"], "fx")
    assert wave["kind"] == "wave" and len(wave["tasks"]) == 2
    with pytest.raises(TmError) as e:
        cl.cluster_tag(store, world, world.survey["id"], "x")
    assert e.value.code == "E_SCHEMA"
    with pytest.raises(TmError):
        cl.norm(" # ")
    assert not [e for e in validate(store.vault)["errors"] if world.trunk in e["path"]]


def test_topology_finds_the_split_and_clears_after_the_fix(store, world):
    cl.cluster_tag(store, world, world.trunk, ANIM)
    found = cl.cluster_topology(store, world, "r1")
    split = [f for f in found if f["issue"] == "split_cluster"]
    assert {f["title"] for f in split} == {"TR-W02 animations", "TR-W03 fx render"}
    wave = next(f for f in split if f["title"] == "TR-W02 animations")
    assert wave["cluster"] == ANIM and "wave_move" in wave["action"]
    rl.place_core(store, "Anim", trunk=world.trunk)
    hint = next(f for f in cl.cluster_topology(store, world, "r1") if f["title"] == "TR-W02 animations")
    assert world.anim["id"] in hint["action"]
    wm.wave_move(store, world, world.w2["id"], world.anim["id"])
    assert [f for f in cl.cluster_topology(store, world, "r1") if f["issue"] == "split_cluster"] == []
    nodes = cl.realm_tree(store, world, "r1")
    assert nodes["Anim"].label == ANIM and nodes["Anim"].parent == world.trunk


def test_untagged_trunk_and_suggest(store, world):
    found = cl.cluster_topology(store, world, "r1")
    assert any(f["issue"] == "untagged_trunk" and f["target"] == world.trunk for f in found)
    sug = cl.cluster_suggest(store, world, "r1")
    assert any(s["target"] == world.trunk and s["cluster"] == ANIM for s in sug)
    cl.cluster_tag(store, world, world.trunk, ANIM)
    w = world.add_project("TR-W04 render fx", parent=world.w3["id"])
    world.add_task(w["id"], title="fx render animation clip")
    sug = cl.cluster_suggest(store, world, "r1")
    assert any(s["target"] == w["id"] and s["cluster"] == ANIM for s in sug)


def test_stems_fold_lithuanian_and_english_endings():
    from taskmem.core.ops.cluster_match import stems
    assert stems("efektai efektų") == {"efekt"} and stems("garso garsų") == {"gars"}
    assert stems("animacija animacijos") == {"animac"} and stems("effects v2 12") == {"effect"}


def test_keyword_sets_and_lt_matching(store, world):
    from taskmem.core.ops import cluster_match as cm
    cl.cluster_tag(store, world, world.trunk, ANIM)
    t2 = mem.trunk_create(store, "r1", "Research and probes", "how scans run", ["scan", "research"])
    cl.cluster_tag(store, world, t2["node"], "research")
    res = cm.cluster_keywords(store, world.trunk, en=["effect"], lt=["animacija", "efektai", "garsas"])
    assert "effect" in res["keywords"] and res["keywords_lt"] == ["animacija", "efektai", "garsas"]
    assert cm.cluster_keywords(store, world.trunk, lt=["vaizdas"], replace=True)["keywords_lt"] == ["vaizdas"]
    cm.cluster_keywords(store, world.trunk, lt=["animacija", "efektai", "garsas"])
    w = world.add_project("TR-W04 Video specialieji efektai", parent=world.w3["id"])
    world.add_task(w["id"], title="MAESTRO - muzikos garsų generatorius")
    world.add_task(w["id"], title="RAIDĖS NARAS - animacijų scena")
    lt = next(m for m in cm.cluster_match(store, world, "r1") if m["wave_id"] == w["id"])
    assert lt["advice"] == "tag" and lt["cluster"] == ANIM and lt["best"]["coverage"] == 1.0
    assert set(lt["best"]["lt_hits"]) == {"efekt", "gars", "animac"}
    keep = next(m for m in cm.cluster_match(store, world, "r1") if m["wave_id"] == world.w2["id"])
    assert keep["label"] == ANIM and keep["advice"] in ("keep", "no_fit")
    w1 = next(m for m in cm.cluster_match(store, world, "r1") if m["wave_id"] == world.w1["id"])
    assert w1["advice"] == "no_fit" and "cluster_keywords" in w1["action"]
    assert any(s["target"] == w["id"] and s["advice"] == "tag" for s in cl.cluster_suggest(store, world, "r1"))
    assert not [e for e in validate(store.vault)["errors"] if world.trunk in e["path"]]
    with pytest.raises(TmError):
        cm.cluster_keywords(store, world.trunk)
    tie = {"cluster": ANIM, "coverage": 0.6}
    assert cm._advice(ANIM, tie, {"cluster": "x", "coverage": 0.55}) == ("keep", None)
    assert cm._advice(None, tie, {"cluster": "x", "coverage": 0.55}) == ("no_fit", None)
