"""B11: the idle-upkeep schedule — which optimisation job to run next, per realm.

upkeep_next() checks every job in priority order and returns the ones that are due:

  job               scope   cadence  due when
  validate          vault   1 d      always (deterministic: `tm doctor --fix`; the nightly script runs it itself)
  wave_rebalance    vault   1 d      a wave of any realm's task cores holds > 12 branch tasks (rebalance.overfull_waves;
                                     deterministic: `tm wave rebalance --all --commit`; needs dotpm)
  usage_plan        taskmem 7 d      the usage log reached its threshold (usage.usage_status)
  wave_archive      realm   1 d      a closed wave is ≥ 7 days old (upkeep.wave_archive_plan; needs dotpm)
  wave_kind         realm   1 d      a core with > 12 waves has waves without a kind of work
                                     (wave_kind.unsorted_waves; needs dotpm)
  memory_summarize  realm   1 d      summarize.archive_plan lists a branch or trunk (incl. old facts ≥ 30 d)
  topology          realm   7 d      topology.memory_topology has findings

Vault-scope jobs cover every realm in one run (one nightly run for the whole vault); realm-scope jobs are
listed per realm. `unlinked_cores` names task cores with waves that no realm lists: their waves escape the
realm jobs until a realm lists them (wave_open(realm=…)).
A job is skipped while its last run (upkeep_done) is younger than its cadence, so a job that
could not finish is not retried in a loop. Each job carries `steps`: what the agent does.
State: TaskMem/.tm/upkeep.json {realm: {job: date}}; every run is logged to .tm/upkeep.jsonl.
"""
from __future__ import annotations

import json
from datetime import datetime

from .. import notes
from ..clock import local_days_ago, local_today, now_iso, utc_now
from ..errors import TmError
from ..store import Store
from .rebalance import overfull_waves, unlinked_cores
from .summarize import archive_plan
from .topology import memory_topology
from .upkeep import wave_archive_plan
from .usage import USAGE_REALM, usage_status
from .wave_kind import unsorted_waves

VAULT = "*"
CADENCE = {"validate": 1, "wave_rebalance": 1, "usage_plan": 7, "wave_archive": 1, "wave_kind": 1,
           "memory_summarize": 1, "topology": 7}
JOBS = tuple(CADENCE)
DETERMINISTIC = ("validate", "wave_rebalance")
STEPS = {
    "validate": "Run validate(fix=true) (or `tm doctor --fix`). Report any error left; never hand-edit a note.",
    "wave_rebalance": ("Run `tm wave rebalance --all --commit`, or per target wave_rebalance(wave_id, "
                       "mode='plan') then mode='commit': the first 12 branch tasks stay, the rest move to "
                       "overflow waves '<label> 2', '<label> 3' in the same realm. upkeep_done('wave_rebalance')."),
    "usage_plan": ("Read every open usage note (memory_get(id, touch=false)). Group them by root cause. Open or "
                   "reuse a wave in the TaskMem core (wave_open, realm=taskmem) and task_create one branch task per "
                   "fix theme, citing the notes as [[fact-…]] in the deliverable or acceptance. Then "
                   "memory_summarize the Usage log "
                   "branch with force=true and covers = the notes you planned from. upkeep_done('usage_plan')."),
    "wave_archive": ("For each listed wave: wave_archive(wave_id, mode='plan'), write the bullets citing every "
                     "task in must_cite, then mode='commit'. upkeep_done('wave_archive', realm)."),
    "wave_kind": ("For each listed wave: read its title and task titles, pick the kind of work (reuse one from "
                  "kinds when it fits; a new one only for a clearly different kind), then wave_kind(wave_id, "
                  "work_kind). upkeep_done('wave_kind', realm)."),
    "memory_summarize": ("For each listed target: memory_summarize(target, mode='plan'), write ≤ 15 bullets that "
                         "cite every covered node once and add nothing new, then mode='commit' with covers. "
                         "upkeep_done('memory_summarize', realm)."),
    "topology": ("Fix the findings you agree with: oversize_branch → branch_create a sibling and memory_move "
                 "facts; tiny_branch → memory_move its fact to a fitting sibling, then branch_archive; empty_node "
                 "→ branch_archive; misrouted_fact → memory_move only when the target's title fits the fact. "
                 "Skip a finding when unsure; dismiss one you rejected with memory_topology(realm, dismiss=[its key]). "
                 "validate() → 0 errors. upkeep_done('topology', realm)."),
}


def _state_path(store: Store):
    return store.state_dir / "upkeep.json"


def _load(store: Store) -> dict:
    try:
        data = json.loads(_state_path(store).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def realms(store: Store) -> list[str]:
    out = []
    for p in sorted(store.tm_root.glob("*/realm-*.md")) if store.tm_root.is_dir() else ():
        try:
            meta = notes.read(p).meta
        except Exception:  # noqa: BLE001 - broken notes are the validator's business
            continue
        if meta.get("kind") == "realm" and meta.get("realm"):
            out.append(meta["realm"])
    return out


def _rested(state: dict, job: str, realm: str, now: datetime) -> bool:
    """True when the job ran within its cadence (so it is not offered again yet)."""
    last = (state.get(realm) or {}).get(job)
    return bool(last) and last > local_days_ago(now, CADENCE[job])


def _job(job: str, realm: str, reason: str, targets: list | None = None) -> dict:
    return {"job": job, "realm": realm, "reason": reason, "targets": targets or [], "steps": STEPS[job],
            "deterministic": job in DETERMINISTIC}


def _kind_job(store: Store, client, realm: str, state: dict, now: datetime, errors: dict) -> list[dict]:
    if client is None or _rested(state, "wave_kind", realm, now):
        return []
    try:
        waves = unsorted_waves(store, client, realm)
    except TmError as exc:
        errors[f"wave_kind:{realm}"] = f"{exc.code}: {exc.message}"
        return []
    return [_job("wave_kind", realm, f"{len(waves)} wave(s) without a kind of work", waves)] if waves else []


def _realm_jobs(store: Store, client, realm: str, state: dict, now: datetime, errors: dict) -> list[dict]:
    out = []
    if client is not None and not _rested(state, "wave_archive", realm, now):
        try:
            waves = wave_archive_plan(store, client, realm, now)
        except TmError as exc:
            waves, errors[f"wave_archive:{realm}"] = [], f"{exc.code}: {exc.message}"
        if waves:
            out.append(_job("wave_archive", realm, f"{len(waves)} closed wave(s) due",
                            [{"wave": w["wave"], "wave_id": w["wave_id"]} for w in waves]))
    out += _kind_job(store, client, realm, state, now, errors)
    if not _rested(state, "memory_summarize", realm, now):
        due = archive_plan(store, realm, now=now)
        if due:
            out.append(_job("memory_summarize", realm, f"{len(due)} branch/trunk target(s) due",
                            [{"target": d["target"], "reason": d["reason"]} for d in due]))
    if not _rested(state, "topology", realm, now):
        found = memory_topology(store, realm, now=now)
        if found:
            out.append(_job("topology", realm, f"{len(found)} finding(s)", found))
    return out


def _vault_dotpm_jobs(store, client, realm, state, now, jobs, extra, errors) -> None:
    try:
        if not _rested(state, "wave_rebalance", VAULT, now):
            over = overfull_waves(store, client, realm)
            if over:
                jobs.append(_job("wave_rebalance", VAULT, f"{len(over)} wave(s) above the soft cap", over))
        if realm is None:
            loose = unlinked_cores(store, client)
            if loose:
                extra["unlinked_cores"] = loose
    except TmError as exc:
        errors["wave_rebalance"] = f"{exc.code}: {exc.message}"


def upkeep_next(store: Store, client=None, realm: str | None = None, now: datetime | None = None,
                limit: int = 10) -> dict:
    """Due jobs in priority order (read-only). `client` None skips the dotpm-backed wave job."""
    now = utc_now(now)
    state, errors, jobs, extra = _load(store), {}, [], {}
    if realm is None and not _rested(state, "validate", VAULT, now):
        jobs.append(_job("validate", VAULT, "daily check"))
    if client is not None:
        _vault_dotpm_jobs(store, client, realm, state, now, jobs, extra, errors)
    if realm in (None, USAGE_REALM) and not _rested(state, "usage_plan", USAGE_REALM, now):
        st = usage_status(store)
        if st["plan_due"]:
            jobs.append(_job("usage_plan", USAGE_REALM, f"{st['open']} open usage notes, {st['major_bugs']} "
                                                        "major bugs", [n["node"] for n in st["notes"]]))
    for r in [realm] if realm else realms(store):
        jobs += _realm_jobs(store, client, r, state, now, errors)
    out = {"jobs": jobs[:limit], "more": max(0, len(jobs) - limit), **extra}
    if errors:
        out["errors"] = errors
    if client is None:
        out["skipped"] = "wave_rebalance, wave_archive, wave_kind (no dotpm client)"
    return out


def upkeep_done(store: Store, job: str, realm: str = VAULT, note: str | None = None,
                now: datetime | None = None) -> dict:
    """Record that a job ran (done, or attempted: say which in `note`); starts its cadence."""
    if job not in CADENCE:
        raise TmError("E_SCHEMA", f"job must be one of {', '.join(JOBS)}")
    with store.lock():
        state = _load(store)
        state.setdefault(realm, {})[job] = local_today(now)
        store.state_dir.mkdir(parents=True, exist_ok=True)
        _state_path(store).write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
        row = {"ts": now_iso(), "job": job, "realm": realm, "note": (note or "")[:500]}
        with (store.state_dir / "upkeep.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"job": job, "realm": realm, "date": state[realm][job]}
