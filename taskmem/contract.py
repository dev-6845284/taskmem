"""The MCP + CLI contract as data: `taskmem.contract/<major>.<minor>` (vault-upgrade design §4.1).

`dump()` is the current contract (every MCP tool's argument schema and every `tm` subcommand path);
`tests/data/contract_<version>.json` keeps one per version, and `breaks(old, new)` lists what makes `new`
not a minor (additive) successor of `old`: a removed tool or CLI path, a changed or removed argument, or a new
required argument. Regenerate the current file with `python -m taskmem.contract > tests/data/contract_1.4.json`.
Older files stay as they were released; tests check that the current contract is an additive successor of each.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .core.vaultmeta import CONTRACT


def cli_paths(parser: argparse.ArgumentParser, prefix: tuple = ()) -> list[str]:
    out = []
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            for name, p in sorted(a.choices.items()):
                out.append(" ".join(prefix + (name,)))
                out += cli_paths(p, prefix + (name,))
    return out


def dump() -> dict:
    from . import cli
    from .mcp_server import server
    tools = {t.name: t.input_schema for t in asyncio.run(server.list_tools())}
    return {"contract": CONTRACT, "tools": dict(sorted(tools.items())), "cli": sorted(cli_paths(cli.build_parser()))}


def breaks(old: dict, new: dict) -> list[str]:
    """Why `new` is not an additive successor of `old` (empty when it is)."""
    out = [f"CLI path removed: {p}" for p in sorted(set(old["cli"]) - set(new["cli"]))]
    for name, schema in sorted(old["tools"].items()):
        cur = new["tools"].get(name)
        if cur is None:
            out.append(f"tool removed: {name}")
            continue
        props, cur_props = schema.get("properties", {}), cur.get("properties", {})
        out += [f"{name}: argument {a} changed or removed" for a in sorted(props) if cur_props.get(a) != props[a]]
        out += [f"{name}: new required argument {a}"
                for a in sorted(set(cur.get("required", [])) - set(schema.get("required", [])))]
    return out


def main() -> int:
    json.dump(dump(), sys.stdout, ensure_ascii=False, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
