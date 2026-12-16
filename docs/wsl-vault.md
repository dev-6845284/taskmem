# Read a Windows vault from Linux TRAM Kit (SSH into WSL)

[windows.md](windows.md) covers the other direction: Claude Code on Windows using the Linux vault.
This page is for a Windows machine that keeps its **own local vault** (`local` mode) and a Linux
machine whose TRAM Kit panel should show that vault. The vault stays on Windows; an SSH server
inside WSL runs a WSL copy of `tm` that reads it through `/mnt/c`. TRAM Kit needs no change.

Placeholders: `<windows-ip>` (the Windows machine's LAN address), `<linux-ip>` (the Linux
machine's), `<user>` (your user name in WSL), `<winuser>` (your Windows user folder),
`<vault>` (the vault folder name, by default `TaskMem Vault`), `<distro>` (the WSL distribution).

## Why WSL

TRAM Kit's SSH reader runs `ssh … <host> sh -s` and sends a POSIX shell script (`find`, `realpath`,
`head`, `TASKMEM_VAULT=… tm export graph`). Its settings accept only a POSIX vault path (`/…` or
`~/…`) and a TaskMem command named `tm` or `taskmem`. Windows' own OpenSSH server starts `cmd` or
PowerShell, its paths are `C:\…` and the command is `tm.exe`, so a plain Windows SSH host cannot
work. Inside WSL all three hold.

A separate SSH server inside WSL, on its own port, is used instead of switching Windows OpenSSH's
default shell to `bash`: that would change every SSH login to Windows (and anything else that
connects to it, such as an Orca remote connection). **Windows' own sshd is left alone.**

## Windows and WSL side

Ask the machine's owner before each admin step (installing packages, `.wslconfig`, firewall rules,
restarting WSL).

1. **TaskMem in WSL**, at the same commit as the Windows checkout, with its own venv (a Windows
   venv cannot run in WSL):

   ```sh
   git clone https://github.com/dev-6845284/taskmem ~/ai/taskmem
   cd ~/ai/taskmem && git checkout <commit of the Windows checkout>
   python3 -m venv .venv && .venv/bin/pip install -e .
   TASKMEM_VAULT="/mnt/c/Users/<winuser>/<vault>" .venv/bin/tm validate
   ```

   Compare `~/ai/taskmem/.venv/bin/tm version` with `tm version` on Windows: the TaskMem version,
   contract and graph versions must match.

2. **systemd** in WSL, so sshd starts with the distribution: `/etc/wsl.conf`

   ```ini
   [boot]
   systemd=true
   ```

   then `wsl --shutdown` from PowerShell and open WSL again.

3. **openssh-server on port 2222, key only.** `sudo apt install openssh-server`, then
   `/etc/ssh/sshd_config.d/taskmem-wsl.conf`:

   ```text
   Port 2222
   PubkeyAuthentication yes
   PasswordAuthentication no
   KbdInteractiveAuthentication no
   PermitRootLogin no
   AllowUsers <user>
   ```

   Put the Linux machine's **public** key in `~/.ssh/authorized_keys` (mode 600, `~/.ssh` 700),
   then `sudo systemctl daemon-reload && sudo systemctl enable --now ssh` (on distributions that
   start sshd from `ssh.socket`, also `sudo systemctl restart ssh.socket`). Check with
   `ss -tlnp | grep 2222`, and note the host key fingerprint for the Linux side:
   `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.

4. **Reach WSL from the LAN.** Preferred: mirrored networking, so WSL listens on the Windows
   machine's own address. In `%USERPROFILE%\.wslconfig`:

   ```ini
   [wsl2]
   networkingMode=mirrored
   ```

   then `wsl --shutdown`. Fallback when mirrored mode is not available (older Windows 11 or
   Windows 10): a port proxy to the WSL address, from an admin PowerShell. The WSL address can
   change after `wsl --shutdown` or a reboot, so the proxy must be updated then:

   ```powershell
   $wslIp = (wsl hostname -I).Trim().Split(' ')[0]
   netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=2222 connectaddress=$wslIp connectport=2222
   ```

5. **Windows Firewall:** one inbound rule for TCP 2222, limited to the Linux machine (or the LAN),
   from an admin PowerShell:

   ```powershell
   New-NetFirewallRule -DisplayName "WSL sshd 2222" -Direction Inbound -Protocol TCP -LocalPort 2222 `
     -RemoteAddress <linux-ip> -Profile Private -Action Allow      # or -RemoteAddress LocalSubnet
   ```

   In mirrored mode the Hyper-V firewall also filters traffic into WSL. If the port is still
   blocked, allow it there too:

   ```powershell
   New-NetFirewallHyperVRule -Name "WSL-sshd-2222" -DisplayName "WSL sshd 2222" -Direction Inbound `
     -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 2222 -RemoteAddresses <linux-ip>
   ```

## Linux side

1. **An SSH alias** in `~/.ssh/config` (TRAM's SSH host setting takes a host or alias, not a port):

   ```text
   Host win-wsl
       HostName <windows-ip>
       Port 2222
       User <user>
       IdentityFile ~/.ssh/id_ed25519
       IdentitiesOnly yes
   ```

2. **The host key, checked.** TRAM connects with `StrictHostKeyChecking=yes`, so the key must be
   in `known_hosts` first. Scan it, compare the fingerprint with the one noted in WSL (step 3
   above), and only then add it:

   ```sh
   ssh-keyscan -p 2222 -t ed25519 <windows-ip> > /tmp/win-wsl.key
   ssh-keygen -lf /tmp/win-wsl.key          # must equal the fingerprint shown in WSL
   cat /tmp/win-wsl.key >> ~/.ssh/known_hosts
   ```

   The entry is stored as `[<windows-ip>]:2222`, separate from any key for Windows' own sshd on
   port 22.

3. **Check without a prompt:**

   ```sh
   ssh -o BatchMode=yes win-wsl '~/ai/taskmem/.venv/bin/tm version'
   ```

   It must print the same versions as `tm version` on Windows. (A bare `tm` works only if it is on
   the PATH of a non-interactive shell in WSL; the full path always does.)

4. **TRAM Kit settings** (Settings → Plugins → TRAM Kit, or the panel's setup form):

   | Setting | Value |
   | --- | --- |
   | SSH host | `win-wsl` |
   | TaskMem command (SSH host) | `~/ai/taskmem/.venv/bin/tm` |
   | Vault folder (SSH host) | `/mnt/c/Users/<winuser>/<vault>` |

   The header's SSH host button then shows the Windows vault, and the this-computer (monitor)
   button shows the local Linux vault. To check, compare task and fact counts with `tm` on
   Windows, then let a Windows agent write something and refresh the panel.

## Limits

- **Slower reads.** Every read goes through `/mnt/c` (the 9P file share between WSL and Windows),
  so exports and change checks take longer than on a Linux disk, more so in a large vault.
- **Keep the two `tm` copies in step.** Whenever the Windows checkout changes, update the WSL one
  to the same commit (`git pull` in both, then `pip install -e .` in WSL if dependencies changed)
  and compare `tm version`. A WSL `tm` older than the vault refuses it or misreads it.
- **One SSH host at a time.** TRAM Kit has one SSH host setting. Pointing it at `win-wsl`
  replaces any other remote vault (for example a Linux host set through tm-route).
- **Read only.** The WSL `tm` only reads the vault (`tm export graph`, `tm task brief`, notes).
  Agents on Windows keep writing with `tm.exe` and `taskmem-mcp.exe`; do not run write commands
  from WSL against the same vault.
- **WSL must be running.** If port 2222 refuses connections after a reboot or a long idle time,
  start WSL on the Windows machine (open a WSL terminal); systemd then starts sshd again.

## Undo

Linux: clear the three SSH settings in TRAM Kit, remove the `win-wsl` block from `~/.ssh/config`
and its `[<windows-ip>]:2222` line from `known_hosts`. Windows: remove the firewall rule(s)
(`Remove-NetFirewallRule -DisplayName "WSL sshd 2222"`, `Remove-NetFirewallHyperVRule -Name
"WSL-sshd-2222"`), any port proxy (`netsh interface portproxy delete v4tov4 listenaddress=0.0.0.0
listenport=2222`), `networkingMode` from `.wslconfig`, and in WSL
`sudo systemctl disable --now ssh` and the `taskmem-wsl.conf` drop-in.
