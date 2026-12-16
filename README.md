# TaskMem

[![CI](https://github.com/dev-6845284/taskmem/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/dev-6845284/taskmem/actions/workflows/ci.yml)
[![Dependencies](https://github.com/dev-6845284/taskmem/actions/workflows/deps.yml/badge.svg?branch=main)](https://github.com/dev-6845284/taskmem/actions/workflows/deps.yml)
[![Version 0.1.0](https://img.shields.io/badge/version-0.1.0-blue)](pyproject.toml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-green)](LICENSE)

Tasks, sessions and layered memory for AI coding agents, kept as plain Markdown notes in one vault
folder. TaskMem is the core of **TRAM Kit** (Tasks, Recall And Memory):

| Part | What it does | Where |
| --- | --- | --- |
| **MCP server** (`taskmem-mcp`, self-hosted) | Tools for projects, waves and tasks (`project_*`, `wave_*`, `task_*`), session nodes (`session_*`) and memory (`memory_*`, `branch_*`) | this repository |
| **CLI** (`tm`) | The same operations from a shell, plus validation, repairs, backups and read-only exports | this repository |
| **Hooks** | Claude Code / Codex / Antigravity hooks that open, heartbeat and close a session node per agent session | this repository (`tm hook`) |
| **Agent skill** | Instructions that teach an agent to use the tools well | [`skill/taskmem/SKILL.md`](skill/taskmem/SKILL.md) |
| **Orca plugin** | Tree, note view and live graph of the vault | the separate TRAM Kit repository |

**Everything is self-hosted.** The MCP server is not a hosted service: `taskmem-mcp` is a local
program that your AI client (Claude Code, Codex, Antigravity) starts on your own computer and talks
to over stdio. There is no TaskMem account, cloud, API key or telemetry, and the vault stays in a
folder you choose. Your AI client does send the tool results it reads (task titles, memory facts)
to its model provider as part of the conversation, the same as any file it reads.

The vault is an ordinary folder: tasks live under `Projects/<core>/<wave>/_tasks/`, everything else
(realms, memory trunks, branches, facts, summaries, sessions) under `TaskMem/<realm>/`. Every write
goes through a tool, which keeps ids, revisions, links and archive folders consistent; `tm validate`
checks the whole vault against the contract in `taskmem/schema/`.

## Screenshots

The TRAM Kit panel in Orca showing a TaskMem vault: agents pulse on the tasks they work on, a vault
change moves an agent to another task, and clicking a node opens its note. Made from TRAM Kit's
synthetic demo vault; more in the [TRAM Kit README](https://github.com/dev-6845284/tram-kit#readme).

![The TRAM panel in Orca's dark theme: two agents pulse on the tasks they work on; a vault change moves one agent to another task and a new task fades in; clicking the agent opens its note.](https://github.com/dev-6845284/tram-kit/raw/readme-media/docs/media/hero.gif)

## Install

Python 3.11 or newer.

```sh
git clone https://github.com/dev-6845284/taskmem.git
cd taskmem
python3 -m venv .venv && .venv/bin/pip install -e .     # or: uv venv && uv pip install -e .
export TASKMEM_VAULT="$HOME/TaskMem Vault"               # any folder; TaskMem/ and Projects/ go inside
mkdir -p "$TASKMEM_VAULT/TaskMem" "$TASKMEM_VAULT/Projects"
.venv/bin/tm validate
```

This installs three commands: `tm` (CLI), `taskmem-mcp` (MCP server over stdio) and `tm-route`
(Windows helper that routes a session to a local or a remote vault; see [docs/windows.md](docs/windows.md)).

### Connect Claude Code

```sh
claude mcp add --scope user taskmem --env TASKMEM_VAULT="$TASKMEM_VAULT" -- "$PWD/.venv/bin/taskmem-mcp"
.venv/bin/tm hooks install --client claude --dry-run   # shows the change to ~/.claude/settings.json
.venv/bin/tm hooks install --client claude             # backs it up, adds TaskMem's session hooks, links the skills
```

`tm hooks install --client claude` adds TaskMem's session hooks (SessionStart, SubagentStart, SubagentStop,
Stop, SessionEnd) to `~/.claude/settings.json` and links the `taskmem` skills into `~/.claude/skills`. It
backs the file up first, is safe to re-run, and touches only TaskMem's entries: Orca's and your own hooks stay,
an older TaskMem entry (another `tm` path or vault) is replaced in place, and a `tm-route` entry is left as it
is. `tm hooks remove --client claude` takes them out again. **Changed:** before, `tm hooks install` without
`--tool-lease` linked only the skills; `--no-hooks` keeps that behaviour (`--no-skill` skips the skills).
`tm hooks-config` prints the same block without writing anything, and `tm hooks-config --client antigravity`
prints the block for Antigravity (see [Connect Antigravity](#connect-antigravity)).

### Connect OpenAI Codex

```sh
codex mcp add taskmem --env TASKMEM_VAULT="$TASKMEM_VAULT" -- "$PWD/.venv/bin/taskmem-mcp"
.venv/bin/tm hooks install --client codex --dry-run   # shows the change to ~/.codex/hooks.json
.venv/bin/tm hooks install --client codex             # backs it up, adds only TaskMem's handlers, links the skills
```

Then trust the new hooks once with `/hooks` in Codex (it skips new or changed hooks until then). The skills
are symlinks to `skill/`, so `git pull` keeps them current (a copy is made where symlinks fail, and the session
start says when it is outdated; `--no-skill` skips them). Details,
event mapping and limits: [docs/codex.md](docs/codex.md). Windows:
[docs/windows.md](docs/windows.md) (an agent can follow [docs/windows-agent-setup.md](docs/windows-agent-setup.md)); to show a Windows vault in Linux TRAM Kit, see [docs/wsl-vault.md](docs/wsl-vault.md).

### Connect Antigravity

```sh
.venv/bin/tm hooks install --client antigravity --dry-run   # shows the changes to ~/.gemini/config/*.json
.venv/bin/tm hooks install --client antigravity             # backs each file up, adds only TaskMem's entries
```

This writes all three files Antigravity reads from `~/.gemini/config` (`%USERPROFILE%\.gemini\config` on
Windows): the `taskmem` MCP server in `mcp_config.json` (`taskmem-mcp` next to `tm`, `TASKMEM_VAULT`,
`disabled: false`), the `taskmem-session` hook group (SessionStart, Stop) in `hooks.json`, and an `entries` item
pointing at this checkout's `skill/` folder in `skills.json`. Each changed file is backed up first
(`.bak-YYYYmmdd-HHMMSS`); re-running changes nothing. Other MCP servers, Orca's hook group, other skills and key
order stay as they are; an older TaskMem entry (another `tm` path or vault, or `disabled: true`) is updated in
place, and a `tm-route` entry or a skills entry for another TaskMem checkout is left alone. `--no-mcp`,
`--no-hooks` and `--no-skill` leave one file out, `--config-dir DIR` points at another folder, `tm hooks status
--client antigravity` shows what is there, and `tm hooks remove --client antigravity` takes only TaskMem's
entries out again. Restart Antigravity afterwards. On Windows the MCP command is `taskmem-mcp.exe`; the hook
command keeps the same `TASKMEM_VAULT="…" tm hook …` form for now (not yet checked against Antigravity on Windows),
and routing through `tm-route` is not covered yet.

### Check your setup

```sh
.venv/bin/tm doctor --agents                       # per agent: "Codex — ready" or "Codex — 2 steps left" + fixes
.venv/bin/tm doctor --agents --fix-hint codex.hooks   # one fix as a full command with this machine's paths
```

`tm doctor --agents` is read-only. For every agent it finds on this machine (Claude Code, Codex, Antigravity:
the command is on PATH, its config folder exists, or the vault has seen its hooks or sessions) it checks the
`taskmem` MCP server, the session hooks (present, pointing at an existing `tm` and this vault), Codex hook
trust (recomputed from `config.toml`, no Codex process), the skill and the tool-lease hook, and prints the
exact command for each step left (for Antigravity that is `tm hooks install --client antigravity`; `--fix-hint
agy.mcp` also prints the by-hand edit). It reads config files only, never `claude mcp list`/`codex mcp list`.
`--json` gives the same as JSON; `--strict` exits 1 when steps are left. `tm export graph` carries the same
check, as statuses and fix ids only (no paths), in `producer.agents` for TRAM Kit's Setup section
(`--no-agents` leaves it out).

## Use

An agent with the skill loaded works like this:

1. Its session node (`ses-…`, or `sub-…` for a sub-agent) is created by the hooks.
2. It finds or creates the task, `session_attach`es to it and runs `memory_recall` before starting.
3. It records progress with `task_update`, durable facts with `memory_add`, and finishes with
   `task_done(summary)`.

A claim on a task has a lease (30 min idle, up to 2 h while a tool runs, renewed by the hooks); an expired
lease frees the task for any agent on any host. Only the holder's own sub-agents may share it (`shared=true`);
`force=true` takes it over and is logged. `tm task reserve <id> --ttl 10m` holds a task for an agent about to
start (it attaches with the printed ticket), `tm task release <id>` frees a stuck lock, and writes that pass
`node=` are refused once another agent has taken the claim over. The `PreToolUse` hook renews the lease while
tools run; add it with `tm hooks install --tool-lease` (`--dry-run` shows the diff first). It backs up
`~/.claude/settings.json`, adds only TaskMem's entry, is safe to re-run, and `tm hooks remove --tool-lease`
takes it out again (`--settings PATH` or `--project DIR` for another file). The hook writes to the vault only
when the lease has 90 minutes or less left, so most tool calls cost one read-only start-up (~90 ms).
The sweep ends a session node after 2 hours without a sign of life and deletes the note 10 minutes later; if
the chat goes on, its next tool call (or the Stop hook) brings the node back: an ended note turns live again,
a deleted one is created again with the same id. The task is not re-attached.

From a shell:

```sh
tm memory recall --realm <realm> "query" # search a realm's memory (and global)
tm task brief <task-id>                   # what an agent needs to start on a task (TRAM: Copy brief)
tm task reserve <task-id> --ttl 10m       # a one-time handoff ticket; tm task release <task-id> frees a lock
tm wave list                              # waves and their tasks
tm validate && tm doctor --fix            # check and repair the vault
tm backup run                             # dated memory backup (TASKMEM_BACKUP_DIR)
tm export graph                           # read-only JSON graph (TRAM Kit reads this)
tm memory health [--counts]               # facts with dead links, missing paths, superseded or closed targets
```

Optional Linux timers for nightly backup and upkeep are in [`scripts/systemd/`](scripts/systemd/).

| Variable | Meaning |
| --- | --- |
| `TASKMEM_VAULT` | the vault folder (or `--vault`) |
| `TASKMEM_REALM` | force the realm instead of deriving it from the working directory |
| `TASKMEM_HOST` | host name written on session nodes (default: this machine's) |
| `TASKMEM_BACKUP_DIR` | where `tm backup` writes (default `~/.local/share/taskmem/backups`) |

## Privacy

TaskMem has no network code apart from the optional SSH routing you set up yourself (`tm-route`);
it never sends vault content anywhere. The MCP server runs on your computer (see above); what your AI client
reads through it goes to that client's model provider like the rest of the conversation. Your vault holds your task titles, memory facts and session
metadata (host name, working directory, transcript path): keep it out of public repositories, and
use synthetic data for bug reports, tests and screenshots.

## Develop

```sh
pip install -e '.[dev]'      # or, with the versions pinned in uv.lock: uv sync --extra dev
python -P -m pytest -q
ruff check .
```

Code rules: module ≤ 400 lines, function ≤ 50 lines, cyclomatic complexity ≤ 12 (checked by
`tests/test_code_rules.py` and ruff). Tests use synthetic vaults only. See
[CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

Dependencies, licences and known advisories: [docs/dependencies.md](docs/dependencies.md) (generated by `scripts/deps_table.py`).

## License

[MIT](LICENSE). TaskMem is free to use.
