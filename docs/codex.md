# TaskMem with OpenAI Codex

Codex (CLI `codex`, and the IDE extension and desktop app that share `~/.codex`) has lifecycle hooks that
work like Claude Code's: the same stdin fields (`session_id`, `transcript_path`, `cwd`, `hook_event_name`,
`agent_id`, `agent_type`, …) and the same `hookSpecificOutput.additionalContext` output. That means
`tm hook --client codex <event>` gives a Codex session the same session node, node-id injection, heartbeat,
lease renewal and end as a Claude Code session. Checked against codex-cli 0.174.0 and the upstream hook
schemas (`codex-rs/hooks/schema/generated/`, rust-v0.177.4).

## Set up

```sh
codex mcp add taskmem --env TASKMEM_VAULT="$TASKMEM_VAULT" -- /path/to/.venv/bin/taskmem-mcp
tm hooks install --client codex --dry-run    # shows the diff for ~/.codex/hooks.json
tm hooks install --client codex              # backup hooks.json.bak-YYYYmmdd-HHMMSS, write, link the skills
tm hooks status --client codex               # hooks on/off, MCP server registered?, skills linked/outdated
tm doctor --agents                           # all of it, plus hook trust: "Codex — ready" or the steps left
```

Then start `codex`, run `/hooks` and trust the six TaskMem entries. Codex runs a new or changed hook only
after it is trusted (it stores a hash under `[hooks.state]` in `config.toml`); TaskMem never writes
`config.toml`, so it never trusts anything for you. `codex --dangerously-bypass-hook-trust` runs them once
without trusting them, which is handy for a test.

## Check your setup

`tm doctor --agents` (read-only) reports Codex as `ready` or `N steps left` and prints each fix with this
machine's paths: the MCP server in `config.toml`, the six hooks in `hooks.json` (present, pointing at an existing
`tm` and this vault), the skill (`$CODEX_HOME/skills` or `~/.agents/skills`), the `PreToolUse` tool-lease hook,
and **hook trust**. Trust is recomputed the way Codex does it (a port of codex-rs `hook_hash`, verified with
codex-cli 0.177.4): a TaskMem hook without a stored hash is `untrusted`, one whose hash no longer matches (its
command changed after you trusted it, e.g. after `tm hooks install` with a new `tm` path) is `modified`; both
need `/hooks` again. When **every** stored hash in the file mismatches, Orca's included, Codex has probably
changed its rules, so the check says `unknown` ("run /hooks in Codex to check") rather than claiming the hooks
are outdated. Only user-level `hooks.json` is checked, not project `.codex/hooks.json`.

- `--settings PATH` writes another file; `--project DIR` writes `DIR/.codex/hooks.json` (Codex loads project
  hooks only in trusted projects). `$CODEX_HOME` moves the default.
- Re-running is safe: handlers that already run the wanted command are left alone, outdated TaskMem handlers
  (another vault or `tm` path) are replaced in place, other handlers (Orca's, your own) are never touched.
- `tm hooks remove --client codex` takes only TaskMem's handlers out again (also with a backup).
- `tm hooks-config --client codex` prints the same block without writing anything.

## Skills

`tm hooks install --client codex` also puts the `taskmem` and `taskmem-import` skills into the `skills/`
folder next to the hooks file (`$CODEX_HOME/skills`, or `DIR/.codex/skills` with `--project`) as symlinks to
the `skill/` folder of the checkout that `tm` runs from, so a `git pull` updates them. Codex follows a
symlinked skill folder (checked with codex-cli 0.174.0). `tm hooks install --client claude` does the same for
`~/.claude/skills` (or `$CLAUDE_CONFIG_DIR/skills`).

- Where a symlink cannot be made (Windows without developer mode) the folder is copied, with a marker file
  `.taskmem-skill.json` holding a hash of the skill's files. When the shipped skill changes, the session-start
  context of the next Claude Code or Codex session carries one line saying the copy is outdated and that
  `tm hooks install --client <client>` refreshes it. Nothing is overwritten automatically.
- A folder that is not TaskMem's (no marker) or a link to something else is never touched, nor a link to
  another TaskMem checkout; `--dry-run` shows what would happen, `--no-skill` leaves the skills folder alone.
- `tm hooks remove` deletes only TaskMem's own link or marked copy (`--no-skill` keeps it).
- `tm hooks status` reports each skill as linked, up to date (copy), outdated copy or missing.

## Event mapping

| Codex event | `tm hook --client codex …` | TaskMem effect | timeout |
|---|---|---|---|
| `SessionStart` | `session-start` | create/revive `ses-codex-gpt-<realm>-…`, inject the node id | 10 s |
| `SubagentStart` | `subagent-start` | create `sub-codex-gpt-<type>-…` under the parent (Codex sends the parent's `session_id`), inject its id | 10 s |
| `SubagentStop` | `subagent-stop` | end the sub node, record `agent_transcript_path` | 10 s |
| `Stop` | `heartbeat` | heartbeat (recreates a swept node), maybe sweep | 10 s |
| `SessionEnd` | `session-end` | end the node and its subs | 3 s (Codex's maximum) |
| `PreToolUse` | `tool-start` | extend the holder's lease to 2 h while a tool runs (sub-agent calls carry `agent_id`); revive a swept node | 5 s |

Nodes carry `client: codex` and `ai: gpt` (from the payload's `model`, e.g. `gpt-6.1-sol`). The Obsidian
graph colours live Codex nodes blue.

## Liveness and transcripts

- The main session's `transcript_path` is the rollout file
  `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-<time>-<thread id>.jsonl`. Every rollout line has a top-level
  ISO `timestamp`, so the sweep's "newest entry" check works as it does for Claude transcripts.
- A sub-agent's rollout is named only at `SubagentStop`, so a Codex sub node starts without a transcript
  and stays live on its heartbeat and its parent (an orphaned sub ends with its parent).
- Codex documents `transcript_path` as nullable and its format as unstable; with no transcript the node
  relies on the `Stop` heartbeat, and the 2 h stale limit still applies.

## Windows

Codex runs `command` with `$SHELL -lc` on Unix but `cmd.exe /C` on Windows, where the
`TASKMEM_VAULT=… tm …` prefix does not work. On Windows `tm hooks install --client codex` therefore also
writes `commandWindows` (`set "TASKMEM_VAULT=…" && "…\tm.exe" hook --client codex <event>`). `tm-route`
(the local/remote router of [windows.md](windows.md)) does not yet pass `--client codex`, so a routed
Windows setup needs the direct `tm.exe` path for now.

## Not used

- `notify` in `config.toml` (the legacy turn-complete program, JSON as the last argv) is covered by the
  `Stop` hook and is not needed.
- Codex also injects `CODEX_THREAD_ID` into the shell commands it runs; TaskMem does not need it because
  the node id arrives through the `SessionStart` context.
