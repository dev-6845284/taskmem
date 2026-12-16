"""Local file paths quoted in a memory fact's body, and whether each one still exists (`tm memory health`).

Only absolute paths of this machine's own form are checked: POSIX paths (`/…`, `~/…`) on POSIX, drive paths
(`C:\\…`) on Windows. A path is checkable only when its anchor (the first two folders below the root, e.g.
`/home/me`, `C:\\Users\\me`) exists here; otherwise it probably names another host and is reported as not
checkable, or, when even its root folder is unknown here (`/api/v1/…`), it is no path and is skipped.
Placeholders (`<…>`, `*`, `$VAR`, `{…}`) and ephemeral roots (`/tmp`, `/proc`, …) are skipped too.
Pure reads: `Path.exists()` only, never a write.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

# `~/x` or `/a/b` not inside a word, URL (`://`) or relative path (`a/b`); stops at whitespace and quotes.
POSIX_RE = re.compile(r"(?<![\w.~/:\\-])(~/|/(?=[\w.@~-]))[^\s`'\"<>|()\[\]]*")
WINDOWS_RE = re.compile(r"(?<![\w])[A-Za-z]:[\\/][^\s`'\"<>|*?]*")
CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
TRAILING = ".,;:!?)]}'\"*_"
LINE_SUFFIX_RE = re.compile(r":\d+(?::\d+)?$")
PLACEHOLDER = set("<>*?{}$…") | {"..."}
EPHEMERAL = ("/tmp", "/var/tmp", "/proc", "/sys", "/dev", "/run")
EXTEND_WORDS = 3   # an unquoted path may contain spaces: try up to this many following words


def _clean(raw: str) -> str:
    p = raw.rstrip(TRAILING)
    return LINE_SUFFIX_RE.sub("", p)


def _placeholder(p: str) -> bool:
    return any(c in p for c in PLACEHOLDER if len(c) == 1) or "..." in p


def _expand(p: str) -> Path:
    return Path(os.path.expanduser(p)) if p.startswith("~") else Path(p)


def _own_form(p: str) -> bool:
    """POSIX paths are this machine's form on POSIX, drive paths on Windows."""
    drive = bool(WINDOWS_RE.fullmatch(p))
    return drive == (os.name == "nt")


def _anchor(path: Path) -> Path:
    parts = path.parts
    return Path(*parts[:3]) if len(parts) >= 3 else path


def classify(p: str) -> str:
    """'ok' | 'missing' | 'unchecked' (another host's form or anchor) | 'skip' (placeholder, ephemeral)."""
    if not p or _placeholder(p) or p in ("/", "~", "~/"):
        return "skip"
    if not _own_form(p):
        return "unchecked"
    path = _expand(p)
    text = path.as_posix()
    if os.name != "nt" and any(text == r or text.startswith(r + "/") for r in EPHEMERAL):
        return "skip"
    if len(path.parts) < 3:
        return "skip"   # `/opt`, `/home`: a root folder, not a pointer to something
    if not _anchor(path).exists():
        # `/api/v1/x` (a URL route) is no path here; `/home/other/x` (an existing root) is another host's
        return "unchecked" if Path(*path.parts[:2]).exists() else "skip"
    return "ok" if path.exists() else "missing"


def _candidates(body: str) -> list[tuple[str, list[str]]]:
    """(path, following words) of every path-like string. A code span that is one existing path with spaces
    (`~/Documents/My Vault`) is taken whole and not scanned again."""
    def whole(m: re.Match) -> str:
        text = m.group(1).strip()
        if " " in text and text.startswith(("~/", "/")) and classify(_clean(text)) == "ok":
            return " " * len(m.group(0))
        return m.group(0)
    rest = CODE_SPAN_RE.sub(whole, body)
    out: list[tuple[str, list[str]]] = []
    for rx in (POSIX_RE, WINDOWS_RE):
        for m in rx.finditer(rest):
            if rest[m.end():m.end() + 1] == "<":
                continue   # `~/ai/<repo>`: the match stopped at a placeholder, so the path is a template
            words = rest[m.end():m.end() + 120].split("`")[0].split()
            out.append((_clean(m.group(0)), words[:EXTEND_WORDS]))
    return out


def body_paths(body: str) -> tuple[list[str], list[str]]:
    """(missing, unchecked) local paths quoted in a body; each listed once, in order."""
    missing: list[str] = []
    unchecked: list[str] = []
    seen: set[str] = set()
    for path, words in _candidates(body):
        if path in seen:
            continue
        seen.add(path)
        state = classify(path)
        if state == "missing":
            state = _extended(path, words)
        if state == "missing":
            missing.append(path)
        elif state == "unchecked":
            unchecked.append(path)
    return missing, unchecked


def _extended(path: str, words: list[str]) -> str:
    """An unquoted path with spaces (`~/My Vault/x`) was cut at the first space: 'ok' if a longer form exists."""
    longer = path
    for w in words:
        longer = f"{longer} {w}"
        if classify(_clean(longer)) == "ok":
            return "ok"
    return "missing"
