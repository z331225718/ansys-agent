"""合成索引与本机临时目录。测试选端、自动回读、切换和旧记录，不启动 PyEDB。"""
import base64
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

here = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(here), *sys.path]):
    for name in ("workflow", "configs", "boards", "board_jobs", "project_paths", "dag", "sync", "scoring"):
        sys.modules.pop(name, None)
    import workflow
    import sync


def pin(refdes, number, x, y):
    return dict(refdes=refdes, pin=number, x=x, y=y, layer="TOP")


class BoardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.wb = workflow.Workbench(base / "workspace")
        self.project = dict(project="合成", projectPath=str(base / "项目目录"))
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
        # 旧版板次没有 projectPath，仍在工作台目录内。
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

    def test_reselect_target_updates_system_name_and_protects_concurrent_rename(self):
        task = self.target(name="  近端  ")
        self.assertEqual((task["name"], task["systemName"], task["nameVersion"]), ("近端", "TX_P · U1", 0))
        self.do("renameTask", nameVersion=0, name="接收通道")
        rx = dict(self.fields, p="RX_P", n="RX_N", pPin="B1", nPin="B2")
        self.reject("editTarget", **rx, nameVersion=0)
        self.reject("editTarget", **rx)
        rx.pop("name")
        changed = self.do("editTarget", **rx, nameVersion=1)["task"]
        self.assertEqual((changed["name"], changed["systemName"]), ("接收通道", "RX_P · U1"))
        reset = self.do("renameTask", nameVersion=changed["nameVersion"], name="")["task"]
        self.assertEqual(reset["name"], "RX_P · U1")

    def test_unnamed_target_follows_new_device_on_reselection(self):
        fields = self.fields.copy()
        fields.pop("name")
        self.assertEqual(self.do("boardTarget", **fields)["task"]["name"], "TX_P · U1")
        fields.update(refdes="J1", pPin="1", nPin="2", bbox=[60, 60, 80, 80])
        updated = self.do("editTarget", **fields)["task"]
        self.assertEqual((updated["name"], updated["systemName"]), ("TX_P · J1", "TX_P · J1"))

    def test_rename_during_cut_keeps_result_bound_to_original_task(self):
        task = self.target(name=" ")
        self.assertEqual(task["name"], "TX_P · U1")
        job = self.start_cut()
        self.do("renameTask", nameVersion=0, name="近端裁剪")
        local = self.complete_cut(job)
        state = self.wb.state()
        self.assert_stackup(state, local)
        self.assertEqual((state["task"]["id"], state["task"]["name"]), (task["id"], "近端裁剪"))

    def test_new_projects_require_a_name_and_independent_local_directory(self):
        for action, fields in (("boardBegin", dict(name="B", filename="sample.brd", size=4)),
                               ("new", self.fields)):
            with self.subTest(action=action):
                self.reject(action, **fields, projectPath=self.project["projectPath"])
                self.reject(action, **fields, project=self.project["project"])
            for path in ("relative", str(self.root), str(self.root / "child"), str(self.root.parent)):
                with self.subTest(action=action, path=path):
                    self.reject(action, **fields, project="合成", projectPath=path)
        task = self.do("new", **self.fields, **self.project)["task"]
        project = Path(self.project["projectPath"])
        self.assertTrue(project.is_dir())
        self.assertEqual(task["project"], self.project["project"])
        self.assertEqual(task["projectPath"], str(project))
        self.assertEqual(Path(task["directory"]), project / "tasks" / task["id"])
        self.reject("boardBegin", project="合成", projectPath=str(project.parent / "其他"),
                    name="B", filename="sample.brd", size=4)
        self.reject("new", **self.fields, project="不同项目", projectPath=str(project))

    def test_board_target_and_cut_use_the_saved_project(self):
        key = self.do("boardBegin", **self.project, name="V1", filename="test.brd", size=4)["uploadId"]
        self.do("boardChunk", uploadId=key, offset=0, data=base64.b64encode(b"test").decode())
        with patch.object(workflow.board_jobs.subprocess, "Popen"):
            board = self.do("boardFinish", uploadId=key)["board"]
        project = Path(self.project["projectPath"])
        job = project / "boards" / key / board["jobId"]
        aedb = job / "output" / "whole.aedb"
        aedb.mkdir(parents=True)
        (aedb / "edb.def").write_bytes(b"fixture")
        raw = json.dumps(self.index).encode()
        (job / "index.json").write_bytes(raw)
        (job / "result.json").write_text(json.dumps(dict(
            aedb=str(aedb), aedbSha256=hashlib.sha256(b"fixture").hexdigest(),
            sha256=hashlib.sha256(b"test").hexdigest(), indexSha256=hashlib.sha256(raw).hexdigest(),
            design=self.index["design"], bounds=self.index["bounds"], layers=self.index["layers"],
            netCount=len(self.index["nets"]), pinCount=sum(map(len, self.index["nets"].values())))))
        self.assertEqual(self.wb.state()["board"]["status"], "ready")
        task = self.target()
        self.assertEqual(task["projectPath"], str(project))
        self.assertEqual(Path(task["directory"]), project / "tasks" / task["id"])
        local = self.complete_cut(self.start_cut())
        self.assertTrue(local.is_relative_to(project / "tasks" / task["id"] / "cuts"))
        self.assert_stackup(workflow.Workbench(self.root).state(), local)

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

    def assert_stackup(self, state, local):
        task = state["task"]
        self.assertEqual((task["phase"], len(task["steps"])), (0, 1))
        self.assertEqual(state["dag"]["currentStep"], "model.stackup")
        self.assertEqual(task["model"], str(local))
        self.assertEqual(task["cut"]["aedb"], str(local))
        self.assertIs(task["cut"]["autoVerified"], True)
        self.assertNotIn("review", task["cut"])
        self.assertFalse(task.get("signed"))

    def test_readback_advances_once_without_manual_review(self):
        self.target()
        local = self.complete_cut(self.start_cut())
        before = self.wb.read()
        state = self.wb.state()
        self.assertEqual(state["revision"], before["revision"] + 1)
        self.assert_stackup(state, local)
        self.assertEqual(workflow.Workbench(self.root).state()["task"], state["task"])
        self.assertEqual(self.wb.read()["revision"], state["revision"])
        cut = state["task"]["cut"]
        self.reject("boardReview", cutReviewed=True, reviewer="工程师", detail="旧版签收请求",
                    jobId=cut["jobId"], aedbSha256=cut["aedbSha256"])
        self.reject("approve", detail="尚未生成送审模型")
        self.reject("boardCut")

    def test_width_is_part_of_target_request_readback_and_recut(self):
        for invalid in ("0", "-0.2", "NaN", "0.2 mm", "0,2", "1e6", True, None, [], "."):
            self.reject("boardTarget", **self.fields, traceWidthMm=invalid)
        task = self.target(traceWidthMm=".1250")
        self.assertEqual(task["traceWidthMm"], "0.125")
        updated = self.do("editTarget", **self.fields, traceWidthMm="0.1")["task"]
        self.assertEqual(updated["traceWidthMm"], "0.1")
        self.reject("boardCut", traceWidthMm="0.2")
        job = self.start_cut()
        self.assertEqual(json.loads((job / "request.json").read_bytes())["target"]["traceWidthMm"], "0.1")
        local = self.complete_cut(job)
        path = job / "result.json"
        result = json.loads(path.read_bytes())
        result["traceWidth"] = dict(targetMm=.1, nets={net: dict(paths=2, changed=1, originalMm=[.1, .15])
                                                         for net in ("TX_P", "TX_N")})
        path.write_text(json.dumps(result))
        state = self.wb.state()
        self.assert_stackup(state, local)
        self.assertEqual(sync.summary(state)["cut"]["traceWidth"], result["traceWidth"])
        self.reject("boardBox", bbox=task["bbox"], traceWidthMm="0.1000")
        recut = self.do("boardBox", bbox=task["bbox"], traceWidthMm="")["task"]
        self.assertEqual(recut["cutHistory"][-1]["traceWidthMm"], "0.1")
        self.assertEqual((recut["model"], recut["steps"], recut["traceWidthMm"]), ("", [], ""))
        new = self.start_cut()
        self.assertNotIn("traceWidthMm", json.loads((new / "request.json").read_bytes())["target"])
        self.assertTrue(local.is_dir())
        self.complete_cut(new)
        self.assertTrue(self.wb.state()["task"]["cut"]["autoVerified"])

    def test_width_requires_matching_two_net_evidence(self):
        self.target(traceWidthMm="0.11")
        for report in (None, dict(targetMm=.12, nets={}), dict(targetMm=.11, nets={"TX_P": {}}),
                       dict(targetMm=.11, nets={"TX_P": {}, "TX_N": {}})):
            job = self.start_cut()
            self.complete_cut(job)
            path = job / "result.json"
            path.write_text(json.dumps(dict(json.loads(path.read_bytes()), traceWidth=report)))
            task = self.wb.state()["task"]
            self.assertEqual((task["cut"]["status"], task["steps"]), ("failed", []))
            self.assertIn("线宽", task["cut"]["error"])

    def test_manual_handoff_defers_readback_until_resume(self):
        self.target()
        job = self.start_cut()
        self.do("manual")
        local = self.complete_cut(job)
        task = self.wb.state()["task"]
        self.assertEqual((task["mode"], task["steps"], task["model"]), ("manual", [], ""))
        self.assertEqual(task["cut"]["status"], "ready")
        self.assertFalse(task["cut"].get("autoVerified"))
        self.reject("boardBox", bbox=[1, 1, 7, 7])
        self.assert_stackup(self.do("resume", detail="工程师交回任务"), local)

    def test_ready_tasks_from_different_boards_advance_in_one_refresh(self):
        first = self.target()
        job = self.start_cut()
        self.do("boardOpen", boardId="rev2")
        second = self.target()
        other_job = self.start_cut()
        local = self.complete_cut(job)
        other = self.complete_cut(other_job)
        db = workflow.Workbench(self.root).refreshed()
        self.assertEqual((db["current"], db["boardId"]), (second["id"], "rev2"))
        for task, path in ((first, local), (second, other)):
            saved = db["tasks"][task["id"]]
            self.assertEqual((len(saved["steps"]), saved["model"]), (1, str(path)))
            self.assertIs(saved["cut"]["autoVerified"], True)

    def test_inconsistent_ready_cut_cannot_advance(self):
        self.target()
        job = self.start_cut()
        self.do("pause")
        self.complete_cut(job)
        pending = self.wb.refreshed()
        tid = pending["current"]
        self.assertEqual(pending["tasks"][tid]["cut"]["status"], "ready")
        for field, value in (
            ("verified", 1), ("evidence", " "), ("evidence", None), ("boardId", "rev2"),
            ("bbox", [1, 1, 9, 9]),
            ("jobId", "other"), ("aedbSha256", "0" * 64), ("aedb", ""),
            ("sourceSha256", "1" * 64), ("pPin", "A3"),
        ):
            with self.subTest(field=field):
                db = deepcopy(pending)
                task = db["tasks"][tid]
                task["mode"] = "active"
                record = task if field in ("sourceSha256", "pPin") else task["cut"]
                record[field] = value
                self.wb.write(db)
                task = self.wb.state()["task"]
                self.assertEqual((task["steps"], task["model"]), ([], ""))
                self.assertFalse(task["cut"].get("autoVerified"))
                self.reject("step", verified=True, detail="不接受补填的回读证据")

        # 即使数据库中任务与裁剪框一致，也不能忽略发起作业时的实际目标。
        task = pending["tasks"][tid]
        task["mode"] = "active"
        task["bbox"] = task["cut"]["bbox"] = [1, 1, 9, 9]
        self.wb.write(pending)
        self.assertEqual(self.wb.state()["task"]["steps"], [])

    def test_legacy_reviewed_cut_is_preserved(self):
        self.target()
        job = self.start_cut()
        self.do("pause")
        local = self.complete_cut(job)
        db = self.wb.refreshed()
        task = db["tasks"][db["current"]]
        cut = task["cut"]
        cut["review"] = dict(reviewer="测试复核人", detail="原记录", time="2026-01-01T00:00:00",
                             taskId=task["id"], boardId=task["boardId"], jobId=cut["jobId"],
                             aedbSha256=cut["aedbSha256"])
        task.update(mode="active", model=str(local), steps=["原记录"])
        self.wb.write(db)
        self.assertEqual(workflow.Workbench(self.root).refreshed(), db)
        self.reject("boardBox", bbox=[1, 1, 7, 7])

    def test_cut_recovery_revision_and_automatic_step_after_resume(self):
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
        state = self.do("resume")
        self.assert_stackup(state, local)
        self.reject("boardCut")
        self.assertEqual(len(state["task"]["cutHistory"]), 1)
        self.do("step", detail="叠层已回读")
        self.reject("boardBox", bbox=self.fields["bbox"])

    def test_review_path_and_recut_preserve_original_evidence(self):
        original = self.target()
        local = self.complete_cut(self.start_cut())
        self.assert_stackup(self.wb.state(), local)
        for _ in range(5):
            self.do("step", detail="合成校验")
        self.reject("step", model=str(local), version="V1", validated=True, detail="仅有局部 AEDB")
        self.reject("step", model="review.aedt", version="V1", validated=False, detail="未通过 Validate")
        t = self.do("step", model="review.aedt", version="V1", validated=True, detail="模拟 Validate")["task"]
        self.assertEqual((t["phase"], len(t["steps"])), (1, 7))
        self.assertFalse(t.get("signed"))
        self.assertEqual(t["model"], "review.aedt")
        self.assertEqual(t["cut"]["aedb"], str(local))
        self.assertEqual(t["sourceSha256"], original["sourceSha256"])
        approval = {key: t[key] for key in ("version", "model", "cycleId")}
        for mismatch in (dict(version="V0"), dict(model="other.aedt"), dict(cycleId=0)):
            self.reject("approve", **dict(approval, **mismatch))
        approved = self.do("approve", **approval)["task"]
        self.assertEqual((approved["phase"], approved["signed"]), (2, "V1"))
        returned = self.do("return", step=0, detail="切口需调整")["task"]
        self.assertEqual(returned["cutHistory"], [t["cut"]])
        self.assertIsNone(returned["cut"])
        self.reject("step", detail="旧结果不得复用")
        self.do("boardBox", bbox=[1, 1, 7, 7])
        second = self.complete_cut(self.start_cut())
        self.assertNotEqual(second, local)
        self.assertEqual((local / "edb.def").read_bytes(), b"local fixture")
        state = self.wb.state()
        self.assert_stackup(state, second)
        self.assertEqual((Path(state["board"]["aedb"]) / "edb.def").read_bytes(), b"fixture")

    def test_adjust_after_automatic_readback_resets_only_current_cut(self):
        self.target()
        local = self.complete_cut(self.start_cut())
        cut = self.wb.state()["task"]["cut"]
        self.reject("boardBox", bbox=self.fields["bbox"])
        edited = self.do("boardBox", bbox=[1, 1, 8, 8])["task"]
        self.assertEqual(edited["cutHistory"], [cut])
        self.assertIsNone(edited["cut"])
        self.assertFalse(edited["steps"])
        self.assertEqual(edited["model"], "")
        self.reject("step", detail="新区域仍需裁剪")
        second = self.complete_cut(self.start_cut())
        self.assertNotEqual(local, second)
        self.assert_stackup(self.wb.state(), second)

    def test_changed_or_missing_copy_rewinds_then_recut_same_box(self):
        self.target()
        for lost in (False, True):
            local = self.complete_cut(self.start_cut())
            ready = self.wb.state()
            self.assert_stackup(ready, local)
            cut = ready["task"]["cut"]
            path = local / "edb.def"
            if lost:
                path.unlink()
            else:
                path.write_bytes(b"changed fixture")
            with self.assertRaisesRegex(ValueError, "刷新"):
                self.do("step", detail="失效副本不得继续叠层")
            state = self.wb.state()
            self.assertEqual(state["dag"]["status"], "blocked")
            self.assertEqual(state["task"]["steps"], [])
            self.assertEqual(state["task"]["model"], "")
            old = state["task"]["cut"]
            self.assertEqual(old["status"], "failed")
            self.assertFalse(old["verified"])
            self.assertEqual(old["jobId"], cut["jobId"])
            self.assertEqual(old["aedbSha256"], cut["aedbSha256"])
            self.assertEqual(old["evidence"], "模拟原生回读")
            self.assertIn("重新裁剪", sync.summary(state)["next"])
            if not lost:
                self.assertIn("摘要已变化", old["error"])
        new = self.complete_cut(self.start_cut())
        self.assertNotEqual(local, new)
        state = self.wb.state()
        self.assert_stackup(state, new)
        final = state["task"]
        self.assertNotEqual(final["cut"]["jobId"], old["jobId"])
        self.assertEqual(final["bbox"], self.fields["bbox"])
        self.assertEqual(final["model"], str(new))
        self.assertEqual(len(final["cutHistory"]), 2)
        self.assertEqual(final["cutHistory"][-1], old)
        first = Path(final["cutHistory"][0]["aedb"])
        self.assertEqual((first / "edb.def").read_bytes(), b"changed fixture")

    def test_automatic_readback_rehashes_even_when_preview_cache_hits(self):
        self.target()
        job = self.start_cut()
        self.do("pause")
        path = self.complete_cut(job) / "edb.def"
        cut = self.wb.state()["task"]["cut"]
        stat = path.stat()
        with patch.object(workflow.board_jobs, "_sha", wraps=workflow.board_jobs._sha) as read:
            self.wb.state()
            self.wb.state()
            read.assert_not_called()
            path.write_bytes(b"x"*stat.st_size)
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            with patch.object(workflow.board_jobs, "_preview_digest", return_value=cut["aedbSha256"]):
                task = self.do("resume")["task"]
            read.assert_any_call(path)
        self.assertEqual(task["steps"], [])
        self.assertEqual(task["cut"]["status"], "failed")
        self.assertIn("摘要已变化", task["cut"]["error"])

    def test_upload_survives_background_cut_and_keeps_other_windows_selection(self):
        task = self.target()
        job = self.start_cut()
        origin = self.do("boardHome")
        active = dict(revision=origin["revision"])
        first, second = [self.do("boardBegin", **self.project, name=name, filename="sample.brd", size=4)["uploadId"]
                         for name in ("B", "C")]

        def chunk(key, offset, data):
            return self.do("boardChunk", uploadId=key, offset=offset,
                           data=base64.b64encode(data).decode(), **active)

        self.assertEqual(chunk(first, 0, b"ab")["offset"], 2)
        self.assertEqual(chunk(second, 0, b"x")["offset"], 1)
        local = self.complete_cut(job)
        self.assertGreater(self.wb.state()["revision"], active["revision"])
        background = self.wb.read()["tasks"][task["id"]]
        self.assertEqual((len(background["steps"]), background["model"]), (1, str(local)))
        with patch.object(workflow.board_jobs, "refresh", side_effect=AssertionError("分块不应轮询作业")):
            self.assertEqual(chunk(first, 2, b"cd")["offset"], 4)
            self.assertEqual(self.do("boardOffset", uploadId=second, **active)["offset"], 1)
        self.reject("boardChunk", uploadId=second, offset=2, data="YQ==", **active)
        self.reject("boardFinish", uploadId=second, **active)
        self.reject("boardOpen", boardId="rev1", **active)
        selected = self.do("select", id=task["id"])
        self.assert_stackup(selected, local)
        self.assertEqual(selected["task"]["cut"]["status"], "ready")
        self.assertEqual(chunk(second, 1, b"yzw")["offset"], 4)
        with patch.object(workflow.board_jobs.subprocess, "Popen") as popen:
            for key, raw in ((first, b"abcd"), (second, b"xyzw")):
                state = self.do("boardFinish", uploadId=key, **active)
                self.assertEqual(state["task"], selected["task"])
                self.assertEqual(state["board"]["id"], "rev1")
                self.assertEqual(state["boards"][-1]["id"], key)
                self.assertEqual(Path(state["boards"][-1]["source"]).read_bytes(), raw)
                self.reject("boardFinish", uploadId=key, **active)
                self.reject("boardOffset", uploadId=key, **active)
            self.assertEqual(popen.call_count, 2)

    def test_upload_only_opens_its_result_from_the_origin_page(self):
        original = self.wb.state()["revision"]
        keys = [self.do("boardBegin", **self.project, name=name, filename="sample.brd", size=1)["uploadId"]
                for name in ("B", "C")]
        for key in keys:
            self.do("boardChunk", uploadId=key, offset=0, data="YQ==")
        with patch.object(workflow.board_jobs.subprocess, "Popen"):
            first = self.do("boardFinish", uploadId=keys[0], revision=original)
            self.assertEqual(first["board"]["id"], keys[0])
            self.do("boardOpen", boardId="rev2")
            second = self.do("boardFinish", uploadId=keys[1], revision=original)
            self.assertEqual(second["board"]["id"], "rev2")
            self.assertEqual(second["boards"][-1]["id"], keys[1])
            self.assertNotIn("origin", second["boards"][-1])

    def test_old_workbench_and_board_level_handoff(self):
        info = sync.summary(self.wb.state())
        self.assertEqual(info["dag"]["currentStep"], "board.target")
        self.assertNotIn("id", info)
        self.assertIsNone(self.do("boardHome")["board"])
        legacy = self.do("new", **self.fields, **self.project, reviewed=True,
                         model="legacy.aedt", version="R1", evidence="已审模")
        db = self.wb.read()
        del db["boards"], db["boardId"]
        for key in ("projectPath", "project"):
            del db["tasks"][legacy["task"]["id"]][key]
        self.wb.write(db)
        self.wb = workflow.Workbench(self.root)
        restored = self.wb.state()["task"]
        self.assertEqual((restored["id"], restored["model"], restored["signed"]),
                         (legacy["task"]["id"], "legacy.aedt", "R1"))
        self.assertEqual(Path(restored["directory"]), self.root / "tasks" / restored["id"])
        self.assertEqual(self.wb.state()["boards"], [])
        self.assertNotIn("boardId", self.wb.state()["task"])
        self.assertEqual(self.do("boardHome")["tasks"][0]["version"], "R1")
        self.assertEqual(self.do("select", id=restored["id"])["task"], restored)


if __name__ == "__main__":
    unittest.main()
