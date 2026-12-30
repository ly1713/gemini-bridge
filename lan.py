"""SSH-paired desktop transport. Only the desktop opens its local API."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time

import bridge

PAIRS = bridge.HOME / "peers.json"
KEY = Path.home()/".gemini-bridge-lan" / "desktop.token"
PORT = 8793
_lock = threading.Lock()
_cache = None


def discover():
    """List local SSH aliases without contacting any hosts."""
    config = Path.home()/".ssh"/"config"
    if not config.exists():
        return []
    aliases = []
    for line in config.read_text().splitlines():
        words = line.split("#")[0].split()
        if words and words[0].lower() == "host":
            aliases.extend(x for x in words[1:] if re.fullmatch(r"[\w][\w.-]*", x))
    return sorted(set(aliases))


def parse_folder(label):
    for i, ch in enumerate(label):
        if ch == " ":
            path = Path(label[i+1:].strip()).expanduser()
            if path.is_absolute() and path.name == label[:i]:
                return path


def connected():
    if sys.platform == "darwin":
        p = subprocess.run([*bridge.dock_command(), "resolve-mount", "--dir", str(bridge.ROOT),
                            "--json"], capture_output=True, env=bridge.dock_env(), timeout=15)
        return [Path(x) for x in json.loads(p.stdout)["connected_folders"]]
    if sys.platform != "win32":
        raise ValueError("No desktop")
    from gemini_driver import GeminiApp
    app = GeminiApp()
    win = app.window()
    if app.is_generating(win) or bridge.draft(app.edit_box(win)) or app.approval_pending(win):
        raise ValueError("Desktop busy")
    buttons = [c for c in win.descendants(control_type="Button")
               if "folder-chip" in c.class_name().split() and c.is_visible()]
    if not buttons:
        # A follow-up window may expose a fixed folder without a menu.
        # Only trust one registered path confirmed by full UIA metadata.
        from gemini_driver import ProjectUI
        matches = {Path(raw) for raw in bridge.projects().values()
                   if ProjectUI(win, "task", Path(raw)).bound_static()}
        if len(matches) == 1:
            return list(matches)
    if len(buttons) != 1:
        raise ValueError("Open task mode")
    toggle = buttons[0].iface_expand_collapse
    if toggle.CurrentExpandCollapseState != 0:
        raise ValueError("Folder menu already open")
    toggle.Expand()
    try:
        time.sleep(.7)
        return [path for c in win.descendants(control_type="ListItem")
                if c.is_visible() and "folder-menu-item" in c.class_name().split()
                and (path := parse_folder(c.element_info.name))]
    finally:
        if toggle.CurrentExpandCollapseState == 1:
            toggle.Collapse()


def project_id(root):
    marker = root/".gemini-bridge-id"
    if marker.is_symlink() or not marker.is_file() or marker.stat().st_size>64:
        raise ValueError("Missing project ID")
    value = marker.read_text(encoding="ascii").strip()
    if not re.fullmatch("[a-f0-9]{32}",value):
        raise ValueError("Invalid project ID")
    return value


def inventory(refresh=False):
    global _cache
    with _lock:
        if not refresh and _cache and time.monotonic()-_cache[0] < 45:
            return _cache[1]
        if bridge.health()["state"] in ("busy","blocked"):
            raise ValueError("Desktop busy")
        roots = connected()
        registered = bridge.projects()
        items = []
        for path in roots:
            if not path.is_absolute() or not path.is_dir() or not bridge.direct_path(path):
                continue
            if sys.platform == "win32":
                mapped = [Path(raw) for raw in registered.values()
                          if len(Path(raw).drive)==2 and Path(raw).is_dir()
                          and bridge.direct_path(Path(raw)) and Path(raw).resolve() == path]
                if len(set(mapped)) == 1:
                    path = mapped[0]
            aliases = [a for a, raw in registered.items() if bridge.project_path(raw) == path]
            try:
                alias = bridge.resolve_project(str(path))
                if Path(bridge.binding("task",alias,"")[2]) == path and alias not in aliases:
                    aliases.append(alias)
            except ValueError:
                pass
            try:
                identity = project_id(path)
            except (ValueError,OSError):
                identity = None
            items.append(dict(path=str(path), aliases=aliases, identity=identity))
        data = dict(platform=sys.platform, folders=items, checked_at=int(time.time()))
        _cache = (time.monotonic(), data)
        return data


def local_call(path, body):
    if path not in ("/health","/workspaces","/refresh","/ask") and not re.fullmatch(
            r"/(tasks|cancel)/[a-f0-9]{32}", path):
        raise ValueError("Invalid path")
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    try:
        conn.request("POST" if body is not None else "GET", path,
                     None if body is None else json.dumps(body, ensure_ascii=False).encode(),
                     {"X-Gemini-Win-Token": KEY.read_text().strip()})
        resp = conn.getresponse()
        if resp.status not in (200,202):
            raise ValueError("Desktop rejected request")
        return json.loads(resp.read())
    finally:
        conn.close()


def remote(peer, path, body=None):
    host = peer["host"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]*",host):
        raise ValueError("Invalid host")
    args = [peer["python"],peer["script"]]
    if not all(re.fullmatch(r"[a-zA-Z0-9_.:/\\ -]+", x) and not x.startswith("-") for x in args):
        raise ValueError("Invalid desktop path")
    cmd = " ".join('"'+x+'"' for x in args)+" relay"
    try:
        p = subprocess.run(["ssh","-T","-oBatchMode=yes","-oStrictHostKeyChecking=yes",
                            "-oConnectTimeout=4",host,cmd], input=json.dumps([path,body]).encode(),
                           capture_output=True, timeout=26)
    except subprocess.TimeoutExpired as exc:
        raise OSError("Desktop timeout") from exc
    if p.returncode:
        raise OSError("SSH or desktop API unavailable")
    return json.loads(p.stdout)


def serve():
    from api import Handler, ThreadingHTTPServer
    bridge.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not KEY.exists():
        with os.fdopen(os.open(KEY,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as f:
            f.write(secrets.token_urlsafe(40))
    with ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as http:
        http.token = KEY.read_bytes().strip()
        if len(http.token)<32:
            raise ValueError("Invalid device token")
        threading.Thread(target=bridge.worker,daemon=True).start()
        http.serve_forever()


def startup(enable):
    """Register as the current desktop user, never as a system service."""
    script = str(Path(__file__).resolve())
    label = "local.gemini-bridge.lan"
    if sys.platform == "darwin":
        import plistlib
        target = Path.home()/"Library"/"LaunchAgents"/(label+".plist")
        domain = f"gui/{os.getuid()}"
        if enable:
            target.parent.mkdir(exist_ok=True,parents=True)
            KEY.parent.mkdir(mode=0o700,exist_ok=True)
            with target.open("xb") as stream:
                plistlib.dump(dict(Label=label,ProgramArguments=[sys.executable,script,"serve"],
                    RunAtLoad=True,KeepAlive=True,ThrottleInterval=20,
                    StandardErrorPath=str(KEY.parent/"service.log")),stream)
            subprocess.run(["launchctl","bootstrap",domain,str(target)],check=True)
        else:
            if plistlib.loads(target.read_bytes()).get("ProgramArguments") != [sys.executable,script,"serve"]:
                raise ValueError("Launch agent belongs to another installation")
            subprocess.run(["launchctl","bootout",domain+"/"+label],check=True)
            target.unlink()
    elif sys.platform == "win32":
        env = dict(os.environ, GB_PY=sys.executable, GB_SCRIPT=script, GB_LABEL=label)
        setup = """
        $a=New-ScheduledTaskAction -Execute $env:GB_PY -Argument ('"'+$env:GB_SCRIPT+'" serve')
        $me=[Security.Principal.WindowsIdentity]::GetCurrent().Name
        $p=New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive
        $t=New-ScheduledTaskTrigger -AtLogOn -User $me
        $s=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName $env:GB_LABEL -Action $a -Principal $p -Trigger $t -Settings $s | Out-Null
        Start-ScheduledTask -TaskName $env:GB_LABEL
        """
        remove = """
        $task=Get-ScheduledTask -TaskName $env:GB_LABEL
        if ($task.Actions.Execute -ne $env:GB_PY -or $task.Actions.Arguments -ne ('"'+$env:GB_SCRIPT+'" serve')) {throw 'Different installation'}
        Stop-ScheduledTask -TaskName $env:GB_LABEL
        Unregister-ScheduledTask -TaskName $env:GB_LABEL -Confirm:$false
        """
        subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",
                        "$ErrorActionPreference='Stop';"+(setup if enable else remove)],env=env,check=True)
    else:
        raise ValueError("Use startup only on a Gemini desktop")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action",choices=["serve","relay","discover","pair","mark","startup","stop"])
    for name in ("name","host","python","script"):
        parser.add_argument("--"+name)
    opt = parser.parse_args()
    if opt.action in ("startup","stop"):
        if opt.action == "stop":
            bridge.HOME = KEY.parent
            info = bridge.health()
            if info["state"] in ("busy","blocked") or info["queued"]:
                parser.error("Resolve pending work before stopping")
        startup(opt.action=="startup")
    elif opt.action == "mark":
        marker = Path.cwd()/".gemini-bridge-id"
        if not marker.exists():
            with marker.open("x", encoding="ascii") as f:
                f.write(secrets.token_hex(16))
        project_id(Path.cwd())
        print("Project marked:", Path.cwd())
    elif opt.action == "discover":
        print(json.dumps(discover()))
    elif opt.action == "pair":
        if not opt.name or not re.fullmatch("[a-z][a-z0-9_]{0,31}", opt.name) or opt.name=="auto":
            parser.error("Specify a device name")
        peers = json.loads(PAIRS.read_text()) if PAIRS.exists() else {}
        peer = dict(host=opt.host, python=opt.python, script=opt.script)
        if opt.name in peers and peers[opt.name]!=peer:
            parser.error("Existing device differs")
        print(remote(peer,"/health"))
        info = remote(peer, "/workspaces")
        print("Connected folders:", len(info["folders"]))
        peers[opt.name]=peer
        PAIRS.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        tmp = PAIRS.with_suffix(".tmp."+secrets.token_hex(6))
        tmp.write_text(json.dumps(peers,indent=2))
        tmp.replace(PAIRS)
    else:
        # Use a separate queue for the paired service and relay.
        bridge.HOME = Path.home()/".gemini-bridge-lan"
        os.environ["BRIDGE_STATE"] = str(bridge.HOME)
        bridge.ROOT = (bridge.HOME/"workspace").resolve()
        if opt.action == "serve":
            serve()
        else:
            print(json.dumps(local_call(*json.load(sys.stdin))))
