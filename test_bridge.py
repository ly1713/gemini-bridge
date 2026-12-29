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
