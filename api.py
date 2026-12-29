import hmac
import json
import os
import sys
import time
from typing import Any
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from bridge import submit, status, health, cancel


def ask(prompt, timeout_s=600, fresh=True, mentions=None, request_id=None, background=False, verbose=False):
    if fresh is not True or mentions:
        raise ValueError("only isolated tasks without mentions supported")
    task = submit(prompt, timeout_s, request_id)
    deadline = time.monotonic()+min(120,timeout_s)
    while not background and task["state"] in ("queued","sending","running") and time.monotonic()<deadline:
        time.sleep(.25)
        task = status(task["task_id"])
    return task


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def reply(self, code, obj):
        data = json.dumps(obj,ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not hmac.compare_digest(self.headers.get("X-Gemini-Win-Token","").encode(),self.server.token):
            return self.reply(401,{"error":"unauthorized"})
        path = urlsplit(self.path).path
        try:
            if self.command=="GET" and path=="/health":
                return self.reply(200, health())
            if self.command=="POST" and path.startswith("/cancel/"):
                return self.reply(200, cancel(path[8:]))
            if self.command=="POST" and path=="/ask":
                n = int(self.headers.get("Content-Length",0))
                if not 0<n<=250000:
                    raise ValueError()
                result = ask(**json.loads(self.rfile.read(n)))
                return self.reply(202 if result["state"] in ("queued","sending","running") else 200,result)
            if self.command=="GET" and path.startswith("/tasks/"):
                return self.reply(200,status(path[7:]))
        except (TypeError, ValueError, AttributeError):
            return self.reply(400,{"error":"invalid request or unknown task"})
        self.reply(404,{})

    do_POST = do_GET


def mcp_server():
    from mcp.server.fastmcp import FastMCP
    server = FastMCP("gemini-bridge")

    @server.tool()
    def gemini_ask_tool(prompt:str, timeout_s:int=600, fresh:bool=True, verbose:bool=False,
                        mentions:list[str]=None, background:bool=False, request_id:str=None) -> dict[str, Any]:
        return ask(prompt,timeout_s,fresh,mentions,request_id,background,verbose)

    @server.tool()
    def gemini_task_status(task_id:str) -> dict[str, Any]:
        return status(task_id)
    @server.tool()
    def gemini_task_cancel(task_id: str) -> dict[str, Any]:
        """Cancel only a queued job. Check returned state."""
        return cancel(task_id)

    @server.tool()
    def gemini_devices() -> dict[str, Any]:
        return {"local": health()}
    return server


if __name__=="__main__":
    if sys.argv[1]=="mcp":
        mcp_server().run()
    elif sys.argv[1]=="http":
        token = os.environ["BRIDGE_TOKEN"].encode()
        if len(token)<32:
            raise ValueError("token too short")
        with ThreadingHTTPServer(("127.0.0.1",8793), Handler) as server:
            server.token = token
            server.serve_forever()
