import asyncio
import http.client
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
import api
import bridge as b


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        b.HOME = b.ROOT = b.Path(tmp.name).resolve()
        env = patch.dict(os.environ,BRIDGE_STATE=tmp.name)
        env.start()
        self.addCleanup(env.stop)

    def test_queue(self):
        key = b.submit("one")["task_id"]
        self.assertEqual(b.submit("one",request_id=key)["task_id"],key)
        with self.assertRaises(ValueError):
            b.submit("two",request_id=key)
        b.submit("next")
        self.assertEqual(b.claim()["id"],key)
        self.assertIsNone(b.claim())
        b.update(key,"uncertain")
        self.assertIsNone(b.claim())
        b.update(key,"abandoned")
        self.assertEqual(b.claim()["prompt"],"next")

    def test_answer(self):
        s = "old BEGIN_old stale END_old BEGIN_new 2+2 END_new"
        self.assertEqual(b.extract(s,"new"),"2+2")
        for bad in (s+s,s[:-2],"old answer","END_new BEGIN_new"):
            self.assertFalse(b.extract(bad,"new"))

    def test_mac(self):
        path = b.ROOT/".gemini-task"/"fixture"/"result.md"
        path.parent.mkdir(parents=True)
        dock = b.HOME/"dock"
        dock.touch()
        os.environ["GEMINIDOCK"] = str(dock)
        job = dict(id="test",prompt="test",seconds=60)
        os.environ["BRIDGE_DOCK_CONV_ID"] = "sidebar.conversation.test"
        def run(*args,**kwargs):
            self.assertEqual(args[0][1:3],["--conv-id","sidebar.conversation.test"])
            self.assertEqual(kwargs["env"]["GEMINI_APP_RUN_DISABLE_AUTO_RESTART"],"1")
            path.write_text(content)
            path.with_name("brief.md").write_text(brief,encoding="utf8")
            return b.subprocess.CompletedProcess([],0,stdout=str(path))
        with patch.object(b.subprocess,"run",run):
            brief = "任务编号 test\ntest"
            content = "answer\nDONE"
            self.assertEqual(b.mac(job),"answer")
            content = "partial"
            with self.assertRaises(RuntimeError):
                b.mac(job)

            content = "answer\nDONE"
            brief = "unrelated"
            with self.assertRaisesRegex(RuntimeError,"task mismatch"):
                b.mac(job)

    def test_draft(self):
        from unittest.mock import MagicMock
        edit = MagicMock()
        edit.class_name.return_value = "ql-editor ql-blank textarea"
        edit.iface_value.CurrentValue = "问问 Gemini\n"
        self.assertFalse(b.draft(edit))
        edit.class_name.return_value = "ql-editor"
        self.assertTrue(b.draft(edit))
        edit.class_name.return_value = "ql-blank"
        edit.iface_value.CurrentValue = "user draft"
        self.assertTrue(b.draft(edit))

    def test_http(self):
        with api.ThreadingHTTPServer(("127.0.0.1",0),api.Handler) as srv:
            srv.token = b"test"
            threading.Thread(target=srv.serve_forever,daemon=True).start()
            try:
                def call(token):
                    c = http.client.HTTPConnection(*srv.server_address,timeout=3)
                    c.request("POST","/ask",json.dumps(dict(prompt="hi",background=True)),{"X-Gemini-Win-Token":token})
                    resp = c.getresponse()
                    return resp.status,json.loads(resp.read())
                self.assertEqual(call("bad")[0],401)
                code,data = call("test")
                self.assertEqual(code,202)
                self.assertEqual(b.claim()["id"],data["task_id"])
            finally:
                srv.shutdown()

    def test_mcp(self):
        srv = api.mcp_server()
        result = asyncio.run(srv.call_tool("gemini_ask_tool",dict(prompt="demo",background=True)))
        self.assertIn("queued",str(result))
        self.assertEqual(b.claim()["prompt"],"demo")

    def test_expire(self):
        key = b.submit("x",5)["task_id"]
        with patch.object(b.time,"time",return_value=b.time.time()+10):
            self.assertIsNone(b.claim())
            self.assertEqual(b.status(key)["state"],"expired")

    def test_crash(self):
        key = b.submit("x",5)["task_id"]
        b.claim()
        with patch.object(b.time,"time",return_value=b.time.time()+25):
            self.assertEqual(b.status(key)["state"],"uncertain")
            self.assertIsNone(b.claim())

    def test_timeout(self):
        key = b.submit("x",5)["task_id"]
        with patch.object(b.subprocess,"Popen") as proc, patch.object(b.os,"killpg",create=True):
            proc.return_value.wait.side_effect = [b.subprocess.TimeoutExpired("test",5),0]
            b.run_one()
        self.assertEqual(b.status(key)["state"],"uncertain")

    def test_windows_driver(self):
        from unittest.mock import MagicMock
        driver = MagicMock()
        app = driver.GeminiApp.return_value
        editor = app.edit_box.return_value.iface_value
        editor.CurrentValue = ""
        editor.CurrentIsReadOnly = False
        def write(value):
            editor.CurrentValue = value
        editor.SetValue.side_effect = write
        app.is_generating.return_value = False
        buttons = [MagicMock(),MagicMock()]
        for button,name in zip(buttons,["发起新对话","发送"]):
            button.element_info.name = name
            button.element_info.control_type = "Button"
        app.window.return_value.descendants.return_value = buttons
        app.document_text.side_effect = ["","old","BEGIN_key ok END_key","BEGIN_key ok END_key"]
        with patch.dict(b.sys.modules,gemini_driver=driver), patch("site.addsitedir"), patch.object(b.time,"sleep"), patch.object(b.sys,"path",[]):
            job = dict(id="key",prompt="2+2",expires=b.time.time()+60)
            self.assertEqual(b.windows(job),"ok")
            with self.assertRaises(ValueError):
                b.windows(job)
        buttons[1].iface_invoke.Invoke.assert_called_once()


class Projects(unittest.TestCase):
    def setUp(self):
        self.home = b.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(b, "HOME", self.home))
        self.enterContext(patch.dict(os.environ, BRIDGE_PROJECT=str(self.home)))
        self.enterContext(patch.object(b.sys, "platform", "win32"))

    def test_binding(self):
        with self.assertRaises(ValueError):
            b.submit("x", mode="task",workspace=str(self.home))
        job = b.submit("x", mode="task", workspace="default")
        with self.assertRaises(ValueError):
            b.submit("x", request_id=job["task_id"])
        with self.assertRaises(ValueError):
            b.submit("x", mode="task",workspace="default",session=job["task_id"])
        b.claim()
        os.environ["BRIDGE_PROJECT"] = str(self.home.parent)
        b.execute(job["task_id"])
        self.assertEqual(b.status(job["task_id"])["state"],"rejected")

    def test_windows_project(self):
        import gemini_driver as driver
        from unittest.mock import MagicMock
        job = b.submit("test", mode="task", workspace="default")
        key = job["task_id"]
        app = MagicMock()
        app.is_generating.return_value=False
        app.document_text.return_value = ""
        editor = app.edit_box.return_value.iface_value
        editor.CurrentIsReadOnly=False
        editor.CurrentValue=""
        editor.SetValue.side_effect=lambda v:setattr(editor,"CurrentValue",v)
        def button(label, help_text=""):
            btn = MagicMock()
            btn.element_info.control_type="Button"
            btn.element_info.name=label
            el=btn.element_info.element
            el.CurrentHelpText=help_text
            el.GetCurrentPropertyValue.side_effect=lambda n:{30036:True,30079:True}.get(n)
            return btn
        send=button("发送")
        folder=button(self.home.name, "D:\\wrong\\"+self.home.name)
        app.window.return_value.descendants.return_value=[button("发起新对话"),button("任务"),folder,send]
        with patch.object(driver,"GeminiApp",return_value=app), patch.object(b.time,"sleep"):
            b.claim()
            b.execute(key)
            send.iface_invoke.Invoke.assert_not_called()
            self.assertEqual(b.status(key)["state"],"rejected")
            good=b.submit("test",mode="task",workspace="default")
            key=good["task_id"]
            folder.element_info.element.CurrentHelpText=str(self.home)
            def respond():
                work=self.home/".gemini-task"/key
                self.assertIn("test",(work/"brief.md").read_text(encoding="utf8"))
                (work/"result.md").write_text(f"任务编号 {key}\nanswer\nDONE",encoding="utf8")
                app.document_text.return_value=f"BEGIN_{key} ok END_{key}"
            send.iface_invoke.Invoke.side_effect=respond
            b.claim()
            with patch.object(driver,"exact_folder",side_effect=lambda c,r:c.element_info.element.CurrentHelpText==str(r)):
                b.execute(key)
            self.assertEqual(b.status(key)["answer"],"answer")
            send.iface_invoke.Invoke.assert_called_once()

    def test_menu_path_and_task_placeholders(self):
        import gemini_driver as driver
        from unittest.mock import MagicMock
        root = b.Path.home()/"dev730"/"demo"
        self.assertTrue(driver.menu_matches("demo "+str(b.Path("~")/"dev730"/"demo"), root))
        self.assertFalse(driver.menu_matches("demo "+str(b.Path("~")/"other"/"demo"), root))
        edit = MagicMock()
        for name in ("描述任务", "接着提问"):
            edit.iface_value.CurrentValue = name+"\r\n"
            edit.class_name.return_value = "ql-editor ql-blank"
            self.assertFalse(b.draft(edit))
            edit.class_name.return_value = "ql-editor"
            self.assertTrue(b.draft(edit))

    def test_project_result(self):
        key = "a"*32
        (self.home/"brief.md").write_text("input")
        for header in (key, "任务编号 "+key, "b"*32):
            (self.home/"result.md").write_text(header+"\nsummary\nDONE", encoding="utf8")
            if header.startswith("b"):
                with self.assertRaises(RuntimeError):
                    b.project_result(self.home,key,"input")
            else:
                self.assertEqual(b.project_result(self.home,key,"input"),"summary")

    def test_approval(self):
        import gemini_driver as driver
        from unittest.mock import MagicMock
        win = MagicMock()
        yes, no = MagicMock(), MagicMock()
        yes.element_info.name = "允许一次"
        no.element_info.name = "不允许"
        win.descendants.return_value = [yes,no]
        self.assertTrue(driver.GeminiApp().approval_pending(win))
        yes.iface_invoke.Invoke.assert_not_called()
        job=b.submit("demo",mode="task",workspace="default")
        b.update(job["task_id"],"running",error="approval_required")
        self.assertTrue(b.status(job["task_id"])["needs_approval"])
        self.assertIsNone(b.claim())

    def test_approval_policy(self):
        policy = self.home/"approval-policy.json"
        self.assertTrue(b.auto_approval())
        for invalid in ('{"auto_approve_tasks":false}', '{}', '[]', 'bad', '{"auto_approve_tasks":"true"}'):
            policy.write_text(invalid)
            self.assertFalse(b.health()["auto_approve_tasks"])
        policy.write_text('{"auto_approve_tasks":true}')
        with patch.object(b.sys, "platform", "darwin"):
            self.assertTrue(b.auto_approval())
            self.assertEqual(b.dock_env()["GEMINI_BRIDGE_APPROVE"], "1")
            policy.write_text('{"auto_approve_tasks":false}')
            self.assertEqual(b.dock_env()["GEMINI_BRIDGE_APPROVE"], "0")

    def test_auto_approval_scope(self):
        from unittest.mock import MagicMock
        from gemini_driver import GeminiApp
        app = GeminiApp()
        win, doc, yes, no = (MagicMock() for _ in range(4))
        win.descendants.return_value = [doc]
        doc.descendants.return_value = [yes,no]
        yes.element_info.name = "允许一次"
        no.element_info.name = "不允许"
        yes.element_info.element.GetRuntimeId.return_value = [1,2]
        key = "a"*32
        text = doc.iface_text.DocumentRange.GetText
        text.return_value = f"任务编号 {key}。读取 .gemini-task/{key}/brief.md"
        once = MagicMock()
        once.element_info.name = "允许一次"
        doc.descendants.return_value = [once, no, yes]
        for label in ("Allow for this chat", "在此对话中允许"):
            yes.element_info.name = label
            self.assertEqual(app.approval_buttons(doc), [yes])
        seen = set()
        deadline = b.time.time()+30
        self.assertTrue(b.auto_approval())
        (self.home/"approval-policy.json").write_text('{"auto_approve_tasks":true}')
        self.assertTrue(b.auto_approval())
        self.assertFalse(app.approve_current(win,"b"*32,seen,deadline))
        self.assertFalse(app.approve_current(win,key,seen,0))
        self.assertTrue(app.approve_current(win,key,seen,deadline))
        self.assertFalse(app.approve_current(win,key,seen,deadline))
        yes.iface_invoke.Invoke.assert_called_once()
        no.iface_invoke.Invoke.assert_not_called()
        once.iface_invoke.Invoke.assert_not_called()

    def test_mapped_drive(self):
        from pathlib import PureWindowsPath
        from unittest.mock import MagicMock
        share = PureWindowsPath(r"\\192.0.2.7\projects")
        target = PureWindowsPath(r"Z:\gemini-bridge")
        path = MagicMock()
        path.drive, path.parts, path.anchor = target.drive, target.parts, target.anchor
        with patch.object(b.os, "name", "nt"), patch.object(b, "Path") as factory:
            factory.return_value.resolve.return_value = share
            path.resolve.return_value = share/"gemini-bridge"
            self.assertTrue(b.direct_path(path))
            path.resolve.return_value = share/"other"/"gemini-bridge"
            self.assertFalse(b.direct_path(path))
            path.resolve.return_value = PureWindowsPath(r"\\other\projects\gemini-bridge")
            self.assertFalse(b.direct_path(path))

    def test_sandbox_error(self):
        self.assertTrue(b.sandbox_denied("exebox: creating sandbox: CreateProcessSecurityEnvironment: Access is denied."))
        self.assertFalse(b.sandbox_denied("Access is denied"))
