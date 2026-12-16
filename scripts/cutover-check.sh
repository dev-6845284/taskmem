#!/usr/bin/env bash
# Read-only checklist for the dotpm → task-store cutover freeze window. Prints the state the freeze window depends on:
# the live repo HEAD, a pending journal, Obsidian and taskmem processes, the timers, the live session nodes.
# It changes nothing: only git log/status, test -f, pgrep, systemctl --user list-timers and grep.
#
# usage: scripts/cutover-check.sh [vault]   (default: $TASKMEM_VAULT, else ~/Documents/Obsidian Vault)
#        LIVE_REPO=~/ai/taskmem (default) is the checkout the timers and MCP servers run from.
set -u

VAULT="${1:-${TASKMEM_VAULT:-$HOME/Documents/Obsidian Vault}}"
LIVE_REPO="${LIVE_REPO:-$HOME/ai/taskmem}"
STATE="$VAULT/TaskMem/.tm"
status=0

section() { printf '\n== %s\n' "$1"; }
warn() { printf '  ! %s\n' "$1"; status=1; }

section "live repo ($LIVE_REPO)"
if git -C "$LIVE_REPO" rev-parse --git-dir >/dev/null 2>&1; then
    printf '  HEAD   %s\n' "$(git -C "$LIVE_REPO" log --oneline -1)"
    printf '  branch %s\n' "$(git -C "$LIVE_REPO" rev-parse --abbrev-ref HEAD)"
    dirty=$(git -C "$LIVE_REPO" status --porcelain --untracked-files=no | wc -l)
    [ "$dirty" -eq 0 ] && echo "  clean (tracked files)" || warn "$dirty tracked file(s) modified"
    if git -C "$LIVE_REPO" rev-parse --verify -q task-store >/dev/null; then
        printf '  task-store %s (%s commit(s) ahead of HEAD)\n' "$(git -C "$LIVE_REPO" log --oneline -1 task-store)" \
            "$(git -C "$LIVE_REPO" rev-list --count HEAD..task-store)"
    fi
else
    warn "not a git checkout"
fi

section "vault ($VAULT)"
[ -d "$VAULT/Projects" ] && printf '  Projects/ notes: %s\n' "$(find "$VAULT/Projects" -name '*.md' | wc -l)" \
    || warn "no Projects/ folder"
if [ -f "$STATE/journal.json" ]; then
    warn "pending journal: $STATE/journal.json ($(stat -c %s "$STATE/journal.json") bytes, $(stat -c %y "$STATE/journal.json" | cut -d. -f1)); run tm doctor --fix first"
else
    echo "  no pending journal"
fi
[ -f "$STATE/changes.jsonl" ] && printf '  changes.jsonl: %s line(s)\n' "$(wc -l < "$STATE/changes.jsonl")" \
    || echo "  no changes.jsonl yet (task store not live)"
[ -f "$VAULT/TaskMem/_meta/task-settings.md" ] && echo "  task-settings.md present" || echo "  no task-settings.md (written by the migration)"

section "processes"
if pgrep -i -x obsidian >/dev/null; then warn "Obsidian is running ($(pgrep -i -x obsidian | wc -l) process(es)): close it"
else echo "  Obsidian not running"; fi
n=$(pgrep -f '[t]askmem-mcp|[t]askmem\.mcp_server' | wc -l)
[ "$n" -eq 0 ] && echo "  no taskmem MCP server running" \
    || echo "  taskmem MCP servers running: $n (they keep the old code until reconnected with /mcp)"

section "timers"
systemctl --user list-timers --all --no-pager 'taskmem-*' 2>/dev/null | sed -n '1,/^$/p' | sed 's/^/  /'
for t in taskmem-backup.timer taskmem-upkeep.timer; do
    printf '  %-22s %s\n' "$t" "$(systemctl --user is-active "$t" 2>/dev/null)"
done

section "live session nodes"
live=0
while IFS= read -r f; do
    field() { grep -m1 "^$1:" "$f" | sed "s/^$1: *//" | tr -d "\"'"; }
    [ "$(field state)" = live ] || continue
    live=$((live + 1))
    realm=$(basename "$(dirname "$(dirname "$f")")")
    hb=$(field heartbeat)
    tid=$(field task_id)
    printf '  %-48s realm=%-16s heartbeat=%s task=%s\n' "$(basename "$f" .md)" "$realm" "${hb:--}" "${tid:--}"
done < <(find "$VAULT/TaskMem" -path '*/Sessions/*.md' -not -path '*/Archive/*' 2>/dev/null | sort)
echo "  live nodes: $live"
[ "$live" -gt 0 ] && warn "live session nodes exist: end or wait for those sessions"

printf '\n%s\n' "$([ $status -eq 0 ] && echo 'READY: nothing blocks the cutover' || echo 'NOT READY: see the ! lines')"
exit $status
