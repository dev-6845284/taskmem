"""The vault registry `~/.taskmem/vaults.json` (docs/vaults.md): named vaults, which of them are private and
who may use those, and which vault a folder uses by default.

    {"version": 1, "default": "main", "strict": false,
     "vaults": {"main":   {"path": "~/vaults/main"},
                "client": {"path": "~/vaults/client", "private": true,
                           "allow": ["~/work/client", "orca-repo:3f2a", "bot:~/bots/clientbot"]},
                "laptop": {"backend": "ssh", "host": "me@pc", "path": "~/vaults/main", "tm": "~/taskmem/.venv/bin/tm"}},
     "bind": {"~/work/client": "client"}}

The file lives next to route.json (TASKMEM_ROUTE_HOME overrides the folder). No file means no registry: every
command behaves as before. This module reads, checks and writes the file; `vault_resolve` picks a vault from it.
Writes are atomic (temp file + replace, mode 600) and keep the previous file as `vaults.json.bak`.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path, PurePath

from .errors import TmError

VERSION = 1
FILE = "vaults.json"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
BACKENDS = ("local", "ssh", "broker")
TOP_KEYS = {"version", "default", "strict", "vaults", "bind"}
VAULT_KEYS = {"path", "backend", "private", "allow", "host", "tm", "mcp"}
ORCA = "orca-repo:"
BOT = "bot:"
LAUNCHED_BY = "TASKMEM_LAUNCHED_BY"


def registry_path() -> Path:
    """`vaults.json` in the folder of tm-route's route.json (TASKMEM_ROUTE_HOME, else ~/.taskmem)."""
    from ..route import home
    return home() / FILE


def empty() -> dict:
    return {"version": VERSION, "default": None, "strict": False, "vaults": {}, "bind": {}}


def load(path: Path | None = None) -> dict | None:
    """The registry with every key filled in, or None when the file does not exist. E_VAULT_REGISTRY when it
    cannot be read or is not valid (the message names each problem)."""
    import json
    file = path or registry_path()
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise TmError("E_VAULT_REGISTRY", f"cannot read {file}: {exc}", registry=str(file)) from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise TmError("E_VAULT_REGISTRY", f"{file} is not valid JSON: {exc}", registry=str(file)) from exc
    probs = problems(data)
    if probs:
        raise TmError("E_VAULT_REGISTRY", f"{file} is not a valid vault registry", registry=str(file), problems=probs)
    return {**empty(), **data}


def problems(data) -> list[str]:
    """Why `data` is not a valid registry (empty when it is)."""
    if not isinstance(data, dict):
        return ["the file must hold a JSON object"]
    out = [f"unknown key '{k}' (known: {', '.join(sorted(TOP_KEYS))})" for k in sorted(set(data) - TOP_KEYS)]
    if data.get("version") != VERSION:
        out.append(f"version must be {VERSION}")
    if not isinstance(data.get("strict", False), bool):
        out.append("strict must be true or false")
    vaults = data.get("vaults", {})
    if not isinstance(vaults, dict):
        return out + ["vaults must be an object of name -> vault"]
    for name, v in vaults.items():
        out += _vault_problems(name, v)
    default = data.get("default")
    if default is not None and default not in vaults:
        out.append(f"default '{default}' is not a vault in vaults")
    bind = data.get("bind", {})
    if not isinstance(bind, dict):
        return out + ["bind must be an object of folder -> vault name"]
    out += [f"bind '{f}': '{n}' is not a vault in vaults" for f, n in bind.items() if n not in vaults]
    return out


def _vault_problems(name, v) -> list[str]:
    if not isinstance(name, str) or not NAME_RE.match(name):
        return [f"vault name '{name}': use 1-48 of a-z 0-9 _ -, starting with a letter or digit"]
    if not isinstance(v, dict):
        return [f"vault '{name}' must be an object"]
    out = [f"vault '{name}': unknown key '{k}'" for k in sorted(set(v) - VAULT_KEYS)]
    if not isinstance(v.get("path"), str) or not v["path"].strip():
        out.append(f"vault '{name}': path is required")
    backend = v.get("backend", "local")
    if backend not in BACKENDS:
        out.append(f"vault '{name}': backend must be one of {', '.join(BACKENDS)}")
    if backend == "ssh" and not isinstance(v.get("host"), str):
        out.append(f"vault '{name}': an ssh vault needs host")
    if not isinstance(v.get("private", False), bool):
        out.append(f"vault '{name}': private must be true or false")
    allow = v.get("allow", [])
    if not isinstance(allow, list):
        return out + [f"vault '{name}': allow must be a list"]
    out += [f"vault '{name}': {p}" for e in allow if (p := allow_problem(e))]
    return out


def allow_problem(entry) -> str | None:
    """Why `entry` is not a valid allow entry: a folder, `orca-repo:<id>` or `bot:<folder>`."""
    if not isinstance(entry, str) or not entry.strip():
        return f"allow entry {entry!r} must be a non-empty string"
    if entry.startswith(ORCA):
        return None if entry[len(ORCA):].strip() else f"allow entry '{entry}' needs a repo id after {ORCA}"
    folder = entry[len(BOT):] if entry.startswith(BOT) else entry
    if not (folder.startswith("~") or PurePath(folder).is_absolute()):
        return f"allow entry '{entry}': the folder must be absolute or start with ~"
    return None


# ---- paths ----------------------------------------------------------------------------------
def expand(folder: str) -> Path:
    """A registry folder on this machine: ~ expanded, made absolute, symlinks resolved."""
    return Path(folder).expanduser().resolve()


def norm_folder(folder: str) -> str:
    """How a folder given on the command line is stored: `~/…` stays as typed (portable), anything else is made
    absolute (a relative folder means the current folder)."""
    if folder.startswith("~"):
        return folder.rstrip("/\\") or "~"
    return str(expand(folder))


def norm_allow(entry: str) -> str:
    if entry.startswith(ORCA):
        return ORCA + entry[len(ORCA):].strip()
    if entry.startswith(BOT):
        return BOT + norm_folder(entry[len(BOT):])
    return norm_folder(entry)


def _key(p: Path) -> PurePath:
    return PurePath(os.path.normcase(str(p)))


def under(folder: Path, prefix: Path) -> bool:
    """`folder` is `prefix` or inside it (whole path parts, case-insensitive where the OS is)."""
    return _key(folder).is_relative_to(_key(prefix))


def longest_prefix(folders: list[Path], prefixes) -> str | None:
    """The registry folder in `prefixes` that holds one of `folders` with the most path parts, or None."""
    best, depth = None, -1
    for prefix in prefixes:
        p = expand(prefix)
        if any(under(f, p) for f in folders) and len(p.parts) > depth:
            best, depth = prefix, len(p.parts)
    return best


# ---- writes ---------------------------------------------------------------------------------
def save(reg: dict, path: Path | None = None) -> Path:
    """Check and write the registry atomically (mode 600); the previous file is kept as `<file>.bak`. Refused
    inside an MCP server's environment (TASKMEM_LAUNCHED_BY set): the owner edits the registry, agents don't."""
    import json
    if os.environ.get(LAUNCHED_BY):
        raise TmError("E_STATE", f"vault registry writes are refused when {LAUNCHED_BY} is set "
                                 "(inside an agent's TaskMem server); run `tm vault` from your own shell")
    probs = problems(reg)
    if probs:
        raise TmError("E_VAULT_REGISTRY", "refusing to write an invalid vault registry", problems=probs)
    file = path or registry_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{file.name}.", suffix=".tmp", dir=file.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(reg, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        if file.exists():
            shutil.copy2(file, file.with_name(file.name + ".bak"))
        os.replace(tmp, file)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return file


# ---- changes (on a loaded registry; the caller saves) -----------------------------------------
def vault(reg: dict, name: str) -> dict:
    if name not in reg["vaults"]:
        known = ", ".join(sorted(reg["vaults"])) or "none"
        raise TmError("E_VAULT_UNKNOWN", f"no vault '{name}' in the registry (known: {known})", vault=name)
    return reg["vaults"][name]


def add_vault(reg: dict, name: str, entry: dict, make_default: bool = False) -> dict:
    """Add a vault; the first one also becomes the default."""
    if not NAME_RE.match(name):
        raise TmError("E_SCHEMA", f"vault name '{name}': use 1-48 of a-z 0-9 _ -, starting with a letter or digit")
    if name in reg["vaults"]:
        raise TmError("E_STATE", f"vault '{name}' is already registered (`tm vault rm {name}` first)", vault=name)
    reg["vaults"][name] = entry
    if make_default or reg.get("default") is None:
        reg["default"] = name
    return reg


def remove_vault(reg: dict, name: str) -> list[str]:
    """Drop a vault, its binds and, if it was the default, the default. Returns the folders unbound."""
    vault(reg, name)
    del reg["vaults"][name]
    unbound = [f for f, n in reg["bind"].items() if n == name]
    for f in unbound:
        del reg["bind"][f]
    if reg.get("default") == name:
        reg["default"] = None
    return unbound


def allow(reg: dict, name: str, entry: str) -> bool:
    """Add an allow entry; False when it was already there."""
    v = vault(reg, name)
    entry = norm_allow(entry)
    if (prob := allow_problem(entry)) is not None:
        raise TmError("E_SCHEMA", prob)
    if entry in v.get("allow", []):
        return False
    v["allow"] = [*v.get("allow", []), entry]
    return True


def deny(reg: dict, name: str, entry: str) -> str:
    v = vault(reg, name)
    for e in (entry, norm_allow(entry)):
        if e in v.get("allow", []):
            v["allow"] = [x for x in v["allow"] if x != e]
            if not v["allow"]:
                del v["allow"]
            return e
    raise TmError("E_NOT_FOUND", f"vault '{name}' has no allow entry '{entry}'", allow=v.get("allow", []))


def bind(reg: dict, folder: str, name: str | None) -> str:
    """Bind a folder to a vault (None removes the bind). Returns the folder as stored."""
    stored = norm_folder(folder)
    if name is None:
        for f in (folder, stored):
            if f in reg["bind"]:
                del reg["bind"][f]
                return f
        raise TmError("E_NOT_FOUND", f"no bind for '{folder}'", bind=reg["bind"])
    vault(reg, name)
    reg["bind"][stored] = name
    return stored
