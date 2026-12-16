# TaskMem with OpenAI Codex

Codex (CLI, IDE extension and desktop app, all sharing `~/.codex`) has lifecycle hooks like Claude Code's.
`tm hook --client codex <event>` gives a Codex session the same session node, heartbeat, lease renewal and end.

## Set up

```sh
codex mcp add taskmem --env TASKMEM_VAULT="$TASKMEM_VAULT" -- /path/to/.venv/bin/taskmem-mcp
tm hooks install --client codex --dry-run    # shows the change to ~/.codex/hooks.json
tm hooks install --client codex              # backs up hooks.json, writes the hooks, links the skills
tm doctor --agents                           # "Codex — ready" or the steps left
```

Then start `codex`, run `/hooks` and trust the six TaskMem hooks. Codex skips new or changed hooks until you trust them.
TaskMem never writes `config.toml`, so it never trusts hooks for you.

- `--project DIR` writes `DIR/.codex/hooks.json` instead (Codex loads project hooks only in trusted projects).
- `$CODEX_HOME` moves the default folder.
- Re-running is safe. Other hooks are never touched; outdated TaskMem hooks are replaced in place.
- `tm hooks remove --client codex` takes TaskMem's hooks out again.
- `tm hooks status --client codex` shows what is installed.

## Hook trust

`tm doctor --agents` checks trust the way Codex does:

- `untrusted`: the hook has no stored trust. Run `/hooks`.
- `modified`: the hook changed after you trusted it (for example a new `tm` path). Run `/hooks`.
- `unknown`: every stored hash in the file mismatches, so Codex has probably changed its rules. Run `/hooks` to check.

Only the user-level `hooks.json` is checked.

## Skills

The `taskmem` and `taskmem-import` skills are linked into `$CODEX_HOME/skills` as symlinks to the checkout, so `git pull` updates them.

- Where a symlink cannot be made (Windows without developer mode), the folder is copied. The next session start says when the copy is outdated; `tm hooks install` refreshes it.
- A skill folder that TaskMem did not create is never touched.
- `--no-skill` leaves the skills alone.

## Events

| Codex event | TaskMem effect |
|---|---|
| `SessionStart` | create the session node (`ses-codex-gpt-…`) and tell the agent its id |
| `SubagentStart` | create a sub node under the parent |
| `SubagentStop` | end the sub node |
| `Stop` | heartbeat |
| `SessionEnd` | end the node and its subs |
| `PreToolUse` | extend the task lease while a tool runs |

## Limits

- A sub-agent's transcript is known only when it stops, so a Codex sub node stays live on heartbeats until then.
- On Windows, Codex runs hooks with `cmd.exe`, so TaskMem also writes a `commandWindows` entry.
  `tm-route` (see [windows.md](windows.md)) does not support Codex yet: use the direct `tm.exe` path.
