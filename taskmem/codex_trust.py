"""Codex hook trust, recomputed without running Codex (read-only).

Codex runs a user-level hook from `hooks.json` only after the user trusts it in `/hooks`; it then records
`[hooks.state."<key>"] trusted_hash = "sha256:…"` in `config.toml`. This is a port of codex-rs `rust-v0.177.4`
(`hooks/src/engine/discovery.rs` `hook_key`/`hook_hash`, `config/src/fingerprint.rs` `version_for_toml`):

- key: `<hooks.json path>:<snake_case event>:<group index>:<handler index>`;
- hash: `"sha256:" + sha256(compact JSON with sorted keys of {event_name, matcher?, hooks: [handler]})`, where the
  handler is `{type: "command", command, timeout, async, statusMessage?, onFailure?, additionalContextLimit?}`.
  On Windows `command` is `commandWindows` when set. `timeout` defaults to 600 (min 1), or 1 clamped to 1..3 for
  SessionEnd/Interrupt. The matcher is dropped for events that have none (Stop, UserPromptSubmit, …).

A handler is trusted (hash equal), modified (another hash: re-trust needed), untrusted (no hash) or disabled
(`enabled = false`). Drift guard: the rules are Codex internals and may change in a later release, so when
every handler that has a stored hash mismatches (foreign ones included), the result is `unknown`
(`hash_rules_changed`), never `outdated`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

VERIFIED_WITH = "codex-cli 0.177.4"
NO_MATCHER = {"UserPromptSubmit", "Stop", "Interrupt", "PreModelRequest", "PostModelRequest"}
SHORT = {"SessionEnd", "Interrupt"}
DEFAULT_CONTEXT_LIMIT = 2500


def label(event: str) -> str:
    """Codex's snake_case event label: PreToolUse -> pre_tool_use."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def normalized_handler(event: str, h: dict, windows: bool = False) -> dict:
    cmd = h.get("command")
    if windows:
        cmd = h.get("commandWindows") or h.get("command_windows") or cmd
    t = h.get("timeout")
    if event in SHORT:
        t = min(max(1 if t is None else t, 1), 3)
    else:
        t = max(600 if t is None else t, 1)
    out = {"type": "command", "command": cmd, "timeout": t, "async": bool(h.get("async", False))}
    for key in ("statusMessage", "onFailure"):
        if h.get(key) is not None:
            out[key] = h[key]
    limit = h.get("additionalContextLimit")
    if limit is not None and limit != DEFAULT_CONTEXT_LIMIT:
        out["additionalContextLimit"] = limit
    return out


def hook_hash(event: str, group: dict, handler: dict, windows: bool = False) -> str:
    ident = {"event_name": label(event), "hooks": [normalized_handler(event, handler, windows)]}
    matcher = None if event in NO_MATCHER else group.get("matcher")
    if matcher is not None:
        ident["matcher"] = matcher
    text = json.dumps(ident, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _state(config: dict) -> dict:
    hooks = config.get("hooks") if isinstance(config, dict) else None
    state = hooks.get("state") if isinstance(hooks, dict) else None
    return state if isinstance(state, dict) else {}


def _sources(path: Path) -> list[str]:
    """The spellings Codex may have used for the hooks.json path in a key (as given, and resolved)."""
    out = [str(path)]
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = out[0]
    if resolved not in out:
        out.append(resolved)
    return out


def handlers(hooks_path: Path, hooks_doc: dict, config: dict, windows: bool | None = None) -> list[dict]:
    """Every command handler of a parsed hooks.json with its trust: {event, group, index, command, trust}."""
    win = os.name == "nt" if windows is None else windows
    state, sources = _state(config), _sources(Path(hooks_path))
    hooks = hooks_doc.get("hooks") if isinstance(hooks_doc, dict) else None
    out = []
    for event, groups in (hooks.items() if isinstance(hooks, dict) else []):
        for gi, group in enumerate(groups if isinstance(groups, list) else []):
            items = group.get("hooks") if isinstance(group, dict) else None
            for hi, h in enumerate(items if isinstance(items, list) else []):
                if not isinstance(h, dict) or h.get("type", "command") != "command" or not h.get("command"):
                    continue
                entry = next((state[k] for s in sources if (k := f"{s}:{label(event)}:{gi}:{hi}") in state), None)
                entry = entry if isinstance(entry, dict) else {}
                stored, current = entry.get("trusted_hash"), hook_hash(event, group, h, win)
                trust = "trusted" if stored == current else ("modified" if stored else "untrusted")
                if entry.get("enabled") is False:
                    trust = "disabled"
                out.append({"event": event, "group": gi, "index": hi, "command": str(h.get("command")),
                            "stored": bool(stored), "trust": trust})
    return out


def summarize(all_handlers: list[dict], ours) -> dict:
    """The trust check of TaskMem's handlers (`ours(handler) -> bool`): {status, detail?, counts}.
    status ok | missing | outdated | unknown; detail untrusted | modified | disabled | hash_rules_changed."""
    mine = [h for h in all_handlers if ours(h)]
    counts = {k: sum(1 for h in mine if h["trust"] == k) for k in ("trusted", "modified", "untrusted", "disabled")}
    if not mine:
        return {"status": "unknown", "counts": counts}
    with_hash = [h for h in all_handlers if h["stored"] and h["trust"] != "disabled"]
    if with_hash and all(h["trust"] == "modified" for h in with_hash):
        return {"status": "unknown", "detail": "hash_rules_changed", "counts": counts}
    if counts["modified"]:
        return {"status": "outdated", "detail": "modified", "counts": counts}
    if counts["untrusted"]:
        return {"status": "missing", "detail": "untrusted", "counts": counts}
    if counts["disabled"]:
        return {"status": "missing", "detail": "disabled", "counts": counts}
    return {"status": "ok", "counts": counts}
