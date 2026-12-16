"""`tm graph`: Obsidian graph colour groups for tm notes (Design.md §10, §15.9).

The tm groups come first (Obsidian colours a node by the first group that matches), then the groups of
the task notes. Those are built by `color_groups()` of the dotpm skill's `graph_colors.py` (legacy, Q6),
imported by path and never modified; the statuses it needs come from the task settings (tasksettings.py)
instead of its `dotpm` CLI calls. Apply writes `colorGroups` in `.obsidian/graph.json` (other settings kept) and,
when Obsidian runs, pushes the groups into the app with the script's own `reload_js` through
`obsidian eval`, so the app does not write the old groups back.

Obsidian matches `[g:x]` when the `g` value *contains* x. Two queries rely on that: `[g:archived]`
(every archived kind) and `[g:summary]` (active summaries and tsummaries, after the archived group).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .. import tasksettings
from ..errors import TmError
from ..ids import KINDS
from ..schema import allowed_states
from ..vault import load

DOTPM_SCRIPT = Path("~/.claude/skills/dotpm/scripts/graph_colors.py")
MAX_QUERY_CHARS = 40
# (query, colour): state first, no repeated prefix (§10). Order matters. A live group may AND one `[ai:x]` or
# `[client:x]` term with its `g` term — Gemini, then Claude run by another client (Antigravity), then OpenAI
# Codex, then native Claude Code (the generic live groups); every other group has one property.
TM_GROUPS = [
    ("[g:live-session] [ai:gemini]", "#a3e635"),
    ("[g:live-sub] [ai:gemini]", "#d9f99d"),
    ("[g:live-session] [client:antigravity]", "#f59e0b"),
    ("[g:live-sub] [client:antigravity]", "#fcd34d"),
    ("[g:live-session] [client:codex]", "#3b82f6"),
    ("[g:live-sub] [client:codex]", "#93c5fd"),
    ("[g:live-session]", "#ff3d8b"),
    ("[g:live-sub]", "#ff8cc0"),
    ("[g:stale-session] OR [g:stale-sub]", "#b0003a"),
    ("[g:ended-session] OR [g:ended-sub]", "#c9b3bd"),
    ("[g:active-fact]", "#14b8a6"),
    ("[g:superseded-fact]", "#7fb8b0"),
    ("[g:archived]", "#6b7280"),
    ("[g:summary]", "#22d3ee"),
    ("[g:active-core] OR [g:active-realm]", "#1e293b"),
    ("[g:active-trunk]", "#475569"),
    ("[g:active-branch]", "#94a3b8"),
]
_TERM_RE = re.compile(r"\[(\w+):([^\]]+)\]")


def g_values() -> list[str]:
    """Every graph key a valid tm note can carry: `<state>-<kind>` (I9)."""
    return [f"{s}-{k}" for k in KINDS for s in allowed_states(k)]


def first_group(g: str, ai: str | None = None, client: str | None = None) -> int | None:
    """Index of the tm group Obsidian would colour a note with (substring match, first wins): terms of one
    property are alternatives (`OR`), terms of different properties must all match."""
    values = {"g": g or "", "ai": ai or "", "client": client or ""}
    for i, (query, _) in enumerate(TM_GROUPS):
        by_prop: dict[str, list[str]] = {}
        for prop, term in _TERM_RE.findall(query):
            by_prop.setdefault(prop, []).append(term)
        if all(any(t in values.get(p, "") for t in ts) for p, ts in by_prop.items()):
            return i
    return None


def load_dotpm_script(path: str | os.PathLike | None = None):
    """The dotpm skill's graph_colors module, imported by path (it runs nothing on import)."""
    p = Path(path or os.environ.get("TASKMEM_DOTPM_GRAPH") or DOTPM_SCRIPT).expanduser()
    if not p.is_file():
        raise TmError("E_NOT_FOUND", f"dotpm graph script not found: {p} (pass --dotpm-script)")
    spec = importlib.util.spec_from_file_location("dotpm_graph_colors", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for name in ("group", "color_groups", "reload_js"):
        if not callable(getattr(mod, name, None)):
            raise TmError("E_STATE", f"{p} has no {name}(); the dotpm skill changed")
    return mod


def task_statuses(vault: Path) -> dict[str, bool]:
    """status id -> finished (the vault's task settings); what the script's statuses() reads."""
    return {s["id"]: bool(s.get("complete")) for s in tasksettings.load(Path(vault))["statuses"]}


def _plan(vault: Path, mod, statuses: dict[str, bool]) -> dict:
    counts = [0] * len(TM_GROUPS)
    for note in load(vault, other_notes=False).tm.values():
        i = first_group(str(note.meta.get("g") or ""), note.meta.get("ai"), note.meta.get("client"))
        if i is not None:
            counts[i] += 1
    tm = [{"query": q, "color": c, "chars": len(q), "notes": n} for (q, c), n in zip(TM_GROUPS, counts, strict=True)]
    dotpm = mod.color_groups(statuses)
    return {"tm": tm, "dotpm": [g["query"] for g in dotpm],
            "groups": [mod.group(q, c) for q, c in TM_GROUPS] + dotpm,
            "too_long": [g["query"] for g in tm if g["chars"] > MAX_QUERY_CHARS],
            "uncovered": [g for g in g_values() if first_group(g) is None]}


def _write_graph_json(vault: Path, groups: list[dict]) -> Path:
    path = vault / ".obsidian" / "graph.json"
    cfg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cfg["colorGroups"] = groups
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".graph.", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)
    return path


def obsidian_eval(vault: Path, js: str) -> str:
    """Run JS in the running Obsidian app for this vault; '' when the CLI is missing."""
    if not shutil.which("obsidian"):
        return ""
    r = subprocess.run(["obsidian", f"vault={vault.name}", "eval", f"code={js}"],
                       capture_output=True, text=True, cwd=vault, timeout=30)
    lines = (r.stdout.strip() or r.stderr.strip() or "no answer").splitlines()
    return lines[-1] if lines else ""


def tm_graph(vault: Path, client=None, apply: bool = False, dotpm_script: str | None = None,
             evaluator=obsidian_eval) -> dict:
    """Dry run (default): the groups, their query lengths and how many tm notes each colours.
    apply: write graph.json and push the groups into the running app. `client` is unused (statuses come
    from the task settings); it stays in the signature for the callers."""
    vault = Path(vault)
    mod = load_dotpm_script(dotpm_script)
    plan = _plan(vault, mod, task_statuses(vault))
    out = {k: plan[k] for k in ("tm", "dotpm", "too_long", "uncovered")}
    out.update(total=len(plan["groups"]), applied=False)
    if not apply:
        return out
    if plan["too_long"] or plan["uncovered"]:
        raise TmError("E_STATE", f"refusing to apply: queries over {MAX_QUERY_CHARS} chars {plan['too_long']}, "
                                 f"uncovered graph keys {plan['uncovered']}")
    out["graph_json"] = str(_write_graph_json(vault, plan["groups"]))
    out["obsidian"] = evaluator(vault, mod.reload_js(plan["groups"]))
    out["applied"] = True
    return out
