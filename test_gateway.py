import asyncio
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

import api
import bridge
import gateway


class Tests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(bridge, "HOME", home))
        self.enterContext(patch.dict(os.environ, BRIDGE_STATE=str(home), BRIDGE_TOKEN_A="a"*32,
                                     BRIDGE_TOKEN_B="b"*32, BRIDGE_GATEWAY_TOKEN="g"*32))
        server = api.ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        server.token = b"a"*32
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.ports = {"a": server.server_port}
        self.router = gateway.Gateway(self.ports)
        (home/"worker.tick").touch()

    def test_route(self):
        self.assertEqual(self.router.devices()["a"]["state"], "idle")
        key = str(uuid.uuid4())
        task = self.router.ask("one", request_id=key)
        self.assertEqual(gateway.Gateway(self.ports).ask("one", request_id=key), task)
        with self.assertRaises(ValueError):
            self.router.ask("two", request_id=key)
        bridge.claim()
        self.assertEqual(self.router.lookup(key, True)["state"], "sending")
        with self.assertRaises(ValueError):
            self.router.ask("busy")
        bridge.update(task["task_id"], "uncertain")
        self.assertEqual(self.router.devices()["a"]["state"], "blocked")

    def test_selection(self):
        router = gateway.Gateway(dict(self.ports, b=1234))
        with patch.object(router, "devices", return_value={"a": dict(state="idle", queued=0),
                                                           "b": dict(state="busy", queued=0)}):
            with self.assertRaises(ValueError):
                router.ask("test", device="b")
            self.assertEqual(router.ask("test")["device"], "a")

    def test_lost_reply(self):
        key = uuid.uuid4().hex
        with patch.object(self.router, "call", side_effect=[dict(state="idle", queued=0), OSError()]):
            self.assertEqual(self.router.ask("x", request_id=key)["state"], "unknown")
        self.assertEqual(self.router.ask("x", request_id=key)["state"], "unknown")
        self.assertIsNone(bridge.claim())

    def test_wire(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}/mcp"
        env = dict(os.environ, BRIDGE_DEVICES=gateway.json.dumps(self.ports))
        proc = subprocess.Popen([sys.executable, str(Path(__file__).with_name("gateway.py")),
                                 "http", "--port", str(port)], env=env)
        try:
            with httpx.Client(trust_env=False) as client:
                for _ in range(120):
                    try:
                        self.assertEqual(client.post(url).status_code, 401)
                        break
                    except httpx.ConnectError:
                        time.sleep(.1)
                else:
                    self.fail("gateway did not start")
            asyncio.run(self.exercise(url))
        finally:
            proc.terminate()
            proc.wait(10)

    async def exercise(self, url):
        headers = {"Authorization": "Bearer " + "g"*32}
        async with httpx.AsyncClient(headers=headers, trust_env=False) as client:
            async with streamable_http_client(url, http_client=client) as (reader, writer, _):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    self.assertEqual(len((await session.list_tools()).tools), 4)
                    async def call(name, **args):
                        result = await session.call_tool("gemini_"+name, args)
                        self.assertFalse(result.isError, result)
                        return result.structuredContent
                    self.assertEqual((await call("devices"))["a"]["state"], "idle")
                    task = await call("ask_tool", prompt="fixture")
                    key = task["task_id"]
                    self.assertEqual((await call("task_status", task_id=key))["state"], "queued")
                    self.assertEqual((await call("task_cancel", task_id=key))["state"], "cancelled")
                    self.assertIsNone(bridge.claim())

    def test_concurrent_stdio(self):
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client

        key = uuid.uuid4().hex
        params = StdioServerParameters(command=sys.executable,
            args=[str(Path(__file__).with_name("gateway.py")), "stdio"],
            env=dict(os.environ, BRIDGE_DEVICES=gateway.json.dumps(self.ports)))

        async def submit():
            async with stdio_client(params) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    result = await session.call_tool("gemini_ask_tool", {"prompt":"demo", "request_id":key})
                    self.assertEqual(result.structuredContent["task_id"], key)
                    self.assertEqual(result.structuredContent["state"], "queued")

        async def run():
            await asyncio.gather(submit(), submit())

        with patch.object(api, "ask", wraps=api.ask) as ask:
            asyncio.run(run())
            ask.assert_called_once()
        self.assertEqual(bridge.health()["queued"], 1)

    def test_project_route(self):
        with patch.dict(os.environ, BRIDGE_PROJECT=str(bridge.HOME)):
            self.assertIn("default", self.router.devices()["a"]["workspaces"])
            with self.assertRaises(ValueError):
                self.router.ask("test", mode="task", workspace="default")
            job = self.router.ask("test", mode="task", workspace="default", device="a")
            self.assertEqual(job["state"], "queued")
            self.assertEqual(job["workspace"], "default")
            with bridge.db() as db:
                self.assertIsNone(db.execute("SELECT id FROM jobs WHERE state='queued'").fetchone())
            self.assertEqual(self.router.lookup(job["task_id"], True)["state"], "cancelled")

    def test_context_switch(self):
        from mcp import StdioServerParameters, types
        from mcp.client.stdio import stdio_client
        parent = bridge.HOME / "trusted"
        first, second = parent/"one project", parent/"two"
        for project in (first,second):
            (project/".git").mkdir(parents=True)
            (project/"src").mkdir()
        (bridge.HOME/"project-roots.json").write_text(gateway.json.dumps([str(parent)]))
        params = StdioServerParameters(command=sys.executable,
            args=[str(Path(__file__).resolve().with_name("api.py")), "mcp"], env=dict(os.environ))
        current = []
        async def roots(ctx):
            return types.ListRootsResult(roots=[types.Root(uri=p.as_uri()) for p in current])
        async def run():
            async with stdio_client(params) as streams:
                async with ClientSession(*streams, list_roots_callback=roots) as client:
                    await client.initialize()
                    async def submit(**extra):
                        return await client.call_tool("gemini_ask_tool",dict(prompt="fixture",mode="task",background=True,**extra))
                    for path in (first,second):
                        current[:] = [path/"src"]
                        result = await submit()
                        self.assertFalse(result.isError,result)
                        self.assertEqual(result.structuredContent["workspace"],"local:"+str(path.resolve()))
                    current.append(first)
                    self.assertTrue((await submit()).isError)
                    self.assertTrue((await submit(cwd=str(first),workspace="default")).isError)
                    self.assertTrue((await submit(cwd=str(bridge.HOME/"missing"))).isError)
                    self.assertFalse((await submit(cwd=str(first))).isError)
        asyncio.run(run())
        self.assertEqual(bridge.health()["queued"],3)

    def test_cross_device_context(self):
        config = bridge.HOME/"project-map.json"
        row = dict(source=r"D:\dev\one", device="a",workspace="default")
        config.write_text(gateway.json.dumps([row]))
        with patch.dict(os.environ, BRIDGE_PROJECT=str(bridge.HOME)):
            job = self.router.ask("test",cwd="d:/dev/one")
            self.assertEqual((job["device"],job["workspace"],job["mode"]),("a","default","task"))
            for source in ("D:/other/one","D:/dev/one/../one","one"):
                with self.assertRaises(ValueError):
                    self.router.ask("test",cwd=source)
            config.write_text(gateway.json.dumps([row,row]))
            with self.assertRaises(ValueError):
                self.router.ask("test",cwd=row["source"])

    def test_paired_project(self):
        import lan
        root = bridge.HOME.resolve()/"share"/"demo"
        root.mkdir(parents=True)
        marker = root/".gemini-bridge-id"
        marker.write_text(uuid.uuid4().hex)
        config = bridge.HOME/"shares.json"
        config.write_text(gateway.json.dumps([dict(source=str(bridge.HOME/"share"),target=str(root.parent),device="a")]))
        paired = gateway.Gateway({"a":dict(host="example")}, paired=True)
        with patch.dict(os.environ,BRIDGE_PROJECT=str(root)), patch.object(lan,"connected",return_value=[root]), patch.object(
                lan,"remote",side_effect=lambda peer,path,body:self.router.call("a",path,body)):
            self.assertEqual(paired.resolve(str(root))["workspace"], "default")
            self.assertTrue(paired.devices(str(root))["a"]["project_ready"])
            with patch.object(lan,"connected",side_effect=ValueError("Open task mode")):
                info = paired.devices(str(root))["a"]
                self.assertEqual(info["state"], "idle")
                self.assertFalse(info["project_ready"])
                self.assertIn("Open task mode", info["project_error"])
            with patch.object(lan,"connected",side_effect=RuntimeError("private text")):
                self.assertNotIn("private text", str(paired.workspaces(refresh=True)))
            task = paired.ask("fixture",cwd=str(root))
            self.assertEqual(task["state"],"queued")
            marker.write_text(uuid.uuid4().hex)
            bridge.claim()
            with patch.object(bridge.sys,"platform","darwin"):
                bridge.execute(task["task_id"])
            self.assertEqual(bridge.status(task["task_id"])["state"],"rejected")
            with patch.object(lan,"connected",return_value=[]), self.assertRaises(ValueError):
                paired.ask("fixture",cwd=str(root))
            with patch.object(lan,"project_id",side_effect=["a"*32,"b"*32]), self.assertRaises(ValueError):
                paired.resolve(str(root))
            with self.assertRaises(ValueError):
                paired.ask("fixture",device="a",workspace="default",mode="task")

    def test_fixed_windows_folder(self):
        import lan
        from unittest.mock import MagicMock
        app = MagicMock()
        app.is_generating.return_value = app.approval_pending.return_value = False
        app.window.return_value.descendants.return_value = []
        with patch.object(lan.sys, "platform", "win32"), patch.object(bridge, "draft", return_value=False), patch(
                "gemini_driver.GeminiApp", return_value=app), patch(
                "gemini_driver.ProjectUI.bound_static", return_value=True) as exact, patch.object(
                bridge, "projects", return_value={"a":"/demo"}) as projects:
            self.assertEqual(lan.connected(), [Path("/demo")])
            projects.return_value = {"a":"/demo", "b":"/other"}
            with self.assertRaisesRegex(ValueError, "Open task mode"):
                lan.connected()
            exact.return_value = False
            with self.assertRaisesRegex(ValueError, "Open task mode"):
                lan.connected()

    def test_new_tools(self):
        paired=gateway.Gateway({"a":dict(host="example")},paired=True)
        names={tool.name for tool in asyncio.run(gateway.server_for(paired).list_tools())}
        self.assertTrue({"gemini_workspaces","gemini_refresh_workspaces","gemini_resolve_workspace"} <= names)
