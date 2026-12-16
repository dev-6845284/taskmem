import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from taskmem.core.dotpm import DotpmClient, discover
from taskmem.core.errors import TmError

TOKEN = "SECRET-TOKEN-xyz"


class FakeDotpm(BaseHTTPRequestHandler):
    tasks = {}
    seen = []

    def log_message(self, *a):
        pass

    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("content-length") or 0)
        return json.loads(self.rfile.read(n)) if n else None

    def _route(self, method):
        FakeDotpm.seen.append((method, self.path, {k.lower(): v for k, v in self.headers.items()}))
        if self.headers.get("authorization") != f"Bearer {TOKEN}":
            return self._send(401, {"error": {"code": "unauthorized", "message": "bad token"}})
        parts = self.path.split("?")[0].strip("/").split("/")
        if parts == ["v1", "health"]:
            return self._send(200, {"ok": True})
        if parts[:2] == ["v1", "tasks"] and len(parts) == 3:
            task = self.tasks.get(parts[2])
            if not task:
                return self._send(404, {"error": {"code": "not_found", "message": "no task"}})
            if method == "GET":
                return self._send(200, task)
            if method == "PATCH":
                if self.headers.get("if-match") != f'"{task["updatedAt"]}"':
                    return self._send(412, {"error": {"code": "conflict", "message": "changed"}})
                task.update(self._body())
                task["updatedAt"] = task["updatedAt"] + "x"
                return self._send(200, task)
        if parts[:2] == ["v1", "projects"] and len(parts) == 4 and parts[3] == "tasks" and method == "POST":
            body = self._body()
            t = {"id": "new1", "updatedAt": "u0", **body}
            self.tasks["new1"] = t
            return self._send(200, t)
        if parts[:2] == ["v1", "projects"] and len(parts) == 3:
            return self._send(200, {"id": parts[2], "statuses": [{"id": "todo", "complete": False},
                                                                   {"id": "done", "complete": True}]})
        return self._send(404, {"error": {"code": "not_found", "message": self.path}})

    def do_GET(self):
        self._route("GET")

    def do_PATCH(self):
        self._route("PATCH")

    def do_POST(self):
        self._route("POST")


@pytest.fixture
def server():
    FakeDotpm.tasks = {"t1": {"id": "t1", "title": "T", "tags": ["a"], "updatedAt": "u1"}}
    FakeDotpm.seen = []
    srv = HTTPServer(("127.0.0.1", 0), FakeDotpm)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def client(url, token=TOKEN):
    return DotpmClient(url=url, token=token, cli_fallback=False)


def test_discover_from_vault(vault):
    url, token = discover(vault, env={})
    assert url == "http://127.0.0.1:1" and token == TOKEN
    assert discover(env={"DOTPM_URL": "http://h:2/", "DOTPM_TOKEN": "t"}) == ("http://h:2", "t")


def test_reads_and_statuses(server):
    c = client(server)
    assert c.health() == {"ok": True}
    assert c.get_task("t1")["title"] == "T"
    assert c.complete_statuses("p1") == {"done"}


def test_update_sends_if_match(server):
    c = client(server)
    t = c.update_task("t1", {"progress": 50})
    assert t["progress"] == 50
    patch = [h for m, p, h in FakeDotpm.seen if m == "PATCH"][0]
    assert patch.get("if-match") == '"u1"'


def test_stale_if_match_is_conflict(server):
    c = client(server)
    with pytest.raises(TmError) as e:
        c.update_task("t1", {"progress": 1}, expected_updated_at="old")
    assert e.value.code == "E_CONFLICT"


def test_merge_list_keeps_existing(server):
    c = client(server)
    t = c.merge_list("t1", "tags", add=["tm/leaf"])
    assert t["tags"] == ["a", "tm/leaf"]


def test_not_found(server):
    with pytest.raises(TmError) as e:
        client(server).get_task("nope")
    assert e.value.code == "E_NOT_FOUND"


def test_bad_title_never_sent(server):
    c = client(server)
    with pytest.raises(TmError) as e:
        c.create_task("p1", {"title": "N1 #109"})
    assert e.value.code == "E_SCHEMA"
    assert not any(m == "POST" for m, _, _ in FakeDotpm.seen)
    assert c.create_task("p1", {"title": "N1 109"})["id"] == "new1"


def test_down_and_token_hidden():
    c = client("http://127.0.0.1:9")  # nothing listens on discard port
    assert TOKEN not in repr(c)
    with pytest.raises(TmError) as e:
        c.get_task("t1")
    assert e.value.code == "E_DOTPM_DOWN" and e.value.exit_code == 6
    assert TOKEN not in str(e.value)


def test_bad_token_is_down(server):
    with pytest.raises(TmError) as e:
        client(server, token="wrong").health()
    assert e.value.code == "E_DOTPM_DOWN" and "wrong" not in str(e.value)
