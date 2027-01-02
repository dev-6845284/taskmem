"""taskmem MCP tools for the shape of a realm across memory and tasks: trunk-owned task cores and wave moves
(B19), wave kinds of work, cluster tags and the cluster advisor (B20), memory tree shape (memory_topology,
memory_move, memory_delink, branch_archive). Registered on the taskmem server by mcp_server.py."""
from __future__ import annotations

from .core.ops import cluster_match as cm
from .core.ops import clusters as cl
from .core.ops import realm as rl
from .core.ops import realm_move as rmv
from .core.ops import topology as topo
from .core.ops import wave_kind as wk
from .core.ops import wave_move as wm
from .core.ops.task_records import basename


def register(server, run, client, store) -> None:
    _memory(server, run, store)
    _cores(server, run, client, store)
    _kinds(server, run, client)
    _clusters(server, run, client, store)


def _cores(server, run, client, store) -> None:
    @server.tool(name="task_core_place", description=(
        "List a task core (a top-level project: id or title) under the memory trunk of its subject "
        "(trunk = id, basename or title), so the trunk's branches and the core's waves branch from one "
        "parent; trunk=null lists it under the realm note again. One note lists a core; the realm stays."))
    def task_core_place(core: str, trunk: str | None = None, realm: str | None = None) -> dict:
        def go():
            c = client()
            rec = next((p for p in c.list_projects(include_archived=True) or []
                        if not p.get("parentId") and core in (p["id"], p.get("title"), basename(p))), None)
            return rl.place_core(store(), basename(rec) if rec else core, trunk=trunk, realm=realm)
        return run(go)

    @server.tool(name="task_core_move_realm", description=(
        "Move a task core (a top-level project: id or title) to another realm: every note that lists it "
        "drops it and the target realm's note lists it (the realm is created if missing). Its waves follow. "
        "For a project filed under the wrong realm; ask the user first."))
    def task_core_move_realm(core: str, realm: str) -> dict:
        def go():
            c = client()
            rec = next((p for p in c.list_projects(include_archived=True) or []
                        if not p.get("parentId") and core in (p["id"], p.get("title"), basename(p))), None)
            return rmv.core_move_realm(store(), basename(rec) if rec else core, realm)
        return run(go)

    @server.tool(name="memory_move_realm", description=(
        "Move an active fact to an active branch of another realm: a copy is added there (moved-from line in "
        "the body) and the old fact becomes superseded by it. For facts filed under the wrong realm; ask the "
        "user first. Within one realm use memory_move."))
    def memory_move_realm(id: str, realm: str, branch: str) -> dict:
        return run(lambda: rmv.memory_move_realm(store(), id, realm, branch))

    @server.tool(name="wave_move", description=(
        "Move a wave and every later wave of its core to another task core of the same realm (titles and "
        "numbers stay; E_STATE if the target has one of those numbers). The first moved wave's prev link "
        "becomes plain text and both cores re-chain. Use it when one core holds two subjects' waves."))
    def wave_move(wave_id: str, core_id: str) -> dict:
        return run(lambda: wm.wave_move(store(), client(), wave_id, core_id))


def _kinds(server, run, client) -> None:
    @server.tool(name="wave_kind", description=(
        "Set or change a wave's kind of work (1-40 characters, not ending in a separate number (`Cases 2`)); "
        "\"\" clears it. Reuse a kind already in use (wave_list lists them): it takes the existing spelling. A "
        "project with more than 12 waves is shown in groups by kind, at most 12 waves each. Archived waves are "
        "allowed."))
    def wave_kind(wave_id: str, work_kind: str) -> dict:
        return run(lambda: wk.wave_kind(client(), wave_id, work_kind))


def _clusters(server, run, client, store) -> None:
    @server.tool(name="cluster_tag", description=(
        "Put a cluster tag (tm/c/<slug>; a plain name is slugged) on a memory trunk, branch or fact, a "
        "task, or every top-level task of a wave; remove=true takes it off. One cluster per node; children "
        "inherit it, so tag the top of a subject (its trunk) and only the exceptions below."))
    def cluster_tag(target: str, cluster: str, remove: bool = False) -> dict:
        return run(lambda: cl.cluster_tag(store(), client(), target, cluster, remove=remove))

    @server.tool(name="cluster_topology", description=(
        "Cluster findings for a realm across memory and tasks (read-only): split_cluster (a subject hangs "
        "from more than one parent; each stray node comes with the tool call that moves it), mixed_node (a "
        "node whose children fall into ≥ 2 clusters), untagged_trunk. Run after memory_topology."))
    def cluster_topology(realm: str) -> list:
        return run(lambda: cl.cluster_topology(store(), client(), realm))

    @server.tool(name="cluster_keywords", description=(
        "Add a trunk's or branch's keyword sets: en (English, the `keywords` field) and lt (Lithuanian, "
        "`keywords_lt`); replace=true sets them instead. cluster_match compares both, as stems, with wave and "
        "task titles. Give the subject's own words in each language, 5–15 per set."))
    def cluster_keywords(target: str, en: list[str] | None = None, lt: list[str] | None = None,
                         replace: bool = False) -> dict:
        return run(lambda: cm.cluster_keywords(store(), target, en=en, lt=lt, replace=replace))

    @server.tool(name="cluster_match", description=(
        "Match every open wave of a realm to the tagged trunks by their LT and EN keyword sets (read-only). "
        "Per wave: best and second trunk with coverage (share of its title and task titles that hit) and the "
        "LT/EN stems that hit, and advice keep | tag | retag | no_fit with the call to make."))
    def cluster_match(realm: str) -> list:
        return run(lambda: cm.cluster_match(store(), client(), realm))

    @server.tool(name="cluster_suggest", description=(
        "Proposed cluster tags for a realm (writes nothing): untagged trunks by title, and waves cluster_match "
        "advises to tag or retag. Apply the ones that fit with cluster_tag."))
    def cluster_suggest(realm: str) -> list:
        return run(lambda: cl.cluster_suggest(store(), client(), realm))


def _memory(server, run, store) -> None:
    @server.tool(name="memory_topology", description=(
        "Tree-shape findings for a realm (read-only): oversize_branch, crowded_trunk, empty_node, tiny_branch, "
        "misrouted_fact — each with the action that fixes it (branch_create, memory_move, branch_archive) and a "
        "`key`. dismiss=[key, …] records findings you reviewed and rejected: they are not listed again until "
        "their note changes (the only write this tool makes)."))
    def memory_topology(realm: str, dismiss: list[str] | None = None) -> list:
        return run(lambda: topo.memory_topology(store(), realm, dismiss=dismiss))

    @server.tool(name="memory_move", description=(
        "Move an active or superseded fact to another active branch of the same realm (E_CAP at the hard cap)."))
    def memory_move(id: str, branch: str) -> dict:
        return run(lambda: topo.memory_move(store(), id, branch))

    @server.tool(name="memory_delink", description=(
        "Rewrite [[fact-…]] / [[sum-…]] wikilinks inside a realm's fact bodies as plain `fact-…` ids, so facts "
        "draw no graph edges to each other (validate warns W_FACT_LINK). Dry run unless apply=true."))
    def memory_delink(realm: str, apply: bool = False) -> dict:
        return run(lambda: topo.memory_delink(store(), realm, apply=apply))

    @server.tool(name="branch_archive", description=(
        "Archive an empty branch or trunk (moves it to Memory/Archive/). A branch's active summaries move up "
        "to its trunk. E_STATE while it still has active facts, branches or trunks."))
    def branch_archive(id: str) -> dict:
        return run(lambda: topo.branch_archive(store(), id))
