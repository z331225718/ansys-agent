"""在临时工作台上通过回环 HTTP 操作配置面板。令牌、Master 和优化轮询均使用替身。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


TOKEN = "synthetic-panel-token"
HOST_KEY = "synthetic-host-key"
SERVER = "https://master.invalid:8443"
PANEL = {"X-Via-Workbench": "1"}


class QueuePanelTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        enter(patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]))
        import optimizer
        import queue_config
        import serve

        self.optimizer = optimizer
        self.client = queue_config.Client
        enter(patch.object(self.client, "_request", side_effect=AssertionError("测试禁止访问队列")))
        enter(patch.object(queue_config.queue_vault, "available", return_value=True))
        enter(patch.object(queue_config.queue_vault, "protect", return_value=b"synthetic-ciphertext"))
        enter(patch.object(queue_config.queue_vault, "reveal", return_value=TOKEN))
        self.logs = enter(patch.object(serve.Handler, "log_message"))
        self.root = Path(enter(tempfile.TemporaryDirectory())).resolve()
        self.server = enter(serve.WorkbenchServer(0))
        self.server.workbench = serve.Workbench(self.root)
        thread = threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        stack.callback(thread.join, 2)
        stack.callback(self.server.shutdown)

    def request(self, action=None, *, path="/api/state", headers=PANEL, expected=200, **fields):
        conn = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            if action:
                conn.request("POST", "/api/action", json.dumps(dict(action=action, **fields)),
                             {"Content-Type": "application/json", **headers})
            else:
                conn.request("GET", path)
            response = conn.getresponse()
            raw = response.read()
            self.assertNotIn(TOKEN.encode(), raw)
            self.assertNotIn(HOST_KEY.encode(), raw)
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(response.status, expected, raw)
            return json.loads(raw)
        finally:
            conn.close()

    def form(self):
        view = self.request("queueConfigRead")
        return dict(config=dict(view["config"], server=SERVER), policy=view["policy"],
                    stamp=view["stamp"], token=TOKEN)

    def test_requires_local_panel_or_dsh_host(self):
        for headers in ({}, {"X-Via-Workbench": "0"}, {**PANEL, "Origin": "https://other.invalid"},
                        {**PANEL, "Sec-Fetch-Site": "cross-site"}):
            self.request("queueConfigRead", headers=headers, expected=403)
        self.request("queueConfigProbe", token="a" * 16384, expected=413)
        self.request("queueConfigUnknown", expected=400)
        self.server.dsh, self.server.host_key = True, HOST_KEY
        for action in ("Read", "Save", "Probe", "Start", "Status", "Stop"):
            self.request("queueConfig" + action, expected=403)
        self.request("queueConfigRead", headers={"X-Via-Host": "bad"}, expected=403)
        view = self.request("queueConfigRead", headers={"X-Via-Host": HOST_KEY})
        self.assertFalse(view["configured"])

    def test_save_and_read_hide_token_and_leave_task_records_untouched(self):
        before = self.server.workbench.file.read_bytes()
        form = self.form()
        form["policy"]["limits"]["build"] = 3
        saved = self.request("queueConfigSave", **form)
        self.assertTrue(saved["tokenSaved"])
        self.assertNotEqual(saved["stamp"], form["stamp"])
        self.assertEqual(self.request("queueConfigRead"), saved)
        self.assertEqual(saved["config"], form["config"])
        self.request("queueConfigSave", **form, expected=400)
        state = self.request()
        self.assertEqual(state["queue"]["limits"]["build"], 3)
        self.assertTrue(state["queue"]["configured"])
        self.assertEqual(state["queue"]["runner"]["state"], "stopped")
        for public in (state, self.request(path="/api/summary"), self.request("queueStatus")):
            self.assertNotIn(SERVER, json.dumps(public))
        self.assertNotIn(TOKEN, str(self.logs.call_args_list))
        self.assertNotIn(TOKEN.encode(), (self.root / "jobqueue.local.json").read_bytes())
        self.assertEqual(self.server.workbench.file.read_bytes(), before)

    def test_probe_allows_state_reads_and_rejects_concurrent_probe(self):
        form = self.form()
        started, release = threading.Event(), threading.Event()
        result = dict(workers=[], online=0, total=0)

        def probe():
            started.set()
            release.wait(6)
            return result

        with patch.object(self.client, "probe", side_effect=probe), ThreadPoolExecutor(1) as pool:
            call = pool.submit(self.request, "queueConfigProbe", **form)
            try:
                self.assertTrue(started.wait(2))
                self.assertFalse(self.server.lock.locked())
                self.assertFalse(self.request()["queue"]["configured"])
                self.request("queueConfigProbe", expected=409, **form)
            finally:
                release.set()
            self.assertEqual(call.result(), result)
        self.assertEqual(self.request("queueConfigRead")["stamp"], form["stamp"])

    def test_explicit_start_and_save_interlock_until_runner_stops(self):
        form = self.form()
        saved = self.request("queueConfigSave", **form)
        start = dict(server=SERVER, stamp=saved["stamp"], confirm=True)
        update = dict(form, stamp=saved["stamp"])
        started, release = threading.Event(), threading.Event()

        def tick(*args, **kwargs):
            started.set()
            release.wait(6)
            return []

        with patch.object(self.optimizer, "tick", side_effect=tick) as advance:
            for invalid in (dict(confirm=False), dict(confirm=1), dict(server="https://other.invalid"),
                            dict(stamp=form["stamp"])):
                self.request("queueConfigStart", expected=400, **(start | invalid))
            advance.assert_not_called()
            try:
                self.assertEqual(self.request("queueConfigStart", **start)["state"], "running")
                self.assertTrue(started.wait(3))
                self.request("queueConfigSave", expected=400, **update)
                self.assertEqual(self.request("queueConfigStop")["state"], "stopping")
                self.request("queueConfigSave", expected=400, **update)
            finally:
                release.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and self.server.runner.status()["state"] == "stopping":
                time.sleep(.01)
            self.assertEqual(self.request("queueConfigStatus")["state"], "stopped")
            self.assertEqual(self.request("queueConfigSave", **update)["runner"]["state"], "stopped")
            advance.assert_called_once()
