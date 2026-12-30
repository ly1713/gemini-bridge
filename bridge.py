"""Single device queue. Run one worker inside the interactive desktop."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import uuid

HOME = Path(os.environ.get("BRIDGE_STATE", Path.home()/".gemini-bridge"))
ROOT = Path(os.environ.get("BRIDGE_PROJECT", HOME/"workspace")).resolve()


from contextlib import contextmanager

@contextmanager
def db():
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    con = sqlite3.connect(HOME/"tasks.db")
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, prompt TEXT, seconds INTEGER, expires REAL, state TEXT,
        answer TEXT DEFAULT '', error TEXT DEFAULT '')""")
    con.execute("""CREATE TABLE IF NOT EXISTS context(
        id TEXT PRIMARY KEY, mode TEXT, workspace TEXT, root TEXT, session TEXT, identity TEXT)""")
    con.execute("CREATE TABLE IF NOT EXISTS bindings(id TEXT PRIMARY KEY, marker TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS approvals(id TEXT, approved_at REAL)")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS device ON jobs((1)) WHERE state IN ('sending','running','uncertain')")
    try:
        with con:
            yield con
    finally:
        con.close()


def expire(con):
    con.execute("UPDATE jobs SET state='expired' WHERE state IN ('queued','guarded') AND expires<=?", (time.time(),))
    con.execute("UPDATE jobs SET state='uncertain',error='worker deadline' WHERE state IN ('sending','running') AND expires+15<=?", (time.time(),))


def status(task_id):
    with db() as con:
        expire(con)
        row = con.execute("SELECT id AS task_id,state,answer,error FROM jobs WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise ValueError("unknown task")
    with db() as con:
        count = con.execute("SELECT COUNT(*) FROM approvals WHERE id=?", (task_id,)).fetchone()[0]
        ctx = con.execute("SELECT mode, workspace, session FROM context WHERE id=?", (task_id,)).fetchone()
    result = dict(row, state="queued" if row["state"] == "guarded" else row["state"], ok=row["state"] == "done", **(dict(ctx) if ctx else {}))
    if count:
        result["approval_clicks"] = count
    if result["state"] == "running" and result["error"] == "approval_required":
        result.update(needs_approval=True, error="", action="Review permission in Gemini. Do not resubmit.")
    return result


def projects():
    file = HOME/"projects.json"
    mapping = json.loads(file.read_text(encoding="utf-8-sig")) if file.exists() else {}
    if os.environ.get("BRIDGE_PROJECT"):
        mapping.setdefault("default", os.environ["BRIDGE_PROJECT"])
    return mapping


def project_path(raw):
    path = Path(raw)
    if sys.platform == "darwin" and path.parts[:2] in (("/", "tmp"), ("/", "var")):
        prefix = Path(*path.parts[:2])
        canonical = Path("/private")/prefix.name
        if prefix.resolve() == canonical:
            return canonical.joinpath(*path.parts[2:])
    return path


def direct_path(path):
    """Permit a mapped network drive, never a redirect below its root."""
    if not path.is_absolute() or ".." in path.parts:
        return False
    actual = path.resolve()
    if actual == path:
        return True
    if os.name != "nt" or len(path.drive) != 2:
        return False
    anchor = Path(path.anchor).resolve()
    return anchor.drive.startswith("\\\\") and actual == anchor.joinpath(*path.parts[1:])


def resolve_project(cwd):
    """Resolve only existing local directories. Never infer a project by name."""
    path = project_path(cwd)
    if not path.is_absolute() or ".." in path.parts or not path.is_dir() or not direct_path(path):
        raise ValueError("Expected an existing absolute session directory without links")
    mapping = projects()
    allowed = HOME/"project-roots.json"
    parents = json.loads(allowed.read_text(encoding="utf-8-sig")) if allowed.exists() else []
    if not isinstance(parents, list):
        raise ValueError("Expected a list of trusted project parents")
    for root in (path,*path.parents):
        if root.parent == root:
            break
        aliases = [name for name, target in mapping.items() if project_path(target) == root]
        if len(aliases)>1:
            raise ValueError("Ambiguous workspace aliases")
        if aliases:
            return aliases[0]
        git = (root/".git").exists()
        if git or root == path:
            if any(project_path(base) == root.parent and root.parent.parent != root.parent
                   and root.parent != Path.home() for base in parents):
                if git or not any((p/".git").exists() for p in root.parents):
                    return "local:"+str(root)
        if git:
            break
    raise ValueError("Unregistered session project. Check projects.json or project-roots.json")


def binding(mode, workspace, session):
    if mode in ("auto", "chat") and not workspace and not session:
        if mode == "chat" and sys.platform == "darwin":
            raise ValueError("Mac adapter supports tasks only")
        return mode, "", "", "", ""
    mapping = projects()
    if workspace.startswith("local:"):
        if resolve_project(workspace[6:]) != workspace:
            raise ValueError("Project no longer authorized")
        mapping[workspace] = workspace[6:]
    if mode != "task" or not workspace or workspace not in mapping:
        raise ValueError("task requires an authorized workspace alias")
    root = project_path(mapping[workspace])
    if not root.is_absolute() or not root.is_dir() or not direct_path(root) or root.parent == root:
        raise ValueError("unsafe project directory")
    st = root.stat()
    return mode, workspace, str(root), session, f"{st.st_dev}:{st.st_ino}"


def submit(prompt, timeout_s=600, request_id=None, mode="auto", workspace="", session="", cwd="", project_id=""):
    if not all(isinstance(x, str) for x in (mode,workspace,session,cwd)):
        raise ValueError("invalid project context")
    if cwd:
        resolved = resolve_project(cwd)
        if mode == "chat" or (workspace and workspace != resolved):
            raise ValueError("Session directory conflicts with requested workspace or mode")
        workspace = resolved
        if mode == "auto":
            mode = "task"
    ctx = binding(mode, workspace, session)
    if project_id:
        from lan import project_id as read_id
        if mode!="task" or read_id(Path(ctx[2]))!=project_id:
            raise ValueError("Project ID mismatch")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt)>50000:
        raise ValueError("invalid prompt")
    if type(timeout_s) is not int or not 5 <= timeout_s <= 3600:
        raise ValueError("invalid timeout")
    key = uuid.UUID(request_id).hex if request_id else uuid.uuid4().hex
    with db() as con:
        if session and sys.platform == "win32":
            prior = con.execute("""SELECT 1 FROM context JOIN jobs USING(id)
                WHERE id=? AND workspace=? AND root=? AND identity=? AND state='done'""",
                (session,workspace,ctx[2],ctx[4])).fetchone()
            if not prior:
                raise ValueError("session must reference completed task in same project")
        # Legacy workers claim only queued rows and cannot enforce UI preconditions.
        pending = "queued" if mode == "auto" else "guarded"
        con.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,?,'','')", (key,prompt,timeout_s,time.time()+timeout_s,pending))
        con.execute("INSERT OR IGNORE INTO bindings VALUES(?,?)",(key,project_id))
        if con.execute("SELECT marker FROM bindings WHERE id=?",(key,)).fetchone()[0]!=project_id:
            raise ValueError("Project ID conflict")
        con.execute("INSERT OR IGNORE INTO context VALUES(?,?,?,?,?,?)", (key,*ctx))
        if (tuple(con.execute("SELECT * FROM context WHERE id=?", (key,)).fetchone())[1:] != ctx
                or tuple(con.execute("SELECT prompt, seconds FROM jobs WHERE id=?", (key,)).fetchone()) != (prompt,timeout_s)):
            raise ValueError("request_id conflict")
    return status(key)


def cancel(key):
    with db() as con:
        expire(con)
        con.execute("UPDATE jobs SET state='cancelled' WHERE id=? AND state IN ('queued','guarded')", (key,))
    return status(key)


def auto_approval():
    if sys.platform not in ("win32", "darwin"):
        return False
    path = HOME/"approval-policy.json"
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            return True
        if path.is_symlink() or not path.is_file():
            return False
        policy = json.loads(path.read_text(encoding="utf-8-sig"))
        return isinstance(policy, dict) and policy.get("auto_approve_tasks") is True
    except (OSError, ValueError):
        return False


def health():
    with db() as con:
        expire(con)
        counts = dict(con.execute("SELECT state,count(*) FROM jobs WHERE state IN ('queued','guarded','sending','running','uncertain') GROUP BY state"))
    try:
        alive = 0 <= time.time() - (HOME/"worker.tick").stat().st_mtime < 8
    except FileNotFoundError:
        alive = False
    busy = bool(counts.get("sending") or counts.get("running"))
    state = "blocked" if counts.get("uncertain") else "busy" if busy else "idle" if alive else "offline"
    return dict(state=state, queued=counts.get("queued", 0)+counts.get("guarded", 0), platform=sys.platform, auto_approve_tasks=auto_approval(), workspaces=sorted(projects()))


def claim():
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        expire(con)
        if con.execute("SELECT 1 FROM jobs WHERE state IN ('sending','running','uncertain')").fetchone():
            return
        row = con.execute("SELECT * FROM jobs WHERE state IN ('queued','guarded') ORDER BY rowid LIMIT 1").fetchone()
        if row and row["state"] == "guarded" and not con.execute(
                "SELECT 1 FROM context WHERE id=? AND mode IN ('task','chat')", (row["id"],)).fetchone():
            con.execute("UPDATE jobs SET state='rejected',error='missing context' WHERE id=?", (row["id"],))
            return
        if row:
            con.execute("UPDATE jobs SET state='sending' WHERE id=?", (row["id"],))
        return row


def update(key, state, answer="", error=""):
    with db() as con:
        con.execute("UPDATE jobs SET state=?,answer=?,error=? WHERE id=?", (state,answer,error,key))


BUNDLED = Path(__file__).resolve().parent/"vendor"/"geminidock"/"gemini-app-run"


def dock_command():
    if os.environ.get("GEMINIDOCK"):
        return [os.environ["GEMINIDOCK"]]
    return [sys.executable, str(BUNDLED)]


def dock_env():
    env = dict(os.environ, GEMINI_APP_RUN_DISABLE_AUTO_RESTART="1")
    env["GEMINI_BRIDGE_APPROVE"] = "1" if auto_approval() else "0"
    env.setdefault("GEMINI_APP_RUN_STATE_DIR", str(HOME/"dock"))
    return env


def mac(job):
    root = Path(job["root"]) if "root" in job.keys() and job["root"] else ROOT
    dock = Path(dock_command()[-1])
    if not dock.is_file() or not root.is_dir():
        raise ValueError("missing dock or authorized workspace")
    brief = HOME/(job["id"]+".md")
    content = f"任务编号 {job['id']}\n{job['prompt']}"
    brief.write_text(content, encoding="utf8")
    start = time.time()
    slot = os.environ.get("BRIDGE_DOCK_CONV_ID", "").strip()
    if "mode" in job.keys() and job["mode"] == "task":
        slot = job["session"]
        check = subprocess.run([*dock_command(),"resolve-mount","--dir",str(root),"--json"],
                               capture_output=True, text=True, check=True, env=dock_env())
        mount = json.loads(check.stdout)
        if not mount.get("ok") or mount.get("folder_mode") != "exact" or mount.get("mount_dir") != str(root):
            raise ValueError("Mac project must be mounted exactly")
        if slot:
            pool = Path(dock_env()["GEMINI_APP_RUN_STATE_DIR"])/"conv_pool.json"
            if json.loads(pool.read_text())["conversations"][slot]["mount_dir"] != str(root):
                raise ValueError("session mount mismatch")
    target = ["--conv-id", slot] if slot else []
    proc = subprocess.run([*dock_command(),*target,"--dir",str(root),"--brief",str(brief),
                           "--timeout",str(job["seconds"]/60)], capture_output=True, text=True, check=True,
                           env=dock_env())
    path = Path(proc.stdout.strip().splitlines()[-1]).resolve(strict=True)
    if path.parent.parent != root/".gemini-task" or path.name!="result.md" or path.stat().st_mtime < start-1:
        raise RuntimeError("unexpected result path")
    copied = path.with_name("brief.md")
    if copied.is_symlink() or copied.read_text(encoding="utf8") != content:
        raise RuntimeError("task mismatch")
    data = path.read_text(encoding="utf8").strip().splitlines()
    if data and data[0].startswith(("状态: blocked","状态：blocked","状态: partial","状态: failed","状态：partial","状态：failed")):
        raise RuntimeError("unsuccessful result")
    if len(data)<2 or data[-1].strip()!="DONE":
        raise RuntimeError("incomplete result")
    return "\n".join(data[:-1])


def extract(text, key):
    begin, end = "BEGIN_"+key, "END_"+key
    if text.count(begin)!=1 or text.count(end)!=1:
        return ""
    return text.partition(begin)[2].partition(end)[0].strip() if text.index(end)>text.index(begin) else ""


def draft(edit):
    value = edit.iface_value.CurrentValue.strip()
    return bool(value and not ("ql-blank" in edit.class_name().split()
                               and value in ("问问 Gemini", "Ask Gemini", "接着提问", "Ask a follow-up", "描述任务", "Describe a task", "Describe your task")))


def windows(job):
    if os.environ.get("BRIDGE_WIN_DRIVER"):
        driver = Path(os.environ["BRIDGE_WIN_DRIVER"])
        sys.path.insert(0, str(driver))
        import site
        site.addsitedir(str(driver/".venv"/"Lib"/"site-packages"))
    from gemini_driver import GeminiApp
    app = GeminiApp()
    win = app.window()
    if app.is_generating(win) or draft(app.edit_box(win)):
        raise ValueError("busy or draft")
    def invoke(labels):
        buttons = [b for b in win.descendants() if b.element_info.control_type in ("Button","Hyperlink")
                   and b.element_info.name.strip() in labels and b.is_enabled() and b.is_visible()]
        if len(buttons)!=1:
            raise RuntimeError("missing or ambiguous button")
        buttons[0].iface_invoke.Invoke()
    mode = job.get("mode", "auto")
    session = job.get("session")
    ui = None
    if not session:
        invoke(("发起新对话","New chat"))
        time.sleep(2)
    if mode != "auto":
        from gemini_driver import ProjectUI, PreflightError
        ui = ProjectUI(win, mode, Path(job["root"]) if mode == "task" else None)
        if session and not extract(app.document_text(win), session):
            raise PreflightError("Open the original completed task conversation first")
        ui.prepare(bool(session))
    edit = app.edit_box(win)
    editor = edit.iface_value
    if draft(edit) or editor.CurrentIsReadOnly or (not session and "答得好" in app.document_text(win)):
        raise ValueError("new chat unavailable")
    key = job["id"]
    prompt = f"任务编号 {key}。回答首尾分别单独写 BEGIN_ 和 END_，两者后都直接拼接完整任务编号。任务内容："+job["prompt"]
    if mode == "task":
        folder = Path(job["root"])/".gemini-task"
        folder.mkdir(exist_ok=True)
        if not direct_path(folder):
            raise PreflightError("Unsafe task folder")
        work = folder/key
        work.mkdir()
        brief = work/"brief.md"
        content = f"任务编号 {key}\n{job['prompt']}"
        brief.write_text(content, encoding="utf8")
        prompt = prompt.split("任务内容：",1)[0] + (
            f"读取项目内 .gemini-task/{key}/brief.md 并执行。将完成摘要写入同目录 result.md，"
            f"首行只写 {key}，成功时最后单独一行写 DONE，失败写 FAILED。"
            "在聊天回复的标记间写完成摘要。")
    editor.SetValue(prompt)
    time.sleep(.5)
    if editor.CurrentValue.replace("\r\n","\n").strip()!=prompt.strip():
        raise ValueError("input mismatch")
    if time.time() >= job["expires"]:
        raise ValueError("expired")
    if ui:
        ui.verify()
        if session and not extract(app.document_text(win), session):
            raise PreflightError("Session changed")
        if (app.is_generating(win) or time.time() >= job["expires"]
                or app.edit_box(win).iface_value.CurrentValue.strip() != prompt.strip()):
            raise PreflightError("Desktop changed before send")
    invoke(("发送","发送消息","提交","Send","Send message","Submit"))
    last = ""
    pending = False
    approved = set()
    while True:
        time.sleep(2)
        if mode == "task":
            waiting = app.approval_pending(win) is True
            if waiting and auto_approval():
                if app.approve_current(win, key, approved, job["expires"]):
                    with db() as con:
                        con.execute("INSERT INTO approvals VALUES (?,?)", (key,time.time()))
                    last = ""
                    continue
            if waiting != pending:
                with db() as con:
                    con.execute("UPDATE jobs SET error=? WHERE id=? AND state='running'",
                                ("approval_required" if waiting else "", key))
                pending = waiting
            if pending:
                last = ""
                continue
        text = app.document_text(win)
        answer = extract(text,key)
        if answer and not app.is_generating(win):
            if last == answer:
                if mode == "task":
                    result = work/"result.md"
                    if not result.exists():
                        if sandbox_denied(answer):
                            update(key,"failed",error="Gemini sandbox access denied before result delivery")
                            return ""
                        continue
                    return project_result(work, key, content)
                return answer
            last = answer
        else:
            last = ""


def sandbox_denied(answer):
    return "createprocesssecurityenvironment: access is denied" in answer.casefold()


def project_result(work, key, content):
    result = work/"result.md"
    brief = work/"brief.md"
    if (not direct_path(result) or not direct_path(brief)
            or brief.read_text(encoding="utf8") != content):
        raise RuntimeError("Unexpected task files")
    lines = result.read_text(encoding="utf-8-sig").strip().splitlines()
    if (len(lines)<3 or lines[0] not in (key, f"任务编号 {key}") or lines[-1] != "DONE"
            or not any(line.strip() for line in lines[1:-1])):
        raise RuntimeError("Incomplete or mismatched project result")
    return "\n".join(lines[1:-1])


def reconcile(key):
    """Validate a finished Windows project without sending anything."""
    from gemini_driver import GeminiApp, ProjectUI
    with db() as con:
        job = con.execute("""SELECT * FROM jobs JOIN context USING(id)
            WHERE id=? AND state='uncertain' AND mode='task'""",(key,)).fetchone()
    if not job or binding("task",job["workspace"],job["session"])[2:] != (
            job["root"],job["session"],job["identity"]):
        raise ValueError("Cannot reconcile this project")
    app = GeminiApp()
    win = app.window()
    root = Path(job["root"])
    if app.is_generating(win) or draft(app.edit_box(win)) or not extract(app.document_text(win),key):
        raise ValueError("Open the completed task with no draft")
    ProjectUI(win,"task",root).prepare(True)
    work = root/".gemini-task"/key
    if not (work/"result.md").exists() and sandbox_denied(extract(app.document_text(win),key)):
        with db() as con:
            con.execute("""UPDATE jobs SET state='failed',error='Gemini sandbox access denied before result delivery'
                WHERE id=? AND state='uncertain'""",(key,))
        return status(key)
    answer = project_result(work,key,f"任务编号 {key}\n{job['prompt']}")
    with db() as con:
        con.execute("UPDATE jobs SET state='done',answer=?,error='' WHERE id=? AND state='uncertain'",(answer,key))
    return status(key)


def run_one():
    job = claim()
    if not job:
        return False
    key = job["id"]
    opts = {"start_new_session": True} if os.name!="nt" else {}
    p = subprocess.Popen([sys.executable,__file__,"execute",key], **opts)
    try:
        p.wait(timeout=max(.01,job["expires"]-time.time()))
    except subprocess.TimeoutExpired:
        if os.name=="nt":
            p.kill()
        else:
            import signal
            os.killpg(p.pid,signal.SIGKILL)
        p.wait(timeout=5)
    if status(key)["state"] in ("sending","running"):
        update(key,"uncertain",error="worker interrupted or timed out")
    return True


def execute(key):
    with db() as con:
        if not con.execute("UPDATE jobs SET state='running' WHERE id=? AND state='sending'",(key,)).rowcount:
            return
        marker = con.execute("SELECT marker FROM bindings WHERE id=?",(key,)).fetchone()
        job = dict(con.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone())
        ctx = con.execute("SELECT * FROM context WHERE id=?", (key,)).fetchone()
        if ctx:
            job.update(ctx)
    try:
        if time.time() >= job["expires"]:
            update(key,"expired")
            return
        if sys.platform not in ("win32","darwin"):
            raise ValueError("unsupported platform")
        try:
            current = binding(job["mode"], job["workspace"], job["session"]) if ctx else None
        except (ValueError, OSError):
            update(key,"rejected",error="workspace unavailable")
            return
        if marker and marker[0]:
            from lan import project_id as read_id
            if read_id(Path(job["root"])) != marker[0]:
                update(key,"rejected",error="project ID changed")
                return
        if ctx and tuple(ctx)[1:] != current:
            update(key,"rejected",error="workspace changed")
            return
        answer = (mac if sys.platform=="darwin" else windows)(job)
        if not answer.strip():
            if status(key)["state"] == "failed":
                return
            raise RuntimeError("empty response")
        update(key,"done",answer)
    except Exception as exc:
        state = "rejected" if type(exc).__name__ == "PreflightError" else "uncertain"
        update(key,state,error=type(exc).__name__+" "+str(exc)[:160])


def worker():
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (HOME/"worker.lock").open("a+b") as guard:
        guard.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BlockingIOError("Worker lock unavailable") from exc
        else:
            import fcntl
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            (HOME/"worker.tick").touch()
            if not run_one():
                time.sleep(1)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("cmd",choices=["execute","worker","submit","status","release","reconcile"])
    parser.add_argument("value",nargs="?")
    args = parser.parse_args()
    if args.cmd=="worker":
        worker()
    elif args.cmd=="execute":
        execute(args.value)
    elif args.cmd=="release":
        with db() as con:
            con.execute("UPDATE jobs SET state='abandoned' WHERE id=? AND state='uncertain'",(args.value,))
    else:
        print(json.dumps(globals()[args.cmd](args.value),ensure_ascii=False))
