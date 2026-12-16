#!/usr/bin/env bash
# After a TaskMem update (git pull in the editable checkout, or a new install): show what the vault needs.
# Dry run only: it runs `tm upgrade` without --apply and never writes to the vault. Apply yourself with
# `tm upgrade --apply` after reading the report (docs/upgrade.md). Exit: 0 vault current, 1 upgrade pending
# or a problem found, 7 vault newer than this TaskMem, 2 usage.
#   TASKMEM_VAULT=<vault> scripts/update.sh        (TM=<path to tm> to use another install)
set -uo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
tm="${TM:-$repo/.venv/bin/tm}"
if [ -z "${TASKMEM_VAULT:-}" ]; then
  echo "update.sh: set TASKMEM_VAULT to the vault folder" >&2
  exit 2
fi
if [ ! -x "$tm" ]; then
  echo "update.sh: no tm at $tm (set TM=...)" >&2
  exit 2
fi
"$tm" version
"$tm" upgrade
code=$?
case $code in
  0) echo "Vault is current. Reconnect taskmem with /mcp in running Claude Code sessions to load the new code." ;;
  1) echo "Upgrade pending or a problem found (see above). Nothing was changed." ;;
  7) echo "The vault is newer than this TaskMem: update TaskMem before writing to it." ;;
esac
exit $code
