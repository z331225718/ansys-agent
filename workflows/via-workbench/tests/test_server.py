"""Exercise the HTTP boundary without opening any real workbench records."""
import io
import json
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


spec = spec_from_file_location("via_server", Path(__file__).resolve().parents[1] / "serve.py")
serve = module_from_spec(spec)
with patch.dict(sys.modules, workflow=SimpleNamespace(Workbench=Mock()), configs=SimpleNamespace()):
    spec.loader.exec_module(serve)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.workbench = Mock()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workbench.root = Path(directory.name)
        self.workbench.state.return_value = {"name": "本机记录"}
        logs = patch.object(serve.Handler, "log_message")
        logs.start()
        self.addCleanup(logs.stop)
        self.server = serve.WorkbenchServer(0)
        self.server.workbench = self.workbench
        self.addCleanup(self.server.server_close)
        self.host, self.port = self.server.server_address
        self.origin = f"http://{self.host}:{self.port}"
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, **headers):
        client = HTTPConnection(self.host, self.port, timeout=3)
        try:
            if body is not None:
                headers.setdefault("Content-Type", "application/json; charset=utf-8")
            client.request("GET" if body is None else "POST", path, body=body, headers=headers)
            response = client.getresponse()
            return response.status, response.headers, response.read()
        finally:
            client.close()

    def test_final_report_requires_explicit_archived_task_and_valid_best(self):
        task = dict(id="case-B", name="所选任务", phase=4, rounds=[], layers=[{}])
        db = dict(current="case-A", tasks={"case-B": task, "case-A": dict(name="其他任务")})
        self.workbench.read.return_value = db
        self.workbench.locations.return_value = (self.workbench.root / "tasks" / "case-B", None)

        def download(selection):
            return self.request("/api/final-report", **{"X-Via-Selection": selection})

        self.assertEqual(self.request("/api/final-report")[0], 400)
        self.assertEqual(download("task/../case-B")[0], 400)
        self.assertEqual(download("task/deleted")[0], 404)
        self.assertIn("尚未归档", json.loads(download("task/case-B")[2])["error"])
        task["phase"] = 5
        status, headers, raw = download("task/case-B")
        self.assertEqual(status, 400)
        self.assertNotIn("Content-Disposition", headers)
        self.assertIn("最佳轮", json.loads(raw)["error"])
        task.update(rounds=[dict(number=0, version="R0")], best=dict(version="R0"))
        status, headers, raw = download("task/case-B")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertEqual(headers["Content-Disposition"], 'attachment; filename="via-final-case-B.html"')
        self.assertEqual(headers["Cache-Control"], "no-store")
        html = raw.decode()
        self.assertIn("所选任务", html)
        self.assertIn("Final R0", html)
        self.assertIn("逐层尺寸", html)
        self.assertNotRegex(html, "T0|改动汇总|case-B")
        self.assertNotRegex(html, r"其他任务|<script|(?:src|href)=")
        self.assertEqual(db["current"], "case-A")
        self.workbench.write.assert_not_called()
        self.workbench.state.assert_not_called()

    def test_version_and_cache_keys_are_independent_of_task_records(self):
        status, headers, raw = self.request("/api/version")
        self.assertEqual(status, 200)
        self.assertIn("no-store", headers["Cache-Control"])
        info = json.loads(raw)
        self.assertEqual(set(info), {"disk", "running", "ui"})
        self.assertEqual(info["running"], info["disk"])
        self.assertEqual(set(info["disk"]), {"version", "backend", "plugin"})
        self.assertRegex(info["ui"], r"^[0-9a-f]{12}$")
        self.assertRegex(info["disk"]["version"], r"^\d+\.\d+\.\d+$")
        for key in ("backend", "plugin"):
            self.assertRegex(info["disk"][key], r"^[0-9a-f]{12}$")
        for route in ("/", "/index.html?v=old"):
            status, headers, page = self.request(route)
            self.assertEqual(status, 200)
            self.assertIn("no-store", headers["Cache-Control"])
            self.assertNotIn(b"__VIA_", page)
            self.assertIn(f'data-release="{info["running"]["version"]}"'.encode(), page)
            for asset, (name, _) in serve.ASSETS.items():
                if name.endswith((".js", ".css")):
                    query = f'{name}?v={info["ui"]}'
                    self.assertIn(query.encode(), page)
                    status, headers, data = self.request("/"+query)
                    self.assertEqual(status, 200)
                    self.assertIn("no-store", headers["Cache-Control"])
                    self.assertEqual(data, (serve.WEB / name).read_bytes())
        self.workbench.state.assert_not_called()

    def test_version_distinguishes_service_restart_from_page_reload(self):
        before = json.loads(self.request("/api/version")[2])
        replacement = dict(before["disk"], backend="0123456789ab")
        with patch.object(serve, "disk_build", return_value=replacement):
            info = json.loads(self.request("/api/version")[2])
            self.assertEqual(info, dict(before, disk=replacement))
        with patch.object(serve, "ui_stamp", return_value="ffeeddccbbaa"):
            info = json.loads(self.request("/api/version")[2])
            self.assertEqual(info, dict(before, ui="ffeeddccbbaa"))
            self.assertIn(b'app.js?v=ffeeddccbbaa', self.request("/")[2])

    def test_preset_is_part_of_backend_fingerprint(self):
        root = self.workbench.root
        (root / "dsh").mkdir()
        (root / "dsh/package.json").write_bytes(b'{"version":"1.2.5"}')
        for name in ("index.js", "client.js"):
            (root / "dsh" / name).touch()
        preset = root / "serdes_112g.json"
        with patch.object(serve, "ROOT", root):
            preset.write_bytes(b'{"stepMHz":50}')
            before = serve.disk_build()
            preset.write_bytes(b'{"stepMHz":100}')
            after = serve.disk_build()
        self.assertNotEqual(before["backend"], after["backend"])
        self.assertEqual(before["plugin"], after["plugin"])

    def test_build_fingerprint_normalizes_windows_line_endings(self):
        path = self.workbench.root / "sample.js"
        path.write_bytes(b"demo\r\n")
        initial = serve.fingerprint([path])
        path.write_bytes(b"demo\n")
        self.assertEqual(serve.fingerprint([path]), initial)
        path.write_bytes(b"changed\n")
        self.assertNotEqual(serve.fingerprint([path]), initial)

    def test_impedance_sources_and_binary_affect_backend_build(self):
        root = self.workbench.root
        (root / "dsh").mkdir()
        (root / "dsh/package.json").write_bytes(b'{"version":"2.0.0"}')
        for name in ("dsh/index.js", "dsh/client.js", "serdes_112g.json"):
            (root / name).touch()
        with patch.object(serve, "ROOT", root):
            for name in ("impedance_calc/engine.py", "native/engine_bridge.cpp", "native/build.ps1",
                         "native/bin/impedance_engine_bridge.exe"):
                asset = root / name
                asset.parent.mkdir(parents=True, exist_ok=True)
                asset.write_bytes(b"first\r\n")
                before = serve.disk_build()
                asset.write_bytes(b"first\n" if name.endswith(".exe") else b"second\n")
                after = serve.disk_build()
                self.assertNotEqual(before["backend"], after["backend"], name)
                self.assertEqual(before["plugin"], after["plugin"])

    def test_picker_does_not_write_tasks_or_block_workbench(self):
        def choose():
            self.assertFalse(self.server.lock.locked())
            self.assertEqual(self.request("/api/state")[0], 200)
            self.assertEqual(self.request("/api/action", body)[0], 409)
            return "D:/测试/项目"
        body = json.dumps({"action": "pickProjectPath"})
        with patch.object(serve, "pick_project_path", side_effect=choose):
            self.assertEqual(json.loads(self.request("/api/action", body)[2]), {"projectPath": "D:/测试/项目"})
        with patch.object(serve, "pick_project_path", return_value=""):
            self.assertEqual(json.loads(self.request("/api/action", body)[2]), {"projectPath": ""})
        self.workbench.act.assert_not_called()

    def test_read_and_act_use_same_workbench_and_forward_entire_request(self):
        self.assertEqual(self.host, "127.0.0.1")
        status, headers, data = self.request("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), self.workbench.state.return_value)
        self.assertIn("no-store", headers["Cache-Control"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        body = {"action": "record", "revision": 3, "notes": ["已审模"]}
        self.workbench.act.return_value = {"revision": 4}
        raw = json.dumps(body, ensure_ascii=False).encode()
        status, _, data = self.request("/api/action", raw, Origin=self.origin)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"revision": 4})
        self.workbench.act.assert_called_once_with(body)

    def test_read_waits_for_active_write(self):
        writing, reading, release = threading.Event(), threading.Event(), threading.Event()

        def write(body):
            writing.set()
            release.wait(3)
            return {"revision": 4}

        def read():
            reading.set()
            return {"revision": 4}

        self.workbench.act.side_effect = write
        self.workbench.state.side_effect = read
        with ThreadPoolExecutor(max_workers=2) as pool:
            update = pool.submit(self.request, "/api/action", b'{"action":"record"}')
            try:
                self.assertTrue(writing.wait(2))
                query = pool.submit(self.request, "/api/state")
                self.assertFalse(reading.wait(0.15))
            finally:
                release.set()
            self.assertEqual(update.result()[0], 200)
            self.assertEqual(query.result()[0], 200)
            self.assertTrue(reading.is_set())

    def test_static_assets_and_download_only(self):
        with tempfile.TemporaryDirectory() as folder:
            web = Path(folder)
            for name in ("index.html", "style.css", "app.js", "boards.js", "boards.css", "private.txt"):
                (web / name).write_bytes(name.encode())
            template = web / "config.example.xml"
            xml = '<!-- 过孔优化配置 --><viaOptimization version="1"/>'.encode("utf-8")
            template.write_bytes(xml)
            with patch.object(serve, "WEB", web), patch.object(
                serve.configs, "template_path", return_value=template, create=True
            ):
                for route, name in (("/", "index.html"), ("/app.js?v=1", "app.js"), ("/style.css", "style.css"),
                                    ("/boards.js", "boards.js"), ("/boards.css", "boards.css")):
                    status, _, data = self.request(route)
                    self.assertEqual((status, data), (200, name.encode()))
                status, headers, data = self.request("/api/template?file=private.txt")
                self.assertEqual((status, data), (200, xml))
                self.assertEqual(headers.get_content_type(), "application/xml")
                self.assertEqual(headers.get_content_charset(), "utf-8")
                self.assertEqual(headers["Content-Disposition"], 'attachment; filename="config.example.xml"')
                for route in ("/config.example.xml", "/private.txt", "/../serve.py", "/%2e%2e/serve.py", "/api/action"):
                    self.assertEqual(self.request(route)[0], 404)

    def test_host_and_origin_must_be_local_and_match(self):
        for headers in (
            {"Host": "invalid.example"},
            {"Host": "localhost:1"},
            {"Origin": "null"},
            {"Origin": self.origin + ".example"},
            {"Origin": f"http://localhost:{self.port}"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("/api/state", **headers)[0], 403)
                self.assertEqual(self.request("/api/action", b'{"action":"record"}', **headers)[0], 403)
        self.workbench.state.assert_not_called()
        self.workbench.act.assert_not_called()

    def test_panel_actions_require_workbench_panel_or_dsh_host(self):
        for action in ("releaseInterrupted", "renameTask"):
            with self.subTest(action=action):
                self.workbench.act.reset_mock()
                self.server.dsh = False
                self.check_panel_action(('{"action":"%s"}' % action).encode())

    def check_panel_action(self, body):
        self.workbench.act.return_value = {"revision": 2}
        panel = {"X-Via-Workbench": "1"}
        self.assertEqual(self.request("/api/action", body)[0], 403)
        self.assertEqual(self.request("/api/action", body, **panel, **{"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.workbench.act.assert_not_called()
        self.assertEqual(self.request("/api/action", body, **panel)[0], 200)
        self.server.dsh, self.server.host_key = True, "synthetic"
        self.assertEqual(self.request("/api/action", body, **panel)[0], 403)
        self.assertEqual(self.request("/api/action", body, **{"X-Via-Host": "synthetic"})[0], 200)
        self.assertEqual(self.workbench.act.call_count, 2)

    def test_reject_invalid_actions_before_calling_workbench(self):
        for raw, headers, expected in (
            (b"{", {}, 400),
            (b"[]", {}, 400),
            (b"{}", {}, 400),
            (b'{"action":" "}', {}, 400),
            (b'{"action":"record","value":NaN}', {}, 400),
            (b'{"action":"record","value":1e500}', {}, 400),
            (b"{}", {"Content-Type": "text/plain"}, 415),
            (b"", {"Content-Length": str(6 * 1024 * 1024 + 1)}, 413),
            (b"", {"Content-Length": "-1"}, 400),
            (b"", {"Transfer-Encoding": "chunked"}, 400),
        ):
            with self.subTest(raw=raw, headers=headers):
                status, _, data = self.request("/api/action", raw, **headers)
                self.assertEqual(status, expected)
                self.assertIn("error", json.loads(data))
        self.workbench.act.assert_not_called()

    def test_value_errors_are_visible_and_internal_errors_are_private(self):
        self.workbench.act.side_effect = ValueError("修订号已过期")
        status, _, data = self.request("/api/action", b'{"action":"record"}')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(data), {"error": "修订号已过期"})
        self.workbench.state.side_effect = RuntimeError("private_file_path")
        status, _, data = self.request("/api/state")
        self.assertEqual(status, 500)
        self.assertIn("error", json.loads(data))
        self.assertNotIn(b"private_file_path", data)

    def test_cli_no_browser_and_busy_port(self):
        output = io.StringIO()
        with patch("sys.stdout", output), patch("sys.stderr", io.StringIO()), patch.object(
            serve.webbrowser, "open"
        ) as browser, patch.object(serve.WorkbenchServer, "serve_forever"), patch.object(serve, "record_lock"):
            serve.main(["--port", "0", "--no-browser"])
            self.assertIn("http://127.0.0.1:", output.getvalue())
            serve.Workbench.assert_called_with(Path(".via-workbench").resolve(), None, project_root=None)
            serve.main(["--port", "0", "--root", "data", "--context", "context.json", "--no-browser"])
            serve.Workbench.assert_called_with(Path("data").resolve(), Path("context.json").resolve(), project_root=None)
            serve.Workbench.reset_mock()
            with self.assertRaises(SystemExit) as caught:
                serve.main(["--port", str(self.port)])
            self.assertEqual(caught.exception.code, 2)
            serve.Workbench.assert_not_called()
            browser.assert_not_called()

    def test_concurrent_asset_burst_does_not_drop_connections(self):
        from concurrent.futures import ThreadPoolExecutor

        self.assertGreaterEqual(serve.WorkbenchServer.request_queue_size, 64)
        paths = [
            "/", "/style.css", "/geometry.css", "/dag.css", "/boards.css", "/model-inputs.css",
            "/queue-settings.css", "/geometry.js", "/dag.js", "/boards.js", "/model-inputs.js",
            "/queue-settings.js", "/report.js", "/app.js", "/api/state", "/api/version",
        ] * 2
        with ThreadPoolExecutor(max_workers=len(paths)) as pool:
            statuses = list(pool.map(lambda p: self.request(p)[0], paths))
        self.assertEqual(statuses, [200] * len(paths))


if __name__ == "__main__":
    unittest.main()
