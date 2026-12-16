"""`tm hooks install|remove|status`: TaskMem's hooks plus its skills (`skills/` next to the hooks file, a symlink
to the shipped skill; skipped with `--no-skill`).

- `--client claude` (default): the session hooks in Claude Code's settings.json (hookinstall_claude; skipped with
  `--no-hooks`, which leaves the skills-only behaviour of earlier versions);
- `--tool-lease`: only the PreToolUse tool-lease hook in that file (hookinstall), plus the skills;
- `--client codex`: all of TaskMem's hooks in Codex's hooks.json (hookinstall_codex; skipped with `--no-hooks`);
- `--client antigravity`: the MCP server, the session hooks and the skill entry in Antigravity's mcp_config.json,
  hooks.json and skills.json (hookinstall_agy; `--no-mcp`, `--no-hooks`, `--no-skill` leave one file alone).
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from .. import hookinstall as hi
from .. import hookinstall_agy as hag
from .. import hookinstall_claude as hcl
from .. import hookinstall_codex as hc
from .. import skillinstall as si
from ..core.vault import vault_path
from .common import Ctx, emit, fail


def _settings(args) -> Path:
    if args.settings:
        return Path(args.settings).expanduser()
    return hc.default_hooks(args.project) if args.client == "codex" else hi.default_settings(args.project)


def _command(args) -> str | None:
    """--tm-bin or --vault build the command; else None (apply() reuses TaskMem's session hooks in the file),
    and when the file has none, the configured vault and this tm."""
    if args.tm_bin or args.vault:
        return hi.hook_command(str(vault_path(args.vault)), args.tm_bin or _this_tm())
    return None


def _this_tm() -> str:
    return shutil.which("tm") or str(Path(sys.argv[0]).resolve())


def _fallback() -> str | None:
    try:
        return hi.hook_command(str(vault_path(None)), _this_tm())
    except SystemExit:   # no vault configured: apply() reports that no command could be built
        return None


def _skills_dir(args) -> Path:
    return _settings(args).parent / "skills"


def _skills(args) -> None:
    """Install or remove the skills (unless --no-skill) and print one line per skill (text mode)."""
    if args.no_skill:
        return None
    fn = si.install if args.verb == "install" else si.remove
    res = fn(_skills_dir(args), dry_run=args.dry_run)
    if not args.json:
        print(si.summary(res) + (" [dry run]" if args.dry_run else ""))
    return res


def _target(args) -> tuple[str | None, str | None]:
    """(vault, tm) for an install: the configured vault and --tm-bin or this tm. (None, None) for remove."""
    if args.verb != "install":
        return None, None
    try:
        vault = str(vault_path(args.vault))
    except SystemExit:   # no vault configured: apply() reports it
        vault = None
    return vault, args.tm_bin or _this_tm()


def _report(args, path: Path, res: dict, what: str, after: str) -> None:
    if res["diff"]:
        print(res["diff"], end="")
    if not res["changed"]:
        print(f"{path}: no change ({what} {'already present' if args.verb == 'install' else 'not present'})")
    elif args.dry_run:
        print(f"{path}: dry run, nothing written")
    else:
        print(f"{path}: {'added' if args.verb == 'install' else 'removed'} {what}"
              + (f"; backup {res['backup']}" if res["backup"] else "") + (after if args.verb == "install" else "."))


def _change_claude(args) -> int:
    """Claude Code session hooks (SessionStart … SessionEnd) in settings.json, then the skills."""
    path = _settings(args)
    res = hcl.apply(path, args.verb, *_target(args), dry_run=args.dry_run)
    if args.json:
        return emit({**res, "skills": _skills(args)})
    _report(args, path, res, "TaskMem's Claude Code session hooks", ". Claude Code reads them on its next session.")
    _skills(args)
    return 0


def _change_codex(args) -> int:
    path = _settings(args)
    res = hc.apply(path, args.verb, *_target(args), dry_run=args.dry_run)
    if args.json:
        return emit({**res, "skills": _skills(args)})
    _report(args, path, res, "TaskMem's Codex hooks", ". Codex skips new hooks until you trust them: run /hooks in "
            "Codex and trust the TaskMem entries (then start a new session).")
    _skills(args)
    return 0


AGY_WHAT = {"mcp": "the taskmem MCP server", "hooks": "TaskMem's session hooks", "skill": "the taskmem skill entry"}


def _agy_parts(args) -> list[str]:
    skip = {"mcp": args.no_mcp, "hooks": args.no_hooks, "skill": args.no_skill}
    return [p for p in hag.FILES if not skip[p]]


def _agy_dir(args) -> Path | None:
    return Path(args.config_dir).expanduser() if args.config_dir else None


def _change_agy(args) -> int:
    """Antigravity: mcp_config.json, hooks.json and skills.json in ~/.gemini/config, each backed up first."""
    parts = _agy_parts(args)
    if not parts:
        return fail(f"tm hooks {args.verb}: nothing to do (drop one of --no-mcp, --no-hooks, --no-skill)")
    res = hag.apply(args.verb, parts, *_target(args), folder=_agy_dir(args), dry_run=args.dry_run)
    if args.json:
        return emit(res)
    for part, f in res["files"].items():
        _report(args, Path(f["path"]), f, AGY_WHAT[part], "")
    if res["changed"] and not args.dry_run:
        print("Restart Antigravity to load the change.")
    return 0


def _change(args, ctx: Ctx) -> int:
    if args.client == "antigravity":
        return _change_agy(args)
    if not args.tool_lease and args.no_hooks:
        if args.no_skill:
            return fail(f"tm hooks {args.verb}: nothing to do (drop --no-hooks or --no-skill)")
        res = _skills(args)
        return emit({"settings": None, "skills": res}) if args.json else 0
    if args.client == "codex":
        return _change_codex(args)
    if not args.tool_lease:
        return _change_claude(args)
    path = _settings(args)
    command = _command(args) if args.verb == "install" else None
    if args.verb == "install" and command is None:
        _, data = hi.read_settings(path)
        command = hi.command_from_session_hooks(data) or _fallback()
    res = hi.apply(path, args.verb, command, dry_run=args.dry_run)
    if args.json:
        return emit({**res, "skills": _skills(args)})
    _report(args, path, res, "the tool-lease hook", ". Claude Code reads it on its next session (or /hooks).")
    _skills(args)
    return 0


def _print_skills(skills: dict) -> None:
    for name, info in skills["skills"].items():
        print(f"skill {name}: {info['label']} ({info['path']})")


AGY_SKILL = {"folder": "in skills/taskmem", "current": "listed (this checkout)", "broken": "listed, folder missing",
             "elsewhere": "listed (another TaskMem checkout)", None: "not listed"}


def _status_agy(args) -> int:
    res = hag.status(_agy_dir(args))
    if args.json:
        return emit(res)
    bad, mcp, hooks = res["unreadable"], res["mcp"], res["hooks"]
    unk = "unknown (unreadable)"
    print(f"{res['config_dir']}/mcp_config.json: MCP server 'taskmem' " + (
        unk if "mcp" in bad else "not registered" if mcp is None else "disabled" if mcp["disabled"]
        else f"registered ({mcp['command']})"))
    state = unk if hooks is None else "on" if hooks["on"] else "off" + (
        f" (missing {', '.join(hooks['missing'])})" if hooks["commands"] else "")
    print(f"{res['config_dir']}/hooks.json: TaskMem session hooks {state}")
    print(f"{res['config_dir']}/skills.json: taskmem skill " + (unk if "skill" in bad else AGY_SKILL[res["skill"]]))
    return 0


def _status(args, ctx: Ctx) -> int:
    if args.client == "antigravity":
        return _status_agy(args)
    skills = si.skill_status(args.client, skills_dir=_skills_dir(args))
    if args.client == "codex":
        res = hc.status(_settings(args))
        if args.json:
            return emit({**res, "skills": skills})
        state = {True: "on", False: "off", None: "unknown (unreadable)"}[res["hooks"]]
        print(f"{res['settings']}: TaskMem Codex hooks {state}"
              + (f" (missing {', '.join(res['missing'])})" if res["hooks"] is False and res["commands"] else ""))
        mcp = {True: "registered", False: "not registered", None: "unknown (unreadable)"}[res["mcp"]]
        print(f"{res['config']}: MCP server '{hc.MCP_NAME}' {mcp}")
        _print_skills(skills)
        return 0
    res = hi.status(_settings(args))
    session = hcl.status(_settings(args))
    if args.json:
        return emit({**res, "session_hooks": session, "skills": skills})
    state = {True: "on", False: "off", None: "unknown (unreadable)"}
    missing = f" (missing {', '.join(session['missing'])})" if session["hooks"] is False and session["commands"] else ""
    print(f"{res['settings']}: TaskMem session hooks {state[session['hooks']]}{missing}")
    print(f"{res['settings']}: tool-lease hook {state[res['tool_lease']]}")
    _print_skills(skills)
    return 0


def register(sub) -> None:
    g = sub.add_parser("hooks", help="add or remove TaskMem hooks in a Claude Code settings file or Codex hooks.json"
                       ).add_subparsers(dest="verb", required=True)
    for verb, text in (("install", "add the hook (backs the file up first; idempotent)"),
                       ("remove", "remove only TaskMem's hook (backs the file up first)"),
                       ("status", "read-only: is the hook there")):
        p = g.add_parser(verb, help=text)
        p.add_argument("--tool-lease", action="store_true",
                       help="only the PreToolUse hook that keeps a task's lease while long tools run (Claude Code), "
                       "not the session hooks")
        p.add_argument("--client", choices=("claude", "codex", "antigravity"), default="claude",
                       help="claude: TaskMem's session hooks (SessionStart, SubagentStart/Stop, Stop, SessionEnd) in "
                       "settings.json; codex: all TaskMem hooks in Codex's hooks.json; antigravity: the taskmem MCP "
                       "server, session hooks and skill entry in ~/.gemini/config (default: claude)")
        where = p.add_mutually_exclusive_group()
        where.add_argument("--settings", metavar="PATH", help="settings file (default: ~/.claude/settings.json, "
                           "or $CLAUDE_CONFIG_DIR/settings.json; codex: $CODEX_HOME/hooks.json, ~/.codex/hooks.json)")
        where.add_argument("--project", metavar="DIR", help="the project's DIR/.claude/settings.json "
                           "(codex: DIR/.codex/hooks.json)")
        where.add_argument("--config-dir", metavar="DIR", help="antigravity: the folder holding mcp_config.json, "
                           "hooks.json and skills.json (default: ~/.gemini/config)")
        if verb != "status":
            p.add_argument("--dry-run", action="store_true", help="print the diff, write nothing")
            p.add_argument("--no-hooks", action="store_true", help="leave the hooks alone, handle only the skills "
                           "(what `tm hooks install` without --tool-lease did before session hooks were added)")
            p.add_argument("--no-skill", action="store_true", help="leave the skills folder alone (by default "
                           "install links the taskmem and taskmem-import skills into the skills/ folder next to the "
                           "settings file, a marked copy where symlinks fail; remove deletes only that link or copy; "
                           "antigravity: leave skills.json alone)")
            p.add_argument("--no-mcp", action="store_true", help="antigravity: leave mcp_config.json alone")
        if verb == "install":
            p.add_argument("--tm-bin", help="tm executable for the hook (default: as in TaskMem's session hooks "
                           "in the file, else this one; codex, antigravity: this one; antigravity takes taskmem-mcp "
                           "from the same folder)")
        p.set_defaults(func=_status if verb == "status" else _change)
