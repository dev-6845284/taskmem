"""`tm vault list|add|rm|allow|deny|bind|default|resolve|import-route`: the vault registry (docs/vaults.md).

Every command takes `--json`. Writes change only `vaults.json` (atomic, previous file kept as `.bak`), never a
vault folder. `resolve` exits 0 whenever it answers; read `allowed` for the verdict.
"""
from __future__ import annotations

import argparse

from ..core import vault_resolve as rs
from ..core import vaults as vr
from ..core.errors import TmError
from .common import emit


def _load_or_new() -> dict:
    return vr.load() or vr.empty()


def _done(args, result: dict, line: str) -> int:
    if args.json:
        return emit(result)
    print(line)
    return 0


def _list(args, ctx) -> int:
    file = vr.registry_path()
    reg = vr.load()
    rows = []
    here = rs.context(args.cwd) if reg else None
    for name, v in sorted((reg or vr.empty())["vaults"].items()):
        backend = v.get("backend", "local")
        rows.append({"name": name, "path": v["path"], "backend": backend, "host": v.get("host"),
                     "private": bool(v.get("private")), "default": name == reg["default"],
                     "allow": v.get("allow", []), "bound": sorted(f for f, n in reg["bind"].items() if n == name),
                     "allowed_here": not v.get("private") or rs.allow_match(v.get("allow", []), here) is not None})
    res = {"registry": str(file), "exists": reg is not None, "default": (reg or {}).get("default"),
           "strict": bool((reg or {}).get("strict")), "vaults": rows}
    if args.json:
        return emit(res)
    if reg is None:
        print(f"no vault registry ({file}): TaskMem uses --vault / TASKMEM_VAULT. Add one with `tm vault add`.")
        return 0
    for r in rows:
        flags = [f for f, on in (("default", r["default"]), ("private", r["private"])) if on]
        if r["private"] and not r["allowed_here"]:
            flags.append("not allowed here")
        where = f"{r['host']}:{r['path']}" if r["backend"] == "ssh" else r["path"]
        print(f"{r['name']:16} {r['backend']:6} {where}" + (f"  [{', '.join(flags)}]" if flags else ""))
        for e in r["allow"]:
            print(f"{'':16} allow {e}")
        for f in r["bound"]:
            print(f"{'':16} bind  {f}")
    return 0


def _entry(args) -> dict:
    if args.ssh:
        entry = {"backend": "ssh", "host": args.ssh, "path": args.path}
        entry.update({k: getattr(args, k) for k in ("tm", "mcp") if getattr(args, k)})
    else:
        path = vr.norm_folder(args.path)
        if not vr.expand(path).is_dir():
            raise TmError("E_NOT_FOUND", f"vault folder {vr.expand(path)} does not exist (create it first)")
        entry = {"path": path}
    if args.private:
        entry["private"] = True
    return entry


def _add(args, ctx) -> int:
    reg = vr.add_vault(_load_or_new(), args.name, _entry(args), make_default=args.default)
    file = vr.save(reg)
    return _done(args, {"added": args.name, "vault": reg["vaults"][args.name], "default": reg["default"],
                        "registry": str(file)}, f"added vault {args.name} ({file})")


def _rm(args, ctx) -> int:
    reg = _load_or_new()
    unbound = vr.remove_vault(reg, args.name)
    file = vr.save(reg)
    note = f"; unbound {', '.join(unbound)}" if unbound else ""
    return _done(args, {"removed": args.name, "unbound": unbound, "default": reg["default"], "registry": str(file)},
                 f"removed vault {args.name} from the registry (its folder is untouched){note}")


def _allow(args, ctx) -> int:
    reg = _load_or_new()
    added = vr.allow(reg, args.name, args.entry)
    file = vr.save(reg) if added else vr.registry_path()
    v = reg["vaults"][args.name]
    note = "" if v.get("private") else f" (no effect until {args.name} is private)"
    return _done(args, {"vault": args.name, "allow": v.get("allow", []), "changed": added, "registry": str(file)},
                 f"{args.name} allows: {', '.join(v['allow'])}{note}")


def _deny(args, ctx) -> int:
    reg = _load_or_new()
    removed = vr.deny(reg, args.name, args.entry)
    file = vr.save(reg)
    return _done(args, {"vault": args.name, "removed": removed, "allow": reg["vaults"][args.name].get("allow", []),
                        "registry": str(file)}, f"{args.name} no longer allows {removed}")


def _bind(args, ctx) -> int:
    if (args.name is None) != args.clear:
        raise TmError("E_SCHEMA", "give a vault name, or --clear to remove the bind")
    reg = _load_or_new()
    folder = vr.bind(reg, args.folder, args.name)
    allowed = False
    if args.name and reg["vaults"][args.name].get("private"):   # binding a folder to a private vault lets it in
        allowed = vr.allow(reg, args.name, folder)
    file = vr.save(reg)
    line = f"{folder} -> {args.name}" + (" (also allowed)" if allowed else "") if args.name else f"unbound {folder}"
    return _done(args, {"folder": folder, "vault": args.name, "allow_added": allowed, "registry": str(file)}, line)


def _default(args, ctx) -> int:
    reg = _load_or_new()
    vr.vault(reg, args.name)
    reg["default"] = args.name
    file = vr.save(reg)
    return _done(args, {"default": args.name, "registry": str(file)}, f"default vault: {args.name}")


def _resolve(args, ctx) -> int:
    res = rs.resolve(explicit=args.vault, cwd=args.cwd).to_dict()
    if args.json:
        return emit(res)
    where = res["path"] or "-"
    print(f"vault {res['name'] or '(unregistered)'} at {where}" if res["path"] else res["reason"])
    if res["path"]:
        print(f"  by {res['rule']} ({res['source']}); {'allowed' if res['allowed'] else 'DENIED'}: {res['reason']}")
    c = res["context"]
    print(f"  folder {c['folder']}" + (f" (worktree of {c['repo_folder']})" if c["worktree"] else "")
          + (f", orca repo {c['orca_repo']}" if c["orca_repo"] else ""))
    return 0


def _import_route(args, ctx) -> int:
    from .. import route
    cfg = route.load()
    reg = _load_or_new()
    added, skipped = [], []
    local, remote = cfg.get("local") or {}, cfg.get("remote") or {}
    wanted = []
    if local.get("vault"):
        wanted.append((args.local_name, {"path": vr.norm_folder(local["vault"])}))
    if remote.get("host") and remote.get("vault"):
        entry = {"backend": "ssh", "host": remote["host"], "path": remote["vault"]}
        entry.update({k: remote[k] for k in ("tm", "mcp") if remote.get(k)})
        wanted.append((args.remote_name, entry))
    for name, entry in wanted:
        (skipped if name in reg["vaults"] else added).append(name)
        if name not in reg["vaults"]:
            vr.add_vault(reg, name, entry)
    mode_name = args.remote_name if cfg.get("mode") == "remote" else args.local_name
    if mode_name in added:
        reg["default"] = mode_name
    file = vr.save(reg) if added else vr.registry_path()
    res = {"route": str(route.config_path()), "added": added, "skipped": skipped, "default": reg["default"],
           "registry": str(file)}
    line = (f"added {', '.join(added) or 'nothing'} from {route.config_path()}"
            + (f"; already registered: {', '.join(skipped)}" if skipped else ""))
    return _done(args, res, line)


def register(sub) -> None:
    p = sub.add_parser("vault", help="the vault registry: named vaults, private vaults, folder binds")
    vs = p.add_subparsers(dest="verb", required=True)
    js = argparse.ArgumentParser(add_help=False)
    js.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print JSON")

    def cmd(name, func, help_):
        c = vs.add_parser(name, help=help_, parents=[js])
        c.set_defaults(func=func)
        return c

    c = cmd("list", _list, "registered vaults, binds and whether each is allowed here")
    c.add_argument("--cwd", help="folder to check 'allowed here' for (default: the current folder)")
    c = cmd("add", _add, "register a vault (never creates or changes the folder)")
    c.add_argument("name")
    c.add_argument("path", help="vault folder (on the SSH host for --ssh)")
    c.add_argument("--private", action="store_true", help="only allowed folders / Orca repos may use it")
    c.add_argument("--default", action="store_true", help="make it the default vault")
    c.add_argument("--ssh", metavar="HOST", help="the vault lives on HOST, reached over ssh")
    c.add_argument("--tm", help="tm on the SSH host")
    c.add_argument("--mcp", help="taskmem-mcp on the SSH host")
    cmd("rm", _rm, "drop a vault from the registry (its folder is untouched)").add_argument("name")
    for name, func, help_ in (("allow", _allow, "let a folder, bot:<folder> or orca-repo:<id> use a private vault"),
                              ("deny", _deny, "remove an allow entry")):
        c = cmd(name, func, help_)
        c.add_argument("name")
        c.add_argument("entry", help="folder, bot:<folder> or orca-repo:<id>")
    c = cmd("bind", _bind, "the vault a folder (and its subfolders, worktrees) uses by default")
    c.add_argument("folder")
    c.add_argument("name", nargs="?")
    c.add_argument("--clear", action="store_true", help="remove the folder's bind")
    cmd("default", _default, "set the default vault").add_argument("name")
    c = cmd("resolve", _resolve, "which vault this context gets, by which rule, and whether it is allowed")
    c.add_argument("--cwd", help="folder to resolve for (default: the current folder)")
    c.add_argument("--vault", default=argparse.SUPPRESS, help="as tm --vault: a vault name or path")
    c = cmd("import-route", _import_route, "register the vaults of tm-route's route.json")
    c.add_argument("--local-name", default="main", help="name for route.json's local vault (default: main)")
    c.add_argument("--remote-name", default="remote", help="name for its SSH vault (default: remote)")
