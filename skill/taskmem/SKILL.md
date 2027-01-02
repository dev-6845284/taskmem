---
name: taskmem
description: Track agent work and memory in the vault with the taskmem tools — attach your session to the task you work on, record progress and finish it with a summary, recall and add project memory facts, plan and split tasks into waves, brief sub-agents, and keep the vault valid. Use when the taskmem MCP tools or the `tm` command are available and you start, continue or finish work on a task, need to remember or look up a durable project fact, plan work, or archive old work.
---

# taskmem

TaskMem keeps agent work as Markdown notes in the vault: tasks under `Projects/`, everything else under `TaskMem/`.

- **The task store owns the tasks**: projects (task cores), sub-projects (waves), tasks, statuses, dependencies, dates.
- **The rest of taskmem owns** your session node, the memory tree, wave and memory summaries, and the scope metadata on tasks.

Use the taskmem tools for everything, projects and tasks included; there is no other task server to call:

- read projects with `project_list` and `project_get` (statuses and priorities), and tasks with `task_get`, `task_list(project_id)` and `task_search(query, project_id, status, assignee)`;
- create a task core with `project_create(title)` and archive a non-wave project with `project_archive`. Waves are opened and closed only with `wave_open` and `wave_archive`; `project_create`/`project_archive` refuse them (E_STATE);
- move a task with `task_move` (another project, under another task, `top_level=true`, or `before`/`after` a sibling); it enforces the destination's cap (E_CAP) and returns W_CAP warnings. Archive a dropped task with `task_archive`; finish real work with `task_done`.

## Rules

- **Never edit notes under `TaskMem/` by hand**, and never edit the task notes under `Projects/` (their `_tasks` folders included). Every write goes through a tool, which keeps ids, revs, links and the archive folders in step. A refused write names the problem: fix the call and retry.
- **Your node id** (`ses-<ai>-…` for a main session, `sub-<ai>-…` for a sub-agent: `ses-claude-…` in native Claude Code, `ses-codex-…` in OpenAI Codex, `ses-agy-claude-…` or `ses-agy-gemini-…` when Antigravity runs the model) and your **realm** are injected at start, in a line starting `TaskMem session node:` — `ses-<ai>-… (realm …; ai …; client …)` for a main session, `sub-<ai>-… (realm …; ai …; client …; parent: ses-…)` for a sub-agent. Use exactly those. If no node was injected, the hooks are not installed: tell the user, and don't create nodes yourself.
- **Realms are isolated.** Write memory only to your own realm, or to the `write_realm` that `session_attach` names for the task you hold. `global` is only for user-level preferences that are not confidential. Never copy one project's facts into another realm.
- **One task per node.** Attaching another task switches. A sub-agent working on its parent's task attaches with `shared=true`. If you can't tell, attach without it: `E_CONFLICT` naming your parent's node means retry with `shared=true`. `shared=true` works only inside your own lineage (your parent session holds the task); a task another session holds is refused. Take it over with `force=true` only when the user asks (it is logged in both nodes and the task).
- **Claims have a lease.** Your hooks renew it (30 min idle, up to 2 h while a tool runs); a holder whose lease expired is replaced by the next attach, from any host. Pass `node=<your node>` to `task_update`, `task_done`, `memory_add` and `memory_update`: when another node took your claim over, the write is refused with `E_CONFLICT` and a `re-attach` hint, so you notice instead of writing over its work. A handoff ticket from `task_reserve(task_id, ttl, by)` (or `tm task reserve`) holds a task for an agent about to start: it attaches with `session_attach(node, task_id, ticket=…)`. `task_release(task_id)` (or `tm task release`) frees a stuck lock by hand.
- **Titles** you send must not contain `# ^ [ ] | \ / : * ? " < > %` (E_SCHEMA). Use a dash instead of a colon.
- **Report taskmem's own problems** with `usage_note(kind, title, body, severity, from_realm=<your realm>, tool=…)` whenever a taskmem tool or this skill fails you, confuses you or wastes calls (`bug`, `friction`), or when you have an `idea` or a clear `win`. It is the one write outside your realm. Describe the call, the error code and what you expected, never your project's data. Severity `major` means a wrong result or a blocked task; `critical` means data loss or a broken vault. One note per problem, at the moment you hit it.
- **Take ids from results.** Don't build ids, basenames or paths yourself. New notes get a random id suffix (`trunk-agent-tooling-a1b2c3`), so a call that needs a new note's id waits for the call that creates it: never send them together.
- Errors carry a code in their JSON:

  | Code | What to do |
  |---|---|
  | `E_NEED_BRANCH` | pick a branch from `candidates` (or create one, below) and retry |
  | `E_CONFLICT` | the note or task changed: read it again and redo the change. With hint `re-attach` (or naming holders or a reservation): another node holds the task; don't force unless the user says so |
  | `E_STATE` | wrong state (task finished, node not live, wave still open): read and rethink, don't force |
  | `E_SCOPE` | the task is too large or has no estimate: split it or add the estimate |
  | `E_CAP` | the parent is full: create a new branch or wave, or summarise |
  | `E_SUMMARY` | the summary bullets break a rule: fix every listed problem |
  | `E_SCHEMA` | a bad value: fix the field it names |
  | `E_NOT_FOUND` | no such note, task or realm: take the id from a result (`memory_tree`, `list_tasks`) and retry |
  | `E_INTERNAL` | a bug or a stale server. Ask the user to reconnect `taskmem` with `/mcp` (that restarts it on the current code) and retry once; if it repeats, report the message |
  | `E_DOTPM_DOWN` | retired: the task store has no server, so this code is no longer raised. If you see it, the server runs old code: ask the user to reconnect `taskmem` with `/mcp` |
  | `server_warning` | not an error code: a key on any result (or a last list item) saying TaskMem's code changed since the server started. The result came from the old code: tell the user to reconnect `taskmem` with `/mcp`. Schema-only updates are reloaded by the server itself |
  | `E_BACKUP` | a backup archive is corrupt or not restorable: tell the user; never delete or restore archives yourself |

## Working on a task

1. **Find the task.** If you were given its id, read it with `task_get`. Otherwise use `task_search` or `task_list`, or `task_recall(realm, query)`, which searches wave summaries first and then the realm's tasks. If the work has no task yet, create one (see "Planning work").
2. **Attach:** `session_attach(node, task_id)`. Reading the task first is fine; attach before you change anything. `E_STATE` here usually means the task is already finished: tell whoever gave it to you instead of redoing it. After attaching, write memory for the task to the realm session_attach names in `write_realm` (it adds a `hint` when the task belongs to another realm than your node); your node's realm does not change.
3. **Recall first:** `memory_recall(realm, query)` before answering from scratch. Read a hit with `memory_get(id)`. An empty result (it may print as nothing at all) means no hits. Scores are word overlap, so judge a hit by its title; read it only if it may matter. If a hit already states what you were going to record, don't add a duplicate: `memory_update` it, or add the new fact with `supersedes=<its id>`.
4. **Report progress** on a long task: `task_update(task_id, progress=…, progress_md=…)`. Record what you learned with `findings_md=…`. Fix a title with `title=…` (the file name stays, links follow) and set dependencies with `depends_on=[ids]` (replaces the list). Don't use `task_update` to finish a task.
5. **Record durable facts** with `memory_add` (next section). Only add facts that stay true and will matter in a later session. Leave out step-by-step logs, things the code or git history already record, and secrets.
6. **Check, then finish.** If the acceptance names a check (tests, `validate`), run it first; when you changed TaskMem notes, run `validate()` — 0 errors. Then `task_done(task_id, summary_md)`. It sets the status to done and progress to 100, appends `## Summary (date)` to the task, and detaches every node that holds the task. Use `status="cancelled"` (or another finished status of the project) when the work was dropped. Write the summary as short bullets: what was delivered, where, the check you ran, and what was left out. Link the memory facts you added with `[[fact-…]]` (the basename from the result).
7. If you stop without finishing, `session_detach(node, note=…)`.

## Memory

The tree runs realm core → trunks (topics, up to 3 deep) → branches → facts. Look at it with `memory_tree(realm)`.

To add a fact:

1. Call `memory_add(realm, title, body, type)` without `branch`. It fails with `E_NEED_BRANCH` and lists up to 3 candidate branches with scores.
2. Retry with the `branch` that fits. Candidate scores only count shared words: a branch fits when its title names the fact's topic, not when it merely shares the project's name. If none fits, or the list is empty:
   - Create a branch under a fitting trunk: `branch_create(up=<trunk>, title, purpose, keywords)`.
   - If there is no trunk yet, create one under the realm core first: `branch_create(up=<core from memory_tree>, title, purpose, keywords, kind="trunk")`.
   - `branch_create` is idempotent by title.
   - Shape: a **trunk** is a lasting area of the project ("Data pipeline", "Deployment", "Agent tooling"); a **branch** is one topic inside it that will collect several facts ("Apify runs", "Prod config"). Prefer an existing trunk; create a new one only for a new area. Give each a one-line `purpose` and 3–6 lowercase `keywords` that later facts on the topic will contain — routing scores on them.
3. Field rules:
   - `type`: `project` (how this project works: decisions, constraints, facts about its code or data), `reference` (where something lives: paths, URLs, dashboards, ids), `feedback` (how the user wants agents to work, with the reason), `user` (who the user is; usually realm `global`).
   - The title is a short statement of the fact (≤ 80 characters, no paths or commands: those go in the body).
   - The body is the fact (one or a few sentences; Markdown and `code` are fine), followed by a `**Why:**` line and a `**How to apply:**` line.
   - To mention another fact in a body, write its id in backticks (`` `fact-…` ``), never `[[fact-…]]`. Facts link only up to their branch; a wikilink between facts draws a graph edge that turns the tree into a net (validate warns `W_FACT_LINK`; `memory_delink(realm)` fixes it). Wikilinks belong in summaries and task summaries.
   - When the new fact replaces an older one, pass the old fact's id as `supersedes`.
   - To correct a fact in place, call `memory_update(id, body, rev)` with the rev you read.

## Planning work

- **Size a task first:** `task_scope(scope_draft={…})`, or `task_scope(task_id)` for an existing task. It returns a size (S, M, L or XL) and whether the task must be split.
  Scope keys: `deliverables`, `unknowns`, `est_calls` (ints), `est_hours` (number), `modules` and `external` (a list of names or an int count; `external: 0` means none), `envs`, `layers` (lists). Any other key is E_SCHEMA.
- **Waves.** A task core is a top-level project. Each batch of work is a wave, a sub-project named `<CODE>-W<nn> <label>`. Open one with `wave_open(core_project_id, label, realm=<realm>)`. To see a core's waves, call `wave_list(core)` or `wave_list(realm=…)`: it returns the waves in order with `newest`, `newest_open` and `pivot` (the wave attached to the core). Don't work it out from the graph or from titles. Passing `realm` lists the core in the realm, so briefs and recall find it. Caps count every task, **finished ones included**: task_create warns `W_CAP` above 12 branch tasks and refuses above 20. An over-full wave is fixed with `wave_rebalance(wave_id, mode="plan")`, then `mode="commit"`: the first 12 stay, the rest move to new waves `<label> 2`, `<label> 3`. That split goes by creation order, so when the tasks fall into kinds, regroup them by kind instead (`wave_open` + `task_move`). Waves link as a **chain**, not a star: the first open wave is parented to the core and every other wave to its neighbour, so only that wave touches the core in the graph. `wave_open` and `wave_archive` keep the chain, and `doctor --fix` repairs it (`W_WAVE_CHAIN`). Waves archive in number order: `wave_archive` refuses (`E_STATE`) while an older wave is open. Never put a `[[wave]]` link in a wave description other than `prev:`.
- **New wave or this one?** Decide before every `task_create` of a branch task; don't default to the newest wave or the one you were handed. Open a new wave (`wave_open`) when any of these holds:
  1. **New kind of work**: a new feature area, add-on or codename family (`TRAM THEMES` next to `TRAM V1–V5` fixes), or a goal that differs from the wave's label.
  2. **The wave is crowded**: 8 branch tasks, or 24 tasks counting subtasks (`crowded` in `wave_list`). The graph draws a beam from every task, subtasks included, so a wave of 9 split branch tasks is already a dense star.
  3. **The wave's goal is done**: all its branch tasks are finished, so only follow-ups remain.

  Reuse a wave only for the same goal: the next version or a fix of a codename already there (`TRAM V6` in the TRAM wave). Label the new wave after its goal (`TRAM themes`, `Usage log fixes`), not `<label> 2`, and pass its `work_kind` (below). `wave_open` gives it the next number and chains it, so never link waves by hand. task_create says so too: `W_WAVE_FULL`, `W_WAVE_FIT` (a new codename family) and `W_WAVE_DONE` come with `suggest`, the `wave_open` call to make. Move a misplaced task with `task_move(task_id, project_id=<new wave>)`.
- **Kinds of work.** A kind is a short name for the sort of work a wave holds (`Looks`, `Kite repairs`). Pass it as `work_kind` to `wave_open`. Reuse a kind in use when it fits: `wave_list` shows them (`kinds` for the core, `work_kind` per wave), and other capitals or extra spaces still join the same kind.
  - A kind is 1–40 characters, does not end in a separate number (`Cases 2`) and is not `Not sorted yet` (E_SCHEMA).
  - `wave_kind(wave_id, work_kind)` sets or changes it later; `""` clears it. Archived waves can have one too. `wave_open` on an open wave that already exists fills a missing kind but never changes one.
  - A core with more than 12 waves (archived ones included) is shown in groups by kind, at most 12 waves each. A larger kind splits into `Cases 1`, `Cases 2`; waves without a kind are under `Not sorted yet`. `wave_list` gives each wave its `group`.
  - A `W_WORK_KIND` warning means the wave has no kind, or the core has more than 12 kinds: set one, or reuse one.
  - To set many at once, put `{wave id or code: kind}` in a JSON file and run `tm wave kind --core <core> --from FILE`. It only previews; add `--commit` to write. A key that names no wave is listed under `unknown` in the preview, and `--commit` then refuses the whole batch.
- **Create tasks** with `task_create(title, scope, deliverable, acceptance, …)`:
  - a branch task: `wave_id=…`;
  - a leaf task: `parent_task_id=…, kind="leaf"`. A leaf must be size M or smaller and carry an estimate.
- **Split a large task** with `task_split(task_id, children)`. Start from the `template` that `task_scope` returns. Re-running it after a failure finishes the job.
- **Brief a sub-agent** with `task_brief(task_id)` and send its `markdown` as the Agent prompt. Never brief a task of size L or XL: split it first. The sub-agent gets its own `sub-` node from the hooks and attaches with `shared=true` if it works on your task.

## Upkeep (when asked, or when the session-start hint names something due)

- **Memory:**
  1. `memory_archive_plan(realm)` lists the branches and trunks that are due.
  2. `memory_summarize(target, mode="plan")` returns a packet. To read a candidate in full, use `memory_get(id, touch=false)`: during upkeep and summarising, never let a read bump a fact's `last_used` (that resets its idle age).
  3. Write at most 15 `- ` bullets. Each is plain prose of at most 200 characters and ends with the `[[node]]` link(s) it condenses. Cite every covered node exactly once and add nothing new.
     A summary that covers a single fact may use up to 3 bullets, each ending with that fact's link (one long fact does not fit in 200 characters); 4 or more is refused with `E_SUMMARY`.
  4. `memory_summarize(target, mode="commit", bullets_md=…, covers=…)`.

  `memory_restore(id)` brings a fact back.
- **Waves:**
  1. `wave_archive_plan(realm)` lists the closed waves that are due.
  2. `wave_archive(wave_id, mode="plan")` returns the packet.
  3. Write bullets that each end with the `[[task]]` link(s) they rest on, and cite every task in `must_cite`.
  4. `wave_archive(wave_id, mode="commit", bullets_md=…)`. It writes the wave summary, then archives the wave.
- **Topology:** `memory_topology(realm)` lists tree-shape findings, each with its fix:
  - `memory_move(id, branch)` re-parents a fact within its realm;
  - `branch_archive(id)` archives an empty branch or trunk;
  - `memory_delink(realm, apply=true)` turns fact-to-fact wikilinks into plain ids.

  Move a fact only when the target branch's title fits it. A finding you reviewed and rejected: pass its `key` in `memory_topology(realm, dismiss=[key])` so it is not offered again until that note changes.
- **One subject, one parent.** A subject's memory trunk and its task work should branch from one node:
  - A task core can be listed by the **memory trunk** of its subject instead of the realm: `task_core_place(core, trunk)` (`trunk=null` puts it back under the realm). The graph then reads realm → memory core → trunk → {branches, task core → waves}. One note lists a core; `validate` errors when two do.
  - When one core holds two subjects' waves, `wave_move(wave_id, core_id)` moves that wave and every later wave to the other core of the same realm. Titles and numbers stay.
- **A project filed under the wrong realm** (only when the user asks): `task_core_move_realm(core, realm)` moves the task core's listing (its waves follow; the realm is created if missing), and `memory_move_realm(id, realm, branch)` moves each of its facts to a branch of that realm: the copy notes where it came from and the old fact becomes superseded by it. Run `tm backup create` first and `validate()` after.
- **Cluster tags.** `cluster_tag(target, cluster)` puts a `tm/c/<slug>` tag on a trunk, branch, fact, task, or every top-level task of a wave. Children inherit their parent's cluster, so tag the trunk of a subject and only the exceptions below it. A wave takes the cluster most of its tasks carry; a trunk-listed task core takes its trunk's.
  - **Two keyword sets per subject.** Every tagged trunk (and, when useful, its branches) carries English `keywords` and Lithuanian `keywords_lt`. Task titles here mix both languages while trunks are in English, so one set alone misses most matches. Add them with `cluster_keywords(trunk, en=[…], lt=[…])`: 5–15 of the subject's own words per language (nouns of what the work produces, not generic verbs).
  - `cluster_match(realm)` matches every open wave against those sets as stems, so endings fold (efektai/efektų, garso/garsų). Per wave it gives the best and second trunk, coverage (the share of the wave's title and task titles that hit), the LT and EN stems that hit, and advice: `keep`, `tag`, `retag` (another trunk fits better: check by eye) or `no_fit` (extend a trunk's sets, or the subject needs its own trunk).
  - `cluster_suggest(realm)` proposes tags from it (writes nothing): untagged trunks by title, and waves `cluster_match` advises to tag or retag. Apply only the ones whose titles fit.
  - `cluster_topology(realm)` reports `split_cluster` (a subject hangs from more than one parent; each stray node comes with the call that moves it), `mixed_node` (a node whose children fall into two or more clusters) and `untagged_trunk`. Run it after `memory_topology`, and ask the user before moving waves or task cores.
- **Check the vault:**
  - `validate()` reports errors, warnings and report-only task-note name findings (`dotpm` key).
  - `validate(fix=true)` also applies the safe repairs: an unfinished journal, stale sessions, the Archive/ folders, renamed-task links and cached counts.
  - Report anything left to the user. Don't hand-edit a note to make a finding go away.
- **Backups:** a daily timer runs `tm backup run` (verified snapshot of `TaskMem/` + `Projects/`, rotation). Before a bulk change (many moves, delink, migration) run `tm backup create` first. Restore only when the user asks: `tm backup restore <archive> --to <new folder>`, then the user swaps folders.
- **Vault upgrades:** after a TaskMem update, `tm upgrade` (a dry run) shows the vault version and any pending upgrade steps. Applying them (`tm upgrade --apply`, verified backup first; `--revert` undoes the last step) is the user's call: report the dry run, don't apply it yourself. `E_CONTRACT_VERSION` on a write means the vault is newer than this tool: tell the user to update TaskMem and reconnect `taskmem` with `/mcp`.

## Idle upkeep (the nightly run, or when you are told to do upkeep)

The nightly run covers **every realm** in one pass: do each job for the realm it names. `unlinked_cores` in the result names task cores with waves that no realm lists; their waves get no realm upkeep until `wave_open(…, realm=…)` links them.

1. `upkeep_next()` returns the due jobs in priority order, each with `realm`, `reason`, `targets` and `steps`:
   - `validate`: daily;
   - `wave_rebalance`: a wave of any realm holds more than 12 branch tasks (deterministic; the nightly script runs `tm wave rebalance --all --commit` itself);
   - `usage_plan`: the usage log has ≥ 3 open major bugs or ≥ 12 open notes;
   - `wave_archive`: a closed wave is due;
   - `wave_kind`: a core with more than 12 waves has waves without a kind of work;
   - `memory_summarize`: a branch or trunk is due, including branches with ≥ 3 facts idle ≥ 30 days;
   - `topology`: weekly, when there are findings.
2. Do the first job by following its `steps`, then `upkeep_done(job, realm, note=…)`. Record it as done even when you finished only part of the job, and say so in `note`. The job is then not offered again until its cadence passes.
3. Keep going while jobs are due and you have budget. Always end with `validate()` → 0 errors.

`usage_plan` turns the usage log into work:
1. Group the open notes by root cause.
2. `task_create` one branch task per fix in a TaskMem wave (realm `taskmem`), citing the `[[fact-…]]` notes.
3. Summarise the notes you planned from (`memory_summarize` on the Usage log branch, `force=true`, `covers` = those notes).

## Commands

The same operations are available from a terminal through `tm` (the vault comes from `--vault` or `TASKMEM_VAULT`; add `--json` for JSON):

| Tool | Command |
|---|---|
| `validate` | `tm validate [--scope S]`, `tm doctor --fix [-v]` |
| `session_attach` / `session_detach` | `tm session attach <node> <task_id> [--shared] [--force] [--ticket T]`, `tm session detach <node>` |
| `task_reserve` / `task_release` | `tm task reserve <id> [--ttl 10m] [--by who]`, `tm task release <id> [--node N] [--reason R]` |
| `task_done` / `task_update` | `tm task done <id> --summary -`, `tm task update <id> --progress N --findings - [--title T] [--depends-on id1,id2]` |
| `task_scope` / `task_create` / `task_split` / `task_brief` / `task_recall` | `tm task scope …`, `tm task create …`, `tm task split …`, `tm task brief <id>`, `tm task recall <realm> <q>` |
| `wave_list` / `wave_open` / `wave_archive` / `wave_rebalance` | `tm wave list [--core C] [--realm R]`, `tm wave open <core_id> --label L [--kind K]`, `tm wave archive <wave_id> [--commit --bullets -]`, `tm wave rebalance <wave_id>\|--all [--commit]` |
| `wave_kind` | `tm wave kind <wave_id> <kind>`, `tm wave kind --core C --from FILE [--commit]` |
| `memory_add` / `memory_recall` / `memory_get` / `memory_tree` | `tm memory add --realm R --title T --type T --body B [--branch B]`, `tm memory recall --realm R <q>`, `tm memory get <id> [--no-touch]`, `tm memory tree --realm R` |
| `branch_create` | `tm branch create --up <trunk> --title T --purpose P [--keywords a,b] [--trunk]` |
| `memory_summarize` / `memory_restore` | `tm memory summarize <target> [--commit]`, `tm memory restore <id>` |
| `memory_archive_plan` / `wave_archive_plan` | `tm doctor --plan-archive` |
| `upkeep_next` / `upkeep_done` / `memory_topology` | `tm upkeep next [--realm R]`, `tm upkeep done <job> --realm R`, `tm upkeep topology --realm R [--dismiss KEY]` |
| `memory_move` / `memory_move_realm` / `branch_archive` / `memory_delink` | `tm memory move <id> --branch B`, `tm memory move-realm <id> --realm R --branch B`, `tm branch archive <id>`, `tm memory delink --realm R [--apply]` |
| `cluster_tag` / `cluster_keywords` / `cluster_match` / `cluster_topology` / `cluster_suggest` / `task_core_place` / `task_core_move_realm` / `wave_move` | `tm cluster tag <target> <cluster> [--remove]`, `tm cluster keywords <trunk> --en a,b --lt c,d [--replace]`, `tm cluster match --realm R`, `tm cluster topology --realm R`, `tm cluster suggest --realm R`, `tm cluster core-place <core> [--trunk T]`, `tm cluster core-realm <core> --realm R`, `tm cluster wave-move <wave_id> <core_id>` |
| `usage_note` | `tm usage note --kind K --severity S --title T --body B`, `tm usage status` |
| (backups, terminal only) | `tm backup run`, `tm backup create`, `tm backup verify [archive] [--quick]`, `tm backup list`, `tm backup status [--require-fresh H]`, `tm backup prune [--dry-run]`, `tm backup restore <archive> --to DIR` |
| (import, terminal only) | `tm import <file> --realm R [--plan P] [--apply]` brings another memory system's export (format `taskmem.import/1`, see docs/import.md) into a realm: dry run by default, facts the plan does not place go to a new branch (the plan can select an existing one instead), backup before `--apply`, re-run safe; `--adapter markdown\|json-export\|claude-memory <src>` reads a known source directly; for an unknown system follow the `taskmem-import` skill |
| other | `tm graph` (graph colours), `tm export graph [--realm R]... [--archived] [--pretty] [--no-health] [--no-agents]` (read-only graph JSON for TRAM Kit), `tm memory health [--realm R]... [--counts]` (read-only: active facts with dead links, missing local paths, superseded or duplicate facts, links to closed tasks), `tm hooks install --client claude [--dry-run] [--settings PATH | --project DIR]` / `tm hooks remove --client claude` / `tm hooks status` (TaskMem's session hooks in Claude Code settings: backs the file up, touches only TaskMem's entries; `--tool-lease` handles only the PreToolUse lease hook; `--client codex` handles all hooks in Codex's hooks.json; `--client antigravity [--no-mcp] [--config-dir DIR]` writes the taskmem MCP server, the session hooks and the skill entry into Antigravity's mcp_config.json, hooks.json and skills.json under ~/.gemini/config; install also links the taskmem skills into the client's skills folder unless `--no-skill`, `--no-hooks` does only that; run it only when the user asks), `tm doctor --agents [--json] [--fix-hint ID] [--strict]` (read-only: per agent found here, MCP server, hooks, Codex hook trust, skill and tool-lease hook, "ready" or the steps left with exact fix commands; suggest it when hooks or the node id seem missing), `tm doctor --stignore` (sync), `tm migrate w00` (W00 legacy plan, dry run), `tm upgrade [--apply] [--revert]` (vault version and upgrade steps, dry run unless `--apply`) |

Hooks own `session_start`, `session_heartbeat`, `session_end` and `session_sweep`. Call them yourself only to repair a session the hooks missed.
