"""`taskmem` MCP server (stdio): thin tool wrappers over the core ops (Design.md §9.3)."""
from __future__ import annotations

import json
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .core.errors import TmError
from .core.ops import memory as mem
from .core.ops import rebalance as rb
from .core.ops import schedule as sch
from .core.ops import scope as sc
from .core.ops import session as ses
from .core.ops import summarize as sm
from .core.ops import sweep as sw
from .core.ops import task as tk
from .core.ops import task_recall as tr
from .core.ops import upkeep as up
from .core.ops import usage as us
from .core.ops import wave as wv
from .core.ops.validate import validate as validate_op
from .core.store import Store
from .core.taskstore import TaskStore, shared
from .core.vault import vault_path
from .core.vaultmeta import CONTRACT, VAULT_VERSION
from .freshness import Freshness, with_warning
from .mcp_claims import NODE_ARG
from .mcp_claims import register as register_claim_tools
from .mcp_tasks import register as register_task_tools
from .mcp_topology import register as register_topology_tools

server = MCPServer(
    name="taskmem",
    instructions=(
        "TaskMem: agent tasks and memory as Markdown notes in one vault (TASKMEM_VAULT); TaskMem's task "
        "store owns the projects, waves and tasks under Projects/. "
        "Session nodes are created by client hooks (Claude Code, Codex, Antigravity/Gemini); your node id "
        "(ses-<ai>-… for the main session, sub-<ai>-… for a sub-agent; ses-agy-<ai>-… when Antigravity runs it, "
        "ses-codex-gpt-… / sub-codex-gpt-… under Codex) "
        "is injected into your context at start. "
        "Projects and tasks are read and moved with project_* and task_get/task_list/task_search/"
        "task_move/task_archive. "
        "When you begin work on a task call session_attach(node, task_id); finish it with "
        "task_done(task_id, summary_md), which marks it done in the task store and detaches every node. "
        "A claim has a lease (renewed by your hooks and by calls that pass node=…); pass node=… on task_update, "
        "task_done and memory writes so a claim another node took over is refused (E_CONFLICT: re-attach). "
        "Memory: "
        "memory_recall(realm, query) before answering from scratch; memory_add(realm, …) to record a durable "
        "fact — routing is explicit (E_NEED_BRANCH lists candidate branches; see memory_tree). Your realm is "
        "your project's (see the session node context); 'global' is only for user-level, non-confidential "
        "preferences. Errors carry a contract code (E_SCHEMA, E_STATE, E_CONFLICT, E_NEED_BRANCH, E_CAP, …) "
        "in the message JSON. "
        f"Contract {CONTRACT}, vault version {VAULT_VERSION} (`validate` returns `versions`); E_CONTRACT_VERSION "
        "on a write means the vault is newer than this server: update TaskMem and reconnect it."),
)


# What this process loaded at start: schema edits are reloaded in place, code edits warn (freshness.py).
_FRESH = Freshness(Path(__file__).parent)


def _fail(exc: TmError, warning: str | None = None):
    raise ToolError(json.dumps(with_warning({"error": exc.to_dict()}, warning), ensure_ascii=False))


def _run(fn, *a, **kw):
    warning = _FRESH.check()
    try:
        return with_warning(fn(*a, **kw), warning)
    except TmError as exc:
        _fail(exc, warning)
    except SystemExit as exc:  # no vault configured
        _fail(TmError("E_NOT_FOUND", str(exc)), warning)
    except Exception as exc:  # noqa: BLE001 - a bug: report its type and message, not a bare failure
        _fail(TmError("E_INTERNAL", f"{type(exc).__name__}: {exc}"), warning)


def _store() -> Store:
    """The vault's one Store in this process (shared with the task store: one lock owner)."""
    return shared(vault_path()).store


@server.tool(name="validate", description=(
    "Check TaskMem notes and task notes against the v1 contract (JSON Schema + invariants I1–I14). "
    "scope: 'all', a realm name, or a vault-relative path prefix. fix=true first applies the safe repairs "
    "(journal roll-forward, own-host session sweep, Archive/ moves, g, detach finished tasks, re-render renamed "
    "task links, active_leaves, the wave chain). Returns {errors[], warnings[], dotpm[], fixed[], not_fixed[]}; "
    "sync conflicts carry a diff in `detail`; `dotpm` lists report-only task-note name problems."))
def validate(scope: str = "all", fix: bool = False) -> dict:
    return _run(lambda: validate_op(vault_path(), scope=scope, fix=fix))


@server.tool(name="session_start", description=(
    "Create or revive a session node (idempotent by session_id; by agent_id for a sub-agent). "
    "Normally done by the SessionStart/SubagentStart hooks — call it only if no node id was injected. "
    "Returns the node {node, kind, state, realm, ai, client, task, task_id, parent?}."))
def session_start(session_id: str, cwd: str | None = None, transcript: str | None = None,
                  host: str | None = None, agent_id: str | None = None, agent_type: str | None = None,
                  parent_session_id: str | None = None, ai: str | None = None,
                  client: str | None = None) -> dict:
    return _run(lambda: ses.session_start(_store(), session_id, host=host, cwd=cwd, transcript=transcript,
                                          agent_id=agent_id, agent_type=agent_type,
                                          parent_session_id=parent_session_id, ai=ai,
                                          client=client))


@server.tool(name="session_detach", description="Unlink your node from its task (idempotent). `note` is logged.")
def session_detach(node: str, note: str | None = None) -> dict:
    return _run(lambda: ses.session_detach(_store(), node, note=note))


@server.tool(name="session_heartbeat", description="Mark a node alive now (the Stop hook does this per turn).")
def session_heartbeat(node: str) -> dict:
    return _run(lambda: ses.session_heartbeat(_store(), node, min_interval_s=0))


@server.tool(name="session_end", description=(
    "End a node: detach, state=ended; also ends its sub-agent children. The note is deleted by the "
    "sweep 10 min later. Normally done by the SessionEnd/SubagentStop hooks."))
def session_end(node: str, reason: str = "manual") -> dict:
    return _run(lambda: ses.session_end(_store(), node, reason=reason))


@server.tool(name="session_sweep", description=(
    "Clean up this host's session nodes: live nodes with no heartbeat and no transcript activity for "
    "stale_after_min → stale; subs of non-live parents → ended; ended/stale nodes older than grace_min "
    "→ deleted. dry_run=true only reports."))
def session_sweep(stale_after_min: int = sw.STALE_AFTER_MIN, grace_min: int = sw.GRACE_MIN,
                  dry_run: bool = False) -> dict:
    return _run(lambda: sw.session_sweep(_store(), stale_after_min=stale_after_min, grace_min=grace_min,
                                          dry_run=dry_run))


@server.tool(name="task_done", description=(
    "Finish a task: status (default 'done'; must be a finished status such as 'cancelled'), "
    "progress 100, and summary_md appended to its description as '## Summary (date)' — then detach "
    "every session node holding it. E_CONFLICT if the task changed meanwhile (re-read and retry). " + NODE_ARG))
def task_done(task_id: str, summary_md: str, status: str = "done", node: str | None = None) -> dict:
    return _run(lambda: ses.task_done(_store(), _client(), task_id, summary_md, status, node=node))


def _client() -> TaskStore:
    """The long-lived task store of this process (warm index; re-stats Projects/ on every read)."""
    return shared(vault_path())


@server.tool(name="task_scope", description=(
    "Size a task (S/M/L/XL from est_calls/est_hours) and check the split rules R1–R6 (Design §6). Give "
    "task_id (reads its ```tm-scope``` block) or scope_draft. " + sc.SCOPE_DOC + " Returns {size, split, "
    "reasons[], template?}: when split=true, "
    "template is a P/Bk/W/V/R children skeleton for task_split (fill deliverable/acceptance/estimates)."))
def task_scope(task_id: str | None = None, scope_draft: dict | None = None, title: str | None = None) -> dict:
    def go():
        if task_id:
            t = _client().get_task(task_id)
            return sc.task_scope(description=t.get("description") or "", title=title or t["title"])
        return sc.task_scope(scope_draft or {}, title=title)
    return _run(go)


@server.tool(name="task_create", description=(
    "Create a task. kind='branch': top level in a wave (wave_id), tag tm/branch; may be large, then "
    "the result carries a split template. kind='leaf': subtask of a branch (parent_task_id), tag tm/leaf, "
    "must be ≤ M with an estimate (E_SCOPE). scope: " + sc.SCOPE_DOC + " deliverable = one sentence; acceptance "
    "= the check. Titles must not contain # ^ [ ] | \\ / : * ? \" < > % (E_SCHEMA). "
    "E_CAP at the wave/branch hard cap. Pick the wave by kind of work, not by recency: warnings "
    "W_WAVE_FULL (wave crowded), W_WAVE_FIT (new codename family) and W_WAVE_DONE (wave goal done) come "
    "with `suggest`, the wave_open call to make for the next task of that kind (for a crowded wave it "
    "carries that wave's work_kind: pass it on)."))
def task_create(title: str, scope: dict, deliverable: str, acceptance: str, wave_id: str | None = None,
                parent_task_id: str | None = None, depends_on: list[str] | None = None,
                kind: str = "branch") -> dict:
    return _run(lambda: tk.task_create(_client(), title, scope, deliverable, acceptance, wave_id=wave_id,
                                       parent_task_id=parent_task_id, depends_on=depends_on, kind=kind))


@server.tool(name="task_split", description=(
    "Split a branch task into leaf subtasks with dependencies. children: [{key, title, deliverable, "
    "acceptance, scope, depends_on_local: [keys], depends_on: [task ids]}] (start from task_scope's "
    "template). Every child is checked before anything is created: size ≤ M with an estimate (E_SCOPE), "
    "titles, no loops (E_CYCLE). Idempotent by child title: re-run after a failure to finish."))
def task_split(task_id: str, children: list[dict]) -> dict:
    return _run(lambda: tk.task_split(_client(), task_id, children))


@server.tool(name="task_brief", description=(
    "Render the sub-agent brief for a task: goal, deliverable, acceptance, modules, out-of-scope (siblings), "
    "dependencies' summaries, realm memory hits and the TaskMem session lines. Send `markdown` as the Agent "
    "prompt. Never brief an L/XL task: split it first."))
def task_brief(task_id: str, realm: str | None = None) -> dict:
    return _run(lambda: tk.task_brief(_store(), _client(), task_id, realm=realm))


@server.tool(name="task_update", description=(
    "Update an open task: status (not a finished one: use task_done), progress 0–100, progress_md "
    "(appended as '## Progress (date time)'), findings_md (appended as '## Findings (date)'), title "
    "(rename: the file name stays, every [[note|title]] alias in the parent, project and dependents is "
    "re-rendered), depends_on (task ids; replaces the whole list, [] clears it; unknown id E_NOT_FOUND, "
    "loop E_CYCLE). One write with If-Match; E_CONFLICT if it changed meanwhile (re-read and retry). " + NODE_ARG))
def task_update(task_id: str, status: str | None = None, progress: int | None = None,
                findings_md: str | None = None, progress_md: str | None = None, title: str | None = None,
                depends_on: list[str] | None = None, node: str | None = None) -> dict:
    return _run(lambda: tk.task_update(_store(), _client(), task_id, status=status, progress=progress,
                                       findings_md=findings_md, progress_md=progress_md, title=title,
                                       depends_on=depends_on, node=node))


@server.tool(name="wave_open", description=(
    "Open the next wave of a task core (top-level project) as a sub-project '<CODE>-W<nn> <label>' "
    "with 'prev: [[previous wave]]'. Idempotent by label. realm: also list the core in that realm's "
    "task_cores (so briefs find the realm's memory). work_kind: name the kind of work, reusing a kind "
    "already in use."))
def wave_open(core_project_id: str, label: str, code: str | None = None, realm: str | None = None,
              description: str | None = None, work_kind: str | None = None) -> dict:
    return _run(lambda: wv.wave_open(_store(), _client(), core_project_id, label, code=code, realm=realm,
                                     description=description, work_kind=work_kind))


@server.tool(name="wave_archive", description=(
    "Close a task wave (sub-project) with a task summary, then archive it. Two phases: "
    "mode='plan' checks every task is finished (and the last finished ≥ 7 days ago; force=true skips "
    "the age rule) and returns a packet (tasks, statuses, deliverables, latest Summary/Findings lines). "
    "Write '- ' bullets (optional '## Outcomes' / '## Decisions' / '## Follow-ups' headings), each ending "
    "with the [[task]] link(s) it rests on, citing every task in must_cite; then mode='commit' with "
    "bullets_md writes TaskMem/<realm>/Summaries/tsum-… and archives the wave. E_STATE (open tasks / too "
    "recent), E_SUMMARY (bad bullets). Re-running commit after a failed archive call only archives."))
def wave_archive(wave_id: str, mode: str = "plan", bullets_md: str | None = None, title: str | None = None,
                 realm: str | None = None, force: bool = False) -> dict:
    return _run(lambda: wv.wave_archive(_store(), _client(), wave_id, mode=mode, bullets_md=bullets_md,
                                        title=title, realm=realm, force=force))


@server.tool(name="wave_rebalance", description=(
    "Fix a wave above its soft cap of 12 branch tasks (finished ones count): the first 12 by creation "
    "stay, the rest move to overflow waves '<label> 2', '<label> 3' (a wave '<label> 2' overflows into "
    "'<label> 3', '<label> 4'; same core and realm), as wave_open "
    "would have done. mode='plan' (read-only) shows the moves; mode='commit' opens the waves and moves "
    "the tasks (re-run after a failure fills the same overflow waves)."))
def wave_rebalance(wave_id: str, mode: str = "plan") -> dict:
    return _run(lambda: rb.wave_rebalance(_store(), _client(), wave_id, mode=mode))


@server.tool(name="task_recall", description=(
    "Search a realm's task side for a query: wave summaries (tsummaries, with matching bullets) first, then "
    "the tasks of the realm's task cores (open before finished). Archived tasks only with expand=true. "
    "Read a hit's task with task_get, or its covered tasks via the tsummary."))
def task_recall(realm: str, query: str, expand: bool = False, k: int = 10) -> list:
    return _run(lambda: tr.task_recall(_store(), _client(), realm, query, expand=expand, k=k))


@server.tool(name="memory_add", description=(
    "Add a memory fact to a realm (your project's realm; 'global' only for user-level, non-confidential "
    "preferences). type: feedback|project|reference|user. body: the fact, then **Why:** and **How to "
    "apply:** lines. Without `branch` it fails with E_NEED_BRANCH carrying the top-3 candidate branches: "
    "pick one (or branch_create a new one) and retry. supersedes: the id of an older fact this replaces. "
    "E_CAP when the branch is full. " + NODE_ARG))
def memory_add(realm: str, title: str, body: str, type: str, branch: str | None = None,
               supersedes: str | None = None, node: str | None = None) -> dict:
    return _run(lambda: mem.memory_add(_store(), realm, title, body, type, branch=branch,
                                       supersedes=supersedes, source="agent", node=node))


@server.tool(name="memory_get", description=(
    "Read one memory note (fact, branch, trunk, summary) by id or basename; bumps a fact's last_used. "
    "touch=false reads without bumping it (no write): use it in upkeep and summarising, so reviewing a fact "
    "does not reset its idle age."))
def memory_get(id: str, touch: bool = True) -> dict:
    return _run(lambda: mem.memory_get(_store(), id, touch=touch))


@server.tool(name="memory_recall", description=(
    "Search active memory of a realm plus 'global' for a query: summaries first, then facts, ranked by "
    "title/body overlap. expand=true also searches archived notes. Read a hit with memory_get."))
def memory_recall(realm: str, query: str, expand: bool = False, k: int = 10) -> list:
    return _run(lambda: mem.memory_recall(_store(), realm, query, expand=expand, k=k))


@server.tool(name="memory_update", description=(
    "Replace a fact's body (optionally its title). rev = the rev you read; E_CONFLICT if it changed meanwhile. "
    + NODE_ARG))
def memory_update(id: str, body: str, rev: int, title: str | None = None, node: str | None = None) -> dict:
    return _run(lambda: mem.memory_update(_store(), id, body, rev, title=title, node=node))


@server.tool(name="branch_create", description=(
    "Create a memory branch under a trunk (kind='branch'), or a trunk under the realm core or another "
    "trunk (kind='trunk', ≤ 3 deep). Give a one-line purpose and routing keywords. Idempotent by title "
    "under the same parent. E_CAP when the parent is full."))
def branch_create(up: str, title: str, purpose: str, keywords: list[str] | None = None,
                  kind: str = "branch") -> dict:
    return _run(lambda: mem.branch_create(_store(), up, title, purpose, keywords, kind=kind))


@server.tool(name="memory_summarize", description=(
    "Summarise and archive memory, two-phase. mode='plan': target = a branch (its facts idle ≥ 14 days "
    "or superseded ≥ 7 days; force=true ignores age) or a trunk (roll-up of its active summaries); returns "
    "a packet {covers[], candidates[{node,title,lines}], constraints}. mode='commit': bullets_md = ≤ 15 "
    "'- ' bullets, each ≤ 200 chars of prose ending with the [[node]] link(s) it condenses, every node in "
    "covers cited exactly once, nothing new; pass covers from the plan. Writes sum-… and moves the "
    "covered notes to Memory/Archive/. E_SUMMARY lists every problem."))
def memory_summarize(target: str, mode: str = "plan", bullets_md: str | None = None,
                     covers: list[str] | None = None, title: str | None = None, force: bool = False) -> dict:
    return _run(lambda: sm.memory_summarize(_store(), target, mode=mode, bullets_md=bullets_md,
                                            covers=covers, title=title, force=force))


@server.tool(name="memory_restore", description=(
    "Bring an archived fact (or a rolled-up summary) back: to its original branch (or `branch`), out of "
    "Archive/, removed from its summary's covers (the summary is then flagged stale; an emptied summary "
    "is deleted)."))
def memory_restore(id: str, branch: str | None = None) -> dict:
    return _run(lambda: sm.memory_restore(_store(), id, branch=branch))


@server.tool(name="memory_archive_plan", description=(
    "Branches and trunks of a realm that are due for memory_summarize (branch ≥ 20 active facts with ≥ 10 "
    "idle ≥ 14 days, or superseded facts ≥ 7 days old; trunk ≥ 10 active summaries). Read-only."))
def memory_archive_plan(realm: str) -> list:
    return _run(lambda: sm.archive_plan(_store(), realm))


@server.tool(name="wave_archive_plan", description=(
    "Closed waves of a realm's task cores that are due for wave_archive (every task finished, the last "
    "one ≥ 7 days ago). Read-only."))
def wave_archive_plan(realm: str) -> list:
    return _run(lambda: up.wave_archive_plan(_store(), _client(), realm))


@server.tool(name="memory_tree", description=(
    "The memory tree of a realm (core → trunks → branches → facts) as an indented flat list; "
    "use it to pick a branch."))
def memory_tree(realm: str) -> list:
    return _run(lambda: mem.memory_tree(_store(), realm))


@server.tool(name="upkeep_next", description=(
    "Idle upkeep: the due optimisation jobs in priority order — validate (daily), wave_rebalance (a wave "
    "of any realm above 12 branch tasks), usage_plan (the usage log reached its threshold), wave_archive, "
    "wave_kind (waves without a kind of work), "
    "memory_summarize (incl. branches with facts idle ≥ 30 d), "
    "topology (weekly). Each job has realm, reason, targets and steps. Do the first job, then call "
    "upkeep_done(job, realm). Read-only; realm omitted = every realm (unlinked_cores: task cores no "
    "realm lists)."))
def upkeep_next(realm: str | None = None, limit: int = 10) -> dict:
    return _run(lambda: sch.upkeep_next(_store(), _client(), realm=realm, limit=limit))


@server.tool(name="upkeep_done", description=(
    "Record that an upkeep job ran (finished, or attempted: say which in note); it is not offered again "
    "until its cadence passes. realm '*' for validate."))
def upkeep_done(job: str, realm: str = "*", note: str | None = None) -> dict:
    return _run(lambda: sch.upkeep_done(_store(), job, realm, note))


@server.tool(name="usage_note", description=(
    "Report how taskmem itself worked for you — from any realm, into the usage log (realm taskmem). "
    "kind: bug | friction | idea | win; severity: minor | major | critical. Describe the tool behaviour, "
    "the call and the error code, never your project's data. tool = the taskmem tool or 'skill'. "
    "Enough open notes trigger an improvement-planning upkeep job."))
def usage_note(kind: str, title: str, body: str, severity: str = "minor", from_realm: str = "taskmem",
               tool: str | None = None) -> dict:
    return _run(lambda: us.usage_note(_store(), kind, severity, title, body, from_realm=from_realm, tool=tool))


register_claim_tools(server, _run, lambda: _store())     # session_attach, task_reserve, task_release (1.3)
register_task_tools(server, _run, lambda: _client(), lambda: _store())   # project_*, task_get/… (B17), wave_list
register_topology_tools(server, _run, lambda: _client(), lambda: _store())   # memory_topology, task_core_*, cluster_*


def main():
    server.run("stdio")


if __name__ == "__main__":
    main()
