"""Pure helpers for memory summaries (Design.md §5): bullet checks and the covered-notes hash.

Used by the summarise op (commit refuses bad bullets with E_SUMMARY) and by the validator
(I6 + W_SUMMARY_STALE). No I/O here.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter

from . import links

MAX_BULLETS = 15
MAX_BULLET_CHARS = 200   # prose only: the trailing citation links do not count (build note §15.5)
MAX_COVERS = 25
SINGLE_MAX_BULLETS = 3   # a summary of one long fact: up to 3 bullets, each citing that fact

_BULLET_RE = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
# the citation tail: one or more wikilinks, optionally separated by , ; or spaces, optional final dot
_TAIL_RE = re.compile(r"(?:[\s,;]*\[\[[^\]]+\]\])+[\s.]*$")


def source_hash(covered) -> str:
    """sha1 over (basename, stripped body) of the covered notes, order-independent.

    `covered`: iterable of (basename, body) pairs or Note objects."""
    pairs = []
    for item in covered:
        if isinstance(item, tuple):
            pairs.append((item[0], item[1] or ""))
        else:
            pairs.append((item.basename, item.body or ""))
    h = hashlib.sha1()
    for bn, body in sorted(pairs):
        h.update(bn.encode("utf-8") + b"\0" + body.strip().encode("utf-8") + b"\0")
    return "sha1:" + h.hexdigest()


def _prose_problems(label: str, text: str) -> list[str]:
    """Checks shared by memory and wave summaries on one cited bullet's text."""
    tail = _TAIL_RE.search(text)
    prose = (text[:tail.start()] if tail else text).strip()
    out = []
    if links.body_links(prose):
        out.append(f"{label}: citations must come at the end of the bullet")
    if not prose.strip(" -–:;,."):
        out.append(f"{label} has no text before its citations")
    if len(prose) > MAX_BULLET_CHARS:
        out.append(f"{label} is {len(prose)} chars (max {MAX_BULLET_CHARS}, links excluded)")
    return out


def check_bullets(md: str, covers: list[str]) -> tuple[list[str], list[str]]:
    """(normalised bullet lines, problems). Rules (§5 commit):
    every line is a `- ` bullet; ≤ 15 bullets; each bullet's prose ≤ 200 chars and ends with its
    citation link(s); every bullet cites ≥ 1 note (no new facts); citations ⊆ covers; every
    covered note is cited exactly once — except when one note is covered: then ≤ SINGLE_MAX_BULLETS
    bullets, each citing that note (one long fact needs more than 200 chars)."""
    problems: list[str] = []
    bullets: list[str] = []
    cites: Counter = Counter()
    lines = [ln for ln in (md or "").splitlines() if ln.strip()]
    if not lines:
        return [], ["no bullets"]
    for i, line in enumerate(lines, 1):
        m = _BULLET_RE.match(line)
        if not m:
            problems.append(f"line {i} is not a '- ' bullet: {line.strip()[:60]!r}")
            continue
        text = m.group(1)
        targets = links.body_links(text)
        if not targets:
            problems.append(f"bullet {i} cites nothing (each bullet must end with the link(s) it condenses)")
            continue
        problems += _prose_problems(f"bullet {i}", text)
        cites.update(targets)
        bullets.append(f"- {text}")
    want = set(covers)
    single = len(want) == 1
    cap = SINGLE_MAX_BULLETS if single else MAX_BULLETS
    if len(bullets) > cap:
        problems.append(f"{len(bullets)} bullets (max {cap}" + (" when one note is covered)" if single else ")"))
    extra = sorted(set(cites) - want)
    missing = sorted(want - set(cites))
    twice = [] if single else sorted(t for t, n in cites.items() if n > 1 and t in want)
    if extra:
        problems.append(f"cites notes that are not covered: {extra}")
    if missing:
        problems.append(f"covered notes not cited: {missing}")
    if twice:
        problems.append(f"cited more than once: {twice}")
    return bullets, problems


def matching_bullets(body: str, words: set[str], tokens) -> list[str]:
    """Bullets of a summary body that share a token with the query (for recall hits)."""
    out = []
    for line in body.splitlines():
        m = _BULLET_RE.match(line)
        if m and words & tokens(links.INLINE_LINK_RE.sub(" ", m.group(1))):  # prose only, not link names
            out.append(m.group(1))
    return out


# ---- task-wave summaries (tsummary, §5 "Task waves") ----------------------------------------------
TS_MAX_BULLETS = 25
_HEADING_RE = re.compile(r"^#{2,4}\s+\S")


def check_tbullets(md: str, covers: list[str], required: list[str]) -> tuple[list[str], list[str]]:
    """(normalised lines, problems) for a tsummary body. Rules:
    lines are `- ` bullets or `##`–`####` section headings (Outcomes / Decisions / Follow-ups);
    ≤ 25 bullets; each bullet's prose ≤ 200 chars and ends with its task link(s); every bullet cites
    ≥ 1 task; citations ⊆ covers; every `required` task (the wave's top-level tasks) is cited ≥ 1.
    Subtasks may be cited but need not be: a wave holds up to 20 branches × 15 subtasks."""
    problems: list[str] = []
    out: list[str] = []
    cites: Counter = Counter()
    n_bullets = 0
    lines = [ln for ln in (md or "").splitlines() if ln.strip()]
    if not lines:
        return [], ["no bullets"]
    for i, line in enumerate(lines, 1):
        if _HEADING_RE.match(line.strip()):
            if links.body_links(line):
                problems.append(f"line {i}: headings carry no links")
            out.append(line.strip())
            continue
        m = _BULLET_RE.match(line)
        if not m:
            problems.append(f"line {i} is neither a '- ' bullet nor a '## ' heading: {line.strip()[:60]!r}")
            continue
        n_bullets += 1
        text = m.group(1)
        targets = links.body_links(text)
        if not targets:
            problems.append(f"bullet {n_bullets} cites no task (each bullet ends with the task link(s) it rests on)")
            continue
        problems += _prose_problems(f"bullet {n_bullets}", text)
        cites.update(targets)
        out.append(f"- {text}")
    if n_bullets == 0:
        problems.append("no bullets")
    if n_bullets > TS_MAX_BULLETS:
        problems.append(f"{n_bullets} bullets (max {TS_MAX_BULLETS})")
    if set(cites) - set(covers):
        problems.append(f"cites notes that are not tasks of this wave: {sorted(set(cites) - set(covers))}")
    if set(required) - set(cites):
        problems.append(f"top-level tasks not cited: {sorted(set(required) - set(cites))}")
    return out, problems
