# Updating TaskMem and upgrading a vault

A TaskMem update can change the shape of the vault (the notes under `TaskMem/` and `Projects/`). `tm upgrade`
brings a vault to the shape the installed TaskMem writes. It is a dry run unless you add `--apply`, and
`--apply` always takes a verified backup first. Design and rules: [vault-upgrade-design.md](vault-upgrade-design.md).

## What the versions mean

| Name | Where you see it | Meaning |
|---|---|---|
| vault version | `tm upgrade`, `TaskMem/_meta/vault.md` | the shape of the whole vault (0 = dotpm era, 1 = native task store) |
| `taskmem.contract/1.2` | `tm version`, `validate` → `versions`, the MCP server's instructions | the MCP tools and `tm` commands; a minor bump only adds (1.2: `tm memory health`) |
| `tmv` | every note's frontmatter | the note format major (1) |
| `tram.graph/1.2` | `tm export graph` | what TRAM Kit reads (TRAM Kit reads majors 1 and 2; a minor only adds fields: 1.1 `host`, 1.2 memory `health`) |

`tm version` prints all of them: `{"taskmem": …, "tmv": 1, "contract": "taskmem.contract/1.2",
"vault_version": 1, "graph": "tram.graph/1.2"}`.

A vault without `TaskMem/_meta/vault.md` is inspected instead: task notes without the `tmv`/`kind`/`rev`
envelope mean version 0, otherwise 1. The first `tm upgrade --apply` writes the record.

## Update, step by step

### Linux

1. Update the code: `git -C ~/ai/taskmem pull` (the install is editable, so the venv follows the checkout).
2. Check the vault (dry run, writes nothing):

   ```sh
   TASKMEM_VAULT=<vault> scripts/update.sh     # = tm version + tm upgrade
   ```

   It prints the vault version (recorded and inferred), the version this TaskMem writes, every pending step
   with its number of changes and problems, and what happens to the record (`create`, `update`, `none`).
   Exit 0: current; 1: something pending or a problem; 7: the vault is newer than this TaskMem.
3. If a step is pending, read the report, then apply:

   ```sh
   TASKMEM_VAULT=<vault> tm upgrade --apply [--backup-dest <folder>]
   ```

   - Refused while a multi-note operation is pending (`tm doctor --roll-forward` first) and, for the dotpm step,
     while Obsidian with the dotpm plugin may be running for this vault.
   - Takes `tm backup create` first (archive with a manifest and sha256, trial restore). A failed backup stops
     everything. Backups go to `--backup-dest`, else `TASKMEM_BACKUP_DIR`, else `~/.local/share/taskmem/backups`.
   - Runs each step, checks it (task and memory note counts, unresolved links, `validate` errors, nothing left to
     do), and only then records it in `TaskMem/_meta/vault.md`. A step that fails its check is undone and not
     recorded; the error names the backup.
   - Running it again changes nothing.
4. Reconnect `taskmem` with `/mcp` in every running Claude Code session (the MCP server is long-lived and keeps
   the old code until then).
5. `tm validate` → 0 errors.

### Windows

Untested on Windows so far (written from the Linux behaviour; the commands are the same Python code).

1. Update the checkout (`git pull`) and run the setup again from PowerShell; it reinstalls TaskMem into
   `~\.taskmem\venv` and ends with a dry-run `tm upgrade` of the local vault:

   ```powershell
   .\scripts\windows\setup.ps1
   ```

2. To check or apply by hand:

   ```powershell
   $tm = "$HOME\.taskmem\venv\Scripts\tm.exe"
   & $tm --vault "$HOME\TaskMem Vault" upgrade            # dry run
   & $tm --vault "$HOME\TaskMem Vault" upgrade --apply    # backup, then the steps
   ```

   Backups default to `~\.local\share\taskmem\backups` under your user folder; set `TASKMEM_BACKUP_DIR` to
   choose another.
3. In `remote` mode the vault is the Linux one: upgrade it on Linux, not from Windows.
4. Restart Claude Code (or `/mcp` reconnect) so the TaskMem tools load the new code.

## Undo

```sh
tm upgrade --revert            # shows the last recorded step and the version it returns to
tm upgrade --revert --apply    # backup first, then undoes that step
```

One step per run. When the last step is undone, `vault.md` is removed, so a vault that started without a record
ends byte-identical to how it was. A step without an undo says so; then restore the backup taken before it:

```sh
tm backup list
tm backup restore <archive> --to <new folder>    # then swap the folders yourself
```

## When the vault is newer than TaskMem

If another machine or a newer install upgraded the vault, an older TaskMem refuses every write with
`E_CONTRACT_VERSION` (exit 7) and writes nothing; reading, `tm export graph` and backups keep working, and
`validate` reports the record. Update TaskMem, then reconnect `/mcp`. Never edit `vault.md` by hand to get past
it.

## What install and update scripts do

`scripts/update.sh` (Linux) and `scripts/windows/setup.ps1` only run the dry run. Nothing applies an upgrade
automatically; `tm upgrade --apply` is always your call.
