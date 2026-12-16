"""Task scoping (Design.md §6): the `tm-scope` block, size classes and split rules R1–R6. Pure.

tm metadata on dotpm tasks travels only in tags and in a fenced `tm-scope` block in the task
description (§3.1, §15 item 7); this module reads and renders that block.
"""
from __future__ import annotations

import re

import yaml

from ..errors import TmError

SIZES = ("S", "M", "L", "XL")
SIZE_LIMITS = {"S": (30, 0.5), "M": (80, 1.5), "L": (150, 3.0)}   # (est_calls, est_hours) upper bounds
SPLIT_HOURS, SPLIT_CALLS = 2.0, 120
SCOPE_KEYS = ("deliverables", "modules", "external", "unknowns", "est_calls", "est_hours", "envs", "layers")
SCOPE_DOC = ("Scope keys (all optional, others are E_SCHEMA; size is derived): deliverables (int), "
             "modules (list of module/path names, or an int count), external (list of external steps such as "
             "paid runs or waits, or an int count; 0 = none), unknowns (int), est_calls (int), est_hours "
             "(number), envs (list, e.g. dev, prod), layers (list: frontend, backend).")
_SCOPE_RE = re.compile(r"```tm-scope\s*\n(.*?)\n```", re.S)
_FRONT = {"frontend", "front", "ui", "web", "client", "components", "pages", "static", "templates", "css"}
_BACK = {"backend", "back", "api", "server", "db", "models", "services", "worker", "pipeline"}


# ---- scope block -----------------------------------------------------------------------------
def parse_scope(description: str | None) -> dict | None:
    """The `tm-scope` block of a task description as a dict, or None when there is none."""
    m = _SCOPE_RE.search(description or "")
    if not m:
        return None
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError as exc:
        raise TmError("E_SCHEMA", f"tm-scope block is not valid YAML: {exc}") from None
    return data if isinstance(data, dict) else {}


def _as_list(v) -> list:
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def _names_or_count(scope: dict, key: str) -> list[str] | int:
    """`modules` / `external`: a list of names, or a count. An int is a count (`external: 0` = none,
    `modules: 6` = six modules); so are a numeric string and a list holding one numeric string (older
    notes store `modules: ['20']`). A bare non-numeric string is one name. Other types: E_SCHEMA."""
    v = scope.get(key)
    if v is None or v == "":
        return []
    if isinstance(v, bool) or not isinstance(v, (int, float, str, list, tuple)):
        raise TmError("E_SCHEMA", f"tm-scope {key}: {v!r} must be a count (int) or a list of names")
    if isinstance(v, float):
        if not v.is_integer():
            raise TmError("E_SCHEMA", f"tm-scope {key}: {v!r} must be a whole count or a list of names")
        v = int(v)
    if isinstance(v, (list, tuple)) and len(v) == 1 and not isinstance(v[0], bool) \
            and isinstance(v[0], (int, str)) and str(v[0]).strip().isdigit():
        v = v[0]
    if isinstance(v, str):
        v = int(v.strip()) if v.strip().isdigit() else [v]
    if isinstance(v, int):
        if v < 0:
            raise TmError("E_SCHEMA", f"tm-scope {key}: {v} is a negative count")
        return v
    for x in v:
        if isinstance(x, (dict, list, tuple)) or isinstance(x, bool) or x is None:
            raise TmError("E_SCHEMA", f"tm-scope {key}: item {x!r} is not a name")
    return [str(x) for x in v]


def count_of(v: list | int | None) -> int:
    """Number of modules / external steps whether stored as names or as a count."""
    return v if isinstance(v, int) else len(v or [])


def _num(scope: dict, key: str, cast):
    v = scope.get(key)
    if v is None or v == "":
        return None
    try:
        return cast(v)
    except (TypeError, ValueError):
        raise TmError("E_SCHEMA", f"tm-scope {key}: {v!r} is not a number") from None


def normalize_scope(scope: dict | None) -> dict:
    """Known keys only, typed; `size` is always derived, never taken from the input."""
    scope = dict(scope or {})
    unknown = sorted(set(scope) - set(SCOPE_KEYS) - {"size"})
    if unknown:
        raise TmError("E_SCHEMA", f"tm-scope: unknown keys {unknown} (allowed: {list(SCOPE_KEYS)})")
    out = {
        "deliverables": _num(scope, "deliverables", int),
        "modules": _names_or_count(scope, "modules"),
        "external": _names_or_count(scope, "external"),
        "unknowns": _num(scope, "unknowns", int),
        "est_calls": _num(scope, "est_calls", int),
        "est_hours": _num(scope, "est_hours", float),
    }
    for key in ("envs", "layers"):
        if scope.get(key) is not None:
            out[key] = [str(x).lower() for x in _as_list(scope[key])]
    return out


def size_of(calls: int | None, hours: float | None) -> str:
    c, h = calls or 0, hours or 0.0
    for s in ("S", "M", "L"):
        lc, lh = SIZE_LIMITS[s]
        if c <= lc and h <= lh:
            return s
    return "XL"


def _packages(modules: list[str] | int) -> set[str]:
    out = set()
    if isinstance(modules, int):        # a bare count names no packages
        return out
    for m in modules:
        parts = [p for p in re.split(r"[/.\\]", m.strip("/")) if p]
        if parts:
            out.add("/".join(parts[:2]))
    return out


def _layers(scope: dict) -> set[str]:
    if scope.get("layers"):
        return {x for x in scope["layers"] if x in ("frontend", "backend")}
    found = set()
    for m in scope["modules"] if isinstance(scope["modules"], list) else []:
        words = set(re.findall(r"[a-z]+", m.lower()))
        if words & _FRONT:
            found.add("frontend")
        if words & _BACK:
            found.add("backend")
    return found


def _split_reasons(s: dict, size: str) -> list[str]:
    """Split rules R1–R6 (§6) that fire for a normalised scope."""
    d, u, c, h = s["deliverables"] or 0, s["unknowns"] or 0, s["est_calls"], s["est_hours"]
    reasons = []
    if d >= 3:
        reasons.append(f"R1: {d} deliverables (≥ 3)")
    if (h or 0) > SPLIT_HOURS or (c or 0) > SPLIT_CALLS:
        reasons.append(f"R2: size {size} (est_hours {h}, est_calls {c}; "
                       f"split above {SPLIT_HOURS} h or {SPLIT_CALLS} calls)")
    if count_of(s["external"]) and count_of(s["modules"]):
        ext = s["external"] if isinstance(s["external"], list) else f"{s['external']} external step(s)"
        reasons.append(f"R3: external step(s) {ext} together with code work → a separate watch task")
    if u >= 2:
        reasons.append(f"R4: {u} unknowns (≥ 2) → a probe task first")
    pk = _packages(s["modules"])
    if len(pk) > 2:
        reasons.append(f"R5: modules span {len(pk)} packages ({sorted(pk)})")
    elif _layers(s) == {"frontend", "backend"}:
        reasons.append("R5: both backend and frontend")
    if {"dev", "prod"} <= set(s.get("envs") or []):
        reasons.append("R6: both DEV and PROD steps → PROD promotion is its own task")
    return reasons


def task_scope(scope_draft: dict | str | None = None, *, description: str | None = None,
               title: str | None = None) -> dict:
    """§6: size class and split rules R1–R6. Pure. `scope_draft` is a dict, or a description
    (str) holding a tm-scope block. Returns {size, split, reasons[], signals, warnings[], template?}."""
    if isinstance(scope_draft, str):
        description, scope_draft = scope_draft, None
    if scope_draft is None:
        scope_draft = parse_scope(description)
        if scope_draft is None:
            raise TmError("E_SCOPE", "no tm-scope block in the task description and no scope_draft given")
    s = normalize_scope(scope_draft)
    c, h = s["est_calls"], s["est_hours"]
    size = size_of(c, h)
    warnings = []
    if c is None and h is None:
        warnings.append("W_SCOPE no est_calls/est_hours: size is a guess (S); add an estimate")
    if s["deliverables"] is None:
        warnings.append("W_SCOPE no deliverables count")
    reasons = _split_reasons(s, size)
    out = {"size": size, "split": bool(reasons), "reasons": reasons,
           "signals": {"D": s["deliverables"] or 0, "F": s["modules"], "X": s["external"], "U": s["unknowns"] or 0,
                       "C": c, "H": h},
           "warnings": warnings, "scope": {**s, "size": size}}
    if reasons:
        out["template"] = split_template(s, title)
    return out


def split_template(scope: dict, title: str | None = None) -> list[dict]:
    """§6 split template P / Bk / W / V / R as a children skeleton for task_split. The caller fills
    in each deliverable and acceptance and corrects the estimates; titles get the parent's title
    as a suffix so they stay unique in the vault (F10)."""
    s = normalize_scope(scope)
    suffix = f" – {title}" if title else ""
    d = max(s.get("deliverables") or 1, 1)
    c, h = s.get("est_calls") or 0, s.get("est_hours") or 0.0
    per_c = max(int(c * 0.7 / d), 10) if c else None
    per_h = round(max(h * 0.7 / d, 0.25), 2) if h else None
    kids = []
    if s.get("unknowns"):
        kids.append({"key": "P", "title": f"P probe{suffix}", "deliverable": "Answers to unknowns U1..Un",
                     "acceptance": "each unknown answered with evidence", "depends_on_local": [],
                     "scope": {"deliverables": 1, "unknowns": s["unknowns"], "est_calls": 20, "est_hours": 0.5}})
    bkeys = []
    mods = s.get("modules") or []
    for k in range(1, d + 1):
        key = f"B{k}"
        bkeys.append(key)
        kids.append({"key": key, "title": f"B{k} build{suffix}", "deliverable": "…",
                     "acceptance": "…", "depends_on_local": ["P"] if s.get("unknowns") else [],
                     "scope": {"deliverables": 1, "modules": mods, "est_calls": per_c, "est_hours": per_h}})
    ext = s.get("external")
    if count_of(ext):
        what = ", ".join(ext) if isinstance(ext, list) else f"{ext} external step(s)"
        kids.append({"key": "W", "title": f"W watch{suffix}",
                     "deliverable": f"external step done: {what}",
                     "acceptance": "the run finished and its output is checked", "depends_on_local": [bkeys[-1]],
                     "scope": {"deliverables": 1, "external": s["external"], "est_calls": 15, "est_hours": 0.5}})
    kids.append({"key": "V", "title": f"V verify{suffix}", "deliverable": "tests and acceptance pass, parts integrated",
                 "acceptance": "…", "depends_on_local": bkeys + (["W"] if count_of(ext) else []),
                 "scope": {"deliverables": 1, "modules": mods, "est_calls": 40, "est_hours": 0.75}})
    prod = {"dev", "prod"} <= set(s.get("envs") or [])
    kids.append({"key": "R", "title": f"R {'promote to PROD' if prod else 'report'}{suffix}",
                 "deliverable": "promoted to PROD and reported" if prod else "findings reported to the user",
                 "acceptance": "…", "depends_on_local": ["V"],
                 "scope": {"deliverables": 1, "est_calls": 20, "est_hours": 0.5,
                           **({"envs": ["prod"]} if prod else {})}})
    return kids


def render_scope(scope: dict) -> str:
    s = normalize_scope(scope)
    s["size"] = size_of(s["est_calls"], s["est_hours"])
    keep = {k: v for k, v in s.items() if v is not None and v != []}
    body = yaml.safe_dump(keep, allow_unicode=True, sort_keys=False, default_flow_style=None).strip()
    return f"```tm-scope\n{body}\n```"


def render_description(deliverable: str, acceptance: str, scope: dict, extra: str | None = None) -> str:
    parts = [f"**Deliverable:** {deliverable.strip()}", f"**Acceptance:** {acceptance.strip()}"]
    if extra and extra.strip():
        parts.append(extra.strip())
    parts.append(render_scope(scope))
    return "\n\n".join(parts) + "\n"
