"""本机合成板的地孔查询。旧板补读走独立 Python 子进程，用临时原生替身。"""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), *sys.path]):
    import boards
    import workflow

ground = workflow.board_ground


def via(x, y=3):
    return dict(x=x, y=y, start="TOP", stop="L4")


class GroundPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.wb = workflow.Workbench(self.base / "records")
        self.job = self.base / "合成项目" / "boards" / "rev1" / "job"
        self.aedb = self.job / "output" / "whole.aedb"
        self.aedb.mkdir(parents=True)
        self.definition = self.aedb / "edb.def"
        self.definition.write_bytes(b"fixture")
        self.index = self.job / "index.json"
        self.request = dict(action="boardGround", boardId="rev1", revision=42, bbox=[0.8, 1, 4, 7])
        self.addCleanup(ground._cache.clear)

    def save(self, **fields):
        index = dict(bounds=[0, 0, 100, 100], nets={"GND": [], "VSS": []})
        index.update(fields)
        raw = json.dumps(index).encode()
        self.index.write_bytes(raw)
        board = dict(projectPath=str(self.job.parents[2]), id="rev1", jobId="job", status="ready",
                     filename="a.brd", aedb=str(self.aedb), aedbSha256=hashlib.sha256(b"fixture").hexdigest(),
                     indexSha256=hashlib.sha256(raw).hexdigest())
        db = self.wb.read()
        db.update(boardId="rev1", boards={"rev1": board}, revision=42)
        self.wb.write(db)

    def query(self, **fields):
        return self.wb.act(dict(self.request, **fields))

    def test_filter_inside_edge_and_half_mm_outside_before_truncation(self):
        self.save(groundComplete=True, previewTruncated=["GND"],
                  vias={"GND": [via(12)] * 300 + [via(0.3), via(0.8), via(1), via(4.5), via(4.50001)],
                        "1V8_AGND": [via(3, 7.5), via(3, 0.499)], "vss": [via(2, 0.5)],
                        "GND_SENSE": [via(3)], "TX_P": [via(3)]})
        before = self.wb.file.read_bytes()
        with patch.object(ground, "_supplement", side_effect=AssertionError):
            result = self.query()
        self.assertEqual((result["revision"], result["groundState"], result["groundTotal"]), (42, "ready", 6))
        self.assertEqual(result["groundVias"], [dict(via(x), net="GND") for x in (0.3, 0.8, 1, 4.5)]
                         + [dict(via(3, 7.5), net="1V8_AGND"), dict(via(2, 0.5), net="vss")])
        self.assertEqual(self.wb.file.read_bytes(), before)

    def test_ground_pins_include_bga_and_bump_with_margin_and_exclude_signals(self):
        pins = [
            dict(refdes="U1", pin="A1", x=0.3, y=2, layer="TOP", net="GND"),      # BGA ball, outside margin
            dict(refdes="U1", pin="A2", x=3, y=4, layer="TOP", net="GND"),       # BGA ball, inside cut
            dict(refdes="U21", pin="B2", x=4.5, y=7.5, layer="BOTTOM", net="VSS"),  # bump, outside margin
            dict(refdes="U21", pin="B3", x=3, y=0.5, layer="BOTTOM", net="1V8_AGND"),  # bump, edge
            dict(refdes="U1", pin="C1", x=4.50001, y=3, layer="TOP", net="GND"),  # beyond margin
            dict(refdes="U1", pin="D1", x=3, y=3, layer="TOP", net="TX_P"),      # not ground
            dict(refdes="U1", pin="E1", x=3, y=3, layer="TOP", net="GND_SENSE"),  # not ground net name
        ]
        self.save(groundComplete=True, nets={"GND": pins[:2] + [pins[4]],
                                             "VSS": [pins[2]], "1V8_AGND": [pins[3]],
                                             "TX_P": [pins[5]], "GND_SENSE": [pins[6]]},
                  vias={"GND": [via(3, 3.5)]})
        before = self.wb.file.read_bytes()
        with patch.object(ground, "_supplement", side_effect=AssertionError):
            result = self.query()
        self.assertEqual(self.wb.file.read_bytes(), before)
        self.assertEqual(result["groundState"], "ready")
        self.assertEqual(result["groundPinTotal"], 4)
        self.assertEqual(result["groundPins"], [
            dict(net="GND", x=0.3, y=2, refdes="U1", pin="A1", layer="TOP"),
            dict(net="GND", x=3, y=4, refdes="U1", pin="A2", layer="TOP"),
            dict(net="VSS", x=4.5, y=7.5, refdes="U21", pin="B2", layer="BOTTOM"),
            dict(net="1V8_AGND", x=3, y=0.5, refdes="U21", pin="B3", layer="BOTTOM"),
        ])
        self.assertEqual(result["groundVias"], [dict(via(3, 3.5), net="GND")])

    def test_reject_stale_record_invalid_box_and_index_change(self):
        self.save()
        with patch.object(ground, "_supplement", side_effect=AssertionError):
            for box in [None, [0, 1, 2], [1, 1, 1, 3], [1, 2, 2, 1], [-1, 1, 5, 3],
                        [0, 0, 1, 101], [0, 0, True, 3], [0, float("nan"), 1, 3]]:
                with self.subTest(box=box), self.assertRaises(ValueError):
                    self.query(bbox=box)
            for fields in [dict(boardId="rev2"), dict(revision=41)]:
                with self.assertRaises(ValueError):
                    self.query(**fields)
            self.index.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "索引"):
                self.query()

    def test_dense_preview_prefers_edge_and_pair_remains_bounded(self):
        points = [via(2)] * 1700 + [via(4)]
        self.save(groundComplete=True, vias={"GND": points})
        result = self.query()
        self.assertEqual(result["groundTotal"], len(points))
        self.assertEqual(len(result["groundVias"]), 1500)
        self.assertEqual(result["groundVias"][0]["x"], 4)
        index = json.loads(self.index.read_bytes())
        index["nets"] = {"GND": [{"refdes": "U1"}], "VSS": [{"refdes": "U1"}]}
        pair = boards.pair(index, dict(p="GND", n="VSS"))
        self.assertEqual(len(pair["vias"]["GND"]), 256)
        self.assertEqual(pair["previewTruncated"], ["GND"])

    def test_empty_complete_and_partial_are_distinct(self):
        with patch.object(ground, "_supplement", side_effect=AssertionError):
            self.save(nets={"BACKGROUND": [], "VSS_SENSE": []}, vias={}, groundComplete=True)
            self.assertEqual(self.query()["groundState"], "partial")
            self.assertIn("未识别", self.query()["groundMessage"])
            self.save(vias={"GND": [via(11)]}, previewTruncated=["TX_P"])
            self.assertEqual(self.query()["groundState"], "ready")
            self.save(groundComplete=False, vias={})
            self.assertEqual(self.query()["groundState"], "partial")
        self.save()  # 旧索引不带预览字段，整板也不在线。
        self.definition.unlink()
        result = self.query()
        self.assertEqual(result["groundState"], "partial")
        self.assertTrue(result["groundMessage"])

    def test_legacy_limit_without_truncation_flag_still_requests_ground(self):
        self.save(vias={"GND": [via(14)] * 256}, previewTruncated=[])
        with patch.object(ground, "_supplement", return_value=None):
            result = self.query()
        self.assertEqual((result["groundState"], result["groundTotal"]), ("loading", 0))

    def wait_result(self):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = self.query()
            if result["groundState"] != "loading":
                return result
            time.sleep(.02)
        self.fail("未收到补读结果")

    def test_legacy_worker_is_read_only_cached_and_verified(self):
        self.save(vias={"GND": [via(2)]}, previewTruncated=["GND"])
        before = self.wb.file.read_bytes(), self.index.read_bytes()
        code = self.base / "fixture"
        code.mkdir()
        for name in ("board_ground.py", "board_jobs.py", "boards.py", "project_paths.py", "evidence.py"):
            shutil.copyfile(HERE / name, code / name)
        (code / "board_native.py").write_text("""
def is_ground_net(name):
    return name == 'GND'
def read_ground_vias(aedb):
    assert aedb.name == 'whole.aedb'
    return {'GND': [dict(x=x, y=3, start='TOP', stop='L4') for x in (2, 3, 26)]}
""", encoding="utf-8")
        with patch.object(ground, "__file__", str(code / "board_ground.py")), \
                patch.object(ground, "_read", wraps=ground._read) as read:
            first = self.query(aedb="ignored.aedb", jobId="ignored")
            self.assertEqual((first["groundState"], first["groundTotal"]), ("loading", 1))
            result = self.wait_result()
            self.assertEqual((result["groundState"], result["groundTotal"]), ("ready", 2))
            self.assertEqual(self.query(bbox=[25, 2, 28, 4])["groundVias"], [dict(via(26), net="GND")])
            self.assertEqual(read.call_count, 1)
            self.assertEqual(self.definition.read_bytes(), b"fixture")
            self.definition.write_bytes(b"changed database")
            failed = self.wait_result()
            self.assertEqual((failed["groundState"], failed["groundTotal"]), ("partial", 1))
            self.assertIn("许可", failed["groundMessage"])
            self.assertEqual(self.query()["groundState"], "partial")
            self.assertEqual(read.call_count, 2)
            with patch.object(ground, "monotonic", return_value=time.monotonic() + 31):
                self.assertEqual(self.query()["groundState"], "loading")
                self.assertEqual(self.wait_result()["groundState"], "partial")
            self.assertEqual(read.call_count, 3)
        self.assertEqual((self.wb.file.read_bytes(), self.index.read_bytes()), before)
