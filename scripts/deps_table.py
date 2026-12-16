#!/usr/bin/env python3
"""Dependency table for TaskMem, from uv.lock (stdlib only).

Reads uv.lock, splits the locked packages into runtime and dev, looks up the latest
version and licence on PyPI and the advisories on OSV.dev, and writes
docs/dependencies.md. With --snapshot it also writes a GitHub dependency-submission
snapshot (no network needed for that part with --offline).

Runtime: everything reachable from the project's own dependencies (transitive ones
included) and from non-dev extras. Dev: what only the dev extras or dependency groups
pull in.

Exit status: 0 no runtime advisory, 1 at least one runtime advisory (dev advisories
are warnings only), 2 the advisory lookup failed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

PYPI = "https://pypi.org/pypi"
OSV_BATCH = "https://api.osv.dev/v1/querybatch"
OSV_VULN = "https://api.osv.dev/v1/vulns"
DEV_EXTRAS = {"dev", "test", "tests", "lint", "docs", "typing"}
USER_AGENT = "taskmem-deps-table/1"
DETECTOR = {"name": "taskmem-deps-table", "version": "1",
            "url": "https://github.com/dev-6845284/taskmem/blob/main/scripts/deps_table.py"}


@dataclass
class Package:
    name: str
    version: str
    scope: str = "dev"            # runtime | dev
    direct: bool = False
    deps: list[str] = field(default_factory=list)
    latest: str = "?"
    licence: str = "?"
    advisories: list[dict] = field(default_factory=list)


# ---- lock parsing and classification ------------------------------------------------

def load_lock(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _root(lock: dict, project: str | None) -> dict:
    for pkg in lock.get("package", []):
        src = pkg.get("source", {})
        if (project and pkg["name"] == project) or (not project and (src.get("editable") == "." or
                                                                     src.get("virtual") == ".")):
            return pkg
    raise SystemExit(f"deps_table: project package {project or '(source = .)'} not found in uv.lock")


def _edges(entries: list[dict]) -> list[tuple[str, list[str]]]:
    return [(e["name"], list(e.get("extra", []))) for e in entries]


def _walk(lock_by_name: dict[str, dict], start: list[tuple[str, list[str]]]) -> set[str]:
    """Names reachable from start, following each package's dependencies and requested extras."""
    seen: set[str] = set()
    todo = list(start)
    while todo:
        name, extras = todo.pop()
        pkg = lock_by_name.get(name)
        if pkg is None:
            continue
        key_new = name not in seen
        seen.add(name)
        if key_new:
            todo += _edges(pkg.get("dependencies", []))
        for extra in extras:
            todo += _edges(pkg.get("optional-dependencies", {}).get(extra, []))
    return seen


def classify(lock: dict, project: str | None = None, dev_extras: set[str] = DEV_EXTRAS) -> dict[str, Package]:
    """Locked third-party packages by name, each marked runtime or dev and direct or indirect."""
    by_name = {p["name"]: p for p in lock.get("package", [])}
    root = _root(lock, project)
    run_start = _edges(root.get("dependencies", []))
    dev_start: list[tuple[str, list[str]]] = []
    for extra, entries in root.get("optional-dependencies", {}).items():
        (dev_start if extra in dev_extras else run_start).extend(_edges(entries))
    for entries in root.get("dev-dependencies", {}).values():       # [dependency-groups]
        dev_start.extend(_edges(entries))
    runtime = _walk(by_name, run_start)
    dev = _walk(by_name, dev_start) - runtime
    direct = {n for n, _ in run_start + dev_start}
    out = {}
    for name in sorted((runtime | dev) - {root["name"]}):
        p = by_name[name]
        out[name] = Package(name, p.get("version", "?"), "runtime" if name in runtime else "dev", name in direct,
                            sorted({d["name"] for d in p.get("dependencies", [])}))
    return out


# ---- network lookups (injected in tests) ---------------------------------------------

def http_json(url: str, body: dict | None = None, timeout: float = 30) -> dict:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _licence(info: dict) -> str:
    expr = (info.get("license_expression") or "").strip()
    if expr:
        return expr
    text = (info.get("license") or "").strip()
    if text and "\n" not in text and len(text) <= 40:
        return text
    trove = [c.split(" :: ")[-1] for c in info.get("classifiers", []) if c.startswith("License :: ")]
    return ", ".join(trove) if trove else ("see project" if text else "?")


def add_pypi(pkgs: dict[str, Package], fetch=http_json) -> None:
    for p in pkgs.values():
        try:
            p.latest = fetch(f"{PYPI}/{p.name}/json")["info"]["version"]
            p.licence = _licence(fetch(f"{PYPI}/{p.name}/{p.version}/json")["info"])
        except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
            print(f"deps_table: PyPI lookup failed for {p.name}: {exc}", file=sys.stderr)


def _fixed(vuln: dict, name: str) -> list[str]:
    fixed = []
    for aff in vuln.get("affected", []):
        if aff.get("package", {}).get("name", "").lower().replace("_", "-") != name:
            continue
        for rng in aff.get("ranges", []):
            fixed += [e["fixed"] for e in rng.get("events", []) if "fixed" in e]
    return sorted(set(fixed))


def add_osv(pkgs: dict[str, Package], fetch=http_json) -> None:
    """Fill advisories from OSV.dev; raises on a failed batch query (the caller exits 2)."""
    order = list(pkgs.values())
    queries = [{"package": {"name": p.name, "ecosystem": "PyPI"}, "version": p.version} for p in order]
    results = fetch(OSV_BATCH, {"queries": queries}).get("results", [])
    for p, res in zip(order, results, strict=False):
        for v in res.get("vulns", []) or []:
            try:
                full = fetch(f"{OSV_VULN}/{v['id']}")
            except (urllib.error.URLError, OSError, ValueError):
                full = {"id": v["id"]}
            p.advisories.append({"id": v["id"], "summary": (full.get("summary") or "").strip(),
                                 "aliases": full.get("aliases", []), "fixed": _fixed(full, p.name)})


# ---- outputs -------------------------------------------------------------------------

def _adv_links(p: Package) -> str:
    return ", ".join(f"[{a['id']}](https://osv.dev/vulnerability/{a['id']})" for a in p.advisories) or "none"


def _row(p: Package) -> str:
    latest = p.latest if p.latest in ("?", p.version) else f"**{p.latest}**"
    kind = "direct" if p.direct else "transitive"
    return f"| {p.name} | {p.version} | {latest} | {p.scope} | {kind} | {p.licence} | {_adv_links(p)} |"


def render_markdown(pkgs: dict[str, Package], today: str) -> str:
    run = [p for p in pkgs.values() if p.scope == "runtime"]
    dev = [p for p in pkgs.values() if p.scope == "dev"]
    hits = [p for p in pkgs.values() if p.advisories]
    lines = [
        "# Dependencies", "",
        f"Generated {today} by `scripts/deps_table.py` from `uv.lock` (do not edit by hand; run "
        "`python scripts/deps_table.py` to refresh).", "",
        f"{len(pkgs)} locked packages: {len(run)} runtime, {len(dev)} dev. "
        f"Advisories: {sum(len(p.advisories) for p in run)} runtime, {sum(len(p.advisories) for p in dev)} dev.", "",
        "Legend:", "",
        "- **Scope**: `runtime` is installed with `pip install taskmem` (direct or pulled in by one); "
        "`dev` is only for tests and lint (the `dev` extra).",
        "- **Kind**: `direct` is listed in `pyproject.toml`; `transitive` comes in through another package.",
        "- **Latest**: newest release on PyPI; **bold** when newer than the locked version.",
        "- **Licence**: from the locked release's PyPI metadata (licence expression, else the licence classifiers).",
        "- **Advisories**: known vulnerabilities for the locked version on [OSV.dev](https://osv.dev) "
        "(PyPI ecosystem). A runtime advisory fails CI; a dev advisory is a warning.", "",
        "| Package | Locked | Latest | Scope | Kind | Licence | Advisories |",
        "|---|---|---|---|---|---|---|",
    ]
    lines += [_row(p) for p in sorted(pkgs.values(), key=lambda p: (p.scope != "runtime", p.name))]
    if hits:
        lines += ["", "## Advisories", ""]
        for p in hits:
            for a in p.advisories:
                fix = ", ".join(a["fixed"]) or "no fixed version listed"
                alias = f" ({', '.join(a['aliases'])})" if a["aliases"] else ""
                lines.append(f"- {p.name} {p.version} ({p.scope}): [{a['id']}](https://osv.dev/vulnerability/"
                             f"{a['id']}){alias} {a['summary']} Fixed in: {fix}.")
    return "\n".join(lines) + "\n"


def purl(name: str, version: str) -> str:
    return f"pkg:pypi/{name.lower().replace('_', '-')}@{version}"


def snapshot(pkgs: dict[str, Package], sha: str, ref: str, run_id: str, now: str) -> dict:
    """GitHub dependency-submission snapshot (POST /repos/{owner}/{repo}/dependency-graph/snapshots)."""
    resolved = {}
    for p in pkgs.values():
        resolved[p.name] = {
            "package_url": purl(p.name, p.version),
            "relationship": "direct" if p.direct else "indirect",
            "scope": "runtime" if p.scope == "runtime" else "development",
            "dependencies": [purl(d, pkgs[d].version) for d in p.deps if d in pkgs],
        }
    return {
        "version": 0, "sha": sha, "ref": ref,
        "job": {"correlator": "deps-table_uv-lock", "id": run_id or "local"},
        "detector": DETECTOR, "scanned": now,
        "manifests": {"uv.lock": {"name": "uv.lock", "file": {"source_location": "uv.lock"}, "resolved": resolved}},
    }


# ---- CLI -----------------------------------------------------------------------------

def _args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lock", type=Path, default=Path("uv.lock"))
    ap.add_argument("--out", type=Path, default=Path("docs/dependencies.md"), help="markdown table to write")
    ap.add_argument("--snapshot", type=Path, help="also write a GitHub dependency-submission snapshot here")
    ap.add_argument("--offline", action="store_true", help="skip PyPI and OSV (only --snapshot is useful then)")
    ap.add_argument("--project", help="project name in uv.lock (default: the package with source = '.')")
    return ap.parse_args(argv)


def _report(pkgs: dict[str, Package]) -> int:
    status = 0
    for p in pkgs.values():
        for a in p.advisories:
            level = "error" if p.scope == "runtime" else "warning"
            print(f"{level}: {p.scope} advisory {a['id']} for {p.name} {p.version}: {a['summary']}")
            status = 1 if p.scope == "runtime" else status
    return status


def main(argv: list[str] | None = None, fetch=http_json) -> int:
    args = _args(argv)
    pkgs = classify(load_lock(args.lock), args.project)
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    if args.snapshot:
        snap = snapshot(pkgs, os.environ.get("GITHUB_SHA", ""), os.environ.get("GITHUB_REF", ""),
                        os.environ.get("GITHUB_RUN_ID", ""), now.isoformat().replace("+00:00", "Z"))
        args.snapshot.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.snapshot} ({len(pkgs)} packages)")
    if args.offline:
        return 0
    add_pypi(pkgs, fetch)
    try:
        add_osv(pkgs, fetch)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"deps_table: OSV lookup failed: {exc}", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_markdown(pkgs, now.date().isoformat()), encoding="utf-8", newline="\n")
    run = sum(p.scope == "runtime" for p in pkgs.values())
    print(f"wrote {args.out}: {len(pkgs)} packages ({run} runtime, {len(pkgs) - run} dev)")
    return _report(pkgs)


if __name__ == "__main__":
    sys.exit(main())
