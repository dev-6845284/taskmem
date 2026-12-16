"""Frontmatter parse/serialize that keeps the body byte-for-byte."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


class _Loader(yaml.SafeLoader):
    """SafeLoader without the timestamp resolver: dates stay strings (the schema checks them)."""


_Loader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:timestamp"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


class _Dumper(yaml.SafeDumper):
    pass


def _str_repr(dumper, data):
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_Dumper.add_representer(str, _str_repr)


class FrontmatterError(ValueError):
    pass


@dataclass
class Note:
    path: Path | None
    meta: dict
    body: str = ""
    has_frontmatter: bool = True
    raw: str | None = field(default=None, repr=False)

    @property
    def basename(self) -> str:
        return self.path.stem if self.path else ""


def split(text: str) -> tuple[str | None, str]:
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return None, text
    lines = text.splitlines(keepends=True)
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r\n") == "---":
            return "".join(lines[1:i]), "".join(lines[i + 1:])
    raise FrontmatterError("unterminated frontmatter")


def load_yaml(text: str):
    """YAML with the note loader (dates stay strings); FrontmatterError on bad YAML."""
    try:
        return yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as exc:
        raise FrontmatterError(f"bad YAML: {exc}") from exc


def parse(text: str, path: Path | None = None) -> Note:
    fm, body = split(text)
    if fm is None:
        return Note(path, {}, body, has_frontmatter=False, raw=text)
    try:
        meta = yaml.load(fm, Loader=_Loader) or {}
    except yaml.YAMLError as exc:
        raise FrontmatterError(f"bad YAML frontmatter: {exc}") from exc
    if not isinstance(meta, dict):
        raise FrontmatterError("frontmatter is not a mapping")
    return Note(path, meta, body, raw=text)


def read(path: Path) -> Note:
    return parse(Path(path).read_text(encoding="utf-8"), Path(path))


def serialize(meta: dict, body: str) -> str:
    fm = yaml.dump(meta, Dumper=_Dumper, sort_keys=False, allow_unicode=True, default_flow_style=None, width=1000)
    return f"---\n{fm}---\n{body}"
