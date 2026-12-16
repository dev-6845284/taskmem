# Show a Windows vault in Linux TRAM Kit (SSH into WSL)

Use this when a Windows machine keeps its own vault (`local` mode) and TRAM Kit on a Linux machine should show it.
The vault stays on Windows. An SSH server inside WSL runs a WSL copy of `tm` that reads it through `/mnt/c`.

Why WSL: TRAM Kit's SSH reader needs a POSIX shell, a POSIX vault path and a command named `tm`.
Windows' own OpenSSH server gives none of these. A separate sshd in WSL on port 2222 leaves Windows' sshd alone.

Placeholders: `<windows-ip>`, `<linux-ip>`, `<user>` (WSL user), `<winuser>` (Windows user folder), `<vault>` (default `TaskMem Vault`).

## Windows and WSL

1. **TaskMem in WSL**, at the same commit as the Windows checkout, with its own venv:

   ```sh
   git clone https://github.com/dev-6845284/taskmem ~/ai/taskmem
   cd ~/ai/taskmem && git checkout <commit of the Windows checkout>
   python3 -m venv .venv && .venv/bin/pip install -e .
   TASKMEM_VAULT="/mnt/c/Users/<winuser>/<vault>" .venv/bin/tm validate
   ```

   `tm version` must match the Windows one.

2. **systemd** in WSL. In `/etc/wsl.conf`:

   ```ini
   [boot]
   systemd=true
   ```

   Then `wsl --shutdown` in PowerShell and open WSL again.

3. **openssh-server on port 2222, key only.** `sudo apt install openssh-server`, then `/etc/ssh/sshd_config.d/taskmem-wsl.conf`:

   ```text
   Port 2222
   PubkeyAuthentication yes
   PasswordAuthentication no
   KbdInteractiveAuthentication no
   PermitRootLogin no
   AllowUsers <user>
   ```

   - Add the Linux machine's public key to `~/.ssh/authorized_keys` (mode 600, `~/.ssh` 700).
   - `sudo systemctl daemon-reload && sudo systemctl enable --now ssh` (where sshd starts from `ssh.socket`, also `sudo systemctl restart ssh.socket`).
   - Check: `ss -tlnp | grep 2222`.
   - Note the host key fingerprint: `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.

4. **Reach WSL from the LAN.** Preferred: mirrored networking. In `%USERPROFILE%\.wslconfig`:

   ```ini
   [wsl2]
   networkingMode=mirrored
   ```

   Then `wsl --shutdown`. Without mirrored mode, add a port proxy from an admin PowerShell (redo it when the WSL address changes):

   ```powershell
   $wslIp = (wsl hostname -I).Trim().Split(' ')[0]
   netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=2222 connectaddress=$wslIp connectport=2222
   ```

5. **Firewall:** allow TCP 2222 from the Linux machine only (admin PowerShell):

   ```powershell
   New-NetFirewallRule -DisplayName "WSL sshd 2222" -Direction Inbound -Protocol TCP -LocalPort 2222 `
     -RemoteAddress <linux-ip> -Profile Private -Action Allow
   ```

   In mirrored mode the Hyper-V firewall may block it too:

   ```powershell
   New-NetFirewallHyperVRule -Name "WSL-sshd-2222" -DisplayName "WSL sshd 2222" -Direction Inbound `
     -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 2222 -RemoteAddresses <linux-ip>
   ```

## Linux

1. **SSH alias** in `~/.ssh/config` (TRAM takes a host or alias, not a port):

   ```text
   Host win-wsl
       HostName <windows-ip>
       Port 2222
       User <user>
       IdentityFile ~/.ssh/id_ed25519
       IdentitiesOnly yes
   ```

2. **Host key.** TRAM uses `StrictHostKeyChecking=yes`. Compare the fingerprint with the one from WSL before adding it:

   ```sh
   ssh-keyscan -p 2222 -t ed25519 <windows-ip> > /tmp/win-wsl.key
   ssh-keygen -lf /tmp/win-wsl.key          # must equal the WSL fingerprint
   cat /tmp/win-wsl.key >> ~/.ssh/known_hosts
   ```

3. **Check:** `ssh -o BatchMode=yes win-wsl '~/ai/taskmem/.venv/bin/tm version'` prints the same versions as on Windows.

4. **TRAM Kit settings** (Settings → Plugins → TRAM Kit):

   | Setting | Value |
   | --- | --- |
   | SSH host | `win-wsl` |
   | TaskMem command (SSH host) | `~/ai/taskmem/.venv/bin/tm` |
   | Vault folder (SSH host) | `/mnt/c/Users/<winuser>/<vault>` |

## Limits

- Reads through `/mnt/c` are slower than on a Linux disk.
- Keep both `tm` copies at the same commit. An older WSL `tm` refuses or misreads a newer vault.
- TRAM Kit has one SSH host setting; this replaces any other remote vault.
- Read only: do not run write commands from WSL against the vault.
- WSL must be running. After a reboot, open a WSL terminal on Windows.

## Undo

- Linux: clear the three TRAM Kit settings; remove `win-wsl` from `~/.ssh/config` and `[<windows-ip>]:2222` from `known_hosts`.
- Windows: `Remove-NetFirewallRule -DisplayName "WSL sshd 2222"`, `Remove-NetFirewallHyperVRule -Name "WSL-sshd-2222"`, `netsh interface portproxy delete v4tov4 listenaddress=0.0.0.0 listenport=2222`, and remove `networkingMode` from `.wslconfig`.
- WSL: `sudo systemctl disable --now ssh` and delete `taskmem-wsl.conf`.
