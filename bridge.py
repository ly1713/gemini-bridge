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
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS device ON jobs((1)) WHERE state IN ('sending','running','uncertain')")
    try:
        with con:
            yield con
    finally:
        con.close()


def expire(con):
    con.execute("UPDATE jobs SET state='expired' WHERE state='queued' AND expires<=?", (time.time(),))
    con.execute("UPDATE jobs SET state='uncertain',error='worker deadline' WHERE state IN ('sending','running') AND expires+15<=?", (time.time(),))


def status(task_id):
    with db() as con:
        expire(con)
        row = con.execute("SELECT id AS task_id,state,answer,error FROM jobs WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise ValueError("unknown task")
    return dict(row, ok=row["state"] == "done")


def submit(prompt, timeout_s=600, request_id=None):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt)>50000:
        raise ValueError("invalid prompt")
    if type(timeout_s) is not int or not 5 <= timeout_s <= 3600:
        raise ValueError("invalid timeout")
    key = uuid.UUID(request_id).hex if request_id else uuid.uuid4().hex
    with db() as con:
        con.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,'queued','','')", (key,prompt,timeout_s,time.time()+timeout_s))
        if con.execute("SELECT prompt FROM jobs WHERE id=?", (key,)).fetchone()[0] != prompt:
            raise ValueError("request_id conflict")
    return status(key)


def cancel(key):
    with db() as con:
        expire(con)
        con.execute("UPDATE jobs SET state='cancelled' WHERE id=? AND state='queued'", (key,))
    return status(key)


def health():
    with db() as con:
        expire(con)
        counts = dict(con.execute("SELECT state,count(*) FROM jobs WHERE state IN ('queued','sending','running','uncertain') GROUP BY state"))
    try:
        alive = 0 <= time.time() - (HOME/"worker.tick").stat().st_mtime < 8
    except FileNotFoundError:
        alive = False
    busy = bool(counts.get("sending") or counts.get("running"))
    state = "blocked" if counts.get("uncertain") else "busy" if busy else "idle" if alive else "offline"
    return dict(state=state, queued=counts.get("queued", 0), platform=sys.platform)


def claim():
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        expire(con)
        if con.execute("SELECT 1 FROM jobs WHERE state IN ('sending','running','uncertain')").fetchone():
            return
        row = con.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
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
    env.setdefault("GEMINI_APP_RUN_STATE_DIR", str(HOME/"dock"))
    env.setdefault("GEMINI_APP_RUN_HELPER_BIN", str(HOME/"gemini-ax-helper"))
    return env


def mac(job):
    dock = Path(dock_command()[-1])
    if not dock.is_file() or not ROOT.is_dir():
        raise ValueError("missing dock or authorized workspace")
    brief = HOME/(job["id"]+".md")
    content = f"任务编号 {job['id']}\n{job['prompt']}"
    brief.write_text(content, encoding="utf8")
    start = time.time()
    slot = os.environ.get("BRIDGE_DOCK_CONV_ID", "").strip()
    target = ["--conv-id", slot] if slot else []
    proc = subprocess.run([*dock_command(),*target,"--dir",str(ROOT),"--brief",str(brief),
                           "--timeout",str(job["seconds"]/60)], capture_output=True, text=True, check=True,
                           env=dock_env())
    path = Path(proc.stdout.strip().splitlines()[-1]).resolve(strict=True)
    if path.parent.parent != ROOT/".gemini-task" or path.name!="result.md" or path.stat().st_mtime < start-1:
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
                               and value in ("问问 Gemini", "Ask Gemini")))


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
    invoke(("发起新对话","New chat"))
    time.sleep(2)
    edit = app.edit_box(win)
    editor = edit.iface_value
    if draft(edit) or editor.CurrentIsReadOnly or "答得好" in app.document_text(win):
        raise ValueError("new chat unavailable")
    key = job["id"]
    prompt = f"任务编号 {key}。回答首尾分别单独写 BEGIN_ 和 END_，两者后都直接拼接完整任务编号。任务内容："+job["prompt"]
    editor.SetValue(prompt)
    time.sleep(.5)
    if editor.CurrentValue.replace("\r\n","\n").strip()!=prompt.strip():
        raise ValueError("input mismatch")
    if time.time() >= job["expires"]:
        raise ValueError("expired")
    invoke(("发送","发送消息","提交","Send","Send message","Submit"))
    last = ""
    while True:
        time.sleep(2)
        text = app.document_text(win)
        answer = extract(text,key)
        if answer and not app.is_generating(win):
            if last == answer:
                return answer
            last = answer
        else:
            last = ""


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
        job = con.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
    try:
        if time.time() >= job["expires"]:
            update(key,"expired")
            return
        if sys.platform not in ("win32","darwin"):
            raise ValueError("unsupported platform")
        answer = (mac if sys.platform=="darwin" else windows)(job)
        if not answer.strip():
            raise RuntimeError("empty response")
        update(key,"done",answer)
    except Exception as exc:
        update(key,"uncertain",error=type(exc).__name__+" "+str(exc)[:160])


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
    parser.add_argument("cmd",choices=["execute","worker","submit","status","release"])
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
