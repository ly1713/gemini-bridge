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
