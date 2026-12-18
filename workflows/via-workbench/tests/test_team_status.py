"""团队只读快照。使用临时工程、真实工作台登记和替代原生建模进程。"""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(HERE), str(HERE / "tests"), *sys.path]):
    import test_case_parallel as parallel
    import test_fast_model as models

workflow = models.workflow
fast = workflow.fast_model


class TeamStatusTests(unittest.TestCase):
    def setUp(self):
        self.h = models.FastModelTests()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.wb = self.h.wb
        self.ref = dict(id=self.h.task["id"], revision=0)

    def query(self):
        return self.wb.act(dict(action="teamStatus", cases=[self.ref]))["cases"][0]

    def build(self):
        with patch.object(fast.sync, "call", self.h.api), patch.object(fast, "build", self.h.fake_build):
            result = fast.run(*self.h.args)
        return Path(result["report"])

    def test_invalid_requests_fail_without_refresh_or_changes(self):
        bad = [None, {}, [], [None], [self.ref] * 4, [self.ref, dict(self.ref, revision=4)],
               [dict(id=self.ref["id"])], [dict(self.ref, extra=True)], [dict(self.ref, id=[])],
               *[[dict(self.ref, revision=r)] for r in (-1, False, "2", 3.14, None)]]
        before = self.wb.file.read_bytes()
        with patch.object(self.wb, "refreshed", side_effect=AssertionError):
            for refs in bad:
                with self.subTest(refs=refs), self.assertRaises(ValueError):
                    self.wb.act(dict(action="teamStatus", cases=refs))
            with self.assertRaisesRegex(ValueError, "找不到"):
                self.wb.act(dict(action="teamStatus", cases=[self.ref, dict(id="missing", revision=9)]))
            self.assertTrue(self.query()["readyToBuild"])
        self.assertEqual(self.wb.file.read_bytes(), before)

    def test_current_native_receipt_and_legacy_cache(self):
        report = self.build()
        before = self.wb.file.read_bytes()
        with patch.object(workflow, "sha", side_effect=AssertionError):
            for _ in range(2):
                row = self.query()
                self.assertTrue(row["nativeValidated"])
                self.assertFalse(row["readyToBuild"])
        self.assertEqual(before, self.wb.file.read_bytes())
        # 1.3 已验证并登记的工程没有持久化文件标识。
        db = self.wb.read()
        event = db["tasks"][self.ref["id"]]["history"][-1]
        del event["reportSha256"], event["fileStamps"]
        self.wb.write(db)
        with patch.object(workflow, "sha", wraps=workflow.sha) as digest:
            self.assertTrue(self.query()["nativeValidated"])
            self.assertTrue(self.query()["nativeValidated"])
            self.assertEqual(digest.call_count, 2)
        data = json.loads(report.read_bytes())
        for key, value in (("id", "wrong"), ("validated", False), ("solved", True), ("modelInputHash", ""),
                           ("sha256", {}), ("xmlSha256", ""), ("cutSha256", ""), ("details", [])):
            with self.subTest(field=key):
                report.write_text(json.dumps({**data, key: value}))
                self.assertFalse(self.query()["nativeValidated"])

    def test_missing_swapped_and_changed_evidence(self):
        report = self.build()
        for file in (report, report.parent / "Initial.aedt", report.parent / "Initial.aedb/edb.def"):
            with self.subTest(file=file.name):
                original = file.read_bytes()
                file.write_bytes(original + b" ")
                self.assertFalse(self.query()["nativeValidated"])
                file.unlink()
                self.assertFalse(self.query()["nativeValidated"])
                file.write_bytes(original)
                self.assertTrue(self.query()["nativeValidated"])
        for changes in (dict(verification="manual"), dict(model="other.aedt"), dict(signed="R0"),
                        dict(phase=2), dict(checks=[]), dict(version="Build-000000000000"), dict(local=False)):
            with self.subTest(change=changes):
                db = self.wb.read()
                db["tasks"][self.ref["id"]].update(changes)
                with patch.object(self.wb, "read", return_value=db):
                    self.assertFalse(self.query()["nativeValidated"])


class TeamHttpTests(unittest.TestCase):
    def test_snapshot_is_ordered_scoped_and_read_only_across_hosts(self):
        h = parallel.CaseParallelTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        claimed = h.claim(h.left, h.a, "保密负责人", "a" * 64)
        before = h.wb.file.read_bytes()
        refs = [dict(id=i, revision=0) for i in (h.c, h.a, h.b)]
        status, body = parallel.post(h.right, dict(action="teamStatus", cases=refs[:2]))
        self.assertEqual(status, 200)
        self.assertEqual(body, dict(cases=[
            dict(id=h.c, revision=h.wb.read()["caseVersions"][h.c], readyToBuild=False,
                 owned=False, running=True, mode="active", nativeValidated=False),
            dict(id=h.a, revision=claimed["revision"], readyToBuild=True,
                 owned=True, running=False, mode="active", nativeValidated=False)]))
        status, body = parallel.post(h.left, dict(action="teamStatus", cases=refs))
        self.assertEqual(status, 200)
        self.assertEqual([r["id"] for r in body["cases"]], [h.c, h.a, h.b])
        self.assertEqual(parallel.post(h.left, dict(action="teamStatus", cases=refs * 2))[0], 400)
        self.assertEqual(before, h.wb.file.read_bytes())
