"""The write guard of `tm migrate dotpm --apply/--revert` (B4 guidance 2).

Refuses (E_STATE) while `.tm/journal.json` is pending, or while dotpm may be running for this vault:
  - the dotpm Local API configured for THIS vault (its data.json port) answers `GET /v1/health` (any HTTP
    answer counts, the token is never sent; a timeout counts as an answer);
  - for a live vault (one Obsidian has registered in ~/.config/obsidian/obsidian.json), also any running
    Obsidian process, because the plugin can rewrite notes with its Local API off.
A vault copy's data.json points at the LIVE port, so on a copy that is not registered with Obsidian the
probe target can be replaced with DOTPM_URL (a dead port in the rehearsal). For a live vault DOTPM_URL only
adds a target: the configured port and the process check always run.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from ..errors import TmError
from ..store import Store

JOURNAL = "journal.json"
DATA = Path(".obsidian/plugins/project-manager/data.json")
OBSIDIAN_CONFIG = Path("~/.config/obsidian/obsidian.json")
# Windows answers a connect to a closed loopback port with a refusal only after ~2 s of SYN retries, so a
# 2 s timeout there would read a dead port as "answers".
PROBE_TIMEOUT_S = 5.0 if sys.platform == "win32" else 2.0
# The probe targets 127.0.0.1 only: never route it through a system proxy (Windows reads one from the registry).
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def live_vaults(config: Path | None = None) -> set[Path]:
    """Vault folders Obsidian knows (it may open any of them); empty when there is no config."""
    path = (config or OBSIDIAN_CONFIG).expanduser()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    vaults = data.get("vaults") if isinstance(data, dict) else None
    return {Path(v["path"]).expanduser().resolve() for v in (vaults or {}).values()
            if isinstance(v, dict) and isinstance(v.get("path"), str)}


def configured_url(vault: Path) -> str | None:
    """http://127.0.0.1:<port> from this vault's dotpm data.json (whatever its on/off switch says)."""
    try:
        data = json.loads((Path(vault) / DATA).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    port = data.get("localApiPort") if isinstance(data, dict) else None
    return f"http://127.0.0.1:{port}" if isinstance(port, int) else None


def targets(vault: Path, env: dict, live: bool) -> list[str]:
    override, own = env.get("DOTPM_URL"), configured_url(vault)
    if live:
        return [u.rstrip("/") for u in (own, override) if u]
    return [u.rstrip("/") for u in ([override] if override else [own]) if u]


def answers(url: str, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """True when something answers HTTP at url/v1/health (no token sent)."""
    try:
        with _NO_PROXY.open(url + "/v1/health", timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except urllib.error.URLError as exc:
        return isinstance(exc.reason, TimeoutError)
    except TimeoutError:
        return True
    except (ConnectionError, OSError):
        return False


def obsidian_running(proc: Path = Path("/proc")) -> bool:
    for comm in proc.glob("[0-9]*/comm"):
        try:
            if comm.read_text(encoding="utf-8").strip().lower() == "obsidian":
                return True
        except OSError:
            continue
    return False


def check_journal(store: Store) -> None:
    if (store.state_dir / JOURNAL).exists():
        raise TmError("E_STATE", "a multi-note op is pending (.tm/journal.json): run `tm doctor --roll-forward`")


def check(store: Store, env: dict | None = None, config: Path | None = None) -> dict:
    """Raise E_STATE when the migration must not write now; else what was checked."""
    env = os.environ if env is None else env
    check_journal(store)
    live = store.vault.resolve() in live_vaults(config)
    probed = targets(store.vault, env, live)
    up = [u for u in probed if answers(u)]
    if up:
        raise TmError("E_STATE", f"dotpm answers at {', '.join(up)}: close Obsidian first", reachable=up)
    if live and obsidian_running():
        raise TmError("E_STATE", "Obsidian is running and this vault is registered with it: close Obsidian first")
    return {"live_vault": live, "probed": probed}
