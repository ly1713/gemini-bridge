"""One trusted group per gateway. Devices are local or SSH-forwarded ports."""
import argparse
import hashlib
import hmac
import http.client
import json
import os
import re
import sqlite3
import time
import uuid
from typing import Any
from concurrent.futures import ThreadPoolExecutor

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.responses import JSONResponse

import bridge


def secret(name):
    value = os.environ.get(name, "")
    if not re.fullmatch(r"[!-~]{32,}", value):
        raise ValueError(f"Set {name} to a random ASCII token of at least 32 characters")
    return value


class Gateway:
    def __init__(self, ports):
        if not isinstance(ports, dict) or not 1 <= len(ports) <= 32:
            raise ValueError("Expected a JSON map of device names to loopback ports")
        self.nodes = {}
        for name, port in ports.items():
            if (not re.fullmatch("[a-z][a-z0-9_]{0,31}", name) or name == "auto"
                    or type(port) is not int or not 1 <= port <= 65535):
                raise ValueError("Invalid device name or port")
            self.nodes[name] = port, secret("BRIDGE_TOKEN_" + name.upper())
        bridge.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = bridge.HOME / "routes.db"
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS routes(id TEXT PRIMARY KEY, node TEXT, digest TEXT)")

    def connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def call(self, name, path, body=None):
        port, token = self.nodes[name]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
            conn.request("GET" if body is None else "POST", path, data,
                         {"X-Gemini-Win-Token": token, "Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status not in (200, 202):
                raise OSError("device rejected request")
            return json.loads(response.read())
        finally:
            conn.close()

    def devices(self):
        def probe(name):
            try:
                return self.call(name, "/health")
            except (OSError, ValueError, http.client.HTTPException):
                return {"state": "unreachable"}
        with ThreadPoolExecutor(max_workers=len(self.nodes)) as pool:
            return dict(zip(self.nodes, pool.map(probe, self.nodes)))

    def result(self, name, key, action="status", body=None):
        path = {"status": "/tasks/"+key, "cancel": "/cancel/"+key, "ask": "/ask"}[action]
        try:
            row = self.call(name, path, body)
            if row["task_id"] != key:
                raise ValueError()
            return dict(row, device=name)
        except (KeyError, OSError, ValueError, http.client.HTTPException):
            return dict(task_id=key, device=name, state="unknown", ok=False,
                        error="Check original device. Do not resubmit.")

    def lookup(self, task_id, cancel=False):
        key = uuid.UUID(task_id).hex
        with self.connect() as db:
            row = db.execute("SELECT node FROM routes WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("Unknown task")
        return self.result(row[0], key, "cancel", {}) if cancel else self.result(row[0], key)

    def ask(self, prompt, timeout_s=600, device="auto", request_id=None, background=True):
        if not prompt.strip() or len(prompt) > 50000 or not 5 <= timeout_s <= 3600:
            raise ValueError("Invalid prompt or timeout")
        key = uuid.UUID(request_id).hex if request_id is not None else uuid.uuid4().hex
        body = dict(prompt=prompt, timeout_s=timeout_s, request_id=key, background=True)
        if len(json.dumps(body, ensure_ascii=False).encode()) > 250000:
            raise ValueError("Request too large")
        digest = hashlib.sha256(json.dumps([prompt, timeout_s, device]).encode()).hexdigest()
        # Separate lock keeps selection and enqueue serialized across stdio clients
        # while allowing the durable routing commit before the network operation.
        with sqlite3.connect(self.path.with_name("dispatch.db"), timeout=15) as lock:
            lock.execute("BEGIN IMMEDIATE")
            name, existing = self.reserve(key, digest, device)
            row = self.result(name, key) if existing else self.result(name, key, "ask", body)
        deadline = time.monotonic() + min(120, timeout_s)
        while not background and row["state"] in ("queued", "sending", "running") and time.monotonic() < deadline:
            time.sleep(1)
            row = self.result(name, key)
        return row

    def reserve(self, key, digest, device):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            route = db.execute("SELECT node,digest FROM routes WHERE id=?", (key,)).fetchone()
            if route:
                name, previous = route
                if previous != digest:
                    raise ValueError("request_id conflict")
            else:
                available = [(info["queued"], name) for name, info in self.devices().items()
                             if device in ("auto", name) and info["state"] == "idle"]
                if not available:
                    raise ValueError("No idle worker for requested device")
                name = min(available)[1]
                db.execute("INSERT INTO routes VALUES(?,?,?)", (key, name, digest))
        return name, bool(route)


def server_for(gateway):
    server = FastMCP("gemini-bridge", host="127.0.0.1", stateless_http=True, json_response=True)

    @server.tool()
    def gemini_devices() -> dict[str, Any]:
        """List worker availability and queue depth."""
        return gateway.devices()

    @server.tool()
    def gemini_ask_tool(prompt: str, timeout_s: int = 600, device: str = "auto",
                        request_id: str | None = None, background: bool = True) -> dict[str, Any]:
        """Delegate text once. Use a unique UUID per task and poll by task_id."""
        return gateway.ask(prompt, timeout_s, device, request_id, background)

    @server.tool()
    def gemini_task_status(task_id: str) -> dict[str, Any]:
        """Poll the original device. Never resend unknown or uncertain tasks."""
        return gateway.lookup(task_id)

    @server.tool()
    def gemini_task_cancel(task_id: str) -> dict[str, Any]:
        """Cancel queued work only. Verify state is cancelled."""
        return gateway.lookup(task_id, True)

    return server


class Auth:
    def __init__(self, app):
        self.app = app
        self.expected = b"Bearer " + secret("BRIDGE_GATEWAY_TOKEN").encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            if b"origin" in headers or not hmac.compare_digest(headers.get(b"authorization", b""), self.expected):
                return await JSONResponse({"error": "unauthorized"}, 401)(scope, receive, send)
        await self.app(scope, receive, send)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("transport", choices=["stdio", "http"])
    parser.add_argument("--port", type=int, default=8794)
    args = parser.parse_args()
    server = server_for(Gateway(json.loads(os.environ["BRIDGE_DEVICES"])))
    if args.transport == "stdio":
        server.run()
    else:
        uvicorn.run(Auth(server.streamable_http_app()), host="127.0.0.1", port=args.port, access_log=False)
