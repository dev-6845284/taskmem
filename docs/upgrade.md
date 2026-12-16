# Updating TaskMem and upgrading a vault

An update can change the shape of the vault. `tm upgrade` brings the vault to the shape the installed TaskMem writes.

- It is a dry run unless you add `--apply`.
- `--apply` always takes a verified backup first.
- Nothing runs `--apply` for you, not even the update scripts.

## Versions

`tm version` prints them all, for example:

```json
{"taskmem": "0.1.0", "tmv": 1, "contract": "taskmem.contract/1.4", "vault_version": 1, "graph": "tram.graph/1.4"}
```

| Name | Meaning |
|---|---|
| `vault_version` | shape of the whole vault, recorded in `TaskMem/_meta/vault.md` |
| `contract` | MCP tools and `tm` commands; a minor bump only adds |
| `tmv` | note format, in every note's frontmatter |
| `graph` | the `tm export graph` format that TRAM Kit reads; a minor bump only adds fields |

## Update on Linux

1. `git pull` in the checkout. The install is editable, so the venv follows it.
2. Check the vault (writes nothing):

   ```sh
   TASKMEM_VAULT=<vault> scripts/update.sh     # tm version + tm upgrade dry run
   ```

   Exit code 0: current. 1: a step is pending or there is a problem. 7: the vault is newer than this TaskMem.
3. If a step is pending, read the report, then apply:

   ```sh
   TASKMEM_VAULT=<vault> tm upgrade --apply [--backup-dest <folder>]
   ```

   - Refused while a multi-note operation is unfinished (run `tm doctor --roll-forward` first).
   - A failed backup stops everything.
   - Each step is checked after it runs. A step that fails its check is undone and not recorded.
   - Running it again changes nothing.
4. Reconnect `taskmem` in each running AI client (`/mcp` in Claude Code). The MCP server keeps the old code until then.
5. `tm validate` should report 0 errors.

## Update on Windows

Not yet tested on Windows; the commands are the same Python code as on Linux.

1. `git pull`, then run `.\scripts\windows\setup.ps1` again. It reinstalls TaskMem and ends with a dry-run `tm upgrade`.
2. To apply:

   ```powershell
   $tm = "$HOME\.taskmem\venv\Scripts\tm.exe"
   & $tm --vault "$HOME\TaskMem Vault" upgrade --apply
   ```

3. In `remote` mode the vault is on Linux: upgrade it there.
4. Restart the AI client so it loads the new code.

## Undo

```sh
tm upgrade --revert            # shows the last step and the version it returns to
tm upgrade --revert --apply    # backup, then undo that step
```

One step per run. If a step has no undo, restore the backup taken before it:

```sh
tm backup list
tm backup restore <archive> --to <new folder>    # then swap the folders yourself
```

## When the vault is newer than TaskMem

An older TaskMem refuses every write with `E_CONTRACT_VERSION` (exit 7). Reading, `tm export graph` and backups still work.
Update TaskMem and reconnect the MCP server. Do not edit `vault.md` by hand.
