"""合成索引与本机临时目录。测试选端、回读签收、切换和旧记录，不启动 PyEDB。"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

here = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(here), *sys.path]):
    for name in ("workflow", "configs", "boards", "board_jobs", "dag", "sync", "scoring"):
        sys.modules.pop(name, None)
    import workflow
    import sync


def pin(refdes, number, x, y):
    return dict(refdes=refdes, pin=number, x=x, y=y, layer="TOP")


class BoardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.wb = workflow.Workbench(Path(tmp.name))
        self.root = self.wb.root
        self.index = dict(
            bounds=[0, 0, 100, 100], layers=["TOP", "BOTTOM"], unit="mm", design="合成版图",
            nets={
                "TX_P": [pin("U1", "A1", 4, 4), pin("U1", "A3", 4, 8), pin("J1", "1", 72, 65)],
                "TX_N": [pin("U1", "A2", 4, 5), pin("J1", "2", 72, 66)],
                "RX_P": [pin("U1", "B1", 5, 6)], "RX_N": [pin("U1", "B2", 6, 6)],
                "N1234": [pin("U1", "C", 1, 1)], "N4321": [pin("U2", "D", 3, 3)],
                **{f"NET{i:03}": [] for i in range(100)}
            },
            paths={"TX_P": [dict(layer="TOP", points=[[4, 4], [5, 5]])], "RX_N": []},
            vias={"TX_N": [dict(x=5, y=4, start="TOP", stop="BOTTOM")]},
            previewTruncated=["RX_N", "TX_P"])
        db = self.wb.read()
        for key in ("rev1", "rev2"):
            out = self.root / "boards" / key / "job"
            aedb = out / "output" / "whole.aedb"
            aedb.mkdir(parents=True)
            raw = json.dumps(self.index).encode()
            (out / "index.json").write_bytes(raw)
            (aedb / "edb.def").write_bytes(b"fixture")
            db["boards"][key] = dict(
                id=key, name=key, project="测试项目", filename="source.brd", size=4,
                jobId="job", sha256=hashlib.sha256(key.encode()).hexdigest(),
                indexSha256=hashlib.sha256(raw).hexdigest(), aedb=str(aedb),
                aedbSha256=hashlib.sha256(b"fixture").hexdigest(), design=self.index["design"],
                status="ready", bounds=self.index["bounds"], layers=self.index["layers"])
        self.wb.write(db)
        self.do("boardOpen", boardId="rev1")
        self.fields = dict(name="近端", p="TX_P", n="TX_N", refdes="U1", interface="BGA",
                           pPin="A1", nPin="A2", bbox=[2, 2, 10, 10])

    def do(self, action, **params):
        db = self.wb.read()
        return self.wb.act(dict(dict(action=action, revision=db["revision"], id=db["current"],
                                     boardId=db["boardId"]), **params))

    def target(self, **params):
        return self.do("boardTarget", **dict(self.fields, **params))["task"]

    def reject(self, action, **params):
        old = self.wb.read()
        with self.assertRaises(ValueError):
            self.do(action, **params)
        self.assertEqual(self.wb.read(), old)

    def test_queries_are_read_only_scoped_and_compact(self):
        before = self.wb.read()
        response = self.do("boardSearch", q="tX_")
        self.assertEqual(response, dict(revision=before["revision"], nets=["TX_N", "TX_P"], total=2))
        self.assertEqual(len(self.do("boardSearch", q="net")["nets"]), 80)
        pins = self.do("boardPins", p="TX_P", n="TX_N")
        self.assertEqual(pins["pPins"], self.index["nets"]["TX_P"])
        self.assertEqual(pins["paths"]["TX_P"], self.index["paths"]["TX_P"])
        self.assertNotIn("RX_N", pins["paths"])
        self.assertEqual(pins["previewTruncated"], ["TX_P"])
        self.assertEqual(self.wb.read(), before)
        self.assertNotIn("NET099", json.dumps(self.wb.state()))
        self.reject("boardSearch", boardId="rev2", q="tx")
        self.reject("boardPins", p="N1234", n="N4321")
        (self.root / "boards/rev1/job/index.json").write_bytes(b"{}")
        self.reject("boardTarget", **self.fields)

    def test_invalid_region_and_ambiguous_selection_fail_closed(self):
        for fields in (
            dict(boardId="rev2"), dict(p="INVALID"), dict(p="TX_N", n="TX_P"), dict(p="TX_N"),
            dict(n="RX_N", nPin="B2"), dict(pPin=None), dict(pPin="1"), dict(nPin="A1"),
            dict(refdes="J1"), dict(interface="Bump/BGA"), dict(interface="待确认"),
            dict(bbox=[True, 0, 10, 10]), dict(bbox=[0, 0, float("inf"), 10]),
            dict(bbox=[-1, 0, 10, 10]), dict(bbox=[2, 2, 5, 4]), dict(bbox=[2, 2, 90, 90]),
            dict(bbox=[2, 2, 5, 5]),
        ):
            with self.subTest(fields=fields):
                self.reject("boardTarget", **dict(self.fields, **fields))

    def test_two_ends_other_pair_and_board_revision_remain_independent(self):
        near = self.target(reviewed=True, model="whole.aedb", version="v", cut=dict(status="ready"))
        self.assertEqual((near["phase"], near["model"], near["cut"]), (0, "", None))
        self.assertEqual(near["anchorPins"][0], self.index["nets"]["TX_P"][0])
        self.assertEqual(near["pins"], "A1 / A2")
        self.reject("note", boardId="rev2", detail="错误板次")
        far = self.target(name="远端", refdes="J1", pPin="1", nPin="2", bbox=[60, 60, 80, 80])
        rx = self.target(name="换网", p="RX_P", n="RX_N", pPin="B1", nPin="B2")
        self.assertEqual(len({x["directory"] for x in (near, far, rx)}), 3)
        self.reject("boardBox", id=near["id"], bbox=[0, 0, 10, 10])
        self.do("boardBox", bbox=[1, 1, 7, 7])
        self.do("boardOpen", boardId="rev2")
        self.reject("step", id=rx["id"], detail="切换后拒绝旧任务")
        newer = self.target()
        self.assertNotEqual(newer["sourceSha256"], near["sourceSha256"])
        self.wb = workflow.Workbench(self.root)
        self.assertEqual(self.do("select", id=far["id"])["task"], far)
        self.assertEqual(self.do("select", id=near["id"])["task"], near)
        state = self.do("select", id=rx["id"])
        self.assertEqual(state["task"]["bbox"], [1, 1, 7, 7])
        self.assertEqual(state["board"]["id"], near["boardId"])
        self.assertEqual(len(state["tasks"]), 4)
        info = sync.summary(state)
        self.assertIn("裁剪", info["next"])
        self.assertEqual(info["board"]["sha256"], near["sourceSha256"])
        self.assertNotIn("otherPins", info)

    def start_cut(self):
        with patch.object(workflow.board_jobs.subprocess, "Popen") as popen:
            t = self.do("boardCut")["task"]
        popen.assert_called_once()
        self.assertEqual(t["cut"]["status"], "running")
        return Path(t["directory"]) / "cuts" / t["cut"]["jobId"]

    def complete_cut(self, job):
        local = job / "output" / "local.aedb"
        local.mkdir(parents=True)
        (local / "edb.def").write_bytes(b"local fixture")
        (job / "result.json").write_text(json.dumps(dict(
            aedb=str(local), aedbSha256=hashlib.sha256(b"local fixture").hexdigest(),
            verified=True, evidence="模拟原生回读")))
        return local

    def test_cut_recovery_revision_and_no_automatic_step(self):
        self.target()
        self.reject("step", detail="无回读证据", verified=True)
        self.do("pause")
        self.reject("boardBox", bbox=self.fields["bbox"])
        self.reject("boardCut")
        self.do("resume")
        job = self.start_cut()
        self.reject("boardBox", bbox=self.fields["bbox"])
        self.reject("boardCut")
        self.reject("finish", detail="不丢失进行中的结果")
        (job / "result.json").write_text(json.dumps(dict(error="模拟裁剪失败")))
        stale = self.wb.read()["revision"]
        with self.assertRaisesRegex(ValueError, "刷新"):
            self.do("step", detail="基于老状态")
        state = self.wb.state()
        self.assertEqual((state["revision"], state["dag"]["status"]), (stale + 1, "blocked"))
        self.assertIn("重试", sync.summary(state)["next"])
        self.reject("step", detail="失败后不能跳过")
        self.do("boardBox", bbox=[1, 1, 9, 9])
        job = self.start_cut()
        self.do("pause")
        local = self.complete_cut(job)
        paused = self.wb.state()
        self.assertEqual(paused["task"]["steps"], [])
        self.assertEqual(paused["task"]["cut"]["status"], "ready")
        self.assertEqual(paused["dag"]["status"], "paused")
        self.reject("step", detail="暂停中")
        self.do("resume")
        self.reject("boardCut")
        state = self.do("step", detail="已核实切边和回流")
        self.assertEqual(state["task"]["model"], str(local))
        self.assertEqual(state["dag"]["currentStep"], "model.stackup")
        self.assertEqual(len(state["task"]["cutHistory"]), 1)
        self.reject("boardBox", bbox=self.fields["bbox"])

    def test_review_path_and_recut_preserve_original_evidence(self):
        original = self.target()
        local = self.complete_cut(self.start_cut())
        self.wb.state()
        for _ in range(6):
            self.do("step", detail="合成校验")
        t = self.do("step", model="review.aedt", version="V1", validated=True, detail="模拟 Validate")["task"]
        self.assertEqual(t["model"], "review.aedt")
        self.assertEqual(t["cut"]["aedb"], str(local))
        self.assertEqual(t["sourceSha256"], original["sourceSha256"])
        returned = self.do("return", step=0, detail="切口需调整")["task"]
        self.assertEqual(returned["cutHistory"], [t["cut"]])
        self.assertIsNone(returned["cut"])
        self.reject("step", detail="旧结果不得复用")
        self.do("boardBox", bbox=[1, 1, 7, 7])
        second = self.complete_cut(self.start_cut())
        self.assertNotEqual(second, local)
        self.assertEqual((local / "edb.def").read_bytes(), b"local fixture")
        state = self.wb.state()
        self.assertEqual(state["task"]["cut"]["aedb"], str(second))
        self.assertEqual((Path(state["board"]["aedb"]) / "edb.def").read_bytes(), b"fixture")

    def test_adjust_after_readback_without_accepting_the_cut(self):
        self.target()
        local = self.complete_cut(self.start_cut())
        cut = self.wb.state()["task"]["cut"]
        self.reject("boardBox", bbox=self.fields["bbox"])
        (local / "edb.def").write_bytes(b"changed fixture")
        self.reject("step", detail="不能签收已变化的副本")
        edited = self.do("boardBox", bbox=[1, 1, 8, 8])["task"]
        self.assertEqual(edited["cutHistory"], [cut])
        self.assertIsNone(edited["cut"])
        self.assertFalse(edited["steps"])
        self.reject("step", detail="新区域仍需裁剪")
        self.assertNotEqual(local, self.complete_cut(self.start_cut()))

    def test_old_workbench_and_board_level_handoff(self):
        info = sync.summary(self.wb.state())
        self.assertEqual(info["dag"]["currentStep"], "board.target")
        self.assertNotIn("id", info)
        self.assertIsNone(self.do("boardHome")["board"])
        legacy = self.do("new", **self.fields, reviewed=True, model="legacy.aedt", version="R1", evidence="已审模")
        db = self.wb.read()
        del db["boards"], db["boardId"]
        self.wb.write(db)
        self.wb = workflow.Workbench(self.root)
        self.assertEqual(self.wb.state()["task"], legacy["task"])
        self.assertEqual(self.wb.state()["boards"], [])
        self.assertNotIn("boardId", self.wb.state()["task"])
        self.assertEqual(self.do("boardHome")["tasks"][0]["version"], "R1")
        self.assertEqual(self.do("select", id=legacy["task"]["id"])["task"], legacy["task"])


if __name__ == "__main__":
    unittest.main()
