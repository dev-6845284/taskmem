# Several vaults

TaskMem can know more than one vault. The registry `~/.taskmem/vaults.json` names each vault, marks some as private, and says which folder uses which vault.

No registry means no change: TaskMem uses `--vault` or `TASKMEM_VAULT`, as before.

> This release adds the registry and `tm vault`. The MCP server, the other `tm` commands and the hooks still use `--vault` / `TASKMEM_VAULT`; they will use the registry in a later release.

## Set up

```sh
tm vault add main ~/vaults/main                  # the first vault becomes the default
tm vault add client ~/vaults/client --private    # only allowed folders may use it
tm vault bind ~/work/client client               # sessions in this folder (and its worktrees) use it
tm vault allow client orca-repo:<repo id>        # or allow an Orca repository by id
tm vault list
```

Already using `tm-route`? `tm vault import-route` registers its local vault as `main` and its SSH vault as `remote`.

## Commands

| Command | Does |
| --- | --- |
| `tm vault list [--cwd DIR]` | vaults, binds, allow entries, and whether each is allowed here |
| `tm vault add <name> <path> [--private] [--default]` | register a local vault (the folder must exist) |
| `tm vault add <name> <path> --ssh HOST [--tm P] [--mcp P]` | register a vault on another machine |
| `tm vault rm <name>` | drop it from the registry; the folder is not touched |
| `tm vault allow <name> <entry>` / `deny` | add or remove an allow entry |
| `tm vault bind <folder> <name>` / `bind <folder> --clear` | the vault a folder uses by default |
| `tm vault default <name>` | the vault used when no bind matches |
| `tm vault resolve [--cwd DIR] [--vault X]` | which vault this folder gets, by which rule, and whether it is allowed |
| `tm vault import-route` | register the vaults from `route.json` |

Every command takes `--json`. Writes are atomic and keep the previous file as `vaults.json.bak`. `tm vault` refuses to write when `TASKMEM_LAUNCHED_BY` is set (inside an agent's TaskMem server).

Binding a folder to a private vault also allows that folder.

## How a vault is picked

The context is the working folder and, in Orca terminals, the repository id from `ORCA_WORKSPACE_ID`. A folder in a git worktree also counts as the same place in its main repository.

First match wins:

1. `--vault <name or path>`;
2. `TASKMEM_VAULT_NAME` (a registry name);
3. the vault pinned for the session (hooks, later release);
4. the longest `bind` folder that holds the working folder;
5. `TASKMEM_VAULT` (a name or path), as a fallback;
6. `default`.

A bind beats `TASKMEM_VAULT`, so an MCP server set up with a fixed `TASKMEM_VAULT` still follows your binds. Without a registry, `TASKMEM_VAULT` is used as is.

A private vault is allowed only when an allow entry matches:

- a folder that holds the working folder (never when the working folder is `/` or your home folder);
- `bot:<folder>`, an Orca bot's home folder;
- `orca-repo:<id>`, the repository id in `ORCA_WORKSPACE_ID`.

A path that is not in the registry is allowed, unless the registry has `"strict": true`.

## `tm vault resolve --json`

```json
{
  "name": "client", "path": "/home/me/vaults/client", "private": true, "backend": "local", "remote": null,
  "registered": true, "rule": "bind", "source": "~/work/client",
  "allowed": true, "reason": "private; allowed by ~/work/client",
  "context": {"cwd": "...", "folder": "...", "repo_folder": "...", "worktree": true,
              "orca_repo": "...", "orca_workspace": "..."},
  "registry": {"path": "/home/me/.taskmem/vaults.json", "exists": true, "error": null}
}
```

- `rule`: `explicit` (`--vault`), `env-name`, `pin`, `bind`, `env` (`TASKMEM_VAULT`), `default` or `none`.
- `remote`: `{host, tm, mcp}` for an SSH vault.
- It exits 0 whenever it answers; read `allowed`.

## The file

```json
{
  "version": 1,
  "default": "main",
  "strict": false,
  "vaults": {
    "main":   {"path": "~/vaults/main"},
    "client": {"path": "~/vaults/client", "private": true, "allow": ["~/work/client", "orca-repo:3f2a"]},
    "far":    {"backend": "ssh", "host": "me@pc", "path": "~/vaults/main", "tm": "~/taskmem/.venv/bin/tm"}
  },
  "bind": {"~/work/client": "client"}
}
```

`TASKMEM_ROUTE_HOME` moves the folder (it also holds `route.json`). A broken file is reported with each problem; `TASKMEM_VAULT` still works then.

## What it protects

This is routing, not a lock. It keeps agents on the right vault through TaskMem. It does not stop a process of your user from reading a vault folder directly or editing `vaults.json`.
