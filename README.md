# TaskMem

[![CI](https://github.com/dev-6845284/taskmem/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/dev-6845284/taskmem/actions/workflows/ci.yml)
[![Dependencies](https://github.com/dev-6845284/taskmem/actions/workflows/deps.yml/badge.svg?branch=main)](https://github.com/dev-6845284/taskmem/actions/workflows/deps.yml)
[![Version 0.1.0](https://img.shields.io/badge/version-0.1.0-blue)](pyproject.toml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-green)](LICENSE)

Tasks, sessions and memory for AI coding agents, stored as plain Markdown notes in one folder (the vault).
It ships an MCP server, a CLI (`tm`), session hooks for Claude Code, Codex and Antigravity, and an agent skill.
It is the core of [TRAM Kit](https://github.com/dev-6845284/tram-kit), an Orca plugin that shows the vault as a tree and a live graph.

**Self-hosted.** `taskmem-mcp` runs on your computer over stdio. No account, cloud, API key or telemetry.

![TRAM Kit in Orca: agents pulse on the tasks they work on; clicking a node opens its note.](https://github.com/dev-6845284/tram-kit/raw/readme-media/docs/media/hero.gif)

## Install

Needs Python 3.11 or newer.

```sh
git clone https://github.com/dev-6845284/taskmem.git
cd taskmem
python3 -m venv .venv && .venv/bin/pip install -e .     # or: uv venv && uv pip install -e .
export TASKMEM_VAULT="$HOME/TaskMem Vault"               # any folder
mkdir -p "$TASKMEM_VAULT/TaskMem" "$TASKMEM_VAULT/Projects"
.venv/bin/tm validate
```

This installs `tm` (CLI), `taskmem-mcp` (MCP server) and `tm-route` (Windows router, see [docs/windows.md](docs/windows.md)).

## Connect your AI client

`tm hooks install` adds TaskMem's session hooks and links the skills. It backs up each file first, keeps other hooks and servers, and is safe to re-run.
Add `--dry-run` to see the change first. `tm hooks remove --client <client>` undoes it.

**Claude Code**

```sh
claude mcp add --scope user taskmem --env TASKMEM_VAULT="$TASKMEM_VAULT" -- "$PWD/.venv/bin/taskmem-mcp"
.venv/bin/tm hooks install --client claude
.venv/bin/tm hooks install --tool-lease      # optional: keeps a task claim alive while long tools run
```

**OpenAI Codex**

```sh
codex mcp add taskmem --env TASKMEM_VAULT="$TASKMEM_VAULT" -- "$PWD/.venv/bin/taskmem-mcp"
.venv/bin/tm hooks install --client codex
```

Then run `/hooks` in Codex once to trust the new hooks. More: [docs/codex.md](docs/codex.md).

**Antigravity**

```sh
.venv/bin/tm hooks install --client antigravity   # MCP server, hooks and skill in ~/.gemini/config
```

Restart Antigravity afterwards.

**Check the setup**

```sh
.venv/bin/tm doctor --agents      # per client: "ready" or the steps left, with the exact commands
```

## Use

An agent with the skill loaded:

1. gets a session node from the hooks (`ses-…`, or `sub-…` for a sub-agent);
2. finds or creates a task, attaches to it (`session_attach`) and recalls memory (`memory_recall`);
3. records progress (`task_update`) and facts (`memory_add`), and finishes with `task_done`.

A claim on a task has a lease. It expires after 30 idle minutes, so a crashed agent does not block the task.

From a shell:

```sh
tm memory recall --realm <realm> "query"  # search memory
tm task brief <task-id>                   # what an agent needs to start a task
tm wave list                              # waves and their tasks
tm validate && tm doctor --fix            # check and repair the vault
tm backup run                             # dated backup
tm export graph                           # read-only JSON graph (TRAM Kit reads this)
tm import <file> --realm <realm>          # import memory from another system (docs/import.md)
```

| Variable | Meaning |
| --- | --- |
| `TASKMEM_VAULT` | the vault folder (or `--vault`) |
| `TASKMEM_REALM` | force the realm instead of deriving it from the working directory |
| `TASKMEM_HOST` | host name written on session nodes |
| `TASKMEM_BACKUP_DIR` | backup folder (default `~/.local/share/taskmem/backups`) |

Linux timers for nightly backup and upkeep: [`scripts/systemd/`](scripts/systemd/).

## Privacy

- TaskMem sends nothing over the network. The only exception is `tm-route` over SSH, if you set it up.
- Your AI client sends what it reads through TaskMem to its model provider, like any other file it reads.
- The vault holds task titles, facts and session metadata (host name, paths). Keep it out of public repositories.

## Docs

- [Codex details](docs/codex.md)
- [Several vaults and private vaults](docs/vaults.md)
- [Windows and a second machine](docs/windows.md), [Windows vault in Linux TRAM Kit](docs/wsl-vault.md)
- [Updating TaskMem and the vault](docs/upgrade.md)
- [Importing memory](docs/import.md)
- [Agent skill](skill/taskmem/SKILL.md)
- [Dependencies](docs/dependencies.md)
- [Contributing](CONTRIBUTING.md), [Security](SECURITY.md)

## Licence

[MIT](LICENSE).
