# TaskMem on Windows (or any second machine)

Claude Code on a second machine can use one of two vaults. You choose a default per machine and can override it per session.

| Mode | Vault | Runs |
| --- | --- | --- |
| `local` (default) | its own folder (default `%USERPROFILE%\TaskMem Vault`), not synced | TaskMem from `~\.taskmem\venv` |
| `remote` | the Linux machine's vault | `tm` and `taskmem-mcp` on Linux over `ssh -o BatchMode=yes` |

`tm-route` does the routing. It is only needed for Claude Code started on Windows.
To show a Windows vault in TRAM Kit on Linux, see [wsl-vault.md](wsl-vault.md).

## Set up

1. Install Python 3.11+ (with the `py` launcher) and Git, and clone this repository.
2. For `remote`: an SSH key that logs in to Linux without a prompt (ssh-agent). Accept the host key once: `ssh <user>@<linux-host> true`.
3. Close Claude Code if `claude` is not on PATH, then run in PowerShell from the checkout:

   ```powershell
   .\scripts\windows\setup.ps1                                       # local vault
   .\scripts\windows\setup.ps1 -SshHost <user>@<linux-host>         # local default, remote ready
   .\scripts\windows\setup.ps1 -Mode remote -SshHost <user>@<linux-host>
   ```

   Linux paths default to the SSH user's home. Use `-RemoteTm`, `-RemoteMcp` and `-RemoteVault` if TaskMem or the vault live elsewhere.

The script:

- installs TaskMem into `~\.taskmem\venv`;
- writes `~\.taskmem\route.json` and creates the local vault folders;
- points Claude Code's `taskmem` MCP server, session hooks and skill at `tm-route` (backs up `settings.json` first).

## Switch

- Default for new sessions: `tm-route mode local` or `tm-route mode remote`.
- One session only: `$env:TASKMEM_ROUTE = "remote"; claude`.
- A running session keeps the mode it started with.
- `tm-route tm <command>` runs any `tm` command against the current mode's vault.

## Remote mode

`tm-route` runs the same command on Linux over SSH, with the vault, the Windows host name and the realm set.
Hooks never fail a session; errors go to `~\.taskmem\route.log`.

## Antigravity

`tm hooks install --client antigravity` works on Windows too (`taskmem-mcp.exe` in `%USERPROFILE%\.gemini\config`).
Not yet checked: which shell Antigravity uses for hooks on Windows. `tm-route` has no Antigravity mode.

## Update

`git pull`, then run `setup.ps1` again. Applying a vault upgrade is a separate step: see [upgrade.md](upgrade.md).

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `py` not found | reinstall Python with the "py launcher" option |
| `claude mcp list` shows `taskmem` failed | run `tm-route mcp` by hand; it should wait silently for input, an error names the problem |
| hooks write nothing, `route.log` says `set local.vault` | run `setup.ps1` again |
| remote: `Permission denied` or `Host key verification failed` | the SSH key or the known host is missing (step 2) |

## Undo

- Hooks: restore the `settings.json.bak-*` file the script reported.
- MCP server: `claude mcp remove --scope user taskmem`.
- TaskMem: delete `~\.taskmem`. The vault folder is your data; it stays.
