#!/usr/bin/env bash
# TaskMem nightly upkeep (B11). Run by the systemd user timer taskmem-upkeep.timer.
# One run covers the whole vault: every realm and every realm's task cores (no per-realm schedules).
#  1. `tm doctor --fix` (deterministic; no LLM), recorded as the daily validate job.
#  2. `tm wave rebalance --all --commit` (deterministic) when a wave of any realm is above its soft cap
#     and a verified backup is < 26 h old: overflow tasks move to new waves, then doctor runs again.
#  3. If any other upkeep job is due (`tm upkeep next`) and a verified backup is < 26 h old (B13), one
#     headless Claude run does them, with only the taskmem tools (they include the dotpm reads) allowed, under a cost cap.
# Usage: nightly-upkeep.sh [--dry-run]   (dry run: print the due jobs and the prompt, change nothing)
# Env: TASKMEM_VAULT, TM_UPKEEP_MODEL (default sonnet), TM_UPKEEP_BUDGET_USD (default 2),
#      TM_UPKEEP_TIMEOUT (default 45m), CLAUDE_BIN
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
export TASKMEM_VAULT="${TASKMEM_VAULT:-$HOME/Documents/Obsidian Vault}"
TM="$REPO/.venv/bin/tm"
CLAUDE="${CLAUDE_BIN:-$HOME/.local/bin/claude}"
MODEL="${TM_UPKEEP_MODEL:-sonnet}"
BUDGET="${TM_UPKEEP_BUDGET_USD:-2}"
LOGDIR="$TASKMEM_VAULT/TaskMem/.tm/nightly"
mkdir -p "$LOGDIR"
LOG="$LOGDIR/$(date +%F).log"
DRY=0
if [[ "${1:-}" == "--dry-run" ]]; then DRY=1; fi

exec 9>"$LOGDIR/.lock"
if ! flock -n 9; then
  echo "$(date -Is) another upkeep run is active" >>"$LOG"
  exit 0
fi

log() { echo "$(date -Is) $*" | tee -a "$LOG"; }

if (( ! DRY )); then
  log "doctor --fix"
  "$TM" doctor --fix >>"$LOG" 2>&1
  rc=$?
  "$TM" upkeep done validate --note "nightly doctor --fix (exit $rc)" >>"$LOG" 2>&1
fi

next_jobs() {
  if ! JOBS="$("$TM" --json upkeep next 2>>"$LOG")"; then
    log "upkeep next failed"
    exit 1
  fi
}
next_jobs
jq -r '(.unlinked_cores // [])[] | "  unlinked task core (no realm lists it; its waves get no upkeep): \(.)"' \
  <<<"$JOBS" | tee -a "$LOG"

# Moving tasks is a bulk change: only with a verified backup from the last 26 h (taskmem-backup.timer, 03:00).
if (( ! DRY )) && jq -e '.jobs[] | select(.job == "wave_rebalance")' <<<"$JOBS" >/dev/null; then
  if "$TM" backup status --require-fresh 26 >>"$LOG" 2>&1; then
    log "wave rebalance (every realm)"
    "$TM" --json wave rebalance --all --commit >>"$LOG" 2>&1 || log "wave rebalance failed (exit $?)"
    "$TM" doctor --fix >>"$LOG" 2>&1
    next_jobs
  else
    log "no fresh verified backup: wave rebalance skipped"
  fi
fi

DUE="$(jq '[.jobs[] | select(.deterministic | not)] | length' <<<"$JOBS")"
log "due agent jobs: $DUE"
jq -r '.jobs[] | "  \(.job) \(.realm): \(.reason)"' <<<"$JOBS" | tee -a "$LOG"
if (( DUE == 0 )); then exit 0; fi

PROMPT="Nightly TaskMem upkeep (unattended: nobody will answer questions). Load the taskmem skill.
The run covers every realm of the vault: do each job for the realm it names, across all realms.
Call taskmem upkeep_next(). Validate and wave_rebalance already ran: skip them. Do the other jobs in the order given by
following each job's steps, then call upkeep_done(job, realm, note=<what you did, or why you stopped>).
Rules: work only on these jobs; summaries and moves stay inside the realm the job names; for topology apply
only clear fixes and skip doubtful ones; never invent facts in summaries. If a taskmem tool or the skill
misbehaves, record usage_note(kind, title, body, severity, from_realm='taskmem', tool=...) and go on.
Finish with validate() (0 errors expected) and a short plain report: jobs done, notes moved or archived, problems."

if (( DRY )); then
  printf '%s\n' "--- prompt (model $MODEL, budget \$$BUDGET) ---" "$PROMPT"
  exit 0
fi

# The headless run edits memory: only with a verified backup from the last 26 h (taskmem-backup.timer, 03:00).
if ! "$TM" backup status --require-fresh 26 >>"$LOG" 2>&1; then
  log "no fresh verified backup (tm backup status): skipping the claude run"
  exit 1
fi

log "claude run (model $MODEL, budget \$$BUDGET)"
cd "$REPO" || exit 1
timeout "${TM_UPKEEP_TIMEOUT:-45m}" "$CLAUDE" -p "$PROMPT" \
  --model "$MODEL" \
  --max-budget-usd "$BUDGET" \
  --allowedTools "mcp__taskmem" "Skill" \
  --disallowedTools "Bash" "Edit" "Write" "NotebookEdit" "WebFetch" "WebSearch" \
  >>"$LOG" 2>&1
log "claude exit $?"
"$TM" upkeep next >>"$LOG" 2>&1
