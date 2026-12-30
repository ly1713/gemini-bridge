"""One trusted group per gateway. Devices are local or SSH-forwarded ports."""
import argparse
import asyncio
from pathlib import PureWindowsPath, PurePosixPath
from api import session_directory
from mcp.server.fastmcp import Context
from contextlib import closing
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
import lan
from pathlib import Path


def secret(name):
    value = os.environ.get(name, "")
    if not re.fullmatch(r"[!-~]{32,}", value):
        raise ValueError(f"Set {name} to a random ASCII token of at least 32 characters")
    return value


class Gateway:
    def __init__(self, ports, paired=False):
        if not isinstance(ports, dict) or not 1 <= len(ports) <= 32:
            raise ValueError("Expected a JSON map of device names to loopback ports")
        self.nodes = {}
        self.paired = paired
        for name, port in ports.items():
            if (not re.fullmatch("[a-z][a-z0-9_]{0,31}", name) or name == "auto"
                    or (not paired and (type(port) is not int or not 1 <= port <= 65535))):
                raise ValueError("Invalid device name or port")
            self.nodes[name] = port if paired else (port, secret("BRIDGE_TOKEN_" + name.upper()))
        bridge.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = bridge.HOME / "routes.db"
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS routes(id TEXT PRIMARY KEY, node TEXT, digest TEXT)")

    def connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def call(self, name, path, body=None):
        if self.paired:
            return lan.remote(self.nodes[name],path,body)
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

    def devices(self, cwd=""):
        def probe(name):
            try:
                info = self.call(name, "/health")
                if cwd and self.paired:
                    info["project_ready"] = False
                    if info["state"] != "idle" or info["queued"]:
                        info["project_error"] = "Worker not idle"
                    else:
                        try:
                            info["project_workspace"] = self.resolve(cwd, name)["workspace"]
                            info["project_ready"] = True
                        except (OSError, ValueError) as exc:
                            info["project_error"] = str(exc) if isinstance(exc, ValueError) else "Project unavailable"
                return info
            except (OSError, ValueError, http.client.HTTPException):
                return {"state": "unreachable"}
        with ThreadPoolExecutor(max_workers=len(self.nodes)) as pool:
            return dict(zip(self.nodes, pool.map(probe, self.nodes)))

    def workspaces(self, device="auto", refresh=False):
        names = list(self.nodes) if device=="auto" else [device]
        def probe(name):
            try:
                return self.call(name,"/refresh",{}) if refresh else self.call(name,"/workspaces")
            except (KeyError, OSError, ValueError, http.client.HTTPException):
                return dict(error="Cannot read authorized folders",folders=[])
        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            return dict(zip(names,pool.map(probe,names)))

    def resolve(self, cwd, device="auto", workspace=""):
        source = bridge.project_path(cwd)
        if (not source.is_absolute() or source.resolve()!=source or not source.is_dir()
                or ".." in source.parts or source.parent==source):
            raise ValueError("Gateway requires a local, absolute shared project path")
        identity = lan.project_id(source)
        config = bridge.HOME/"shares.json"
        shares = json.loads(config.read_text()) if config.exists() else []
        problems = []
        matches = []
        inventories = self.workspaces(device,True)
        for rule in shares:
            base = bridge.project_path(rule["source"])
            node = rule["device"]
            if node not in inventories or not source.is_relative_to(base) or base.parent==base:
                continue
            inventory = inventories[node]
            if inventory.get("error"):
                problems.append(f"{node}: {inventory['error']}")
                continue
            kind = PureWindowsPath if inventory.get("platform")=="win32" else PurePosixPath
            expected = kind(rule["target"]).joinpath(*source.relative_to(base).parts)
            folders = [f for f in inventory["folders"] if kind(f["path"]) == expected]
            if not folders:
                problems.append(f"{node}: expected folder not connected or inaccessible")
            for folder in folders:
                if folder.get("identity") != identity:
                    problems.append(f"{node}: project ID missing or different")
                    continue
                if not folder["aliases"]:
                    problems.append(f"{node}: no registered workspace")
                for alias in folder["aliases"]:
                    if not workspace or workspace==alias:
                        matches.append(dict(device=node,workspace=alias,identity=identity))
        if len(matches)!=1:
            if not matches and problems:
                raise ValueError("; ".join(problems))
            raise ValueError("Multiple authorized workspaces, specify device or workspace" if matches else "No matching share rule")
        return matches[0]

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
        with closing(self.connect()) as db, db:
            row = db.execute("SELECT node FROM routes WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("Unknown task")
        return self.result(row[0], key, "cancel", {}) if cancel else self.result(row[0], key)

    def mapped_project(self, cwd, device, workspace):
        config = bridge.HOME/"project-map.json"
        if not config.is_file():
            raise ValueError("Missing gateway project-map.json")
        kind = PureWindowsPath if PureWindowsPath(cwd).drive else PurePosixPath
        path = kind(cwd)
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("Expected absolute project path")
        matches = []
        for entry in json.loads(config.read_text(encoding="utf-8-sig")):
            source = kind(entry["source"])
            if path == source and source.parent != source:
                matches.append((entry["device"],entry["workspace"]))
        if len(matches) != 1:
            raise ValueError("No unique mapping for session project")
        node, alias = matches[0]
        if (node not in self.nodes or not alias or device not in ("auto",node)
                or (workspace and workspace != alias)):
            raise ValueError("Conflicting project mapping")
        return node, alias

    def ask(self, prompt, timeout_s=600, device="auto", request_id=None, background=True, mode="auto", workspace="", session="", cwd=""):
        resolved = None
        if self.paired and (mode=="task" or workspace) and not cwd:
            raise ValueError("Paired tasks require source cwd")
        if cwd:
            if self.paired:
                resolved = self.resolve(cwd,device,workspace)
                device, workspace = resolved["device"], resolved["workspace"]
            else:
                device, workspace = self.mapped_project(cwd, device, workspace)
            if mode == "auto":
                mode = "task"
        if mode == "task" and (device == "auto" or not workspace):
            raise ValueError("Specify device and workspace for project tasks")
        if mode not in ("task","chat","auto") or (mode != "task" and (workspace or session)):
            raise ValueError("Invalid task context")
        if not prompt.strip() or len(prompt) > 50000 or not 5 <= timeout_s <= 3600:
            raise ValueError("Invalid prompt or timeout")
        key = uuid.UUID(request_id).hex if request_id is not None else uuid.uuid4().hex
        body = dict(prompt=prompt, timeout_s=timeout_s, request_id=key, background=True)
        extra = []
        if mode != "auto":
            body.update(mode=mode, workspace=workspace, session=session)
            extra = [mode, workspace, session]
            if cwd:
                extra.append(cwd)
        if resolved:
            body["project_id"] = resolved["identity"]
            extra.append(resolved["identity"])
        if len(json.dumps(body, ensure_ascii=False).encode()) > 250000:
            raise ValueError("Request too large")
        digest = hashlib.sha256(json.dumps([prompt, timeout_s, device, *extra]).encode()).hexdigest()
        # Separate lock keeps selection and enqueue serialized across stdio clients
        # while allowing the durable routing commit before the network operation.
        with closing(sqlite3.connect(self.path.with_name("dispatch.db"), timeout=15)) as lock, lock:
            lock.execute("BEGIN IMMEDIATE")
            name, existing = self.reserve(key, digest, device, workspace if cwd else "")
            row = self.result(name, key) if existing else self.result(name, key, "ask", body)
        deadline = time.monotonic() + min(120, timeout_s)
        while not background and row["state"] in ("queued", "sending", "running") and time.monotonic() < deadline:
            time.sleep(1)
            row = self.result(name, key)
        return row

    def reserve(self, key, digest, device, mapped=""):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            route = db.execute("SELECT node,digest FROM routes WHERE id=?", (key,)).fetchone()
            if route:
                name, previous = route
                if previous != digest:
                    raise ValueError("request_id conflict")
            else:
                available = [(info["queued"], name) for name, info in self.devices().items()
                             if device in ("auto", name) and info["state"] == "idle"
                             and (not mapped or self.paired or mapped in info.get("workspaces", []))]
                if not available:
                    raise ValueError("No idle worker for requested device")
                name = min(available)[1]
                db.execute("INSERT INTO routes VALUES(?,?,?)", (key, name, digest))
        return name, bool(route)


def server_for(gateway):
    server = FastMCP("gemini-bridge", host="127.0.0.1", stateless_http=True, json_response=True)

    @server.tool()
    def gemini_devices(cwd: str = "") -> dict[str, Any]:
        """List workers. On paired gateways pass cwd to check project mapping on idle desktops (may open folder menu)."""
        return gateway.devices(cwd)

    if gateway.paired:
        @server.tool()
        def gemini_workspaces(device: str="auto") -> dict[str, Any]:
            """List Gemini folders, registered aliases and project IDs of paired devices."""
            return gateway.workspaces(device)

        @server.tool()
        def gemini_refresh_workspaces(device: str="auto") -> dict[str, Any]:
            """Re-read connected folders from Gemini on idle desktops."""
            return gateway.workspaces(device,True)

        @server.tool()
        def gemini_resolve_workspace(cwd: str, device: str="auto") -> dict[str, Any]:
            """Verify shared project by prefix, authorization and project ID before sending."""
            return gateway.resolve(cwd,device)

    @server.tool()
    async def gemini_ask_tool(prompt: str, ctx: Context, timeout_s: int = 600, device: str = "auto",
                        request_id: str | None = None, background: bool = True,
                        mode: str = "auto", workspace: str = "", session: str = "", cwd: str = "") -> dict[str, Any]:
        """For project tasks pass mode=task and cwd equal to the caller project root every time. Use a unique UUID per task and poll by task_id."""
        cwd = await session_directory(ctx, mode, workspace, cwd)
        return await asyncio.to_thread(gateway.ask, prompt, timeout_s, device, request_id, background, mode, workspace, session, cwd)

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
    if "BRIDGE_DEVICES" in os.environ:
        gateway = Gateway(json.loads(os.environ["BRIDGE_DEVICES"]))
    else:
        gateway = Gateway(json.loads(lan.PAIRS.read_text()), paired=True)
    server = server_for(gateway)
    if args.transport == "stdio":
        server.run()
    else:
        uvicorn.run(Auth(server.streamable_http_app()), host="127.0.0.1", port=args.port, access_log=False)
