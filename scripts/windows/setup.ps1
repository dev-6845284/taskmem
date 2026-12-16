<#
.SYNOPSIS
  Sets up TaskMem for Claude Code on Windows: its own vault, or the Linux vault over SSH.

.DESCRIPTION
  Creates a venv in ~\.taskmem\venv with this checkout installed (editable: `git pull` updates
  it), writes ~\.taskmem\route.json, creates the local vault, and points Claude Code's TaskMem
  MCP server, hooks and skill at `tm-route`. The MCP server is registered with
  `claude mcp add --scope user` when `claude` is on PATH (safe while Claude Code runs); without it
  ~\.claude.json is edited, so close Claude Code first (a dated backup is kept next to it).

  Switch later with `tm-route mode local` / `tm-route mode remote`, or for one session only:
  `$env:TASKMEM_ROUTE = "remote"; claude`.

.EXAMPLE
  .\scripts\windows\setup.ps1
  .\scripts\windows\setup.ps1 -Mode remote -SshHost me@linux-box
#>
param(
  [ValidateSet("local", "remote")] [string]$Mode = "local",
  [string]$LocalVault = (Join-Path $HOME "TaskMem Vault"),
  [string]$SshHost = "",
  [string]$RemoteTm = "",     # default: /home/<ssh user>/ai/taskmem/.venv/bin/tm
  [string]$RemoteMcp = "",    # default: /home/<ssh user>/ai/taskmem/.venv/bin/taskmem-mcp
  [string]$RemoteVault = ""   # default: /home/<ssh user>/Documents/Obsidian Vault
)
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$state = Join-Path $HOME ".taskmem"
$venv = Join-Path $state "venv"
$py = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $py)) {
  Write-Host "Creating $venv"
  New-Item -ItemType Directory -Force $state | Out-Null
  & py -3 -m venv $venv
  if ($LASTEXITCODE) { throw "py -3 -m venv failed: install Python 3.11+ from python.org (with the py launcher)" }
}
Write-Host "Installing TaskMem from $repo"
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet -e $repo
if ($LASTEXITCODE) { throw "pip install failed" }

# Remote paths left empty follow the SSH user's home (user@host); with a host alias, pass them.
if ($SshHost -match '^([^@]+)@') {
  $remoteHome = "/home/$($Matches[1])"
  if (-not $RemoteTm) { $RemoteTm = "$remoteHome/ai/taskmem/.venv/bin/tm" }
  if (-not $RemoteMcp) { $RemoteMcp = "$remoteHome/ai/taskmem/.venv/bin/taskmem-mcp" }
  if (-not $RemoteVault) { $RemoteVault = "$remoteHome/Documents/Obsidian Vault" }
}
$init = @("-m", "taskmem.route", "init", "--mode", $Mode, "--local-vault", $LocalVault)
if ($SshHost) { $init += @("--ssh-host", $SshHost) }
if ($RemoteTm) { $init += @("--remote-tm", $RemoteTm) }
if ($RemoteMcp) { $init += @("--remote-mcp", $RemoteMcp) }
if ($RemoteVault) { $init += @("--remote-vault", $RemoteVault) }
& $py @init
& $py -P -m taskmem.route install-claude --skill (Join-Path $repo "skill\taskmem")

# Vault check after an install or update: dry run only, never --apply (docs/upgrade.md).
if (Test-Path (Join-Path $LocalVault "TaskMem")) {
  Write-Host ""
  Write-Host "Checking the local vault (tm upgrade, dry run):"
  & $py -P -m taskmem.cli --vault $LocalVault upgrade
  $global:LASTEXITCODE = 0
}

Write-Host ""
Write-Host "Done. Mode: $Mode. Start Claude Code again to load the TaskMem tools and hooks."
Write-Host "tm-route is in $venv\Scripts: add it to PATH to run 'tm-route mode remote' from any shell."
if ($SshHost) { Write-Host "Check SSH once (accept the host key; it must not ask for a password): ssh $SshHost true" }
