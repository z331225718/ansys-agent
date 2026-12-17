"""工作流状态机回归测试。仅在临时目录留档，配置预检使用内存替身。"""
import base64
import hashlib
import json
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


here = Path(__file__).resolve().parents[1]
dag_spec = spec_from_file_location("via_dag", here / "dag.py")
dag = module_from_spec(dag_spec)
dag_spec.loader.exec_module(dag)
spec = spec_from_file_location("via_workflow", here / "workflow.py")
workflow = module_from_spec(spec)
with patch.dict(sys.modules, configs=Mock(), dag=dag), patch.object(sys, "path", [str(here), *sys.path]):
    spec.loader.exec_module(workflow)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.wb = workflow.Workbench(self.root / "数据")
        self.info = dict(name="测试任务", refdes="U1", interface="BGA", p="TX_P", n="TX_N",
                         route="L7", pins="A1 / A2", design="测试设计",
                         model=str(self.root / "R1.aedt"), version="R1")
        self.values = {
            "起始频率": 0, "分界频率": 28, "截止频率": 56,
            "主频段门限": -16, "主频段比较符": "≤", "高频段门限": -12, "高频段比较符": "<",
            "最大试调轮数": 5, "回退等待轮数": 2,
        }
        self.configs = Mock()
        replace = patch.object(workflow, "configs", self.configs)
        replace.start()
        self.addCleanup(replace.stop)
        self.configs.inspect_config.side_effect = lambda *_: self.config
        self.configs.freeze_config.side_effect = self.freeze_config
        self.configure()

    def configure(self, **changes):
        self.values.update(changes)
        digest = hashlib.sha256(json.dumps(self.values).encode()).hexdigest()
        self.config = dict(ready=True, hash=digest, snapshot="", values=self.values.copy())

    def freeze_config(self, *_, expected_hash):
        self.assertEqual(expected_hash, self.config["hash"])
        self.config["snapshot"] = self.config["hash"]
        return self.config

    @property
    def task(self):
        return self.wb.state()["task"]

    def act(self, action, **fields):
        db = self.wb.read()
        request = dict(action=action, id=db["current"], revision=db["revision"])
        return self.wb.act({**request, **fields})["task"]

    def reject(self, action, **fields):
        before = self.wb.read()
        with self.assertRaises(ValueError):
            self.act(action, **fields)
        self.assertEqual(self.wb.read(), before, "被拒绝的操作不应修改任务或修订号")

    def reviewed(self):
        return self.act("new", **self.info, reviewed=True, evidence="工程师签收")

    def freeze(self):
        return self.act("freeze", hash=self.config["hash"])

    def result(self, version, **changes):
        return dict(dict(version=version, verified=True, main=-15, mainFreq=20, high=-11,
                         highFreq=40, result="已核实两段与时域结果", direction="复核回流",
                         evidence="测试结果报告"), **changes)

    def baseline(self):
        self.reviewed()
        self.freeze()
        return self.act("record", **self.result("R1"))

    def test_collected_trial_uses_original_snapshot_after_config_change(self):
        old = self.baseline()
        self.trial()
        self.configure(主频段门限=-22)
        self.assertTrue(self.task["stale"])
        t = self.act("record", **self.result("R2", main=-18))
        self.assertEqual(t["rounds"][-1]["snapshot"], old["frozen"])
        self.assertTrue(t["rounds"][-1]["mainOK"])
        self.reject("step", detail="配置变化后不得直接开始下一轮")
        self.assertEqual(self.freeze()["phase"], 4)

    def trial(self, count=4, version="R2"):
        for i in range(count):
            if i == 3:
                self.submit(version)
            self.act("step", detail=f"依据 {i + 1}")

    def submit(self, version):
        return self.act("submit", jobId="job-" + version, version=version, detail="核对外部提交编号")

    def candidate(self, version, **changes):
        self.trial(version=version)
        return self.act("record", **self.result(version, **changes))

    def local_task(self):
        model = Path(self.info["model"])
        edb = model.with_suffix(".aedb") / "edb.def"
        edb.parent.mkdir()
        model.write_bytes(b"fixture project")
        edb.write_bytes(b"fixture database")
        hashes = {file.relative_to(self.root).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
                  for file in (model, edb)}
        context = self.root / "context.json"
        context.write_text(json.dumps(dict(self.info, verified=True, sha256=hashes,
                                           layers=[{"name": "L2"}], checks=[{"label": "已核实"}])))
        self.wb = workflow.Workbench(self.root / "本地数据", context)
        return model, edb

    def test_unsigned_context_never_grants_access_after_manual_review(self):
        context = self.root / "unverified.json"
        context.write_text(json.dumps(dict(self.info, verified=False, sha256={"R1.aedt": "ignored"})))
        self.wb = workflow.Workbench(self.root / "草稿", context)
        self.assertFalse(self.task["projectConfigAllowed"])
        for i in range(6):
            self.act("step", detail=f"回读记录 {i}")
        self.act("step", validated=True, detail="已核实校验结果", model=self.info["model"], version="R2")
        signed = self.act("approve", detail="工程师人工签收")
        self.assertFalse(signed["projectConfigAllowed"])
        self.assertEqual(self.freeze()["phase"], 3)

    def test_new_task_revision_and_selection(self):
        self.reject("new", **dict(self.info, n=self.info["p"]))
        first = self.act("new", **self.info, verified=True, sha256={"ignored": "hash"})
        self.assertEqual(first["phase"], 0)
        self.assertNotIn("sha256", first)
        for invalid in (0, True, 1.0, "1", None):
            with self.subTest(revision=invalid):
                self.reject("note", detail="过期操作", revision=invalid)
        second = self.reviewed()
        self.assertNotEqual(first["id"], second["id"])
        self.reject("note", id=first["id"], detail="非当前任务")
        self.reject("select", id="unknown")
        self.assertEqual(self.act("select", id=first["id"]), first)
        self.assertEqual(workflow.Workbench(self.wb.root).state(), self.wb.state())

    def test_seven_steps_validation_return_and_approval(self):
        self.act("new", **self.info)
        self.reject("approve", detail="不可跳步")
        self.reject("step", detail=" ")
        for i in range(6):
            self.assertEqual(self.act("step", detail=f"步骤 {i}")["phase"], 0)
        submission = dict(detail="校验通过", validated=True, model=self.info["model"], version="R1")
        self.reject("step", **dict(submission, validated=False))
        self.reject("step", **dict(submission, model=""))
        task = self.act("step", **submission)
        self.assertEqual((task["phase"], len(task["steps"])), (1, 7))
        self.reject("approve", detail="")
        for bad in (-1, 7, True):
            self.reject("return", step=bad, detail="返工")
        task = self.act("return", step=5, detail="端口需调整")
        self.assertEqual(task["steps"], [f"步骤 {i}" for i in range(5)])
        self.act("step", detail="已修订走线端口")
        self.reject("step", **submission)
        submission.update(version="R2", model=str(self.root / "R2.aedt"))
        self.act("step", **submission)
        signed = self.act("approve", detail="同意签收")
        self.assertEqual((signed["phase"], signed["signed"]), (2, "R2"))
        self.act("return", step=6, detail="更换求解设置")
        self.reject("step", **submission)
        self.act("step", **dict(submission, version="R3", model=str(self.root / "R3.aedt")))
        self.assertEqual(self.act("approve", detail="重新签收")["signed"], "R3")

    def test_review_import_and_manual_handoff(self):
        self.reject("new", **self.info, reviewed=True, evidence=" ")
        self.reject("new", **dict(self.info, version=""), reviewed=True, evidence="已审模")
        self.reviewed()
        self.assertEqual(self.act("pause")["mode"], "paused")
        self.reject("freeze", hash=self.config["hash"])
        self.reject("manual")
        self.act("note", detail="暂停期间补记")
        self.act("resume")
        self.assertEqual(self.act("manual", detail="人工检查")["mode"], "manual")
        self.reject("resume", detail=" ")
        self.reject("direction", detail="等待接手结束")
        task = self.act("resume", detail="已复核工程")
        self.assertEqual(task["mode"], "active")
        self.assertEqual(task["history"][-1]["detail"], "已复核工程")
        self.reject("resume")

    def test_local_context_checks_both_files_before_freeze_and_record(self):
        model, edb = self.local_task()
        self.assertEqual(self.task["signed"], "R1")
        project = model.read_bytes()
        model.write_bytes(b"changed")
        self.reject("freeze", hash=self.config["hash"])
        self.configs.freeze_config.assert_not_called()
        model.write_bytes(project)
        self.freeze()
        edb.write_bytes(b"changed")
        self.reject("record", **self.result("R1"))

    def test_config_precheck_and_upload(self):
        self.reviewed()
        self.config["ready"] = False
        self.reject("freeze", hash=self.config["hash"])
        self.configs.import_config.return_value = self.config
        raw = '<viaOptimization version="1"><!-- 待补充 --><budget maxTrials="5"/></viaOptimization>'.encode("utf-8")
        data = base64.b64encode(raw).decode("ascii")
        task = self.act("upload", filename="config.xml", data=data)
        self.configs.import_config.assert_called_once_with(Path(task["directory"]), "config.xml", raw, model=None)
        self.assertFalse(task["frozen"])
        self.configure()
        self.reject("freeze", hash="expired")
        self.configs.freeze_config.assert_not_called()
        task = self.freeze()
        self.assertEqual((task["phase"], task["frozen"]), (3, self.config["hash"]))
        self.reject("step", detail="缺少基线")

    def test_baseline_metric_bounds_and_comparators(self):
        self.reviewed()
        self.freeze()
        for overrides in (dict(mainFreq=-1), dict(mainFreq=29), dict(highFreq=27), dict(highFreq=57),
                          dict(main=float("nan")), dict(high=True), dict(mainFreq=float("inf")),
                          dict(verified=False), dict(dip=True), dict(evidence="")):
            with self.subTest(overrides=overrides):
                self.reject("record", **self.result("R1", **overrides))
        t = self.act("record", **self.result("R1", main=-16, mainFreq=28, high=-12, highFreq=56))
        r = t["best"]
        self.assertEqual((t["phase"], t["used"], r["number"], r["snapshot"]), (4, 0, 0, t["frozen"]))
        self.assertTrue(r["mainOK"])
        self.assertFalse(r["highOK"])

    def test_round_order_version_and_best(self):
        self.baseline()
        self.trial(3)
        self.reject("record", **self.result("R2"))
        self.reject("step", detail="未登记不能取数")
        self.submit("R2")
        self.act("step", detail="求解证据")
        self.reject("step", detail="超出本轮")
        self.reject("record", **self.result("R1"))
        task = self.act("record", **self.result("R2", main=-16, high=-9))
        self.assertEqual(task["best"]["version"], "R2")
        self.assertEqual(task["best"]["change"], "依据 3")
        self.assertEqual(task["best"]["steps"][-1], "求解证据")
        self.assertEqual(self.candidate("R3", main=-15, high=-20)["best"]["version"], "R2")
        self.assertEqual(self.candidate("R4", main=-17, high=-13, dip=True)["best"]["version"], "R2")
        self.assertEqual(self.candidate("R5", main=-17, high=-13)["best"]["version"], "R5")
        task = self.candidate("R6", main=-17, high=-13, bandBetter=True)
        self.assertEqual(task["best"]["version"], "R6")
        self.assertEqual([r["number"] for r in task["rounds"]], list(range(6)))

    def test_budget_only_changes_preserve_best_and_policy_change_requires_new_baseline(self):
        self.baseline()
        task = self.candidate("R2", main=-14, flatter=True)
        self.assertEqual(task["observation"], 2)
        self.configure(最大试调轮数=3, 回退等待轮数=1)
        self.assertTrue(self.task["stale"])
        self.reject("step", detail="配置变动未确认")
        budget = self.freeze()
        self.assertEqual((budget["phase"], budget["best"], budget["observation"]), (4, task["best"], 1))
        self.configure(主频段门限=-18)
        changed = self.freeze()
        self.assertEqual(changed["phase"], 4)
        self.assertEqual(changed["best"]["version"], "R1")
        self.assertTrue(changed["regrades"])
        self.configure(分界频率=29)
        changed = self.freeze()
        self.assertEqual((changed["phase"], changed["best"], changed["observation"]), (3, None, None))
        self.assertEqual(changed["rounds"], task["rounds"])
        self.assertEqual(changed["used"], 1)
        baseline = self.act("record", **self.result("R1"))
        self.assertEqual(baseline["best"]["number"], 0)
        self.assertNotEqual(baseline["best"]["snapshot"], task["best"]["snapshot"])

    def test_abort_does_not_refund_solve_or_charge_preview(self):
        self.baseline()
        self.trial(2)
        self.reject("freeze", hash=self.config["hash"])
        self.reject("upload", filename="config.xml", data="YWJj")
        self.configs.import_config.assert_not_called()
        self.reject("finish", detail="尚未收尾")
        self.assertEqual(self.act("abort", detail="放弃方案")["used"], 0)
        self.trial()
        self.configure(最大试调轮数=3)
        # 已取数时允许沿用原快照收尾，也允许中断；不能直接从未确认的预算开启下一轮。
        self.assertTrue(self.task["stale"])
        self.reject("step", detail="跳过本轮对比")
        t = self.act("abort", detail="配置变动")
        self.assertEqual((t["used"], t["trial"]), (1, []))
        self.assertEqual(len(t["rounds"]), 1)
        self.freeze()
        t = self.candidate("R3", main=-17)
        self.assertEqual(t["best"]["number"], 2)

    def test_only_one_region_and_real_evidence(self):
        for change in ({"refdes":"U1, U2"}, {"refdes":"U1/U2"}, {"p":"P，P2"}, {"n":"待确认"}):
            self.reject("new", **dict(self.info, **change))
        self.reject("new", **self.info, reviewed=True, evidence="待核实")
        self.act("new", **self.info)
        for value in ("待确认", "待 确认...", "TBD", "?", "未完成", "N/A"):
            self.reject("step", detail=value)
        with self.assertRaises(ValueError):
            workflow.create(dict(self.info, verified=True), context=True)
        with self.assertRaises(ValueError):
            workflow.create(dict(self.info, verified=True, sha256={"file":"123"}), context=True)

    def test_charge_at_submission_and_finish_after_xml_change(self):
        self.configure(最大试调轮数=1)
        self.baseline()
        self.trial(3)
        self.reject("submit", version="R2", jobId="job", detail="待确认")
        submitted = self.submit("R2")
        self.assertEqual(submitted["used"], 1)
        self.assertEqual(submitted["submission"]["baseVersion"], "R1")
        self.reject("return", step=0, detail="不能丢失在途状态")
        self.reject("submit", jobId="job-R2", version="R2", detail="重复")
        self.configure(主频段门限=-21)
        self.assertEqual(self.wb.state()["dag"]["currentStep"], "trial.measure")
        after = self.act("step", detail="已补导出")
        self.assertEqual(after["used"], 1)
        self.reject("record", **self.result("R3", main=-19))
        done = self.act("record", **self.result("R2", main=-19))
        self.assertTrue(done["rounds"][-1]["mainOK"])
        self.assertEqual(done["attempts"][-1]["status"], "recorded")
        self.assertIsNone(done["submission"])
        self.assertEqual(done["used"], 1)
        self.assertEqual(self.wb.state()["dag"]["current"], "config")
        newer = self.freeze()
        self.assertTrue(newer["rounds"][-1]["mainOK"])
        self.assertFalse(newer["best"]["mainOK"])
        self.assertEqual(newer["used"], 1)
        self.reject("step", detail="不能多派一轮")

    def test_failed_job_keeps_budget_and_job_id(self):
        self.baseline()
        self.trial(3)
        self.submit("R2")
        self.act("pause")
        self.reject("step", detail="暂停")
        self.act("resume")
        stopped = self.act("abort",detail="外部求解确认失败")
        self.assertEqual(stopped["used"], 1)
        self.assertEqual(stopped["attempts"][0]["status"], "aborted")
        self.assertEqual(self.wb.state()["dag"]["round"], 2)
        self.trial(3)
        self.reject("submit", jobId="job-R2", version="R3", detail="旧作业")
        self.assertEqual(self.submit("R3")["used"], 2)

    def test_wait_limit_budget_and_archive(self):
        self.configure(最大试调轮数=4)
        self.baseline()
        for version, wait in (("R2", 2), ("R3", 1), ("R4", None), ("R5", None)):
            with self.subTest(version=version):
                task = self.candidate(version, main=-14, flatter=True)
                self.assertEqual(task["best"]["version"], "R1")
                self.assertEqual(task["observation"], wait)
                if wait is None:
                    self.assertIn("回到 R1", task["rounds"][-1]["decision"])
        self.reject("step", detail="超预算")
        self.reject("finish", detail="")
        done = self.act("finish", detail="预算用完，保留基线")
        self.assertEqual(done["phase"], 5)
        self.assertEqual(done["used"], 4)
        self.assertEqual(len(done["rounds"]), 5)
        self.reject("return", step=0, detail="已归档")
        self.reject("note", detail="已归档")
        self.assertEqual(workflow.Workbench(self.wb.root).state()["task"], done)

    def test_return_clears_old_geometry_and_comparison_but_retains_history(self):
        self.local_task()
        self.freeze()
        self.act("record", **self.result("R1"))
        self.trial(2)
        t = self.act("return", step=2, detail="重做背钻")
        self.assertEqual((t["phase"], len(t["steps"]), t["signed"], t["frozen"]), (0, 2, "", ""))
        self.assertFalse(any(t.get(key) for key in ("local", "sha256", "best", "layers", "checks", "trial")))
        self.assertEqual(len(t["rounds"]), 1)
        self.assertIn("依据 2", t["history"][-1]["detail"])


if __name__ == "__main__":
    unittest.main()
