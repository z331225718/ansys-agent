"""使用回环地址、合成 ZIP 和虚构令牌，覆盖 HTTP 与结果包边界。"""
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import jq_client as jq


TOKEN = "test-token-from-fixture"
JOB = dict(job_id=42, job_name="case-1", solver="ansys", solver_mode="mock",
           input_manifest={"board.aedt": {"size": 3, "sha256": "0" * 64}})
SUMMARY = dict(job_id=42, solver="ansys", status="SUCCEEDED", exit_code=0,
               execution_engine="PROTOTYPE_MOCK")


def result(*entries, summary=SUMMARY):
    data = BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if summary is not None:
            archive.writestr("_jobqueue_run_summary.json", json.dumps(summary))
        for name in entries:
            archive.writestr(name, b"data")
    return data.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path, self.headers, data))
        if self.server.code is None:
            return  # 已收完请求，但模拟没有回执
        response = self.server.reply
        if isinstance(response, dict):
            response = json.dumps(response).encode()
        self.send_response(self.server.code)
        if self.server.code == 307:
            self.send_header("Location", "/redirect")
        self.send_header("Content-Length", str(len(response) + self.server.missing))
        self.end_headers()
        self.wfile.write(response)

    do_POST = do_GET


class ClientTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.archive = self.root / "input.zip"
        self.archive.write_bytes(result("board.aedt", summary=None))
        self.destination = self.root / "output"
        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.http.calls = []
        self.http.code, self.http.reply, self.http.missing = 200, {"job": JOB}, 0
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.http.shutdown)
        url = f"http://127.0.0.1:{self.http.server_port}"
        self.client = jq.Client(url + "/", TOKEN, timeout=3)
        self.assertEqual(self.client.server, url)

    def submit(self, **overrides):
        params = dict(name="case-1", entry="board.aedt", mode="mock", cores=2, memory_gb=4.5,
                      solver_version="", queue="batch")
        return self.client.submit(self.archive, **(params | overrides))

    def test_origin_and_token(self):
        self.assertEqual(jq.normalize_server("HTTPS://HOST/"), "https://host:443")
        self.assertEqual(jq.normalize_server("http://[::1]"), "http://[::1]:80")
        for url in ("file://host", "http://host/foo", "http://host:0", "http://host:70000",
                    f"http://{TOKEN}@host", f"http://host?key={TOKEN}", "https://host#",
                    "http://host\\user", "http://host\n"):
            with self.subTest(url=url), self.assertRaises(ValueError) as raised:
                jq.Client(url, TOKEN)
            self.assertNotIn(TOKEN, str(raised.exception))
        for token in ("", " ", TOKEN + "\r\nHeader: 1"):
            with self.assertRaises(ValueError):
                jq.Client(self.client.server, token)

    def test_probe_one_authenticated_get_and_filtered_worker_summary(self):
        self.http.reply = {"workers": [
            dict(hostname="node-2", status="DRAINED", cpu_cores=8, total_ram_gb=16,
                 solvers={"ansys": dict(installed=False, version="2025.2")}),
            dict(hostname="node-1", status="ONLINE", cpu_cores=32, core_capacity=12,
                 total_ram_gb=63.968, available_cores=6, ip_address="10.0.0.1",
                 solvers={"ansys": dict(installed=True, version="2026 R1", cmd_template=TOKEN)}),
            dict(hostname="node-3", status="ONLINE",
                 solvers={"ansys": dict(installed=True, exe=r"D:\private\v252\ansysedt.exe")}),
            dict(hostname=TOKEN, status="OFFLINE", cpu_cores=True, total_ram_gb=float("inf"),
                 solvers={"ansys": dict(installed=True, version=TOKEN)})],
            "jobs": [JOB], "token": TOKEN}
        result = self.client.probe()
        (method, path, headers, data), = self.http.calls
        self.assertEqual((method, path, data), ("GET", "/api/workers", b""))
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(result, dict(total=4, online=2, workers=[
            dict(hostname="node-1", status="ONLINE", online=True, versions=["2026.1"], cores=12, memoryGB=63.97),
            dict(hostname="node-3", status="ONLINE", online=True, versions=["2025.2"], cores=None, memoryGB=None),
            dict(hostname="node-2", status="DRAINED", online=False, versions=[], cores=8, memoryGB=16),
            dict(hostname="名称不可用", status="OFFLINE", online=False, versions=[], cores=None, memoryGB=None)]))

    def test_probe_limits_and_empty_cluster(self):
        self.http.reply = {"workers": []}
        self.assertEqual(self.client.probe(), dict(total=0, online=0, workers=[]))
        self.http.reply = {"workers": [dict(status="OFFLINE", hostname="down")] +
                           [dict(status="ONLINE", hostname=f"node-{i}") for i in range(53)]}
        view = self.client.probe()
        self.assertEqual((view["total"], view["online"], len(view["workers"])), (54, 53, 50))
        self.assertTrue(all(w["online"] for w in view["workers"]))
        with patch.object(jq, "_MAX_PROBE", 50), self.assertRaisesRegex(ValueError, "大小限制"):
            self.client.probe()

    def test_probe_rejects_invalid_auth_redirect_and_unrelated_response_without_echo(self):
        for code, message in ((401, "令牌"), (403, "权限"), (307, "307"), (404, "404"), (None, "无法连接")):
            self.http.code, self.http.reply = code, TOKEN.encode()
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, message) as raised:
                self.client.probe()
            self.assertNotIn(TOKEN, str(raised.exception))
        self.assertEqual([call[1] for call in self.http.calls], ["/api/workers"] * 5)
        self.http.code = 200
        for body in ({"job": JOB}, {"workers": TOKEN}, {"workers": [None]}, {"workers": [{"status": TOKEN}]}):
            self.http.reply = body
            with self.subTest(body=body), self.assertRaises(ValueError) as raised:
                self.client.probe()
            self.assertNotIn(TOKEN, str(raised.exception))

    def test_upload_contract(self):
        self.assertEqual(self.submit(), JOB)
        (method, path, headers, data), = self.http.calls
        self.assertEqual((method, path), ("POST", "/api/jobs/submit_upload"))
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn(TOKEN.encode(), data)
        self.assertEqual(len(data), int(headers["Content-Length"]))
        prefix = f'Content-Type: {headers["Content-Type"]}\r\n\r\n'.encode()
        message = BytesParser(policy=default).parsebytes(prefix + data)
        fields = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                  for part in message.iter_parts()}
        self.assertEqual(fields.pop("archive"), self.archive.read_bytes())
        self.assertEqual({k: v.decode() for k, v in fields.items()}, dict(
            job_name="case-1", entry_file="board.aedt", solver="ansys", solver_mode="mock",
            req_cores="2", req_ram_gb="4.5", queue="batch", solver_version="",
            return_mode="outputs_only", submit_mode="upload", extra_args="", timeout_sec="3600"))

    def test_check_upload_schema_blocks_explicitly_old_master_only(self):
        properties = {"archive": {}, "entry_file": {}}
        schema = {"type": "object", "properties": properties}
        form = {"schema": schema}
        body = {"content": {"multipart/form-data": form}}
        path = {"post": {"requestBody": body}}
        self.http.reply = {"paths": {"/api/jobs/submit_upload": path}, "components": {"schemas": {"Form": schema}}}
        for form["schema"] in (schema, {"$ref": "#/components/schemas/Form"}):
            with self.assertRaisesRegex(jq.ReceiptError, "未发送.*solver_version.*升级"):
                self.client.check_upload_schema()
            properties["solver_version"] = {"type": "string"}
            self.client.check_upload_schema()
            properties.pop("solver_version")
        for form["schema"] in ({"$ref": "https://example.invalid/external"}, {"$ref": "#/components/schemas/Other"},
                               {"properties": properties, "allOf": [{}]}, None):
            self.client.check_upload_schema()
        self.assertEqual([call[:2] for call in self.http.calls], [("GET", "/openapi.json")] * 8)

    def test_openapi_disabled_or_inconclusive_does_not_change_upload(self):
        for code, body in ((404, {}), (403, {}), (200, b"<html>"), (200, {"paths": {}})):
            self.http.code, self.http.reply = code, body
            self.client.check_upload_schema()
        self.http.code, self.http.reply = 200, {"job": JOB}
        self.assertEqual(self.submit(), JOB)
        self.assertEqual([call[:2] for call in self.http.calls],
                         [("GET", "/openapi.json")] * 4 + [("POST", "/api/jobs/submit_upload")])

    def test_preflight(self):
        for overrides in ({"mode": "auto"}, {"cores": True}, {"memory_gb": float("nan")},
                          {"solver_version": "2026.1"}, {"entry": "bad\nname"}, {"queue": "fast"}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.submit(**overrides)
        self.assertEqual(self.http.calls, [])

    def test_no_redirect_retry_or_echo(self):
        for index, code in enumerate((None, 307, 401, 500, 200), 1):
            self.http.code, self.http.reply = code, TOKEN.encode()
            with self.subTest(code=code), self.assertRaises(ValueError) as raised:
                self.submit()
            self.assertNotIn(TOKEN, str(raised.exception))
            self.assertEqual(len(self.http.calls), index)

    def test_get_and_find(self):
        self.assertEqual(self.client.get("42"), JOB)
        with self.assertRaises(ValueError):
            self.client.get(43)
        duplicate = dict(JOB, job_id=44)
        self.http.reply = {"jobs": [duplicate, dict(JOB, job_name="case-11"), JOB]}
        self.assertEqual(self.client.find("case-1"), [duplicate, JOB])
        self.assertEqual(self.http.calls[-1][1], "/api/jobs?solver=ansys&job_name=case-1&limit=500")
        name = "via-" + "a" * 32
        exact = dict(JOB, job_name=name)
        self.http.reply = {"jobs": [dict(JOB, job_name=name + "1"), exact, JOB]}
        self.assertEqual(self.client.find(name), [exact])
        self.assertEqual(self.http.calls[-1][1], f"/api/jobs?solver=ansys&job_name={name}&limit=500")
        self.assertEqual(self.client.find("A/B &job_name=ignored"), [])
        self.assertEqual(self.http.calls[-1][1], "/api/jobs?solver=ansys&job_name=A%2FB+%26job_name%3Dignored&limit=500")
        self.http.missing = 1
        with self.assertRaises(ValueError):
            self.client.find("case-1")

    def test_fetch_into_new_folder_only(self):
        self.http.reply = result("board.aedtresults/data.bin")
        self.assertEqual(self.client.fetch(42, self.destination, mode="mock"), SUMMARY)
        self.assertEqual((self.destination / "board.aedtresults/data.bin").read_bytes(), b"data")
        with self.assertRaises(ValueError):
            self.client.fetch(42, self.destination, mode="mock")
        self.assertEqual([call[:2] for call in self.http.calls], [("GET", "/api/jobs/42/result.zip")])
        synthetic = dict(SUMMARY, execution_engine="REAL")
        self.http.reply = result(summary=synthetic)
        self.assertEqual(self.client.fetch(42, self.root / "second", mode="real"), synthetic)

    def assert_rejected(self, data, mode="mock"):
        self.http.reply = data
        with self.assertRaises(ValueError):
            self.client.fetch(42, self.destination, mode=mode)
        self.assertEqual(list(self.root.iterdir()), [self.archive])

    def test_summary_and_engine(self):
        self.destination = self.root / "not-there" / "result"
        self.assert_rejected(result(), mode="real")
        self.assert_rejected(result(summary=None))
        for overrides in ({"execution_engine": "REAL"}, {"execution_engine": "MOCK"},
                          {"status": "FAILED"}, {"job_id": 43}, {"solver": "hspice"},
                          {"exit_code": 1}, {"exit_code": False}, {"job_id": 42.0}):
            with self.subTest(overrides=overrides):
                self.assert_rejected(result(summary=SUMMARY | overrides))
        self.http.reply = result()
        self.assertEqual(self.client.fetch(42, self.destination, mode="mock"), SUMMARY)

    def test_unsafe_paths_corrupt_archive_and_size_limits_leave_no_files(self):
        link = zipfile.ZipInfo("link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for name in ("../bad", "..\\bad", "C:/bad", "/bad", "a:b", "CON.txt",
                     "folder/../file", "trailing. ", "_JOBQUEUE_RUN_SUMMARY.JSON", link):
            with self.subTest(name=name):
                self.assert_rejected(result(name))
        self.assert_rejected(result("file", "file/sub"))
        self.assert_rejected(result("data")[:-10])
        with patch.object(jq, "_MAX_ZIP", 1):
            self.assert_rejected(result())
        with patch.object(jq, "_MAX_OUTPUT", 1):
            self.assert_rejected(result())
