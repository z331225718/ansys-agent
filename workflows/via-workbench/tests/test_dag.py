"""在临时任务里验证流程图位置、实际分支和 Agent 摘要。"""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET


here = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(here), str(here / "tests"), *sys.path]):
    for name in ("dag", "configs", "workflow", "sync"):
        sys.modules.pop(name, None)
    import plot_fixture
    import dag
    import workflow
    import sync


class DagTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.wb = workflow.Workbench(Path(tmp.name) / "记录")
        self.info = dict(project="项目", projectPath=str(Path(tmp.name) / "独立项目"),
                         name="测试", p="P", n="N", refdes="U1", interface="BGA",
                         model="example.aedt", version="V0", evidence="已签收")

    def do(self, action, **fields):
        db = self.wb.read()
        state = self.wb.act(dict(id=db["current"], revision=db["revision"], action=action, **fields))
        return state["dag"]

    def position(self, expected, status):
        state = self.wb.state()
        dag = state["dag"]
        self.assertEqual((dag["currentStep"], dag["status"]), (expected, status))
        self.assertEqual(sync.summary(state)["dag"]["currentStep"], expected)
        nodes = dag["nodes"]
        self.assertEqual(len(nodes), 6)
        self.assertEqual([n["id"] for n in nodes if n["state"] == "current"], [dag["current"]])
        self.assertEqual([s["id"] for n in nodes for s in n["steps"] if s["state"] == "current"], [expected])
        order = {node["id"]: node["phase"] for node in nodes}
        reachable = {"model"}
        for edge in dag["edges"]:
            self.assertLess(order[edge["from"]], order[edge["to"]])
            if edge["from"] in reachable:
                reachable.add(edge["to"])
        self.assertIn("archive", reachable)
        self.assertIn(dag["current"], reachable)
        self.assertEqual(json.loads(json.dumps(dag)), dag)
        return dag

    def upload(self, limit=-16, budget=3):
        elem = ET.parse(workflow.configs.template_path()).getroot()
        elem.find("bands/primary").set("limitDb", str(limit))
        elem.find("geometry").set("minCopperGapMil", "4")
        elem.find("geometry/nfp").set("maxDiameterMil", "15")
        elem.find("budget").set("maxTrials", str(budget))
        data = base64.b64encode(ET.tostring(elem, encoding="utf-8")).decode("ascii")
        self.do("upload", data=data, filename="config.xml")

    def freeze(self):
        return self.do("freeze", hash=self.wb.state()["config"]["hash"])

    def result(self, version, main=-18):
        return self.do("record", version=version, main=main, high=-11, mainFreq=10,
                       highFreq=35, evidence="测试", result="结果", direction="方向", verified=True,
                       plotInputs=plot_fixture.inputs())

    def reviewed(self):
        self.do("new", **self.info, reviewed=True)

    def baseline(self, budget=3):
        self.reviewed()
        self.upload(budget=budget)
        self.freeze()
        self.result("V0")

    def readback(self):
        return self.do("step", detail="回读 L3 参考铜", layer="L3", kind="antiPad", beforeMil=9,
                       afterMil=10, limitMil=10, gapMil=4, netChanged=True, validated=True,
                       readback="重开核实半径 10 mil，实铜已减少，Validate 通过")

    def submit(self, job_id, version):
        intent = self.wb.state()["task"]["intent"]
        return self.do("submit", jobId=job_id, version=version, detail="外部记录", intentId=intent["intentId"])

    def test_model_review_return_and_pause(self):
        self.assertIsNone(self.wb.state()["dag"])
        self.do("new", **self.info)
        self.position("model.cut", "ready")
        for _ in range(6):
            self.do("step", detail="测试")
        self.position("model.setup", "ready")
        self.do("step", detail="测试", validated=True, version="V0", model=self.info["model"])
        self.position("review.approve", "waiting")
        self.do("return", step=2, detail="复核主钻")
        self.assertIn("返工", self.position("model.drill", "ready")["detail"])
        self.do("pause")
        self.position("model.drill", "paused")
        self.do("resume")
        self.do("manual")
        self.position("model.drill", "manual")
        self.assertNotIn("next", sync.summary(self.wb.state()))

    def test_import_branch_confirmation_and_no_projection_on_disk(self):
        self.reviewed()
        dag = self.position("config.import", "waiting")
        self.assertEqual(dag["edges"][0]["to"], "config")
        self.assertEqual(dag["nodes"][1]["state"], "skipped")
        self.upload(limit="")
        self.position("config.check", "blocked")
        self.upload()
        self.position("config.confirm", "waiting")
        self.freeze()
        self.assertEqual(self.position("baseline.record", "waiting")["round"], 0)
        self.assertNotIn("dag", self.wb.read())
        self.assertEqual(self.wb.state(), workflow.Workbench(self.wb.root).state())

    def test_trial_rework_and_no_extra_round_after_last_sample(self):
        self.baseline(budget=2)
        for i in (1, 2):
            for step in ("direction", "preview", "readback", "prepare", "submit", "measure", "decide"):
                status = "waiting" if step in ("prepare", "submit", "measure", "decide") else "ready"
                self.assertEqual(self.position("trial." + step, status)["round"], i)
                if step == "readback":
                    self.readback()
                elif step == "prepare":
                    self.do("prepare", version=f"V{i}", detail="授权依据")
                elif step == "submit":
                    self.submit(f"job{i}", f"V{i}")
                elif step != "decide":
                    self.do("step", detail="测试")
            decision = self.result("V" + str(i), main=-14)
            if i == 1:
                self.assertIn("回到 V0", decision["detail"])
        self.assertEqual(self.position("trial.direction", "blocked")["round"], 2)
        self.assertNotIn("next", sync.summary(self.wb.state()))

    def test_bound_trial_replaces_last_advice_on_screen_and_in_agent_summary(self):
        self.reviewed()
        self.upload()
        self.freeze()
        self.result("V0", main=-13)
        self.do("step", detail="先看 L2")
        self.do("step", detail="核实参考面")
        self.readback()
        self.do("prepare", version="T01", detail="测试授权")
        self.submit("job1", "T01")
        self.do("step", detail="核对曲线")
        self.do("record", version="T01", main=-14, mainFreq=10, high=-11, highFreq=35,
                verified=True, evidence="合成结果", result="试调完成", direction="回退到 V0",
                plotInputs=plot_fixture.inputs())
        idle = sync.summary(self.wb.state())
        self.assertEqual((idle["best"], idle["resumeVersion"], idle["direction"]), ("T01", "T01", ""))
        self.assertEqual(idle["rounds"][-1]["direction"], "回退到 V0")
        self.assertFalse(idle["trialContext"]["active"])
        self.do("step", detail="核对本轮 L3")
        active = sync.summary(self.wb.state())
        self.assertEqual(active["direction"], "核对本轮 L3")
        self.assertEqual(active["trialContext"]["baseVersion"], "T01")
        self.assertIsNone(active["trialContext"]["version"])
        self.do("step", detail="核对实际间距")
        self.readback()
        self.do("prepare", version="T02", detail="测试授权")
        for key in ("intent", "submission"):
            if key == "submission":
                self.submit("job2", "T02")
            state = workflow.Workbench(self.wb.root).state()
            info = sync.summary(state)
            ctx = state["dag"]["trialContext"]
            self.assertTrue(ctx["active"])
            self.assertEqual(ctx, info["trialContext"])
            self.assertEqual((ctx["baseVersion"], ctx["version"]), ("T01", "T02"))
            self.assertEqual(info[key]["baseVersion"], ctx["baseVersion"])
            self.assertEqual(info["direction"], "核对本轮 L3")
            self.assertIn("L3 · Anti-pad 半径 9 → 10 mil", ctx["geometry"])
            self.assertNotIn("trialContext", self.wb.read()["tasks"][info["id"]])

    def test_explicit_direction_survives_notes_but_not_regrade_or_archive(self):
        self.baseline()
        self.do("direction", detail="手动调整 L4")
        self.do("note", detail="待核对")
        self.assertEqual(sync.summary(self.wb.state())["direction"], "手动调整 L4")
        self.upload(limit=-19)
        self.freeze()
        after = sync.summary(self.wb.state())
        self.assertTrue(after["lastRegrade"])
        self.assertEqual(after["direction"], "")
        self.assertEqual(after["trialContext"]["baseVersion"], after["resumeVersion"])
        self.do("direction", detail="复核入口")
        self.do("finish", detail="不再试调")
        archived = sync.summary(self.wb.state())
        self.assertEqual(archived["direction"], "")
        self.assertNotIn("trialContext", archived)

    def test_old_submission_never_infers_source_from_best_or_observation(self):
        task = dict(phase=4, best={"version": "V0"}, resumeVersion="T03", observation=1,
                    trial=[], submission={"version": "T04"}, direction="上一轮建议")
        ctx = dag.direction_context(task)
        self.assertEqual((ctx["direction"], ctx["version"], ctx["baseVersion"]), ("", "T04", None))
        task["submission"]["baseVersion"] = "T01"
        self.assertEqual(dag.direction_context(task)["baseVersion"], "T01")
        task.update(submission=None, cycleId=2,
                    history=[dict(cycleId=1, title="调整方向", detail=task["direction"])])
        self.assertEqual(dag.direction_context(task)["baseVersion"], "T03")
        self.assertEqual(dag.direction_context(task)["direction"], "")

    def test_direction_context_displays_actual_unit_mm(self):
        task = dict(
            phase=4,
            best={"version": "V0"},
            resumeVersion="V0",
            trial=["按 mm 调整", "预览", "回读"],
            submission={
                "version": "V1",
                "baseVersion": "V0",
                "adjustment": {
                    "kind": "antiPad",
                    "layer": "L2",
                    "unit": "mm",
                    "beforeMil": 0.2,
                    "afterMil": 0.25,
                    "bridge": False,
                },
            },
        )
        ctx = dag.direction_context(task)
        self.assertIn("L2 · Anti-pad 半径 0.2 → 0.25 mm", ctx["geometry"])
        self.assertNotIn("mil", ctx["geometry"])

    def test_config_change_before_or_after_collection(self):
        self.baseline()
        path = Path(self.wb.state()["task"]["directory"]) / "config.xml"
        original = path.read_bytes()
        self.do("step", detail="判断")
        path.write_bytes(b"<broken")
        dag = self.position("config.check", "blocked")
        self.assertEqual(dag["round"], 1)
        self.assertIn("方案预览", dag["detail"])
        info = sync.summary(self.wb.state())
        self.assertEqual((info["stage"], info["recordedStage"]), ("配置预检", "逐轮优化"))
        self.assertNotIn("next", info)
        path.write_bytes(original)
        self.do("step", detail="测试")
        self.readback()
        self.do("prepare", version="V1", detail="授权依据")
        self.submit("backup", "V1")
        self.do("step", detail="测试")
        path.write_bytes(original.replace(b'limitDb="-16"', b'limitDb="-20"'))
        dag = self.position("trial.decide", "waiting")
        self.assertIn("原快照", dag["detail"])
        self.result("V1")
        self.position("config.confirm", "waiting")
        self.freeze()
        self.position("trial.direction", "ready")

    def test_baseline_and_trial_intent_survive_live_xml_edit(self):
        self.reviewed()
        self.upload()
        self.freeze()
        path = Path(self.wb.state()["task"]["directory"]) / "config.xml"
        for index, phase in enumerate(("baseline", "trial")):
            if index:
                self.do("step", detail="判断")
                self.do("step", detail="预览")
                self.readback()
            version = f"V{index}"
            self.do("prepare", version=version, detail="核对工程师授权")
            old = path.read_bytes()
            path.write_bytes(b"<broken")
            self.wb = workflow.Workbench(self.wb.root)
            intent = self.position(f"{phase}.submit", "waiting")
            self.assertEqual(intent["round"], index)
            self.assertIn("原快照", intent["detail"])
            self.submit(f"job{index}", version)
            self.assertEqual(self.wb.state()["task"]["used"], index)
            if index:
                self.position("trial.measure", "waiting")
                self.do("step", detail="导出曲线")
            else:
                self.position("baseline.record", "waiting")
            self.result(version)
            self.position("config.check", "blocked")
            path.write_bytes(old)
            self.position("trial.direction", "ready")

    def test_project_discovery_is_explicit_and_revocable(self):
        folder = self.wb.root / "approved"
        folder.mkdir()
        model = folder / "demo.aedt"
        model.touch()
        template = ET.parse(workflow.configs.template_path()).getroot()
        template.find("bands/primary").set("limitDb", "-18")
        template.find("geometry").set("minCopperGapMil", "4")
        template.find("geometry/nfp").set("maxDiameterMil", "15")
        data = ET.tostring(template, encoding="utf-8")
        (folder / "config.xml").write_bytes(data)
        self.info["model"] = str(model)
        self.reviewed()
        self.position("config.import", "waiting")
        wb = workflow.Workbench(self.wb.root, project_root=folder)
        self.assertTrue(wb.state()["task"]["projectConfigAllowed"])
        self.assertEqual(wb.state()["config"]["source"], "model")
        self.assertTrue(wb.state()["config"]["ready"])
        self.assertTrue(self.wb.state()["config"]["preview"])
        self.assertFalse(workflow.Workbench(self.wb.root, project_root=Path(self.info["projectPath"]) / "tasks").state()["task"]["projectConfigAllowed"])
        self.upload()
        self.assertEqual(wb.state()["config"]["source"], "uploaded")
        self.assertEqual((folder / "config.xml").read_bytes(), data)

    def test_early_archive_does_not_imply_required_evidence(self):
        self.reviewed()
        self.info["name"] = "仅检查基线"
        self.do("finish", detail="停止")
        dag = self.position("archive.finish", "archived")
        self.assertEqual([n["state"] for n in dag["nodes"][2:5]], ["skipped"] * 3)
        self.assertIn("提前归档", [edge["label"] for edge in dag["edges"]])
        self.baseline()
        self.do("finish", detail="仅检查基线")
        dag = self.position("archive.finish", "archived")
        self.assertEqual(dag["nodes"][3]["state"], "done")
        self.assertEqual(dag["nodes"][4]["state"], "skipped")

    def test_joint_direction_context_inherits_top_level_mm_unit(self):
        task = {
            "phase": 4,
            "trial": ["方向", "预览", "回读"],
            "adjustment": {
                "kind": "antiPad",
                "unit": "mm",
                "perLayer": [
                    {"layer": "L2", "beforeMil": 0.2, "afterMil": 0.25},
                    {"layer": "L3", "beforeMil": 0.2, "afterMil": 0.25, "unit": None},
                ],
            },
        }
        ctx = dag.direction_context(task)
        self.assertIn("L2 · Anti-pad 半径 0.2 → 0.25 mm", ctx["geometry"])
        self.assertIn("L3 · Anti-pad 半径 0.2 → 0.25 mm", ctx["geometry"])
        self.assertNotIn("mil", ctx["geometry"])


if __name__ == "__main__":
    unittest.main()
