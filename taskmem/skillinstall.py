"""TaskMem's agent skills (`taskmem`, `taskmem-import`) in a client's skills folder, put there by `tm hooks install`.

The skills ship in the repo's `skill/` folder next to the `taskmem` package. Installing one makes
`<skills dir>/<name>` a symlink to that folder, so the skill follows every `git pull`. Where a symlink cannot be
made (Windows without developer mode) the folder is copied instead, with a marker file `.taskmem-skill.json`
holding a stamp (a hash of the skill's files): that marker is how a copy is known as TaskMem's, and how the
session-start hook (`outdated_warning`) sees that the copy is older than the shipped skill. It only warns: a copy
is refreshed only by `tm hooks install`.

Never touched: a folder or link that is not TaskMem's (no marker, link to something else), and a TaskMem link
that points at another checkout (`linked-elsewhere`). `remove` deletes only a link to this checkout or a marked copy.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

SKILLS = ("taskmem", "taskmem-import")
MARKER = ".taskmem-skill.json"
LABELS = {"linked": "linked", "copy-current": "up to date (copy)", "copy-outdated": "outdated copy",
          "missing": "missing", "linked-elsewhere": "linked to another TaskMem checkout (left alone)",
          "foreign": "not TaskMem's (left alone)", "unshipped": "not shipped with this tm"}


def shipped_root() -> Path | None:
    """The `skill/` folder shipped with this tm (repo checkout or editable install), else None."""
    root = Path(__file__).resolve().parent.parent / "skill"
    return root if (root / "taskmem" / "SKILL.md").is_file() else None


def user_skills_dir(client: str) -> Path:
    """The user-level skills folder: `$CODEX_HOME/skills` (~/.codex) or `$CLAUDE_CONFIG_DIR/skills` (~/.claude)."""
    var, default = ("CODEX_HOME", ".codex") if client == "codex" else ("CLAUDE_CONFIG_DIR", ".claude")
    base = os.environ.get(var)
    return (Path(base).expanduser() if base else Path.home() / default) / "skills"


def stamp(folder: Path) -> str:
    """Hash of a skill folder's files (relative path + bytes), the marker file left out."""
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file() and p.name != MARKER):
        h.update(f.relative_to(folder).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def _marker(dest: Path) -> dict | None:
    try:
        data = json.loads((dest / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _names_skill(folder: Path, name: str) -> bool:
    try:
        head = (folder / "SKILL.md").read_text(encoding="utf-8")[:400]
    except OSError:
        return False
    return f"\nname: {name}\n" in head.replace("\r\n", "\n")


def state(dest: Path, src: Path | None) -> str:
    """linked | copy-current | copy-outdated | missing | linked-elsewhere | foreign | unshipped."""
    if dest.is_symlink():
        if src is not None and dest.resolve() == src.resolve():
            return "linked"
        return "linked-elsewhere" if _names_skill(dest, dest.name) else "foreign"
    if not dest.exists():
        return "missing" if src is not None else "unshipped"
    mark = _marker(dest) if dest.is_dir() else None
    if mark is None:
        return "foreign"
    if src is None:
        return "unshipped"
    return "copy-current" if mark.get("stamp") == stamp(src) else "copy-outdated"


def status(skills_dir: Path, root: Path | None = None) -> dict:
    """Read-only: skill name -> {path, state, label}."""
    root = shipped_root() if root is None else root
    out = {}
    for name in SKILLS:
        src = root / name if root and (root / name / "SKILL.md").is_file() else None
        st = state(skills_dir / name, src)
        out[name] = {"path": str(skills_dir / name), "state": st, "label": LABELS[st]}
    return out


STATUS = {"linked": "linked", "copy-current": "current_copy", "copy-outdated": "outdated_copy",
          "missing": "missing", "linked-elsewhere": "linked_elsewhere", "foreign": "foreign", "unshipped": "unshipped"}


def skill_status(client: str, home: Path | str | None = None, skills_dir: Path | str | None = None,
                 root: Path | None = None) -> dict:
    """Read-only skill status for one client, for `tm hooks status` and setup checks. The skills folder is
    `skills_dir` when given, else `<home>/.codex/skills` / `<home>/.claude/skills` when `home` is given (a fake
    home for tests), else the user's (user_skills_dir: CODEX_HOME / CLAUDE_CONFIG_DIR). `status` is the
    `taskmem` skill's: linked | current_copy | outdated_copy | missing | foreign | linked_elsewhere | unshipped;
    `skills` has it per skill, with `path` and a human `label`."""
    if skills_dir is not None:
        base = Path(skills_dir).expanduser()
    elif home is not None:
        base = Path(home).expanduser() / (".codex" if client == "codex" else ".claude") / "skills"
    else:
        base = user_skills_dir(client)
    per = {name: {"status": STATUS[i["state"]], "path": i["path"], "label": i["label"]}
           for name, i in status(base, root).items()}
    return {"client": client, "skills_dir": str(base), "status": per["taskmem"]["status"], "skills": per}


def _copy(src: Path, dest: Path) -> None:
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", MARKER))
    (dest / MARKER).write_text(json.dumps({"source": str(src), "stamp": stamp(src)}, indent=1) + "\n",
                               encoding="utf-8")


def _place(src: Path, dest: Path, link: bool) -> str:
    """Make dest a link to src ('link'), or a marked copy when links fail ('copy')."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if link:
        try:
            os.symlink(src, dest, target_is_directory=True)
            return "link"
        except (OSError, NotImplementedError):
            pass
    _copy(src, dest)
    return "copy"


def _drop(dest: Path, st: str) -> None:
    if st == "linked":
        dest.unlink()
    else:
        shutil.rmtree(dest)


def install(skills_dir: Path, dry_run: bool = False, root: Path | None = None, link: bool = True) -> list[dict]:
    """Install each shipped skill. Result per skill: {name, path, state (before), action}; action is one of
    link, copy, update (an outdated copy replaced), none (already right) or skip (not ours / not shipped)."""
    root = shipped_root() if root is None else root
    out = []
    for name, info in status(skills_dir, root).items():
        st, dest = info["state"], skills_dir / name
        action = {"missing": "link", "copy-outdated": "update", "linked": "none",
                  "copy-current": "none"}.get(st, "skip")
        if not dry_run and action in ("link", "update"):
            if st == "copy-outdated":
                _drop(dest, st)
            placed = _place(root / name, dest, link)
            action = placed if action == "link" else "update"
        out.append({"name": name, "path": str(dest), "state": st, "action": action})
    return out


def remove(skills_dir: Path, dry_run: bool = False, root: Path | None = None) -> list[dict]:
    """Remove each skill that is a link to this checkout or a marked copy; leave everything else."""
    out = []
    for name, info in status(skills_dir, root).items():
        st, dest = info["state"], skills_dir / name
        ours = st in ("linked", "copy-current", "copy-outdated") or (st == "unshipped" and _marker(dest))
        if ours and not dry_run:
            _drop(dest, st)
        out.append({"name": name, "path": str(dest), "state": st, "action": "remove" if ours else "skip"})
    return out


def outdated_warning(client: str) -> str:
    """One line for the session-start context when a user-level TaskMem skill copy is older than the shipped
    skill, else ''. Cheap: a stat per skill, and hashing only when a marked copy exists. Never raises."""
    try:
        root = shipped_root()
        if root is None:
            return ""
        base = user_skills_dir(client)
        stale = [n for n in SKILLS if (base / n / MARKER).is_file() and not (base / n).is_symlink()
                 and (root / n).is_dir() and (_marker(base / n) or {}).get("stamp") != stamp(root / n)]
    except Exception:  # noqa: BLE001 - a hook must never fail on this
        return ""
    if not stale:
        return ""
    return (f" TaskMem skill copy outdated ({', '.join(stale)} in {base}): run `tm hooks install --client "
            f"{client}` to refresh it.")


def summary(results: list[dict]) -> str:
    """One line per skill for the CLI."""
    verbs = {"link": "linked", "copy": "copied (symlinks unavailable; refresh with tm hooks install)",
             "update": "outdated copy refreshed", "none": "already in place", "remove": "removed"}
    return "\n".join(f"skill {r['name']}: {verbs.get(r['action']) or 'skipped, ' + LABELS[r['state']]} ({r['path']})"
                     for r in results)
