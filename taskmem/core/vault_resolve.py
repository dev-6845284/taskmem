"""Which vault a context gets, and whether it may use it: the one resolver for `tm`, `taskmem-mcp` and hooks.

Context = folder (the `cwd` argument, else the process folder; a git worktree also counts as its main
repository, found with `git rev-parse --git-common-dir`) and Orca repo id (the part of ORCA_WORKSPACE_ID
before `::`). Order, first match wins:

1. explicit: `--vault <name|path>`: a registry name, a registered vault's path, or any other path;
2. TASKMEM_VAULT_NAME: a registry name;
3. the session's pinned vault name (`pinned`, given by the caller);
4. `bind`: the longest folder prefix holding the folder (a bind beats TASKMEM_VAULT, so an MCP entry with a
   fixed TASKMEM_VAULT still follows the registry);
5. TASKMEM_VAULT (then DOTPM_VAULT), read like `--vault`, as a fallback;
6. the registry's `default`.

Allowed = the vault is not private, or an `allow` entry matches (a folder holding the context folder, a
`bot:` folder, or `orca-repo:<id>`). A folder entry never matches when the folder is `/` or the home folder.
An unregistered path is allowed unless the registry says `"strict": true`. No registry file = no change: only
`--vault`, then TASKMEM_VAULT / DOTPM_VAULT apply, and the answer is the vault they gave before (the same holds
for a broken registry when one of them is set).
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import vaults as vr
from .errors import TmError

GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")
_LOAD = object()   # resolve(): read the registry file


@dataclass
class Context:
    cwd: str | None = None           # the folder as given
    folder: str | None = None        # absolute, symlinks resolved
    repo_folder: str | None = None   # the same place in the main repository when `folder` is in a linked worktree
    worktree: bool = False
    orca_repo: str | None = None
    orca_workspace: str | None = None

    def folders(self) -> list[Path]:
        return [Path(f) for f in dict.fromkeys((self.repo_folder, self.folder)) if f]

    def shown(self) -> str:
        return self.repo_folder or self.folder or "this context (no folder)"


def main_repo_folder(folder: Path) -> Path | None:
    """`folder` moved from a linked git worktree into its main repository (same relative place), or None when
    it is not in a linked worktree (or git is missing)."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_ENV_DROP}
    try:
        done = subprocess.run(["git", "-C", str(folder), "rev-parse", "--show-toplevel", "--git-common-dir"],
                              capture_output=True, text=True, timeout=5, env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = done.stdout.splitlines()
    if done.returncode or len(lines) < 2:
        return None
    top, common = Path(lines[0]).resolve(), (folder / lines[1]).resolve()
    if common.name != ".git" or common.parent == top:   # main checkout, bare repo or submodule
        return None
    try:
        return common.parent / folder.relative_to(top)
    except ValueError:
        return common.parent


def context(cwd: str | os.PathLike | None = None, env: dict | None = None, git: bool = True) -> Context:
    env = os.environ if env is None else env
    raw = str(cwd) if cwd is not None else os.getcwd()
    folder = Path(raw).expanduser().resolve()
    repo = main_repo_folder(folder) if git and folder.is_dir() else None
    ws = env.get("ORCA_WORKSPACE_ID") or None
    orca = ws.split("::", 1)[0].strip() or None if ws else None
    return Context(raw, str(folder), str(repo) if repo else None, repo is not None, orca, ws)


@dataclass
class Resolution:
    name: str | None                 # registry name; None for an unregistered path or no vault
    path: str | None                 # the vault folder (on the vault's host for an ssh vault)
    private: bool = False
    backend: str = "local"
    remote: dict | None = None       # ssh: host, tm, mcp
    registered: bool = False
    rule: str = "none"               # explicit | env | env-name | pin | bind | default | none
    source: str | None = None        # the option, variable or bind folder that decided
    allowed: bool = False
    reason: str = ""
    context: Context = field(default_factory=Context)
    registry: dict = field(default_factory=dict)   # path, exists, error

    def to_dict(self) -> dict:
        return asdict(self)

    def require(self) -> Path:
        """The local vault folder, or the refusal as a TmError (for callers that open the vault)."""
        if self.path is None:
            raise TmError("E_VAULT_UNKNOWN", self.reason)
        if not self.allowed:
            raise TmError("E_VAULT_DENIED", self.reason, vault=self.name, folder=self.context.shown())
        return vr.expand(self.path)


def _vault_result(reg: dict, name: str, rule: str, source: str | None) -> Resolution:
    v = reg["vaults"][name]
    backend = v.get("backend", "local")
    path = v["path"] if backend != "local" else str(vr.expand(v["path"]))
    remote = {k: v.get(k) for k in ("host", "tm", "mcp")} if backend == "ssh" else None
    return Resolution(name, path, bool(v.get("private")), backend, remote, True, rule, source)


def _by_value(reg: dict | None, value: str, rule: str, source: str) -> Resolution:
    """--vault / TASKMEM_VAULT: a registry name, a registered local vault's path, or any other path."""
    if reg and value in reg["vaults"]:
        return _vault_result(reg, value, rule, source)
    path = vr.expand(value)
    for name, v in (reg or {}).get("vaults", {}).items():
        if v.get("backend", "local") == "local" and vr.expand(v["path"]) == path:
            return _vault_result(reg, name, rule, source)
    return Resolution(None, str(path), rule=rule, source=source)


def _named(reg: dict | None, name: str, rule: str, source: str) -> Resolution:
    if reg is None:
        raise TmError("E_VAULT_UNKNOWN", f"{source} names vault '{name}' but there is no vault registry "
                                         f"({vr.registry_path()})", vault=name)
    vr.vault(reg, name)
    return _vault_result(reg, name, rule, source)


def _env_path(reg, env) -> Resolution | None:
    for var in ("TASKMEM_VAULT", "DOTPM_VAULT"):
        if env.get(var):
            return _by_value(reg, env[var], "env", var)
    return None


def _pick(reg, ctx: Context, explicit, pinned, env) -> Resolution:
    if explicit:
        return _by_value(reg, str(explicit), "explicit", "--vault")
    if reg is None and (found := _env_path(None, env)):   # no registry: TASKMEM_VAULT as before
        return found
    if env.get("TASKMEM_VAULT_NAME"):
        return _named(reg, env["TASKMEM_VAULT_NAME"], "env-name", "TASKMEM_VAULT_NAME")
    if pinned:
        return _named(reg, pinned, "pin", "session")
    if reg is None:
        return Resolution(None, None, reason="no vault: pass --vault, set TASKMEM_VAULT or register one "
                                             "with `tm vault add`")
    bound = vr.longest_prefix(ctx.folders(), reg["bind"])
    if bound is not None:
        return _vault_result(reg, reg["bind"][bound], "bind", bound)
    if found := _env_path(reg, env):
        return found
    if reg.get("default"):
        return _vault_result(reg, reg["default"], "default", "default")
    return Resolution(None, None, reason="no vault: no bind matches this folder and the registry has no default")


def _too_broad(folder: Path) -> bool:
    return folder == Path(folder.anchor) or folder == Path.home().resolve()


def allow_match(entries: list[str], ctx: Context) -> str | None:
    """The first allow entry that lets this context in, or None."""
    folders = [f for f in ctx.folders() if not _too_broad(f)]
    for entry in entries:
        if entry.startswith(vr.ORCA):
            if ctx.orca_repo and entry[len(vr.ORCA):] == ctx.orca_repo:
                return entry
            continue
        prefix = vr.expand(entry[len(vr.BOT):] if entry.startswith(vr.BOT) else entry)
        if any(vr.under(f, prefix) for f in folders):
            return entry
    return None


def _decide(res: Resolution, reg: dict | None, ctx: Context) -> None:
    if res.path is None:
        return
    if res.name is None:
        strict = bool(reg and reg.get("strict"))
        res.allowed = not strict
        res.reason = ("not in the vault registry and strict mode is on" if strict
                      else "not in the vault registry (allowed: strict mode is off)" if reg else "no vault registry")
        return
    if not res.private:
        res.allowed, res.reason = True, "not private"
        return
    entry = allow_match(reg["vaults"][res.name].get("allow", []), ctx)
    if entry:
        res.allowed, res.reason = True, f"private; allowed by {entry}"
        return
    hint = ctx.repo_folder or ctx.folder or "<folder>"
    res.reason = (f"vault '{res.name}' is private and not allowed for {ctx.shown()} "
                  f"(run `tm vault allow {res.name} {hint}` as the owner)")


def resolve(*, explicit: str | None = None, cwd: str | os.PathLike | None = None, pinned: str | None = None,
            env: dict | None = None, registry=_LOAD, registry_file: Path | None = None) -> Resolution:
    """The vault for this context and whether it may use it (never raises for a denial: see `require`).
    E_VAULT_UNKNOWN for a name not in the registry; E_VAULT_REGISTRY for a broken registry unless an explicit
    path or TASKMEM_VAULT decides (that path is then used as before, with the error in `registry.error`)."""
    env = os.environ if env is None else env
    file = registry_file or vr.registry_path()
    error = None
    try:
        reg = vr.load(file) if registry is _LOAD else registry
    except TmError as exc:
        reg, error = None, exc
    ctx = context(cwd, env, git=reg is not None)
    if error and not (explicit or env.get("TASKMEM_VAULT") or env.get("DOTPM_VAULT")):
        raise error
    res = _pick(reg, ctx, explicit, pinned, env)
    res.context = ctx
    res.registry = {"path": str(file), "exists": reg is not None or error is not None,
                    "error": error.to_dict() if error else None}
    _decide(res, reg, ctx)
    if error:
        res.reason += f"; the vault registry is broken ({error.message}), so {res.source} is used as before"
    return res
