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
with patch.dict(sys.modules, configs=Mock(), dag=dag), patch.object(sys, "path", [str(here), str(here / "tests"), *sys.path]):
    import plot_fixture
    from test_ground_patch import change as patch_change
    spec.loader.exec_module(workflow)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.wb = workflow.Workbench(self.root / "数据")
        self.info = dict(project="测试", projectPath=str(self.root / "项目 A"),
                         name="测试任务", refdes="U1", interface="BGA", p="TX_P", n="TX_N",
                         route="L7", pins="A1 / A2", design="测试设计",
                         model=str(self.root / "R1.aedt"), version="R1")
        self.values = {
            "起始频率": 0, "分界频率": 28, "截止频率": 56,
            "主频段门限": -16, "主频段比较符": "≤", "高频段门限": -12, "高频段比较符": "<",
            "最大试调轮数": 5, "回退等待轮数": 2,
            "调整 Anti-pad": "是", "Anti-pad 最大半径": "自动",
            "开窗形状": "跑道形", "最小铜间距": 4, "调整 NFP": "否",
            "目标差分阻抗": 90, "TDR 允许偏差": .05,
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

    def test_record_replace_retries_only_transient_windows_denials_and_is_bounded(self):
        temp = Mock()
        denied = PermissionError("busy")
        denied.winerror = 5
        with patch.object(workflow.time, "sleep") as sleep:
            temp.replace.side_effect = [denied, denied, None]
            workflow.replace_record(temp, self.wb.file)
            self.assertEqual(temp.replace.call_count, 3)
            self.assertEqual(sleep.call_count, 2)
            temp.reset_mock()
            temp.replace.side_effect = denied
            with self.assertRaises(PermissionError):
                workflow.replace_record(temp, self.wb.file)
            self.assertEqual(temp.replace.call_count, 5)
            temp.reset_mock()
            temp.replace.side_effect = PermissionError("unrelated")
            with self.assertRaises(PermissionError):
                workflow.replace_record(temp, self.wb.file)
            temp.replace.assert_called_once_with(self.wb.file)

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

    def test_named_task_directory_and_older_id_directory_are_stable(self):
        fields = self.info.copy()
        fields.pop("name")
        self.reject("new", **fields)
        self.reject("new", **fields, reviewed=True)
        old = self.act("new", **fields, name="  近端 L7  ")
        self.assertEqual(old["name"], "近端 L7")
        directory = Path(fields["projectPath"]) / "tasks" / "近端 L7"
        self.assertTrue((directory / "modeling").is_dir())
        self.assertEqual(self.wb.locations(old)[0], directory)
        self.reject("renameTask", name="另一个名字",nameVersion=0)
        self.reject("new", **fields, name="近端 l7")
        db = self.wb.read()
        legacy = db["tasks"][old["id"]]
        legacy.pop("taskFolder")
        legacy.pop("name")
        legacy.pop("nameVersion")
        legacy.pop("systemName")
        legacy.pop("directoryIdentity")
        prev = directory.parent / old["id"]
        prev.mkdir()
        self.wb.file.write_text(json.dumps(db), encoding="utf-8")
        state = workflow.Workbench(self.wb.root).state()
        self.assertEqual(Path(state["task"]["directory"]),prev)
        for rows in ([state["task"]],state["tasks"],state["cases"]):
            self.assertEqual(rows[0]["name"], "TX_P · U1")
        self.reject("renameTask", name="遗留任务改名", nameVersion=0)

    def test_directory_name_validation_and_no_adoption(self):
        for name in (None, True, "", "  ", "\t", "分\n行", "控制\x00字符", "多"*256,
                     "a/b", "a\\b", "/绝对路径", "..", ".", "C:unsafe", "NUL.txt", "com1", "x.", "a*b",
                     "x|y", "a?b", 'a"b', ".remove-1", "..\\other", "x.aedb"):
            with self.subTest(name=repr(name)[:15]):
                self.reject("new", **dict(self.info, name=name))
        folder = Path(self.info["projectPath"]) / "tasks" / "已占用"
        folder.mkdir(parents=True)
        (folder / "existing.txt").write_text("keep")
        self.reject("new", **dict(self.info, name=folder.name))
        self.assertEqual([p.name for p in folder.iterdir()], ["existing.txt"])
        self.assertEqual((folder / "existing.txt").read_text(), "keep")
        self.act("new", **self.info)
        self.reject("new", **self.info)
        other = dict(self.info, project="其他项目", projectPath=str(self.root / "项目 B"))
        t = self.act("new", **other)
        self.assertEqual(self.wb.locations(t)[0], Path(other["projectPath"]) / "tasks" / self.info["name"])

    def test_cannot_rename_archived_and_claimed_tasks(self):
        self.act("new", **dict(self.info, name="历史对照"))
        archived = self.act("finish", detail="归档测试")["id"]
        active = self.reviewed()["id"]
        self.freeze()
        self.submit("R1")
        self.act("caseClaim", caseId=active, revision=self.wb.read()["caseVersions"][active],
                 owner="子会话", claimKey="a" * 64)
        for ident in (archived,active):
            self.reject("renameTask",id=ident,nameVersion=0,name="改名")

    def approve(self, **changes):
        task = self.task
        binding = {key: task[key] for key in ("version", "model", "cycleId")}
        return self.act("approve", **dict(binding, **changes))

    def reviewed(self):
        return self.act("new", **self.info, reviewed=True, evidence="工程师签收")

    def freeze(self):
        return self.act("freeze", hash=self.config["hash"])

    def result(self, version, **changes):
        return dict(dict(version=version, verified=True, main=-15, mainFreq=20, high=-11,
                         highFreq=40, result="已核实两段与时域结果", direction="复核回流",
                         tdrWindow="10–80 ps", tdrOffset=-1, tdrRipple=10-len(self.task["rounds"]),
                         evidence="测试结果报告", plotInputs=plot_fixture.inputs()), **changes)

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

    def readback(self, **changes):
        return dict(dict(kind="antiPad", layer="L2", beforeMil=8, afterMil=9, limitMil=10,
                         gapMil=4, netChanged=True, validated=True,
                         readback="重开 L2 半径 9 mil，实铜差集非空，Validate 通过"), **changes)

    def trial(self, count=4, version="R2"):
        for i in range(count):
            if i == 3:
                self.submit(version)
            self.act("step", detail=f"依据 {i + 1}", **(self.readback() if i == 2 else {}))

    def prepare(self, version):
        return self.act("prepare", version=version, detail="核对授权和拟派发工况")["intent"]

    def submit(self, version):
        intent = self.task["intent"] or self.prepare(version)
        return self.act("submit", intentId=intent["intentId"], jobId="job-" + version,
                        version=version, detail="核对外部提交编号")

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
        signed = self.approve()
        self.assertFalse(signed["projectConfigAllowed"])
        self.assertEqual(self.freeze()["phase"], 3)

    def test_new_task_revision_and_selection(self):
        self.reject("new", **dict(self.info, n=self.info["p"]))
        first = self.act("new", **dict(self.info, name="新建工程"), verified=True, sha256={"ignored": "hash"})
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
        self.reject("step", **dict(submission, model="cut.aedb"))
        task = self.act("step", **submission)
        self.assertEqual((task["phase"], len(task["steps"])), (1, 7))
        self.reject("approve", detail="")
        for wrong in [dict(model="wrong.aedt"), dict(version="V0"), dict(cycleId=True), dict(cycleId=2)]:
            with self.assertRaises(ValueError):
                self.approve(**wrong)
        for bad in (-1, 7, True):
            self.reject("return", step=bad, detail="返工")
        task = self.act("return", step=5, detail="端口需调整")
        self.assertEqual(task["steps"], [f"步骤 {i}" for i in range(5)])
        self.act("step", detail="已修订走线端口")
        self.reject("step", **submission)
        submission.update(version="R2", model=str(self.root / "R2.aedt"))
        self.act("step", **submission)
        signed = self.approve()
        self.assertEqual((signed["phase"], signed["signed"]), (2, "R2"))
        self.act("return", step=6, detail="更换求解设置")
        self.reject("step", **submission)
        self.act("step", **dict(submission, version="R3", model=str(self.root / "R3.aedt")))
        self.assertEqual(self.approve()["signed"], "R3")

    def test_review_import_and_manual_handoff(self):
        self.reject("new", **dict(self.info, projectPath=""), reviewed=True)
        task = self.act("new", **dict(self.info, name="初次签收"), reviewed=True)
        self.assertEqual(task["signed"], "R1")
        self.assertTrue((Path(task["directory"]) / "modeling").is_dir())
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

    def test_manual_record_requires_two_curves_and_reopens_without_raw_uploads(self):
        self.reviewed()
        self.freeze()
        data = self.result("R1")
        files = data.pop("plotInputs")
        self.reject("record", **data)
        for field in ("s4p", "tdr", "ports"):
            with self.subTest(missing=field):
                self.reject("record", **data, plotInputs={k: v for k, v in files.items() if k != field})
        self.reject("record", **data, plotInputs={**files, "ports": [1, 1, 3, 4]})
        task = self.act("record", **data, plotInputs=files)
        state = workflow.Workbench(self.wb.root).state(task["id"])
        plots = state["roundPlots"][task["rounds"][0]["plotKey"]]
        self.assertTrue(plots["frequency"] and plots["tdr"])
        self.assertEqual(plots["tdrOrigin"], "manual")
        saved = json.dumps(self.wb.read())
        for name, digest in (("s4p", "curveHash"), ("tdr", "tdrHash")):
            self.assertEqual(plots[digest], hashlib.sha256(base64.b64decode(files[name])).hexdigest())
            self.assertNotIn(files[name], saved)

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
        task = self.candidate("R6", main=-17, high=-13, bandBetter=True,
                              bandEvidence="R5/R6 整带叠图宽峰缩窄，高段未退化")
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
        intent = self.prepare("R2")
        self.reject("submit", intentId=intent["intentId"], version="R2", jobId="job", detail="待确认")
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
        intent = self.prepare("R3")
        self.reject("submit", intentId=intent["intentId"], jobId="job-R2", version="R3", detail="旧作业")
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

    def test_cycle_preserves_review_model_and_isolates_reused_names_and_config(self):
        self.local_task()
        original = self.freeze()
        self.act("record", **self.result("R0", main=-20))
        self.configure(主频段门限=-17)
        old = self.freeze()
        self.assertTrue(old["regrades"][-1]["results"][0]["mainOK"])
        self.act("direction", detail="检查旧版 L2")
        returned = self.act("return", step=6, detail="端口参考变化")
        self.assertEqual((returned["cycleId"], returned["direction"]), (2, ""))
        review = returned["reviewHistory"][-1]
        self.assertEqual((review["cycleId"], review["direction"]), (1, "检查旧版 L2"))
        self.assertEqual((review["model"], review["sha256"]), (original["model"], original["sha256"]))
        self.act("step", version="R2", detail="重开核对端口参考", validated=True, model="R2.aedt")
        self.approve()
        self.freeze()
        new = self.act("record", **self.result("R0", main=-13))
        self.assertEqual([r["cycleId"] for r in new["rounds"]], [1, 2])
        self.assertFalse(new["best"]["mainOK"])
        self.assertEqual(new["regrades"], old["regrades"])
        self.configure(主频段门限=-19)
        grades = self.freeze()["regrades"]
        self.assertEqual([r["cycleId"] for r in grades], [1, 2])
        self.assertEqual(len(grades[-1]["results"]), 1)
        self.assertFalse(grades[-1]["results"][0]["mainOK"])

    def test_invalid_adjustments_cannot_be_prepared_or_submitted(self):
        self.configure(**{"Anti-pad 最大半径": 10})
        self.baseline()
        self.trial(2)
        self.reject("step", detail="只有文字不足以确认回读")
        for changes in (dict(kind="drill"), dict(kind="nfp"), dict(validated=False),
                        dict(validated=1), dict(netChanged=False), dict(netChanged="true"),
                        dict(readback="TBD"), dict(layer=""), dict(afterMil=8),
                        dict(limitMil=8), dict(gapMil=3.99), dict(beforeMil=-1),
                        dict(afterMil=11, limitMil=12), dict(beforeMil=11, limitMil=12),
                        dict(gapMil=True), dict(limitMil=float("inf")),
                        dict(afterMil=float("nan")), dict(beforeMil=0)):
            with self.subTest(changes=changes):
                self.reject("step", detail="不能跳过几何校验", **self.readback(**changes))
        self.reject("prepare", version="V2", detail="未完成回读")
        self.reject("submit", version="V2", jobId="J2", detail="未登记意图")
        valid = self.act("step", detail="同半径双圆加桥", **self.readback(afterMil=8, bridge=True,
                         readback="重开 L2 确认 8 mil，双圆间桥下铜已扣除，Validate 通过"))
        self.assertTrue(valid["adjustment"]["bridge"])
        self.assertEqual(self.prepare("R2")["adjustment"], valid["adjustment"])

    def test_manual_patch_compares_the_local_window_with_archived_diff1(self):
        self.reviewed()
        self.freeze()
        inputs = plot_fixture.inputs()
        raw = base64.b64decode(inputs["tdr"]).replace(b"40,94", b"40,98")
        inputs["tdr"] = base64.b64encode(raw).decode()
        self.act("record", **self.result("R1", plotInputs=inputs))
        self.trial(2)
        body = dict(patch_change(), detail="出线段试补参考铜")
        self.reject("step", **dict(body, routeWindowPs=[10, 20]))
        self.act("step", **body)
        self.assertEqual(self.prepare("R2")["adjustment"]["routePeakPs"], 40)

    def test_joint_window_validates_both_layers_and_counts_one_trial(self):
        self.configure(**{"Anti-pad 最大半径": 12})
        self.baseline()
        self.trial(2)
        first = self.readback(layer="L2", proposedMil=10.125, afterMil=10.0, limitMil=10.125)
        second = self.readback(layer="L3", proposedMil=11.7, afterMil=11.5, limitMil=12.2)
        change = dict(kind="antiPad", netChanged=True, validated=True, readback="联合回读且 Validate 通过",
                      detail="BGA 入口两层联合开窗")
        for bad in (dict(layer="l02"), dict(layer="L2_GND"), dict(kind="nfp"), dict(readback=""),
                    dict(limitMil=11.6), dict(afterMil=12.1), dict(gapMil=3.9), dict(netChanged=False),
                    dict(validated=False), dict(perLayer=[]), dict(afterMil=8)):
            with self.subTest(bad=bad):
                self.reject("step", **change, perLayer=[first, dict(second, **bad)])
        for invalid in (dict(perLayer=[first]), dict(perLayer=[first, second, first]), dict(perLayer=None),
                        dict(perLayer=[first, second], layer="L2"), dict(perLayer=[first, second], kind="nfp")):
            self.reject("step", **dict(change, **invalid))
        self.act("step", **change, perLayer=[first, second])
        t = self.submit("R2")
        self.assertEqual(t["used"], 1)
        rows = t["submission"]["adjustment"]["perLayer"]
        self.assertEqual([r["proposedMil"] for r in rows], [10.125, 11.7])
        self.assertEqual([r["afterMil"] for r in rows], [10.0, 11.5])
        self.assertEqual([r["limitGridMil"] for r in rows], [10.0, 12.0])
        self.assertTrue(t["submission"]["adjustment"]["quantized"])
        # 10 mil = 0.254 mm, 11.5 mil = 0.2921 mm
        self.assertEqual(t["submission"]["adjustment"]["geometrySignature"], "antiPad[l2=0.254mm:b0,l3=0.2921mm:b0]")
        self.assertEqual(workflow.adjustment(t["adjustment"], self.values), t["adjustment"])
        self.assertIn("L3 · Anti-pad 半径 8 → 11.5 mil", dag.direction_context(t)["geometry"])

    def test_nfp_diameter_is_free_within_pad_and_frozen_limits(self):
        self.configure(**{"调整 Anti-pad": "否", "调整 NFP": "是", "NFP 最大直径": 12})
        self.baseline()
        self.trial(2)
        self.reject("step", detail="禁用项", **self.readback())
        raw_nfp = self.readback(kind="nfp", beforeMil=11.8, afterMil=11.953, limitMil=13, padDiameterMil=11,
                                readback="L2 重开直径 11.953 mil，核实新增实铜与孔壁连通和 Validate")
        # 缺陷 2 回归：未按量化网格修改实铜，直接登记非网格回读 11.953 必须被拒绝
        self.reject("step", detail="拒绝非网格实测回读", **raw_nfp)
        for changes in (dict(afterMil=12.1), dict(afterMil=10.99), dict(limitMil=11.95), dict(bridge=True)):
            self.reject("step", detail="不合规 NFP", **dict(raw_nfp, **changes))
        # 先调用 quantize_proposal(11.953) -> 12.0，再按 12.0 回读登记，保留 proposedMil/afterMil 双值
        plan_q = workflow.quantize_proposal(11.953, self.values, kind="nfp", limit_mil=13, pad_diameter_mil=11)
        self.assertEqual((plan_q["proposedMil"], plan_q["afterMil"], plan_q["quantized"]), (11.953, 12.0, True))
        nfp = dict(raw_nfp, proposedMil=plan_q["proposedMil"], afterMil=plan_q["afterMil"],
                   readback="L2 按量化目标 12 mil 修改并重开回读，Validate 通过")
        self.act("step", detail="NFP 直径增大至量化网格", **nfp)
        adj = self.submit("R2")["submission"]["adjustment"]
        self.assertEqual(adj["proposedMil"], 11.953)
        self.assertEqual(adj["afterMil"], 12.0)
        self.assertEqual(adj["beforeMil"], 11.8)
        self.assertEqual(adj["padDiameterMil"], 11)
        self.assertEqual(adj["padDiameterGridMil"], 11.0)
        # 12 mil = 0.3048 mm
        self.assertEqual(adj["geometrySignature"], "nfp:l2=0.3048mm:b0")
        self.assertTrue(adj["quantized"])
        self.assertTrue(any("未在 0.5mil 网格上" in w for w in adj["warnings"]))

    def test_quantization_bounds_mm_step_and_duplicate_hint(self):
        self.configure(**{"Anti-pad 最大半径": "自动", "调整 NFP": "是", "NFP 最大直径": "自动"})
        self.baseline()
        self.trial(2)
        # 回归 1：limitMil=14.87 -> floor=14.5；提议 14.8（无论传 afterMil=14.8 或 proposedMil=14.8, afterMil=15.0）被拒，14.5 通过
        self.reject("step", detail="越过 floor 上限", **self.readback(beforeMil=14.0, afterMil=14.8, limitMil=14.87))
        self.reject("step", detail="提议与回读同越上限", **self.readback(beforeMil=14.0, proposedMil=14.8, afterMil=15.0, limitMil=14.87))
        # 回归 2：NFP padDiameterMil=11.1 -> ceil=11.5；提议 11.2（half_up=11.0）被拒，11.5 通过
        self.reject("step", detail="低于 ceil 下界", **self.readback(kind="nfp", beforeMil=0, afterMil=11.2,
                                                                      limitMil=15, padDiameterMil=11.1))
        ok_nfp = workflow.adjustment(
            self.readback(kind="nfp", beforeMil=0, proposedMil=11.5, afterMil=11.5, limitMil=15, padDiameterMil=11.1),
            self.values,
        )
        self.assertEqual((ok_nfp["afterMil"], ok_nfp["padDiameterGridMil"]), (11.5, 11.5))
        # 回归 4：proposedMil=10.26 与 afterMil=14.5 不一致配对必须被拒绝
        self.reject("step", detail="提议与回读不一致", **self.readback(beforeMil=8.0, proposedMil=10.26, afterMil=14.5, limitMil=14.87))
        # 回归 6：超大整数 9007199254740995 必须被直接拒绝，绝不转 float 越界成 9007199254740996
        big = 9007199254740995
        self.reject("step", detail="超大整数越界", **self.readback(beforeMil=8, proposedMil=big, afterMil=big, limitMil=big))
        # 非网格 beforeMil=8.23 首步过渡到合法网格 14.5（提议 14.7 -> half_up 14.5 <= 14.5）
        t = self.act("step", detail="安全区间内量化", **self.readback(beforeMil=8.23, proposedMil=14.7, afterMil=14.5, limitMil=14.87))
        adj = t["adjustment"]
        self.assertEqual((adj["beforeMil"], adj["proposedMil"], adj["afterMil"], adj["limitMil"], adj["limitGridMil"]),
                         (8.23, 14.7, 14.5, 14.87, 14.5))
        self.assertTrue(adj["quantized"])
        # 14.5 mil = 0.3683 mm
        self.assertEqual(adj["geometrySignature"], "antiPad:l2=0.3683mm:b0")
        self.assertTrue(any("未在 0.5mil 网格上" in w for w in adj["warnings"]))
        # 回归 3：mm 单位与 10 mil（0.254 mm）配置上限、4 mil（0.1016 mm）最小铜间距精确换算
        mm_values = dict(self.values, **{"Anti-pad 最大半径": 10, "最小铜间距": 4})
        with self.assertRaisesRegex(ValueError, "超过实测或配置上限"):
            workflow.adjustment(
                self.readback(unit="mm", beforeMil=0.20, proposedMil=0.256, afterMil=0.26, limitMil=0.30, gapMil=0.2),
                mm_values,
            )
        with self.assertRaisesRegex(ValueError, "实测铜间距"):
            workflow.adjustment(
                self.readback(unit="mm", beforeMil=0.20, proposedMil=0.252, afterMil=0.25, limitMil=0.30, gapMil=0.10),
                mm_values,
            )
        mm_adj = workflow.adjustment(
            self.readback(unit="mm", beforeMil=0.20, proposedMil=0.252, afterMil=0.25, limitMil=0.30, gapMil=0.11),
            mm_values,
        )
        self.assertEqual((mm_adj["unit"], mm_adj["proposedMil"], mm_adj["afterMil"], mm_adj["limitGridMil"], mm_adj["quantizationStep"]),
                         ("mm", 0.252, 0.25, 0.25, 0.01))
        self.assertEqual(mm_adj["geometrySignature"], "antiPad:l2=0.25mm:b0")
        # 提交第 1 轮后，第 2 轮用不同连续值 14.6 量化撞点到 14.5，应产生非阻断 duplicateOf 提示
        self.submit("R2")
        self.act("step", detail="取数证据")
        self.act("record", **self.result("R2"))
        self.trial(2)
        dup_task = self.act("step", detail="重复量化点", **self.readback(beforeMil=8.0, proposedMil=14.6, afterMil=14.5, limitMil=14.87))
        self.assertEqual(dup_task["adjustment"]["duplicateOf"], {"round": 1, "version": "R2"})
        self.assertTrue(any("重复" in w for w in dup_task["adjustment"]["warnings"]))

    def test_joint_window_top_level_unit_mm_and_conflict(self):
        self.configure(**{"Anti-pad 最大半径": 10, "最小铜间距": 4})
        self.baseline()
        self.trial(2)
        base = dict(kind="antiPad", unit="mm", netChanged=True, validated=True,
                    readback="联合回读 mm", detail="顶层 mm 联合开窗")
        # 0.5 mm 超过配置上限 10 mil (0.254 mm)，必须被拒绝
        over_layers = [
            dict(layer="L2", beforeMil=0.2, afterMil=0.5, limitMil=0.6, gapMil=4,
                 netChanged=True, validated=True, readback="L2 0.5mm"),
            dict(layer="L3", beforeMil=0.2, afterMil=0.5, limitMil=0.6, gapMil=4,
                 netChanged=True, validated=True, readback="L3 0.5mm"),
        ]
        self.reject("step", **base, perLayer=over_layers)
        # 顶层 mm 与子层 mil 冲突必须被拒绝
        conflict_layers = [
            dict(over_layers[0], afterMil=0.25),
            dict(over_layers[1], afterMil=0.25, unit="mil"),
        ]
        self.reject("step", **base, perLayer=conflict_layers)
        # 合法 0.25 mm 通过，签名与 DAG 均展示为 mm
        ok_layers = [
            dict(over_layers[0], afterMil=0.25),
            dict(over_layers[1], afterMil=0.25),
        ]
        t = self.act("step", **base, perLayer=ok_layers)
        adj = t["adjustment"]
        self.assertEqual(adj["unit"], "mm")
        self.assertEqual([r["unit"] for r in adj["perLayer"]], ["mm", "mm"])
        self.assertEqual(adj["geometrySignature"], "antiPad[l2=0.25mm:b0,l3=0.25mm:b0]")
        self.assertIn("L2 · Anti-pad 半径 0.2 → 0.25 mm", dag.direction_context(t)["geometry"])
        self.assertIn("L3 · Anti-pad 半径 0.2 → 0.25 mm", dag.direction_context(t)["geometry"])

    def test_new_nfp_requires_pad_diameter_and_legacy_allows_missing(self):
        self.configure(**{"调整 Anti-pad": "否", "调整 NFP": "是", "NFP 最大直径": 12})
        self.baseline()
        self.trial(2)
        with self.assertRaisesRegex(ValueError, "padDiameterMil"):
            workflow.quantize_proposal(11, self.values, kind="nfp", limit_mil=12)
        missing_nfp = self.readback(kind="nfp", beforeMil=0, afterMil=11, limitMil=12,
                                    readback="新 NFP 缺省功能 Pad 外径")
        self.reject("step", detail="新 NFP 缺少 padDiameterMil", **missing_nfp)
        # 旧在途记录（legacy=True）省略 padDiameterMil 仍可复核收尾
        legacy_adj = workflow.adjustment(missing_nfp, self.values, legacy=True)
        self.assertEqual(legacy_adj["afterMil"], 11)
        self.assertNotIn("padDiameterMil", legacy_adj)
        # 通过 prepare 复核旧在途记录也应允许
        self.act("step", detail="暂存", **dict(missing_nfp, padDiameterMil=10))
        db = self.wb.read()
        db["tasks"][db["current"]]["adjustment"] = dict(missing_nfp)
        self.wb.write(db)
        intent = self.prepare("R2")
        self.assertEqual(intent["adjustment"]["afterMil"], 11)

    def test_mixed_per_layer_rejected_on_prepare(self):
        self.configure(**{"Anti-pad 最大半径": 15})
        self.baseline()
        self.trial(2)
        first = self.readback(layer="L2", proposedMil=10.5, afterMil=10.5, limitMil=15)
        second = self.readback(layer="L3", proposedMil=11.0, afterMil=11.0, limitMil=15)
        self.act("step", kind="antiPad", netChanged=True, validated=True,
                 readback="联合回读", detail="联合", perLayer=[first, second])
        db = self.wb.read()
        task = db["tasks"][db["current"]]
        # 一层带 quantizationStep 且含非法配对 10.26->14.5，另一层缺少 quantizationStep
        bad_l2 = dict(first, proposedMil=10.26, afterMil=14.5, quantizationStep=0.5)
        legacy_l3 = dict(layer="L3", kind="antiPad", beforeMil=8, afterMil=11.0, limitMil=15, gapMil=4,
                         bridge=False, netChanged=True, validated=True, readback="L3 旧记录")
        task["adjustment"] = dict(kind="antiPad", perLayer=[bad_l2, legacy_l3],
                                  netChanged=True, validated=True, readback="混合记录")
        self.wb.write(db)
        with self.assertRaisesRegex(ValueError, "新旧混用"):
            self.prepare("R2")

    def test_tampered_or_incomplete_new_records_rejected_on_prepare(self):
        self.configure(**{"Anti-pad 最大半径": 15, "调整 NFP": "是", "NFP 最大直径": 12})
        self.baseline()
        self.trial(2)
        first = self.readback(layer="L2", proposedMil=10.5, afterMil=10.5, limitMil=15)
        second = self.readback(layer="L3", proposedMil=11.0, afterMil=11.0, limitMil=15)
        t = self.act("step", kind="antiPad", netChanged=True, validated=True,
                     readback="联合回读", detail="联合", perLayer=[first, second])
        good_joint = json.loads(json.dumps(t["adjustment"]))

        # 1) 联合开窗保留双层 quantizationStep，单删 L3 的 proposedMil -> prepare() 拒绝
        db = self.wb.read()
        drop_proposed = json.loads(json.dumps(good_joint))
        drop_proposed["perLayer"][1].pop("proposedMil", None)
        db["tasks"][db["current"]]["adjustment"] = drop_proposed
        self.wb.write(db)
        with self.assertRaisesRegex(ValueError, "proposedMil"):
            self.prepare("R2")

        # 2) 联合开窗保留双层 quantizationStep，单删 L3 的 geometrySignature -> prepare() 拒绝
        db = self.wb.read()
        drop_sig = json.loads(json.dumps(good_joint))
        drop_sig["perLayer"][1].pop("geometrySignature", None)
        db["tasks"][db["current"]]["adjustment"] = drop_sig
        self.wb.write(db)
        with self.assertRaisesRegex(ValueError, "geometrySignature"):
            self.prepare("R2")

        # 3) 联合开窗篡改 L3 的 geometrySignature -> prepare() 拒绝
        db = self.wb.read()
        bad_sig = json.loads(json.dumps(good_joint))
        bad_sig["perLayer"][1]["geometrySignature"] = "antiPad:l3=0.9999mm:b0"
        db["tasks"][db["current"]]["adjustment"] = bad_sig
        self.wb.write(db)
        with self.assertRaisesRegex(ValueError, "geometrySignature.*不一致"):
            self.prepare("R2")

        # 4) 新 NFP 删除 quantizationStep 与 padDiameterMil，保留 proposedMil=11 且改 afterMil=10.1 -> prepare() 拒绝
        db = self.wb.read()
        tampered_nfp = dict(
            kind="nfp",
            layer="L4",
            bridge=False,
            beforeMil=0,
            proposedMil=11,
            afterMil=10.1,
            limitMil=12,
            gapMil=4,
            netChanged=True,
            validated=True,
            readback="篡改的新 NFP 记录",
        )
        db["tasks"][db["current"]]["adjustment"] = tampered_nfp
        self.wb.write(db)
        with self.assertRaisesRegex(ValueError, "padDiameterMil"):
            self.prepare("R2")

    def test_quantize_proposal_rejects_zero_result(self):
        self.configure(**{"Anti-pad 最大半径": "自动"})
        with self.assertRaisesRegex(ValueError, "须大于 0"):
            workflow.quantize_proposal(0.1, self.values, kind="antiPad", limit_mil=10)

    def test_history_dedup_does_not_false_positive_on_legacy_10_625(self):
        self.configure(**{"Anti-pad 最大半径": 15})
        self.baseline()
        self.trial(2)
        self.act("step", detail="占位", **self.readback(beforeMil=8, afterMil=10.5, limitMil=12))
        self.submit("R2")
        self.act("step", detail="取数")
        self.act("record", **self.result("R2"))
        # 将第 1 轮历史调整（rounds 与 attempts）改写为旧实测 10.625 mil（无 quantizationStep）
        db = self.wb.read()
        task = db["tasks"][db["current"]]
        legacy_10_625 = self.readback(beforeMil=8, afterMil=10.625, limitMil=12)
        task["rounds"][-1]["submission"]["adjustment"] = dict(legacy_10_625)
        task["attempts"][-1]["adjustment"] = dict(legacy_10_625)
        self.wb.write(db)
        # 新登记 10.5 mil 不得误判为与旧实测 10.625 mil 重复
        self.trial(2)
        ok_task = self.act("step", detail="新 10.5", **self.readback(beforeMil=8, afterMil=10.5, limitMil=12))
        self.assertNotIn("duplicateOf", ok_task["adjustment"])
        self.assertFalse(any("重复" in w for w in ok_task["adjustment"].get("warnings", [])))
        # 提交第 2 轮（已落盘 10.5）后，第 3 轮再登记 10.5 必须正常触发重复提示
        self.submit("R3")
        self.act("step", detail="取数")
        self.act("record", **self.result("R3"))
        self.trial(2)
        dup_task = self.act("step", detail="再 10.5", **self.readback(beforeMil=8, afterMil=10.5, limitMil=12))
        self.assertEqual(dup_task["adjustment"]["duplicateOf"], {"round": 2, "version": "R3"})
        self.assertTrue(any("重复" in w for w in dup_task["adjustment"].get("warnings", [])))

    def test_legacy_inflight_adjustment_passes_prepare_without_requantization(self):
        self.configure(**{"Anti-pad 最大半径": 12})
        self.baseline()
        self.trial(2)
        # 先登记合法调整，再模拟升级前遗留的旧在途记录 8 -> 8.0375（无 quantizationStep）
        self.act("step", detail="初始登记", **self.readback(beforeMil=8, afterMil=8.5, limitMil=10))
        db = self.wb.read()
        task = db["tasks"][db["current"]]
        task["adjustment"] = self.readback(beforeMil=8, afterMil=8.0375, limitMil=10)
        self.wb.write(db)
        intent = self.prepare("R2")
        self.assertEqual(intent["adjustment"]["beforeMil"], 8)
        self.assertEqual(intent["adjustment"]["afterMil"], 8.0375)
        self.assertNotIn("quantizationStep", intent["adjustment"])

    def test_intent_needs_positive_reconciliation_across_pause_restart_and_switch(self):
        old = self.baseline()
        self.trial(3)
        self.reject("prepare", version=old["signed"], detail="不得覆盖签收版")
        self.reject("prepare", version="R2", detail="待确认")
        intent = self.prepare("R2")
        self.assertEqual((intent["number"], self.task["used"]), (1, 0))
        self.act("manual", detail="核对外部状态")
        self.reject("abort", detail="手动接手不得代替取消", notSubmitted=True)
        self.info["name"] = "另一个任务"
        self.reviewed()
        self.act("select", id=old["id"])
        self.act("resume", detail="核实未派发")
        self.wb = workflow.Workbench(self.wb.root)
        self.assertEqual(self.task["intent"], intent)
        self.reject("abort", detail="断线尚未确认外部状态")
        self.reject("abort", detail="断线", notSubmitted=1)
        self.reject("prepare", detail="重复准备", version="R2")
        self.reject("step", detail="未绑定提交就取数")
        cancelled = self.act("abort", detail="调度端确认未受理", notSubmitted=True)
        self.assertEqual(cancelled["attempts"][-1]["status"], "cancelled")
        self.assertIsNone(cancelled["intent"])
        self.assertEqual(cancelled["used"], 0)
        self.trial(3)
        retry = self.prepare("R2")
        self.reject("submit", intentId=intent["intentId"], jobId="J", version="R2", detail="旧意图")
        self.reject("submit", intentId=retry["intentId"], jobId="J", version="R3", detail="版号不符")
        self.configure(主频段门限=-22)
        self.assertEqual(self.submit("R2")["used"], 1)
        self.reject("submit", intentId=retry["intentId"], jobId="job-R2", version="R2", detail="重复回执")
        self.act("step", detail="导出报告")
        done = self.act("record", **self.result("R2", main=-18))
        self.assertTrue(done["rounds"][-1]["mainOK"])
        self.assertEqual(done["rounds"][-1]["submission"]["snapshot"], old["frozen"])
        self.assertEqual(done["used"], 1)

    def test_baseline_intent_no_bypass_and_zero_charge_on_failure_or_success(self):
        self.reviewed()
        old = self.freeze()
        self.reject("record", **self.result("TBD"))
        self.reject("prepare", version="TBD", detail="授权依据")
        self.prepare("R0")
        for op, args in (("freeze", dict(hash=old["frozen"])), ("upload", dict(filename="config.xml", data="YWJj")),
                         ("return", dict(step=0, detail="不得丢记录")), ("finish", dict(detail="不得归档"))):
            self.reject(op, **args)
        self.reject("record", **self.result("R0"))
        self.assertEqual(self.submit("R0")["used"], 0)
        self.reject("step", detail="基线无需试调步骤")
        self.reject("record", **self.result("R2"))
        failed = self.act("abort", detail="队列确认作业失败")
        self.assertEqual((failed["phase"], failed["used"]), (3, 0))
        self.assertEqual(failed["attempts"][0]["status"], "aborted")
        retry = self.prepare("R0")
        self.reject("submit", intentId=retry["intentId"], jobId="job-R0", version="R0", detail="重复编号")
        self.configure(主频段门限=-22)
        self.act("submit", intentId=retry["intentId"], jobId="job-new", version="R0", detail="新作业回执")
        self.wb = workflow.Workbench(self.wb.root)
        done = self.act("record", **self.result("R0", main=-18))
        self.assertTrue(done["best"]["mainOK"])
        self.assertEqual((done["best"]["submission"]["jobId"], done["used"]), ("job-new", 0))
        self.assertEqual(done["attempts"][-1]["status"], "recorded")

    def test_legacy_placeholder_cannot_be_the_base_for_another_dispatch(self):
        self.baseline()
        self.trial(3)
        db = self.wb.read()
        task = db["tasks"][db["current"]]
        task["best"]["version"] = task["rounds"][0]["version"] = task["resumeVersion"] = "TBD"
        self.wb.write(db)
        self.reject("prepare", version="R2", detail="旧记录的出发版不可信")

    def test_legacy_submitted_trial_can_finish_without_inventing_adjustment(self):
        self.baseline()
        self.trial(3)
        self.submit("R2")
        db = self.wb.read()
        task = db["tasks"][db["current"]]
        for row in (task, task["best"], task["rounds"][0], task["submission"], *task["attempts"], *task["history"]):
            for key in ("intent", "intentId", "adjustment", "cycleId", "reviewHistory", "frozenHash"):
                row.pop(key, None)
        self.wb.write(db)
        self.configure(主频段门限=-22)
        self.act("step", detail="补导出")
        done = self.act("record", **self.result("R2"))
        self.assertEqual((done["cycleId"], done["used"]), (1, 1))
        self.assertEqual(done["attempts"][0]["status"], "recorded")
        self.assertNotIn("adjustment", done["rounds"][-1]["submission"])

    def test_legacy_return_and_unsubstantiated_observation_recover_without_crossing_cycles(self):
        self.baseline()
        self.configure(主频段门限=-18)
        self.freeze()
        self.act("return", step=6, detail="核对端口")
        self.act("step", version="R2", detail="核对端口和配对", validated=True, model="R2.aedt")
        self.approve()
        self.freeze()
        self.act("record", **self.result("R1"))
        self.candidate("R3", main=-14, flatter=True)
        db = self.wb.read()
        task = db["tasks"][db["current"]]
        self.assertEqual((task["observation"], task["resumeVersion"]), (2, "R3"))
        task["rounds"][-1].pop("tdrRipple")
        for item in (task, task["best"], *task["history"], *task["rounds"], *task["regrades"], *task["attempts"]):
            item.pop("cycleId", None)
        self.wb.write(db)
        restored = workflow.Workbench(self.wb.root).state()["task"]
        self.assertEqual([r["cycleId"] for r in restored["rounds"]], [1, 2, 2])
        self.assertEqual((restored["regrades"][-1]["cycleId"], restored["attempts"][-1]["cycleId"]), (1, 2))
        self.assertEqual((restored["observation"], restored["resumeVersion"]), (None, "R1"))
        self.assertEqual(restored["used"], 1)


if __name__ == "__main__":
    unittest.main()
