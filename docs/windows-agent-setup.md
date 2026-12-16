# Set up TaskMem and TRAM Kit on Windows: instructions for an agent

You are a Claude Code agent on the user's Windows machine. Follow these steps in order and check
each result before going on. Read the whole file first. Background for people:
[windows.md](windows.md).

## What you are setting up

- **TaskMem** in `~\.taskmem\venv`. It has its own vault, `~\TaskMem Vault`, which is **separate**:
  it is never synced with the Linux machine.
- **`tm-route`**: Claude Code's `taskmem` tools (MCP server), its five session hooks and the
  `taskmem` skill all go through it. It sends them to the local vault (mode `local`, the default)
  or to the Linux machine's vault over SSH (mode `remote`).
- **TRAM Kit**, the Orca plugin. It shows the vault of the workspace in focus: this machine's vault
  for local workspaces, the Linux vault for workspaces that run on Linux.

## Rules

- **Ask the user before you**:
  - install software (Python, Git, `gh`);
  - sign in anywhere;
  - change their SSH keys or `authorized_keys`;
  - approve the Orca plugin.

  The user types their own passwords and sign-ins. Never type them for the user, never ask them to
  paste one into the chat, and never print tokens or private keys.
- **Approving the Orca plugin is the user's decision.** Show them the list of access Orca prints,
  and re-run with `--approve <fingerprint>` only after they say yes to that exact list. Never make
  up a fingerprint.
- **Never remove other hooks or MCP servers.** The installer keeps them; do not edit
  `~\.claude\settings.json` or `~\.claude.json` by hand.
- **On Linux, never write anything.** You may only run the read-only checks below over SSH.
- **Stop on a failed step.** Report the command, its full output and `~\.taskmem\route.log` (if it
  exists) to the user. Do not improvise workarounds that touch other parts of their setup.
- **Use PowerShell.** Run the commands below in PowerShell, not in Git Bash.

## Step 0: confirm the inputs with the user

Ask the user once, showing these defaults:

| Input | Default |
| --- | --- |
| Where to clone the repository | `$HOME\ai\taskmem` |
| Local vault folder | `$HOME\TaskMem Vault` |
| Default mode for Claude sessions started on Windows | `local` |
| Linux SSH host (only if they want the Linux vault available) | ask the user (`user@host`), or none |

## Step 1: check the machine

```powershell
$PSVersionTable.PSVersion.ToString()
py -3 --version            # needs Python 3.11 or newer
git --version
claude --version
ssh -V                     # Windows OpenSSH client; only needed for the Linux vault
if ($env:ORCA_CLI_COMMAND) { & $env:ORCA_CLI_COMMAND --version } else { orca --version }
```

- **Python is missing or older than 3.11:** ask the user to install it, either with
  `winget install Python.Python.3.12` or from python.org with the `py` launcher. Then open a new
  terminal.
- **`claude` is not on PATH:** carry on. In step 3 the installer then edits `~\.claude.json`
  directly, so **ask the user to close every Claude Code window** before step 3, and run steps 3 and
  4 from a plain PowerShell window instead.
- **The Orca CLI is missing:** you can do steps 1–5, then ask the user to run step 6 from a terminal
  inside Orca.

Below, `ORCA` means `$env:ORCA_CLI_COMMAND` when it is set, else `orca`.

## Step 2: get the code

The repository is private. Git must be signed in to GitHub. Try the clone; if it asks for
credentials, let the user sign in in the browser window Git Credential Manager opens, or ask them to
run `gh auth login` and then `gh auth setup-git`.

```powershell
git clone https://github.com/dev-6845284/taskmem.git "$HOME\ai\taskmem"
git -C "$HOME\ai\taskmem" log --oneline -1
```

If the folder already exists, update it instead:
`git -C "$HOME\ai\taskmem" pull --ff-only`.

## Step 3 (only for the Linux vault): SSH without a prompt

Skip this step if the user has no Linux SSH host.

```powershell
Test-Path "$HOME\.ssh\id_ed25519.pub"   # is there a key already?
```

1. **No key yet.** Ask the user's permission, then run `ssh-keygen -t ed25519`. The user chooses
   the passphrase.
2. **Copy the key to Linux.** The user types their Linux password once:

   ```powershell
   type "$HOME\.ssh\id_ed25519.pub" | ssh <user>@<linux-host> "cat >> ~/.ssh/authorized_keys"
   ```
3. **The key has a passphrase.** Ask the user to run these themselves; the service step may need an
   administrator PowerShell:

   ```powershell
   Get-Service ssh-agent | Set-Service -StartupType Automatic
   Start-Service ssh-agent
   ssh-add
   ```
4. **Test.** The first connection asks the user to accept the host key; after that it must not
   prompt:

   ```powershell
   ssh -o BatchMode=yes <user>@<linux-host> true; $LASTEXITCODE    # must print 0
   ssh -o BatchMode=yes <user>@<linux-host> "test -x /home/<user>/ai/taskmem/.venv/bin/tm && echo tm-ok"
   ```

## Step 4: install TaskMem and connect Claude Code

```powershell
cd "$HOME\ai\taskmem"
# with a Linux host:
powershell -ExecutionPolicy Bypass -File .\scripts\windows\setup.ps1 -SshHost <user>@<linux-host>
# without one:
powershell -ExecutionPolicy Bypass -File .\scripts\windows\setup.ps1
```

Add `-Mode remote` only if the user chose `remote` as the default, and add `-LocalVault "<folder>"`
if they chose another vault folder.

The output ends with a JSON report. In it:
- `settings_backup` is the backup of the old `settings.json` (or `null` if there was none);
- `claude_json_backup` says "not touched: registered with `claude mcp add --scope user`" when
  `claude` was on PATH.

Then make `tm-route` easy to call in this terminal:

```powershell
$tr = "$HOME\.taskmem\venv\Scripts\tm-route.exe"
```

## Step 5: verify TaskMem

Run each check and compare with the expected result.

| Check | Expected |
| --- | --- |
| `& $tr mode` | JSON with `"mode": "local"` (or the chosen default) and the config path |
| `& $tr tm version` | `{"taskmem": "0.1.0", "tmv": 1}` or newer |
| `claude mcp list` | a `taskmem` line marked connected |
| `Select-String -Path "$HOME\.claude\settings.json" -Pattern "taskmem.route hook" \| Measure-Object` | `Count` 5 |
| `Test-Path "$HOME\.claude\skills\taskmem\SKILL.md"` | `True` |

**A real session.** Start a short Claude Code session, then look for its session note in the local
vault:

```powershell
claude -p "Reply with the single word ok"
Get-ChildItem "$HOME\TaskMem Vault\TaskMem" -Recurse -Filter "ses-*.md" | Sort-Object LastWriteTime | Select-Object -Last 3 FullName, LastWriteTime
Get-Content "$HOME\.taskmem\route.log" -ErrorAction SilentlyContinue     # should be empty or missing
```

- **A new `ses-*.md` appears:** the hooks work. Look right away: a `claude -p` session ends at
  once, and the sweep deletes an ended session's note about 10 minutes later (by design). A missing
  note after that is not an error; `route.log` staying empty is what counts.
- **No new file:** report `route.log` and the hooks section of `~\.claude\settings.json`.

**With a Linux host:** test the Linux vault for one session only, without changing the default:

```powershell
$env:TASKMEM_ROUTE = "remote"
& $tr tm version
& $tr tm session list --live | Select-Object -First 20
Remove-Item Env:TASKMEM_ROUTE
```

Both must answer without a password prompt. `session list` shows the Linux vault's live sessions.

## Step 6: install TRAM Kit in Orca

```powershell
ORCA plugin install dev-6845284/tram-kit --json
```

1. **Exit code 3 (`approval_required`)** is expected. Show the user what `error.data` lists:
   - the access it asks for: own storage and settings, `workspace:read`, `agent:read`, and the
     `workspace.changed` and `agent.status.changed` events;
   - the publisher and the repository;
   - the command with `--approve <fingerprint>`.
2. **Only if the user says yes to that list,** run that exact command.
3. **Check it runs:**

   ```powershell
   ORCA plugin list --json        # find the row named "TRAM Kit"; note its pluginKey; status should be running or idle
   ORCA plugin shot <pluginKey> --panel tram --out "$HOME\tram-shot.png" --json
   ORCA plugin logs <pluginKey> --json
   ```

   Open `tram-shot.png` and look at it. The panel should show the tree and graph of the local vault,
   which is nearly empty at first: the realm of the folder the step 5 session ran in (`taskmem`,
   from the checkout) and its memory core. That session's agent node shows only for about 10
   minutes after the session ended (see step 5). The footer says "… notes in the graph · read …";
   a shot taken in the first seconds may still say "Reading the vault…": take it again.

   - "TaskMem not found": the panel's setup form is showing. Report it, together with the result of
     `Test-Path "$HOME\.taskmem\venv\Scripts\tm.exe"`.
   - `plugin_system_disabled`: ask the user to click "Turn on plugins" in Settings → Plugins.

The three vault buttons in the panel header choose what TRAM shows:
- **follow workspace** (default): the local vault for local workspaces, the Linux vault for remote
  ones;
- **this computer**;
- **SSH host**.

TRAM reads its paths from `~\.taskmem\route.json`, so no plugin settings are needed.

## Step 7: report to the user

Tell the user, briefly:

- **What was installed:** the TaskMem commit, the venv path and the vault path.
- **Default mode:** `local` or `remote`, and the Linux host if there is one.
- **Each check in steps 5 and 6:** passed or failed, with the output of any failure.
- **The backups made:** `settings_backup`, `claude_json_backup`.
- **How to switch:**
  - default for new sessions: `tm-route mode local` / `tm-route mode remote`;
  - one session only: `$env:TASKMEM_ROUTE = "remote"; claude`;
  - TRAM: the header's vault buttons.
- **A new Claude Code session is needed.** The `taskmem` tools and hooks load when a session starts,
  so the session you are in does not have them yet.

## Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| `py` not found | Python installed without the launcher: ask the user to reinstall it with "py launcher" ticked |
| `pip install` fails building a package | Python too new for a dependency wheel: install Python 3.12 and rerun `setup.ps1` (it reuses or recreates the venv) |
| `claude mcp list` shows taskmem failed | Run `& $tr mcp` by hand: it should wait silently for input (Ctrl+C to stop); an error there names the problem |
| a hook or `claude mcp list` fails with `cannot import name '__version__' from 'taskmem'` | Old hook lines without `-P`: Claude started in a folder that holds a `taskmem` folder (such as `~\ai`). Pull and rerun `setup.ps1` |
| hooks write nothing, `route.log` says `set local.vault` | `~\.taskmem\route.json` lacks the vault: rerun `setup.ps1` |
| remote mode: `Permission denied` or `Host key verification failed` | Step 3 is incomplete: the key or the known host is missing |
| remote mode: `E_LOCKED` | the Linux vault was busy for 5 s; retry |
| TRAM shows "TaskMem not found" | `~\.taskmem\venv\Scripts\tm.exe` missing (rerun `setup.ps1`) or the vault folder has no `TaskMem\` |

## Undo

- **Hooks:** restore the `settings.json.bak-*` file the report named.
- **MCP server:** `claude mcp remove --scope user taskmem`.
- **TaskMem itself:** delete `~\.taskmem`. The vault folder stays; it is the user's data, so ask
  before deleting it.
- **TRAM Kit:** `ORCA plugin uninstall <pluginKey>`.
