"""The vault version record `TaskMem/_meta/vault.md` and vault-version inference (vault-upgrade design §2).

The record is frontmatter only: `vault_version` (int) and `applied` (one entry per upgrade step: id, from, to,
date, tool). It carries no `tmv`/`kind`, so the vault loader treats it as an "other" note. Absent record: the
version is inferred by inspection (`infer`): any task-family note without the full `tmv`/`kind`/`rev`
envelope → 0 (dotpm era), else 1 (native task store). `vault_version` is separate from the per-note `tmv`.
"""
from __future__ import annotations

from pathlib import Path

from . import CONTRACT_MAJOR, notes
from .errors import TmError

VAULT_VERSION = 1          # the vault shape this tool writes (design §3)
CONTRACT = "taskmem.contract/1.5"   # MCP tools + CLI (design §4.1); 1.0 = the frozen a2ac898 set, 1.2 `memory health`,
#                                     1.3 task claims (TASK LOCK: task_reserve/task_release, attach force/ticket, node=)
#                                     1.4 `tm hooks install|remove|status` (LEASE HOOK, CLI only)
#                                     1.5 kinds of work (WAVE GROUPS): wave_kind, `tm wave kind`, wave_open work_kind
RECORD = Path("TaskMem/_meta/vault.md")
RECORD_BODY = ("Vault version record, written by `tm upgrade`. Do not edit by hand: "
               "`tm upgrade` (dry run) shows the version and pending steps.\n")
_ENVELOPE = ("tmv", "kind", "rev")
_cache: dict[str, tuple[tuple[int, int], dict | None]] = {}


def record_path(vault: Path) -> Path:
    return Path(vault) / RECORD


def read_record(vault: Path) -> dict | None:
    """{"vault_version": int, "applied": [...]} or None when there is no record. A record that does not parse
    or has no integer vault_version is E_SCHEMA (never guessed)."""
    p = record_path(vault)
    try:
        st = p.stat()
    except FileNotFoundError:
        return None
    key, sig = str(p), (st.st_mtime_ns, st.st_size)
    hit = _cache.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    try:
        meta = notes.parse(p.read_text(encoding="utf-8"), p).meta
    except (OSError, UnicodeDecodeError, notes.FrontmatterError) as exc:
        raise TmError("E_SCHEMA", f"{RECORD}: unreadable vault record ({exc})") from None
    version = meta.get("vault_version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        raise TmError("E_SCHEMA", f"{RECORD}: vault_version must be a non-negative integer, not {version!r}")
    rec = {"vault_version": version, "applied": list(meta.get("applied") or [])}
    _cache[key] = (sig, rec)
    return rec


def write_record(store, version: int, applied: list[dict]) -> Path:
    """Write the record (caller holds the store lock); an empty `applied` removes it (the vault is then
    inferred again, so a full revert leaves no trace)."""
    p = record_path(store.vault)
    if not applied:
        p.unlink(missing_ok=True)
        return p
    store.atomic_write(p, notes.serialize({"vault_version": version, "applied": applied}, RECORD_BODY))
    return p


def infer(vault: Path) -> dict:
    """Inspect the notes: {"version", "task_notes", "bare", "partial", "newer_tmv"} (paths capped at 20)."""
    from .tasknotes import kind_of
    from .vault import load
    idx = load(Path(vault), other_notes=False)
    bare, partial, newer, total = [], [], [], 0
    for item in idx.task_files:
        if item.kind == "file" or kind_of(item.meta) is None:
            continue
        total += 1
        have = [k for k in _ENVELOPE if k in item.meta]
        if not have:
            bare.append(item.path)
        elif len(have) < len(_ENVELOPE):
            partial.append(item.path)
        if _newer(item.meta):
            newer.append(item.path)
    newer += [idx.rel(n.path) for n in idx.tm.values() if _newer(n.meta)]
    return {"version": 0 if bare or partial else 1, "task_notes": total, "bare": len(bare),
            "partial": partial[:20], "newer_tmv": newer[:20]}


def _newer(meta: dict) -> bool:
    tmv = meta.get("tmv")
    return isinstance(tmv, int) and tmv > CONTRACT_MAJOR


def check_writable(vault: Path) -> None:
    """E_CONTRACT_VERSION when the recorded vault version is newer than this tool (design §3.1). Reads the
    record only (cached by mtime and size), never infers. A long-lived MCP server older than a just-upgraded
    vault stops here at its next write."""
    rec = read_record(vault)
    if rec and rec["vault_version"] > VAULT_VERSION:
        raise TmError("E_CONTRACT_VERSION",
                      f"vault version {rec['vault_version']} is newer than this tool ({VAULT_VERSION}); nothing was "
                      "written. Update TaskMem, then reconnect `taskmem` with /mcp", **versions(vault))


def writable(vault: Path) -> bool:
    """False when check_writable would refuse (for read paths that write only incidentally)."""
    try:
        check_writable(vault)
    except TmError:
        return False
    return True


def finding(vault: Path) -> tuple[str, str, str] | None:
    """(code, severity, message) of the vault version for `validate`, or None when it is current/absent."""
    try:
        rec = read_record(vault)
    except TmError as exc:
        return ("E_SCHEMA", "error", exc.message)
    if not rec or rec["vault_version"] == VAULT_VERSION:
        return None
    if rec["vault_version"] > VAULT_VERSION:
        return ("E_CONTRACT_VERSION", "error",
                f"vault version {rec['vault_version']} is newer than this tool ({VAULT_VERSION}): update TaskMem")
    return ("W_VAULT_OLD", "warning", f"vault version {rec['vault_version']} < {VAULT_VERSION}: run `tm upgrade`")


def versions(vault: Path | None = None) -> dict:
    """What this tool speaks, plus the vault's recorded version when a vault is given (for reports)."""
    from .. import __version__
    from .ops.graph_export import CONTRACT as GRAPH
    out = {"taskmem": __version__, "contract": CONTRACT, "tmv": CONTRACT_MAJOR,
           "vault_version": VAULT_VERSION, "graph": GRAPH}
    if vault is not None:
        try:
            rec = read_record(vault)
        except TmError:
            rec = None
        out["vault_recorded"] = rec["vault_version"] if rec else None
    return out
