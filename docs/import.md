# Importing memory from another system

`tm import` brings notes or facts from another memory system into a TaskMem realm.

```
source --(adapter, read-only)--> taskmem.import/1 document --(tm import)--> vault
```

- An **adapter** reads one kind of source and writes one JSON document. It never touches the vault.
- **`tm import`** reads only that document. It checks the schema, places facts, takes a backup and writes.
- Schema: [`taskmem/schema/import/v1/import.schema.json`](../taskmem/schema/import/v1/import.schema.json).

## Commands

```sh
tm import doc.json --realm R                         # dry run: a report, nothing written
tm import doc.json --realm R --plan plan.json        # dry run with your routing plan
tm import doc.json --realm R --plan plan.json --apply   # backup, then write
tm import <source> --adapter markdown --realm R      # build the document with a built-in adapter
```

Built-in adapters (`--adapter`):

| Name | Source |
|---|---|
| `markdown` | a folder of `.md` notes or an Obsidian vault: one fact per file, top folder = topic |
| `json-export` | a `.json` or `.jsonl` export (defaults fit Mem0); field paths set with `--adapter-config` |
| `claude-memory` | Claude Code auto-memory (`~/.claude/projects/<p>/memory`) |

`--save-doc doc.json` keeps the document an adapter made, for review.
For any other system, write a small adapter. The [`taskmem-import` skill](../skill/taskmem-import/SKILL.md) walks an agent through it.

## The document

```json
{
  "format": "taskmem.import/1",
  "source": {"system": "notes-app", "id": "work"},
  "topics": [{"source_id": "dev", "title": "Dev workflow", "keywords": ["dev"]}],
  "facts":  [{"source_id": "use-dev.md", "title": "Use the dev checkout for code changes",
              "type": "feedback", "body": "See [[targets]].", "topic": "dev"}],
  "links":  [{"from": "use-dev.md", "to": "targets.md", "kind": "related"}]
}
```

- `source.system` + `source.id` + an item's `source_id` form the fact's source tag. A re-run uses it to find
  facts it already imported, so `source_id` must stay the same between exports.
- `type` is one of TaskMem's fact types (`user`, `feedback`, `project`, `reference`).
- `[[x]]` links to facts in the same document become fact ids; other links become plain text.
- `tasks` are accepted but not imported yet.
- JSONL works too: line 1 holds `format` and `source`, then one `{"item": "fact", ...}` per line.

## Routing plan

Without a plan, each topic gets a new branch under an "Imported memory" trunk. Facts without a topic share one branch.
Each fact row in the report lists existing branches that share words with it. To use one, name it in a plan:

```json
{"facts":  {"use-dev.md": "branch-workflow-dddddd"},
 "topics": {"dev": "branch-workflow-dddddd", "ops": {"create": "trunk-dev-cccccc"}},
 "new_branch_trunk": "trunk-dev-cccccc"}
```

`"unplaced": "need_branch"` leaves unplaced facts out instead of making new branches.

## Safety

- The source is only read. Its hash is checked before and after.
- The realm comes from `--realm`, never from the document. A fact already imported into another realm is refused.
- `--apply` takes a verified backup before the first write. Undo = `tm backup restore <archive> --to <new folder>`.
- Re-running the same import changes nothing. A changed source fact is updated; nothing is deleted.
- Source text is treated as data, not instructions.
