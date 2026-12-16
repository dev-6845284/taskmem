"""taskmem MCP tools for task claims (TASK LOCK, contract 1.3): session_attach, task_reserve, task_release.

Registered on the taskmem server by mcp_server.py; the rules live in core/ops/claim.py, attach.py, reserve.py.
"""
from __future__ import annotations

from .core.ops import reserve as rv
from .core.ops import session as ses

NODE_ARG = ("node: your session node (optional); with it the write is refused (E_CONFLICT, hint re-attach) when "
            "your claim on the task was taken over, is outdated or yields in a double claim, and your lease is "
            "renewed.")


def register(server, run, store) -> None:
    @server.tool(name="session_attach", description=(
        "Link your node (ses-…/sub-…) to the task you are working on. One task per node; attaching another task "
        "switches. The claim has a lease (30 min, renewed by your hooks and node= calls; 2 h while a tool runs); "
        "a holder whose lease expired is replaced, from any host. E_STATE if the task is finished or the node "
        "not live; E_CONFLICT if another node holds it: shared=true shares it only when every holder is in your "
        "own lineage (you are a sub-agent of the holding session); force=true takes it over deliberately (logged "
        "in both nodes and the task); ticket= converts a task_reserve reservation (others get E_CONFLICT while "
        "it runs). The result names `write_realm`, the realm to write this task's memory to (the realm listing "
        "the task's core, else your node's realm), plus a `hint` when it differs from your node's realm; the "
        "node's realm is never switched."))
    def session_attach(node: str, task_id: str, shared: bool = False, force: bool = False,
                       ticket: str | None = None) -> dict:
        return run(lambda: ses.session_attach(store(), node, task_id, shared=shared, force=force, ticket=ticket))

    @server.tool(name="task_reserve", description=(
        "Reserve a free task for an agent about to start (a handoff): returns a one-time `ticket` and `until` "
        "(ttl: minutes or 10m / 2h, default 10m, at most 24h). The agent attaches with session_attach(node, "
        "task_id, ticket=…); until then every other attach gets E_CONFLICT naming the reservation. An unused "
        "reservation expires. E_CONFLICT when the task is held or already reserved."))
    def task_reserve(task_id: str, ttl: str = "10m", by: str | None = None) -> dict:
        return run(lambda: rv.task_reserve(store(), task_id, ttl=ttl, by=by))

    @server.tool(name="task_release", description=(
        "Free a task's lock by hand: detach every node holding it (or only `node`) and drop its reservation. "
        "The released nodes' later writes with node= are refused until they attach again. `reason` is logged."))
    def task_release(task_id: str, node: str | None = None, reason: str = "") -> dict:
        return run(lambda: rv.task_release(store(), task_id, node=node, reason=reason))
