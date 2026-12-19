"""旧版 JobQueue 成功原单核验。使用本机合成 ZIP，禁止访问外部服务。"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from zipfile import ZipFile

HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), str(HERE / "tests"), *sys.path]):
    import test_via_queue as fixture
    import legacy_receipt
    import via_queue
    from jq_client import Client


class LegacyMaster(fixture.Fake):
    fetch = Client.fetch
    downloads = 0

    def username(self):
        return "engineer"

    def submit(self, *args, **kwargs):
        data = super().submit(*args, **kwargs)
        del data["solver_version"]
        data.update(submit_user=self.username(), submit_mode="upload", return_mode="outputs_only",
                    operator_dir="", cancel_requested=False, assigned_worker_host="test-worker",
                    started_at=124, finished_at=130, status="SUCCEEDED", return_status="READY_FOR_DOWNLOAD")
        self.files = {"_jobqueue_run_summary.json": json.dumps(dict(self.summary(data["job_id"], "real"),
                                                                   compute_host="test-worker")).encode(),
                      "Test.aedtresults/mock.dat": b"isolated test"}
        data["returned_files"] = [dict(path=k, size=len(v)) for k, v in self.files.items()]
        return data

    def get(self, job_id):
        return deepcopy(self.jobs[job_id])

    def _request(self, path, *, output):
        assert path == "/api/jobs/1/result.zip"
        self.downloads += 1
        with ZipFile(output, "w") as z:
            for name, data in self.files.items():
                z.writestr(name, data)


class LegacyTests(unittest.TestCase):
    def start(self, candidate=False):
        h = fixture.QueueTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        h.client = self.client = LegacyMaster()
        h.m = self.manager = h.manager()
        case = fixture.prepared(h.root, "B", candidate=True) if candidate else h.a
        self.ident, _, self.ticket, _, _ = h.authorize(case)
        self.call = self.manager, self.ident, self.ticket, 1
        with self.assertRaisesRegex(ValueError, "solver_version"):
            self.manager.baseline(self.ident, self.ticket, dispatch=True)
        self.remote = self.client.jobs[1]
        self.params = dict(confirm=True, created_at=str(self.remote["created_at"]), solver_version="2026.1",
                           note="核对原单测试节点上的 AEDT 启动日志为 2026.1")
        self.result = h.root / "jobqueue" / self.ticket / "result"
        self.before = self.manager.wb.file.read_bytes()

    def check_unchanged(self):
        self.assertEqual(self.before, self.manager.wb.file.read_bytes())
        self.assertEqual(self.manager.status()["used"]["solve"], 1)
        self.assertFalse(self.result.exists())
        self.assertEqual(len(self.client.jobs), 1)

    def test_preview_then_bind_baseline_and_check_after_restart(self):
        self.start()
        args = ["--root", str(self.manager.root), "--id", self.ident, "--intent", self.ticket, "--job-id", "1"]
        with patch.object(via_queue, "Manager", return_value=self.manager), patch("builtins.print") as output:
            legacy_receipt.main(args)
            info = json.loads(output.call_args.args[0])
            self.assertTrue(info["preview"])
            self.assertEqual(self.client.downloads, 0)
            self.check_unchanged()
            legacy_receipt.main(args + ["--confirm", "--created-at", info["createdAt"], "--solver-version", "2026.1",
                                        "--evidence", self.params["note"]])
        db = self.manager.wb.read()
        task, row = db["tasks"][self.ident], db["queueJobs"][self.ticket]
        self.assertEqual((task["used"], row["jobId"], task["submission"]["jobId"]), (0, 1, "1"))
        self.assertEqual(row["legacyVersionEvidence"]["evidence"], self.params["note"])
        self.assertNotIn("solver_version", self.remote)
        via_queue._check_remote(row, self.remote)
        for patch_row in (dict(server="http://other:1"), dict(legacyVersionEvidence={}), dict(version="B")):
            with self.assertRaises(ValueError):
                via_queue._check_remote(dict(row, **patch_row), self.remote)
        with self.assertRaisesRegex(ValueError, "queue"):
            via_queue._check_remote(row, dict(self.remote, queue="high"))
        self.assertEqual(self.manager.status()["used"]["solve"], 0)
        status = via_queue.Manager(self.manager.root, client=self.client).baseline(self.ident, self.ticket)
        self.assertTrue(status["fetched"])
        self.assertEqual(Path(status["resultDir"]), self.result)
        self.assertEqual(len(self.client.jobs), 1)

    def test_candidate_empty_version_counts_once(self):
        self.start(candidate=True)
        self.remote["solver_version"] = ""
        legacy_receipt.reconcile(*self.call, **self.params)
        with self.assertRaises(ValueError):
            legacy_receipt.reconcile(*self.call, **self.params)
        self.assertEqual(self.manager.wb.read()["tasks"][self.ident]["used"], 1)
        self.assertEqual((self.client.downloads, len(self.client.jobs)), (1, 1))

    def test_only_missing_version_is_eligible(self):
        self.start()
        original = self.remote.copy()
        for fields in (dict(job_id=2), dict(job_name="other"), dict(queue="batch"), dict(extra_args=""),
                       dict(input_manifest={}), dict(solver_version="2025.2"), dict(solver_version="2026.1"),
                       dict(solver_version=None), dict(status="RUNNING"), dict(status="FAILED"),
                       dict(submit_user="someone"), dict(exit_code=None), dict(returned_files=[]),
                       dict(finished_at=119), dict(solver_mode="mock"), dict(cancel_requested=True)):
            with self.subTest(fields=fields):
                self.remote.update(fields)
                with self.assertRaises(ValueError):
                    legacy_receipt.reconcile(*self.call, **self.params)
                self.remote.update(original)
                self.remote.pop("solver_version", None)
        for fields in (dict(created_at=None), dict(created_at="5"), dict(solver_version="2026.2"), dict(note="TBD"),
                       dict(note="实际日志显示 2025.1"), dict(note="根据本机配置猜测版本"),
                       dict(note=""), dict(note="2026.1"), dict(confirm=False)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                legacy_receipt.reconcile(*self.call, **dict(self.params, **fields))
        self.assertEqual(self.client.downloads, 0)
        self.check_unchanged()

    def test_archive_version_conflict_blocks_manual_confirmation(self):
        self.start()
        key = "_jobqueue_run_summary.json"
        self.client.files[key] = json.dumps(dict(json.loads(self.client.files[key]),
                                                 detected_solver_version="v252")).encode()
        self.remote["returned_files"][0]["size"] = len(self.client.files[key])
        with self.assertRaisesRegex(ValueError, "人工签收不一致"):
            legacy_receipt.reconcile(*self.call, **self.params)
        self.check_unchanged()

    def test_bad_zip_or_receipt_change_leaves_no_binding(self):
        self.start()
        key = "_jobqueue_run_summary.json"
        original = self.client.files[key]
        self.client.files[key] = original.replace(b"REAL", b"mock")
        with self.assertRaises(ValueError):
            legacy_receipt.reconcile(*self.call, **self.params)
        self.check_unchanged()
        self.client.files[key] = original
        with patch.object(self.client, "get", side_effect=[self.remote, dict(self.remote, finished_at=144)]):
            with self.assertRaisesRegex(ValueError, "下载期间"):
                legacy_receipt.reconcile(*self.call, **self.params)
        self.check_unchanged()

    def test_record_failure_rolls_back_capacity_and_output(self):
        self.start()
        with patch.object(self.manager, "save", side_effect=OSError("busy")), self.assertRaisesRegex(ValueError, "busy"):
            legacy_receipt.reconcile(*self.call, **self.params)
        self.check_unchanged()
        legacy_receipt.reconcile(*self.call, **self.params)
        self.assertEqual(self.manager.status()["used"]["solve"], 0)
