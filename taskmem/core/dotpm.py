"""DotpmClient: the only writer of dotpm notes. HTTP to the dotpm Local API, `dotpm --json` fallback.

Connection: DOTPM_URL + DOTPM_TOKEN, else the vault's plugin data.json (the same discovery the
dotpm CLI does). The token is never logged or put into an error message.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .errors import TmError
from .ids import check_title

SETTINGS = Path(".obsidian/plugins/project-manager/data.json")
_API_CODES = {"invalid": "E_SCHEMA", "not_found": "E_NOT_FOUND", "conflict": "E_CONFLICT",
              "unauthorized": "E_DOTPM_DOWN", "unavailable": "E_DOTPM_DOWN"}
_STATUS_CODES = {400: "E_SCHEMA", 401: "E_DOTPM_DOWN", 404: "E_NOT_FOUND", 409: "E_CONFLICT",
                 412: "E_CONFLICT", 503: "E_DOTPM_DOWN"}
_CLI_EXIT = {2: "E_SCHEMA", 3: "E_NOT_FOUND", 4: "E_CONFLICT", 5: "E_DOTPM_DOWN", 6: "E_DOTPM_DOWN"}


def discover(vault: Path | None = None, env: dict | None = None) -> tuple[str, str]:
    env = os.environ if env is None else env
    url, token = env.get("DOTPM_URL"), env.get("DOTPM_TOKEN")
    if url and token:
        return url.rstrip("/"), token
    if vault is None:
        v = env.get("TASKMEM_VAULT") or env.get("DOTPM_VAULT")
        vault = Path(v) if v else None
    if vault is None:
        raise TmError("E_DOTPM_DOWN", "no dotpm connection: set DOTPM_URL/DOTPM_TOKEN or a vault")
    try:
        data = json.loads((Path(vault) / SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TmError("E_DOTPM_DOWN", f"dotpm settings unreadable in {vault}: {type(exc).__name__}") from None
    if data.get("localApiEnabled") is not True:
        raise TmError("E_DOTPM_DOWN", "dotpm Local API is off for this vault")
    port, token = data.get("localApiPort"), data.get("localApiToken")
    if not isinstance(port, int) or not token:
        raise TmError("E_DOTPM_DOWN", "dotpm Local API has no port/token yet")
    return f"http://127.0.0.1:{port}", token


class DotpmClient:
    def __init__(self, vault: Path | None = None, url: str | None = None, token: str | None = None,
                 *, cli_fallback: bool = True, timeout: float = 10.0):
        self.vault = Path(vault) if vault else None
        if url and token:
            self.base, self._token = url.rstrip("/"), token
        else:
            self.base, self._token = discover(self.vault)
        self.cli_fallback = cli_fallback and shutil.which("dotpm") is not None
        self.timeout = timeout

    def __repr__(self):
        return f"DotpmClient({self.base!r}, token=***)"

    # ---- transport -----------------------------------------------------
    def _http(self, method: str, path: str, body=None, headers=None):
        req = urllib.request.Request(self.base + path, method=method)
        req.add_header("authorization", f"Bearer {self._token}")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            req.add_header("content-type", "application/json")
        try:
            with urllib.request.urlopen(req, data=data, timeout=self.timeout) as resp:
                text = resp.read().decode()
                return json.loads(text) if text else None
        except urllib.error.HTTPError as exc:
            text = exc.read().decode(errors="replace")
            try:
                err = json.loads(text).get("error", {})
            except (ValueError, AttributeError):
                err = {}
            code = _API_CODES.get(err.get("code")) or _STATUS_CODES.get(exc.code, "E_SCHEMA")
            raise TmError(code, f"dotpm {method} {path}: HTTP {exc.code}: {err.get('message') or text[:200]}",
                          http_status=exc.code) from None

    def _cli(self, args: list[str], stdin: str | None = None):
        env = dict(os.environ)
        if self.vault:
            env["DOTPM_VAULT"] = str(self.vault)
        proc = subprocess.run(["dotpm", *args, "--json"], input=stdin, capture_output=True,
                              text=True, env=env, timeout=self.timeout * 3)
        if proc.returncode != 0:
            code = _CLI_EXIT.get(proc.returncode, "E_DOTPM_DOWN")
            try:
                msg = json.loads(proc.stderr).get("error", {}).get("message", "")
            except (ValueError, AttributeError):
                msg = proc.stderr.strip()[:200]
            raise TmError(code, f"dotpm {args[0]}: {msg}")
        return json.loads(proc.stdout) if proc.stdout.strip() else None

    def _call(self, method, path, body=None, headers=None, cli_args=None, cli_stdin=None):
        try:
            return self._http(method, path, body, headers)
        except urllib.error.URLError as exc:
            if self.cli_fallback and cli_args:
                return self._cli(cli_args, cli_stdin)
            raise TmError("E_DOTPM_DOWN", f"dotpm not reachable at {self.base}: {exc.reason}") from None
        except (ConnectionError, TimeoutError) as exc:
            if self.cli_fallback and cli_args:
                return self._cli(cli_args, cli_stdin)
            raise TmError("E_DOTPM_DOWN", f"dotpm not reachable at {self.base}: {exc}") from None

    @staticmethod
    def _q(value: str) -> str:
        return urllib.parse.quote(value, safe="")

    # ---- reads ---------------------------------------------------------
    def health(self):
        return self._call("GET", "/v1/health")

    def list_projects(self, include_archived=False):
        q = "?includeArchived=true" if include_archived else ""
        return self._call("GET", "/v1/projects" + q,
                          cli_args=["projects"] + (["--archived"] if include_archived else []))

    def get_project(self, project_id):
        return self._call("GET", f"/v1/projects/{self._q(project_id)}", cli_args=["project", project_id])

    def list_tasks(self, project_id, include_archived=False):
        q = "?includeArchived=true" if include_archived else ""
        return self._call("GET", f"/v1/projects/{self._q(project_id)}/tasks{q}",
                          cli_args=["tasks", project_id] + (["--archived"] if include_archived else []))

    def get_task(self, task_id):
        return self._call("GET", f"/v1/tasks/{self._q(task_id)}", cli_args=["task", task_id])

    def search_tasks(self, query=None, project_id=None, status=None, include_archived=None, limit=None,
                     assignee=None):
        params = {k: v for k, v in (("q", query), ("projectId", project_id), ("status", status),
                                    ("assignee", assignee),
                                    ("includeArchived",
                                     None if include_archived is None else str(include_archived).lower()),
                                    ("limit", limit)) if v is not None}
        qs = ("?" + urllib.parse.urlencode(params)) if params else ""
        return self._call("GET", "/v1/search" + qs)

    def complete_statuses(self, project_id) -> set[str]:
        return {s["id"] for s in self.get_project(project_id).get("statuses", []) if s.get("complete")}

    # ---- writes (titles are checked at the tm boundary, F9) ------------
    def create_task(self, project_id, fields: dict):
        check_title(fields.get("title", ""))
        return self._call("POST", f"/v1/projects/{self._q(project_id)}/tasks", fields,
                          cli_args=["create", project_id, "--data", "-"], cli_stdin=json.dumps(fields))

    def update_task(self, task_id, fields: dict, expected_updated_at: str | None = None):
        """PATCH; always sends If-Match. Without expected_updated_at it reads the task first."""
        if "title" in fields:
            check_title(fields["title"])
        if expected_updated_at is None:
            expected_updated_at = self.get_task(task_id)["updatedAt"]
        return self._call("PATCH", f"/v1/tasks/{self._q(task_id)}", fields,
                          headers={"if-match": f'"{expected_updated_at}"'},
                          cli_args=["update", task_id, "--if-match", expected_updated_at, "--data", "-"],
                          cli_stdin=json.dumps(fields))

    def merge_list(self, task_id, field: str, add=(), remove=()):
        """tags/dependencies replace the whole list: read, merge, write with If-Match."""
        task = self.get_task(task_id)
        values = [v for v in task.get(field) or [] if v not in set(remove)]
        values += [v for v in add if v not in values]
        return self.update_task(task_id, {field: values}, task["updatedAt"])

    def move_task(self, task_id, **move):
        return self._call("POST", f"/v1/tasks/{self._q(task_id)}/move", move)

    def archive_task(self, task_id, archived=True):
        return self._call("POST", f"/v1/tasks/{self._q(task_id)}/archive", {"archived": archived},
                          cli_args=["archive", task_id] + ([] if archived else ["--restore"]))

    def create_project(self, fields: dict):
        check_title(fields.get("title", ""))
        return self._call("POST", "/v1/projects", fields,
                          cli_args=["create-project", "--data", "-"], cli_stdin=json.dumps(fields))

    def archive_project(self, project_id, archived=True):
        return self._call("POST", f"/v1/projects/{self._q(project_id)}/archive", {"archived": archived},
                          cli_args=["archive-project", project_id] + ([] if archived else ["--restore"]))
