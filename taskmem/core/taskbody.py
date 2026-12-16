"""Bodies of task-family notes: the store-owned blocks around a task's or project's description.

dotpm wrote these blocks, and TaskStore keeps writing them the same way, so the API field
`description` keeps its meaning: the body without the blocks below.

  project / wave  "\\n# <icon> <title>\\n\\n<description>\\n\\n## Tasks\\n- [x] [[bn|title]]…\\n" (final newline)
  task            "\\n<description>\\n\\nProject: [[wave|title]]" (top level) or "…\\n\\nParent: [[bn|title]]";
                  an empty description gives "\\nProject: …"; the description has no trailing newlines
                  then "\\n\\n## Subtasks\\n- [ ] [[bn|title]]…" when it has children

A checkbox is [x] when the child's status is a finished one. Parsing never needs the frontmatter, so a
body written by hand (no blocks) still yields a description.
"""
from __future__ import annotations

import re

_ITEM = r"- \[[ x]\] \[\[[^\]]+\]\]"
_TASK_TAIL = re.compile(rf"(?:\A|(?<=\n))(?:Project|Parent): \[\[[^\]\n]+\]\]"
                        rf"(?:\n\n## Subtasks\n{_ITEM}(?:\n{_ITEM})*)?\Z")
_TASKS_BLOCK = re.compile(rf"\n\n## Tasks\n{_ITEM}(?:\n{_ITEM})*\n?\Z")


def checklist(heading: str, items: list[tuple[str, str, bool]]) -> str:
    """`## <heading>` and one line per (basename, title, finished)."""
    lines = [f"- [{'x' if done else ' '}] [[{bn}|{title}]]" for bn, title, done in items]
    return f"## {heading}\n" + "\n".join(lines)


def task_description(body: str) -> str:
    """The description part of a task body (generated footer and ## Subtasks removed)."""
    text = body[1:] if body.startswith("\n") else body
    m = _TASK_TAIL.search(text)
    return (text[:m.start()] if m else text).rstrip("\n")


def render_task(description: str, footer_kind: str, footer_link: str,
                children: list[tuple[str, str, bool]]) -> str:
    """footer_kind: 'Project' (top level) or 'Parent'; footer_link: a rendered [[bn|title]]."""
    desc = (description or "").rstrip("\n")
    body = f"\n{desc}\n\n{footer_kind}: {footer_link}" if desc.strip() else f"\n{footer_kind}: {footer_link}"
    if children:
        body += "\n\n" + checklist("Subtasks", children)
    return body


def project_description(body: str) -> str:
    """The description part of a project body (H1 and ## Tasks removed)."""
    m = re.match(r"\n# [^\n]*", body)
    text = body[m.end():] if m else body
    t = _TASKS_BLOCK.search(text)
    if t:
        text = text[:t.start()]
    return text[2:] if text.startswith("\n\n") else text.lstrip("\n")


def render_project(icon: str | None, title: str, description: str,
                   tasks: list[tuple[str, str, bool]]) -> str:
    parts = [f"# {icon} {title}" if icon else f"# {title}"]
    if (description or "").strip():
        parts.append(description)
    if tasks:
        parts.append(checklist("Tasks", tasks))
    body = "\n" + "\n\n".join(parts)
    return body if body.endswith("\n") else body + "\n"
