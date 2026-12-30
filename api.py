import asyncio
import hmac
import json
import os
import sys
import time
from typing import Any
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from bridge import submit, status, health, cancel


def ask(prompt, timeout_s=600, fresh=True, mentions=None, request_id=None, background=False, verbose=False, mode="auto", workspace="", session="", cwd="", project_id=""):
    if fresh is not True or mentions:
        raise ValueError("only isolated tasks without mentions supported")
    task = submit(prompt, timeout_s, request_id, mode, workspace, session, cwd, project_id)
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
            if (self.command,path) in (("GET","/workspaces"),("POST","/refresh")):
                from lan import inventory
                try:
                    result = inventory(path=="/refresh")
                except Exception as exc:
                    # Do not expose arbitrary UI text or local paths over the API.
                    known = {"Desktop busy", "Open task mode", "Folder menu already open",
                             "Open exactly one unlocked Gemini.exe chat window",
                             "Expected one Gemini ql-editor", "Missing Accessibility permission"}
                    reason = str(exc) if isinstance(exc, ValueError) and str(exc) in known else "Desktop folder inspection failed"
                    result = dict(error=reason, folders=[], platform=sys.platform)
                return self.reply(200,result)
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
        except (TypeError, ValueError, AttributeError, OSError):
            return self.reply(400,{"error":"invalid request or unknown task"})
        self.reply(404,{})

    do_POST = do_GET


async def session_directory(ctx, mode, workspace, cwd):
    if mode != "task" or workspace or cwd:
        return cwd
    from mcp import types
    from urllib.request import url2pathname
    session = ctx.session
    if not session.check_client_capability(types.ClientCapabilities(roots=types.RootsCapability())):
        raise ValueError("Pass cwd from this conversation, not the MCP process directory")
    roots = (await asyncio.wait_for(session.list_roots(), timeout=5)).roots
    if len(roots) != 1:
        raise ValueError("Multiple or missing roots. Pass the exact current session cwd")
    uri = urlsplit(str(roots[0].uri))
    if uri.scheme != "file" or uri.netloc not in ("", "localhost") or uri.query or uri.fragment:
        raise ValueError("Expected a local file workspace URI")
    return url2pathname(uri.path)


def mcp_server():
    from mcp.server.fastmcp import FastMCP, Context
    server = FastMCP("gemini-bridge")

    @server.tool()
    async def gemini_ask_tool(prompt:str, ctx:Context, timeout_s:int=600, fresh:bool=True, verbose:bool=False,
                        mentions:list[str]=None, background:bool=False, request_id:str=None,
                        mode:str="auto", workspace:str="", session:str="", cwd:str="") -> dict[str, Any]:
        """For project work use mode=task and pass cwd as the current conversation absolute directory on EVERY call. Windows session is previous task_id, Mac session is a Dock conversation ID."""
        cwd = await session_directory(ctx, mode, workspace, cwd)
        return await asyncio.to_thread(ask,prompt,timeout_s,fresh,mentions,request_id,background,verbose,mode,workspace,session,cwd)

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
