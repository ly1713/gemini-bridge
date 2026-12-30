"""Agent-friendly local installation and end-to-end verification."""
import hashlib
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
import tempfile
import uuid

ROOT = Path(__file__).resolve().parent
ENV = ROOT / ".venv"
PY = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
NAME = "gemini-bridge"
TOOLS = {"gemini_devices", "gemini_ask_tool", "gemini_task_status", "gemini_task_cancel"}


def check_desktop(prepare=False):
    import bridge
    if sys.platform == "win32":
        from gemini_driver import GeminiApp
        app = GeminiApp()
        window = app.window()
        if app.is_generating(window) or bridge.draft(app.edit_box(window)):
            raise SystemExit("Gemini is busy or has a draft. Preserve the draft and retry when idle.")
        app.document_text(window)
    elif sys.platform == "darwin":
        bridge.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
        bridge.ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        def dock(*args, **kwargs):
            return subprocess.run([*bridge.dock_command(), *args], env=bridge.dock_env(), **kwargs)
        dock("check", check=True)
        target = ["--dir", str(bridge.ROOT)]
        result = dock("resolve-mount", *target, "--json", capture_output=True)
        data = json.loads(result.stdout)
        if data.get("folder_mode") not in ("exact", "parent"):
            if not prepare:
                raise SystemExit("Run install.py prepare-mac and grant the dedicated workspace access.")
            if dock("connect-folder", *target).returncode:
                raise SystemExit(f"Connect this directory in Gemini and retry: {bridge.ROOT}")
        if not os.environ.get("BRIDGE_DOCK_CONV_ID"):
            free = dock("pool-free", *target, "--json", capture_output=True)
            if free.returncode and prepare and json.loads(free.stdout).get("total_for_mount") == 0:
                dock("prepare-pool", *target, "--count", "1", check=True)
                free = dock("pool-free", *target, "--json", capture_output=True)
            if free.returncode:
                raise SystemExit("No free Mac session. Check access, or run prepare-mac for initial setup.")
    else:
        raise SystemExit("Desktop execution requires Windows or macOS. Use gateway.py on Linux.")


def register(client, gateway=False):
    command = ([str(PY), str(ROOT/"gateway.py"), "stdio"] if gateway else
               [str(PY), str(ROOT/"install.py"), "serve"])
    if client == "manual":
        print(json.dumps({"mcpServers": {NAME: {"command": command[0], "args": command[1:]}}}))
        return
    cli = shutil.which(client)
    if not cli:
        raise SystemExit(f"{client} CLI not found. Use --client manual.")
    folder = Path(os.environ.get("CODEX_HOME", Path.home()/".codex") if client == "codex"
                  else os.environ.get("CLAUDE_CONFIG_DIR", Path.home()/".claude"))
    dest = folder/"skills"/NAME/"SKILL.md"
    skill = (ROOT/"skills"/NAME/"SKILL.md").read_bytes()
    previous = dest.read_bytes() if dest.exists() else None
    upgrade = previous is not None and hashlib.sha256(previous).hexdigest() in (
        "9677b970c167702900badece28a7ea5542ba887756885b127e60e27cba3f93e5",
        "bec76c76ca825a600f097492aece78a3b1db5beab26145a4ea89551223005dfd")
    if previous is not None and previous != skill and not upgrade:
        raise SystemExit(f"Existing skill differs, preserved {dest}")
    existing = subprocess.run([cli, "mcp", "get", NAME], capture_output=True)
    if existing.returncode == 0:
        if not all(os.fsencode(part) in existing.stdout for part in command[:2]):
            raise SystemExit("Existing MCP entry differs. Preserved it. Inspect with mcp get gemini-bridge.")
    else:
        scope = ["--scope", "user"] if client == "claude" else []
        if client == "codex" and not gateway:
            for key in ("BRIDGE_STATE", "BRIDGE_PROJECT"):
                if os.environ.get(key):
                    scope.extend(["--env", f"{key}={Path(os.environ[key]).resolve()}"])
        subprocess.run([cli, "mcp", "add", *scope, NAME, "--", *command], check=True)
        subprocess.run([cli, "mcp", "get", NAME], check=True, stdout=subprocess.DEVNULL)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if upgrade and dest.read_bytes() == previous and not dest.is_symlink():
        with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as updated:
            updated.write(skill)
        os.replace(updated.name,dest)
    elif not dest.exists():
        with dest.open("xb") as file:
            file.write(skill)
    print(f"Registered {client}. Reload the client and check gemini_devices.")


async def verify(live=False, gateway=False):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    mode = "serve" if live else "schema"
    args = [str(ROOT/"gateway.py"), "stdio"] if gateway else [str(ROOT/"install.py"), mode]
    params = StdioServerParameters(command=sys.executable, args=args,
                                  env=dict(os.environ))
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            expected = set(TOOLS)
            if gateway and "BRIDGE_DEVICES" not in os.environ:
                expected.update({"gemini_workspaces","gemini_refresh_workspaces","gemini_resolve_workspace"})
            if {t.name for t in (await session.list_tools()).tools} != expected:
                raise RuntimeError("Unexpected MCP tools")
            async def call(name, **args):
                result = await session.call_tool("gemini_"+name, args)
                if result.isError or not result.structuredContent:
                    raise RuntimeError("MCP failed: "+name)
                return result.structuredContent
            devices = await call("devices")
            if gateway:
                print("Gateway MCP", devices)
                if not devices or any(d["state"] != "idle" for d in devices.values()):
                    raise RuntimeError("All configured workers must be idle for initial setup")
                return
            info = devices["local"]
            print("MCP OK", info, flush=True)
            if not live:
                return
            if info["state"] != "idle" or info["queued"]:
                raise RuntimeError("Worker unavailable or busy")
            a, b = secrets.randbelow(900)+100, secrets.randbelow(90)+10
            key = uuid.uuid4().hex
            print("Single live request. If interrupted check task", key, flush=True)
            row = await call("ask_tool", prompt=f"Calculate {a} times {b}. Use only digits for the answer. Preserve any required task markers or result file protocol.",
                             request_id=key, background=True, timeout_s=180)
            deadline = time.monotonic()+195
            while row["state"] in ("queued","sending","running") and time.monotonic()<deadline:
                await asyncio.sleep(2)
                row = await call("task_status", task_id=key)
            if row["task_id"] != key or row["state"] != "done" or row["answer"].strip() != str(a*b):
                raise RuntimeError(f"Live check failed ({row['state']}). Inspect {key}. Do not resend.")
            print("LIVE PASS", key)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install","install-gateway","probe-gateway","doctor","prepare-mac","verify","serve","schema","smoke"])
    parser.add_argument("--client", choices=["manual","codex","claude"], default="manual")
    args = parser.parse_args()
    if args.action in ("install", "install-gateway"):
        gateway = args.action == "install-gateway"
        if sys.version_info < (3, 11):
            raise SystemExit("Python 3.11+ required")
        if not PY.is_file():
            subprocess.run([sys.executable, "-m", "venv", str(ENV)], check=True)
        subprocess.run([str(PY), "-m", "pip", "install", "-r", str(ROOT/"requirements.txt")], check=True)
        subprocess.run([str(PY), str(ROOT/"install.py"), "probe-gateway" if gateway else "doctor"], check=True)
        register(args.client, gateway)
        return
    if args.action == "probe-gateway":
        asyncio.run(verify(gateway=True))
        return
    if args.action in ("serve", "schema"):
        import api
        if args.action == "serve":
            if sys.platform not in ("win32", "darwin"):
                raise SystemExit("Use install-gateway on Linux")
            import bridge
            import threading
            def supervise():
                while True:
                    try:
                        bridge.worker()
                    except (BlockingIOError, PermissionError):
                        time.sleep(1)
            threading.Thread(target=supervise, daemon=True).start()
            for _ in range(50):
                if bridge.health()["state"] != "offline":
                    break
                time.sleep(.1)
            if bridge.health()["state"] == "offline":
                raise SystemExit("Worker unavailable")
        api.mcp_server().run()
        return
    if args.action == "prepare-mac" and sys.platform != "darwin":
        raise SystemExit("macOS only")
    if args.action != "smoke":
        check_desktop(args.action == "prepare-mac")
    if args.action == "prepare-mac":
        print("Mac workspace ready. Continue with install.")
        return
    if args.action == "verify":
        asyncio.run(verify(live=True))
    else:
        with tempfile.TemporaryDirectory() as state:
            os.environ["BRIDGE_STATE"] = state
            asyncio.run(verify())


if __name__ == "__main__":
    main()
