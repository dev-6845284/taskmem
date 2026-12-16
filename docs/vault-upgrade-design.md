# Vault upgrade design (VAULT MIGRATION)

Status: draft for review, written 2026-12-12 night (lane C). Every open point carries a default marked
**DEFAULT**; overturn any of them in review. Nothing here has touched the live vault; shapes were taken from the
code and a read-only look at the live vault's frontmatter counts.

Goal: before TaskMem and TRAM Kit go public, a vault must survive tool updates. Three promises:

1. **Durable updates** - an update that changes the vault shape runs through one command (`tm upgrade`), dry run
   first, a verified backup before any write, idempotent, verifiable and revertible.
2. **Updates that don't break memory** - a newer tool reads and writes the previous vault version without
   upgrading first (a compatibility window), and an older tool never writes into a newer vault.
3. **Contract updates** - the MCP tools, the CLI and the `tram.graph` export carry explicit versions, with a rule
   for what counts as a compatible change and what the other side does with an unknown version.

## 1. Inventory: every vault shape so far

### 1.1 Where notes live

| Folder | Notes | Owner |
|---|---|---|
| `TaskMem/<realm>/…` | tm notes, each with `tmv`, `id`, `kind`, `state`, `rev` | Store (`core/store.py`) |
| `TaskMem/_meta/` | `realms.md` (realm map), `task-settings.md` (statuses/priorities), runbooks (`migration.md`, `b9-plan.md`, `b10-plan.md`, `sync.md`) | no `tmv`/`kind`: the loader treats them as "other" notes |
| `TaskMem/Design.md` | design note | other note |
| `TaskMem/.tm/` | state, not notes: `lock`, `journal.json`, `changes.jsonl`, `taskindex.json` (cache, own `v`), `upkeep.json(l)`, `last_*`, `nightly/`, `hook.log` | Store / hooks |
| `Projects/<core>/<wave>/_tasks/…` | task-family notes (project, wave, task): every dotpm key plus the envelope `tmv`, `kind`, `rev` | TaskStore (`core/taskstore.py`) |
| `.obsidian/plugins/project-manager/data.json` | legacy dotpm settings (statuses source before `task-settings.md`) | read-only |

### 1.2 Note kinds and their schema

All schemas are `taskmem/schema/v1/*.schema.json` (draft 2020-12). `common.schema.json` requires `tmv`, `id`,
`kind`, … on tm notes.

| Kind | Schema | Where | Since |
|---|---|---|---|
| realm | `realm.schema.json` | `TaskMem/<realm>/realm-*.md` | B0 |
| core | `core.schema.json` | `TaskMem/<realm>/Memory/core-*.md` | B0 |
| trunk | `trunk.schema.json` (+`keywords_lt`, `tags`, `task_cores` since B19-B21) | memory tree | B0 |
| branch | `branch.schema.json` | memory tree | B0 |
| fact | `fact.schema.json` | memory tree | B0 |
| summary | `summary.schema.json` | memory tree | B3 |
| tsummary | `tsummary.schema.json` | wave summaries | B3 |
| session | `session.schema.json` (+`ai`, `client` since B16) | `TaskMem/<realm>/Sessions/` | B0 |
| sub | `sub.schema.json` (+`ai`, `client`, `agent_*`) | Sessions | B0 |
| project | `project.schema.json` + `taskcommon` | `Projects/` | task store B1 (2026-12-11) |
| wave | `wave.schema.json` + `taskcommon` | `Projects/` | task store B1 |
| task | `task.schema.json` + `taskcommon` | `Projects/…/_tasks/` | task store B1 |

Graph export schema: `taskmem/schema/graph/v1/graph.schema.json` (`tram.graph/1` and its minors; TaskMem writes
`tram.graph/1.4`, see §4.3; 1.3 added task claims, 1.4 `producer.os` and `producer.agents`).

Every schema change since B0 added **optional** fields only (git log of `taskmem/schema/v1`), so every tm note
ever written is still valid v1. `tmv` has always been `1` (live vault: 1130 notes with `tmv: 1`, none other).

### 1.3 Vault shapes (versions)

| Vault version | Shape | How to recognise it |
|---|---|---|
| **0** | dotpm era: tm notes `tmv: 1`; `Projects/` notes are plain dotpm notes (`pm-project`/`pm-task`, `status`), no envelope; statuses in dotpm's `data.json`; no `task-settings.md` | any task-family note (`kind_of(meta)` is not None) without all three envelope keys |
| **1** | native task store (cutover 2026-12-11): every task-family note carries `tmv: 1`, `kind`, `rev`; `TaskMem/_meta/task-settings.md` exists | every task-family note has the envelope (or there are none) and no note has `tmv > 1` |
| (pre-0) | dotpm only, no `TaskMem/` | treated as 0; `TaskMem/` is created by the first tm write |

The live vault is version 1 (665 tasks, 57 waves, 10 projects all enveloped).

### 1.4 Existing migration paths and where they go

| Path | What it does | Writes? | In the new design |
|---|---|---|---|
| `core/ops/migrate_dotpm.py` (`tm migrate dotpm`) | 0 → 1: inserts `tmv`/`kind`/`rev` into each task-family note, writes `task-settings.md`; `plan`/`apply`/`revert`, re-checks each note under the lock (E_CONFLICT) | `--apply`, `--revert` | wrapped as registry step **m001 `dotpm-envelope`** (0 → 1); the command stays as an alias |
| `core/ops/migrate_guard.py` | refuses while the journal is pending or dotpm/Obsidian may be running for this vault | - | m001's pre-check; the journal check becomes the runner's common pre-check |
| `core/ops/migrate_verify.py` | counts per kind/status, wikilinks before/after, API parity, validate | - | the runner's generic verifier (counts, links, validate) for every step; parity stays m001-only |
| `core/ops/migrate.py` (`tm migrate w00`) | read-only W00 legacy plan (P1 → P2 task regrouping) | never | not a shape migration; stays a planning tool outside the registry |
| `core/ops/memory_import.py` (`tm memory import`) | imports Claude auto-memory as facts | yes | content import, not a shape migration; outside the registry |
| `core/ops/backup.py` (`tm backup create`) | verified snapshot (manifest, sha256, trial restore) | archive only | the runner's mandatory pre-write backup |
| `CONTRACT_MAJOR` (`core/__init__.py`), `schema.check`, `Store.read/_check` | refuse notes with `tmv > 1` (E_CONTRACT_VERSION) | - | stays as the per-note guard; joined by the vault-level guard (§3) |
| `graph_export.CONTRACT = "tram.graph/1"`, TRAM Kit `src/contract.ts` | exact string match on the reader side | - | versioned with majors and a reader window (§4.3) |

## 2. The vault version record

`TaskMem/_meta/vault.md`, frontmatter only plus a short "written by tm upgrade, do not edit" body:

```yaml
vault_version: 1
applied:
  - {id: m001-dotpm-envelope, from: 0, to: 1, date: 2026-12-13T08:00:00Z, tool: 0.1.0}
```

- No `tmv`/`kind`, so `vault.load()` keeps treating it as an "other" note (validate does not schema-check it).
  It is written with `Store.atomic_write` under the store lock, like `task-settings.md`.
- It is inside `TaskMem/`, so `tm backup` saves it and sync carries it.
- **`vault_version` is separate from per-note `tmv`.** `vault_version` counts shape migrations of the whole vault;
  `tmv` is the note contract major. A migration may bump both (when a note's meaning changes, it must bump that
  note's `tmv`, see §3.3).
- **Absent record** = version inferred by inspection (§1.3). Inference walks the vault, so only `tm upgrade`,
  `tm version` and `validate` infer; the write guard never does (§3.1).
- A recorded shape is authoritative over inference; `tm upgrade` reports a mismatch (recorded 1 but un-enveloped
  notes found) as a problem instead of guessing.

## 3. Compatibility window and the write guard

The tool knows `VAULT_VERSION = N` (today 1) and the registry of steps up to N.

| Vault | Reads | Writes | Message |
|---|---|---|---|
| `< N-1` | yes (best effort) | yes, but every command warns | `W_VAULT_OLD`: run `tm upgrade` |
| `N-1` | yes | yes | `W_VAULT_OLD` in `validate` (from the record only; an absent record gives no warning) and the `tm upgrade` dry run |
| `N` | yes | yes | - |
| `> N` | yes, per-note `tmv` check still applies | **refused: E_CONTRACT_VERSION, nothing written** | "vault version V is newer than this tool (N): update TaskMem" |

### 3.1 Where the guard sits

Every write in TaskMem takes `Store.lock()` (Store.write/write_to/delete/move, `journal.run`, TaskStore writes
through `taskwrite.locked`, the migrations). The guard runs inside `Store.lock()` right after the lock is
obtained: it reads `TaskMem/_meta/vault.md` (one small file, cached by mtime) and raises E_CONTRACT_VERSION when
`vault_version > VAULT_VERSION`. Because it is in the lock, no write path can skip it, and a long-lived MCP server
that is older than a just-upgraded vault refuses at its next write (the message says to reconnect `/mcp`).
Reads are not refused: they take no lock, or (backups, `memory_get` in a newer vault, which then skips its
`last_used` bump) take it with `guard=False`. The rebuildable task index cache `.tm/taskindex.json` may still be
written by a read.

### 3.2 Rule for every future migration

A step N-1 → N must keep the N-1 shape readable **and writable** by tool N (tool N's code handles both shapes),
so installing a new tool never blocks work before `tm upgrade` runs. Breaking changes are therefore done in two
releases: release K learns the new shape and writes the old one (or both); release K+1 ships the migration.

### 3.3 Tools older than the framework

The live tool today does not read `vault.md`. Such tools are stopped only by the per-note check (`tmv > 1` →
E_CONTRACT_VERSION on read and write). So a migration that changes what an existing field *means* (not only adds
one) must also bump `tmv` on the notes it changes, which makes every older tool refuse them.

## 4. Contract versions

### 4.1 MCP tools and CLI: `taskmem.contract/<major>.<minor>`

- `1.0` = the frozen a2ac898 set (`tests/data/contract_a2ac898.json`: 53 tools with their argument schemas, 67
  CLI paths).
- `1.1` (2026-12-12): 1.0 + CLI paths `migrate dotpm`, `export`, `export graph`, `upgrade`.
- `1.2` = current (MEMORY HEALTH, 2026-12-13): 1.1 + CLI path `memory health`; the MCP tools are unchanged.
  Vault version stays 1: the contract minor and the vault shape are independent, so a 1.2 tool reads and writes
  a version 1 vault, and E_CONTRACT_VERSION still depends only on `vault_version` and note `tmv`.
- **Minor** = additive: a new tool, a new optional argument, a new CLI path, a new result key.
  **Major** = a removed or renamed tool or path, a new required argument, a changed argument type or meaning.
- One snapshot per minor: `tests/data/contract_1.<n>.json` (tools + CLI). A test checks that the current file
  matches the code and that the current contract is an additive successor of the previous snapshot and of the
  frozen a2ac898 set (both stay as released). Regenerate only the current file
  (`python -m taskmem.contract > tests/data/contract_1.2.json`); a release that adds a tool, argument or CLI path
  bumps the minor and adds a new file instead of rewriting the old one.
- **Reported by:** `tm version` (`{"taskmem", "tmv", "contract", "vault_version", "graph"}`, the old keys kept);
  the MCP server's instructions text and the `versions` key of the `validate` result (no new MCP tool, so the
  frozen tool list is unchanged); the `producer` block of the graph export (§4.3); the `data` of every
  E_CONTRACT_VERSION error.

### 4.2 E_CONTRACT_VERSION rules

| Situation | Who raises | Effect |
|---|---|---|
| a note has `tmv` > `CONTRACT_MAJOR` | Store.read/_check, schema.check (existing) | that note is refused; validate reports it |
| `vault.md` `vault_version` > `VAULT_VERSION` | Store.lock (new) | every write refused before anything is written; reads go on |
| `tm upgrade` on a vault newer than the tool | upgrade runner | refuses, exit 7 |
| TRAM Kit reads a `tram.graph` major it does not know | TRAM Kit `checkDoc` | clear message naming both versions and which side to update |

Exit code stays 7. Error data carries `{"vault_version", "tool_vault_version", "contract", "taskmem"}`.

### 4.3 `tram.graph`

- Contract string `tram.graph/<major>` or `tram.graph/<major>.<minor>`. The reader parses the major and ignores
  the minor; unknown fields are ignored (this is already true of the TypeScript reader).
- **TaskMem export** stays on major 1. A minor (`tram.graph/1.<n>`) only adds optional fields; a /1 reader
  that parses the major and ignores unknown fields reads every 1.x document (TRAM Kit does from 0.6.5).
  - /1 added an optional `producer` block `{taskmem, contract, vault_version}`.
  - **/1.1** adds `host`: on session and sub nodes, the machine the agent runs on (the note's
    `host`); in `producer`, the host name of the machine the vault is read on (`socket.gethostname()`, not
    `TASKMEM_HOST`, which tm-route sets to the agent's machine). The schema accepts `tram.graph/1` and any
    `tram.graph/1.<n>`.
  - **/1.2** (current, MEMORY HEALTH) adds `health` on active fact nodes (what `tm memory health` found) and
    `stats.health`; `tm export graph --no-health` leaves both out.
- **`tram.graph/2` (reserved, DEFAULT)**: the same node and edge shapes as /1, with three relaxations a /1 reader
  would choke on: `stats`, `warnings` and `scope` may be absent; node `kind` may be any string (unknown kinds are
  drawn as generic nodes); `producer` is required. TRAM Kit accepts majors {1, 2} and fills the absent blocks
  with defaults, so TaskMem can move to /2 without a TRAM Kit release in lock step.
- A major above 2: TRAM Kit refuses with "This vault's graph export is tram.graph/N; this TRAM Kit reads
  tram.graph/1-2. Update TRAM Kit." Below 1 or not `tram.graph/…`: "unsupported contract".
- Window rule on both sides: the exporter of release K writes major M; the reader of release K reads M-1 and M
  (and one reserved M+1 where its shape is already fixed, as /2 is here).

## 5. Migration registry and runner (`tm upgrade`)

### 5.1 Registry

`taskmem/core/ops/upgrade_steps.py` holds the ordered list of steps (the runner is `core/ops/upgrade.py`, the
record `core/vaultmeta.py`):

```python
@dataclass(frozen=True)
class Step:
    id: str              # "m001-dotpm-envelope"
    from_version: int
    to_version: int
    title: str
    plan: Callable[[Path], dict]            # writes nothing; {"changes": n, "problems": [...], ...}
    apply: Callable[[Store, dict], dict]    # caller holds the lock; idempotent per note
    revert: Callable[[Store], dict] | None  # None = revert only from the backup
    guard: Callable[[Store], None] | None   # extra pre-check (m001: dotpm/Obsidian not running)
```

Today it has one step, m001 (wrapping `migrate_dotpm.plan/apply/revert` and `migrate_guard.check`). Tests
register synthetic steps (e.g. a fake 1 → 2) to exercise the runner; the shipped registry never contains test
steps.

### 5.2 Runner

1. **Detect**: recorded version, else inferred. `> VAULT_VERSION` → E_CONTRACT_VERSION. Mismatch between record
   and inspection → reported problem, no write.
2. **Plan** (default, dry run): the pending steps from current to `VAULT_VERSION`, each with its plan summary and
   problems; plus the record action (`create` when the vault is at N with no record, i.e. the live vault today).
   Writes nothing. Exit 0 when clean and nothing pending, 1 when something is pending or a problem was found.
3. **Apply** (`--apply`): refuse if the plan has problems or the journal is pending; run every step guard; take a
   **verified backup** (`backup.backup_create`, trial restore on) - a failed backup stops everything; then per
   step, under the lock: re-plan, apply, verify (counts by kind unchanged, no new unresolved links, validate
   error count not higher than before, and a fresh plan of the step finds nothing left), then append the step
   to `applied` and set `vault_version` in the record (the record is written last, so a crash leaves the step to
   be redone, and every step is idempotent). Stamp-only (no step pending, record absent) writes the record after
   the backup.
4. **Idempotent**: a second `--apply` finds nothing pending and writes nothing (no second backup).
5. **Revert** (`--revert`): undoes the last applied step with its `revert` (dry run unless `--apply` is also
   given), takes a backup first, removes the step from `applied` and lowers `vault_version`. A step without
   `revert` says to restore the backup listed in the report (`tm backup restore <archive> --to <new folder>`; the
   user swaps folders). Reverting the record stamp deletes `vault.md`.

The output names the backup archive, the steps, per-step verification and `clean`.

### 5.3 Who runs it

- Nobody runs `--apply` automatically. Install/update scripts run `tm upgrade` (dry run) and print its report;
  the user runs `tm upgrade --apply`.
- `tm migrate dotpm` stays as a working alias of m001 for the runbook; new docs point at `tm upgrade`.

## 6. Open questions (each with its default)

1. **Record location** - DEFAULT: `TaskMem/_meta/vault.md` frontmatter (synced and backed up, readable in
   Obsidian). Alternative: `.tm/vault.json` (not synced on Windows viewers, not in the trust path of a reader).
2. **Window size** - DEFAULT: [N-1, N] read and write, > N writes refused; older than N-1 still works with a
   warning (we have no N-2 yet, so no stronger rule is needed).
3. **Guard cost** - DEFAULT: read `vault.md` on every lock acquisition, cached by (mtime, size). No inference in
   the guard.
4. **Stale MCP server after an upgrade** - DEFAULT: refuses writes via the guard; message says reconnect `/mcp`.
5. **Revert depth** - DEFAULT: one step per `--revert`; deeper reverts by running it again or restoring a backup.
6. **Backup before apply** - DEFAULT: mandatory, with trial restore; `--backup-dest` chooses the folder; there is
   no `--no-backup` flag.
7. **Contract version of tonight's lanes** - DEFAULT: all additive, string stays `taskmem.contract/1.1`;
   regenerate `contract_1.1.json` after the morning merge.
8. **tram.graph/2 shape** - DEFAULT: as §4.3 (tolerant /1). Overturn if a real /2 needs different fields; TRAM
   Kit's reader is one function (`checkDoc`) to change.
9. **Exporter on a newer vault** - DEFAULT: `tm export graph` is read-only and keeps working (it is not a write),
   adding `W_VAULT_NEWER` to `warnings`.
10. **Windows** - DEFAULT: the same commands (`tm upgrade` is pure Python and paths go through `pathlib`);
    untested on Windows tonight.
11. **Live vault** - not tonight: the first live run is VAULT MIGRATION W (a dry run, then `--apply`, which only
    stamps `vault.md` at version 1 since the live vault is already enveloped), done with the user present.
