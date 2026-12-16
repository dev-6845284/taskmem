# TaskMem on Windows (and any second machine)

Claude Code on the second machine uses **one of two vaults**, chosen per machine with a default and
per session with an environment variable:

| Mode | Vault | Runs |
| --- | --- | --- |
| `local` (default) | its own folder (default `%USERPROFILE%\TaskMem Vault`), not synced with anything | TaskMem from this checkout in `~\.taskmem\venv` |
| `remote` | the Linux machine's vault | `tm` / `taskmem-mcp` on Linux through `ssh -o BatchMode=yes` |

Agents in Orca workspaces that live on the Linux machine (a connected Orca) run on Linux and use
the Linux setup directly; the router is only for Claude Code started on the Windows machine.

The other direction, Linux TRAM Kit showing the Windows machine's local vault, goes through an SSH
server inside WSL: see [wsl-vault.md](wsl-vault.md).

## Set up

1. Python 3.11+ from python.org (with the `py` launcher), Git, and this repository cloned.
2. For `remote`: an SSH key that logs in to Linux without a prompt (ssh-agent), and the host key
   accepted once: `ssh <user>@<linux-host> true`.
3. In PowerShell from the checkout (close Claude Code first if the `claude` command is not on PATH):

   ```powershell
   .\scripts\windows\setup.ps1                                       # local vault
   .\scripts\windows\setup.ps1 -SshHost <user>@<linux-host>         # local default, remote ready
   .\scripts\windows\setup.ps1 -Mode remote -SshHost <user>@<linux-host>
   ```

   The Linux paths default to the SSH user's home (`/home/<user>/ai/taskmem/.venv/bin/tm`,
   `…/taskmem-mcp`, `/home/<user>/Documents/Obsidian Vault`); pass `-RemoteTm`, `-RemoteMcp` and
   `-RemoteVault` when TaskMem or the vault live elsewhere, or when `-SshHost` is an ssh alias.

It installs TaskMem (editable) into `~\.taskmem\venv`, writes `~\.taskmem\route.json`, creates the
local vault folders, and points Claude Code's `taskmem` MCP server, the five session hooks and the
`taskmem` skill at `tm-route` (hooks in `~\.claude\settings.json`, backed up; the MCP server with
`claude mcp add --scope user`). An agent can do all of this: see [windows-agent-setup.md](windows-agent-setup.md).

## Switch

- Default for new sessions: `tm-route mode local` / `tm-route mode remote` (`~\.taskmem\venv\Scripts`).
  A running session keeps the mode it started with: SessionStart pins it in `~\.taskmem\route-sessions.json`
  (entries expire after two days), so its hooks stay in the same vault as its MCP server.
- One session only: `$env:TASKMEM_ROUTE = "remote"; claude`.
- `tm-route tm <command>` runs any `tm` command against the current mode's vault.

## How remote mode works

`tm-route` runs the same command on Linux with `TASKMEM_VAULT` set, `TASKMEM_HOST` set to the
Windows host name (so the Linux session sweep leaves these sessions alone), and `TASKMEM_REALM`
worked out on Windows from the session folder's git repository (Linux cannot see that disk). Every
word is shell-quoted. Hooks never fail a session: errors go to `~\.taskmem\route.log`.

## Antigravity

`tm hooks install --client antigravity` works on Windows too: it writes `%USERPROFILE%\.gemini\config`, with
`taskmem-mcp.exe` as the MCP command. The hook command keeps the form `tm hooks-config --client antigravity` has
always printed (`TASKMEM_VAULT="…" …\tm.exe hook --client antigravity <event>`). Which shell Antigravity runs
hooks in on Windows is not checked yet, and `tm-route` has no Antigravity mode, so remote mode does not reach
Antigravity sessions.

## Update

`git pull`, then run `setup.ps1` again: it reinstalls and ends with a dry-run `tm upgrade` of the local vault.
Applying an upgrade is a separate, manual step: see [upgrade.md](upgrade.md).
