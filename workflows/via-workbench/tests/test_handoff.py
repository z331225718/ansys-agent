"""合成交接记录，验证换会话、在途配置和 CLI 的写入边界。"""
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


here = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(here), *sys.path]):
    for name in ("sync", "scoring"):
        sys.modules.pop(name, None)
    import sync


def result(i):
    return dict(number=i, version=f"R{i}", snapshot="旧配置", main=-19, mainFreq=11, high=-12,
                highFreq=35, mainOK=True, highOK=True, worst=-12, tdrOffset=-1, tdrRipple=3,
                tdrWindow="0–60 ps", change="L2 半径 11 mil", evidence=f"R{i} 曲线",
                steps=["改善低阻段", "L2 半径增至 11 mil", "读回 11 mil", "取数报告"],
                result="起伏减小", reason="回损未改善", decision="继续观察")


class HandoffTests(unittest.TestCase):
    def setUp(self):
        rounds = [result(i) for i in range(5)]
        self.task = dict(
            id="A", name="任务 A", phase=4, mode="active", version="R0", signed="R0",
            pins="A1/A2", route="L7", steps=["裁剪依据"], checks=[{"label": "已检查端口"}],
            layers=[{"name": "L2", "axes": ["不传几何"]}],
            history=[dict(title="签收 R0", detail="签收单")] + [dict(title="备注")] * 5,
            best=rounds[3], rounds=rounds, used=4, trial=[], observation=1, resumeVersion="R4",
            frozen="旧配置", frozenValues={"主频段门限": -15}, stale=True,
        )
        self.state = dict(revision=10, task=self.task, tasks=[dict(id="B", name="其他项目")],
                          phases=["建模", "审模", "配置", "基线", "试调", "归档"],
                          trialSteps=["判断", "预览", "回读", "取数", "登记"],
                          config=dict(ready=True, path="config.xml", values={"主频段门限": -20}))

    def test_resume_and_evidence_without_unrelated_tasks_or_geometry(self):
        info = sync.summary(self.state)
        self.assertEqual((info["signed"], info["best"], info["lastTrial"], info["resumeVersion"]),
                         ("R0", "R3", "R4", "R4"))
        self.assertEqual(info["signoff"]["detail"], "签收单")
        self.assertEqual(info["rounds"], [result(3), result(4)])
        for key in ("pins", "route", "steps", "checks", "observation"):
            self.assertEqual(info[key], self.task[key])
        self.assertEqual(info["layerNames"], ["L2"])
        self.assertNotRegex(json.dumps(info, ensure_ascii=False), "不传几何|其他项目")
        self.task.pop("resumeVersion")
        self.assertEqual(sync.summary(self.state)["resumeVersion"], "R4")
        self.task["observation"] = None
        self.assertEqual(sync.summary(self.state)["resumeVersion"], "R3")

    def test_revised_best_and_base_are_available_but_keep_original_grades(self):
        self.task.update(best=result(1), resumeVersion="R1", observation=None, frozen="重评",
                         regrades=[dict(snapshot="重评", results=[dict(version=f"R{i}", highOK=False)
                                                               for i in range(5)])])
        self.task["rounds"][-1]["baseVersion"] = "R2"
        info = sync.summary(self.state)
        self.assertEqual([r["version"] for r in info["rounds"]], ["R1", "R2", "R3", "R4"])
        self.assertTrue(info["rounds"][0]["highOK"])
        self.assertEqual(info["lastRegrade"]["results"][0], dict(version="R1", highOK=False))
        self.task.update(roundStart=5, best=None, resumeVersion="")
        self.assertEqual(sync.summary(self.state)["rounds"], [])
        self.task["regrades"].append(dict(snapshot="重评", roundStart=5, results=[], gaps=["需复核频率覆盖"]))
        self.assertEqual(sync.summary(self.state)["lastRegrade"]["gaps"], ["需复核频率覆盖"])
        self.task.update(frozen="")
        self.assertIsNone(sync.summary(self.state)["lastRegrade"])

    def test_submitted_work_keeps_its_frozen_config(self):
        job = dict(jobId="J5", version="R5", baseVersion="R4", snapshot="旧配置", number=5,
                   detail="已提交回执", time="12:00")
        self.task.update(used=5, trial=result(5)["steps"][:3], submission=job, attempts=[job])
        info = sync.summary(self.state)
        self.assertEqual(info["used"], 5)
        self.assertEqual(info["submission"], job)
        self.assertEqual(info["lastAttempt"], job)
        self.assertEqual(info["trial"], self.task["trial"])
        self.assertEqual(info["config"]["values"]["主频段门限"], -20)
        self.assertEqual(info["frozenValues"]["主频段门限"], -15)
        self.assertEqual(info["frozen"], job["snapshot"])
        self.assertIn("不要重复提交", info["configHint"])

    def test_reset_baseline_cannot_reuse_previous_grades_even_with_identical_snapshot(self):
        current = dict(result(0), cycleId=1, main=-14)
        self.task["rounds"].append(current)
        self.task.update(roundStart=5, best=current, resumeVersion="R0", observation=None,
                         attempts=[dict(cycleId=1, roundStart=0, jobId="前次基线的回执")],
                         regrades=[dict(cycleId=1, roundStart=0, snapshot="旧配置", results=[result(0)])])
        info = sync.summary(self.state)
        self.assertEqual(info["rounds"], [current])
        self.assertIsNone(info["lastRegrade"])
        self.assertIsNone(info["lastAttempt"])

    def test_previous_cycle_does_not_supply_same_version_or_same_snapshot(self):
        current = dict(result(0), cycleId=2, main=-13, mainOK=False, direction="新方向")
        self.task["rounds"].append(current)
        self.task.update(cycleId=2, roundStart=5, best=current, resumeVersion="R0", observation=None,
                         direction="新方向", attempts=[dict(cycleId=1, jobId="旧作业")],
                         regrades=[dict(cycleId=1, snapshot="旧配置", results=[result(0)])],
                         history=[dict(cycleId=1, title="签收 R0", detail="旧签收")])
        info = sync.summary(self.state)
        self.assertEqual((info["cycleId"], info["rounds"], info["direction"]), (2, [current], "新方向"))
        self.assertEqual(info["latest"], [])
        for key in ("lastRegrade", "lastAttempt", "signoff"):
            self.assertIsNone(info[key])

    def test_reconnect_baseline_intent_and_receipt_are_not_charged_trials(self):
        intent = dict(intentId="I0", number=0, baseVersion="R0", version="R0", snapshot="旧配置")
        self.task.update(phase=3, rounds=[], best=None, intent=intent, observation=None, used=0)
        info = sync.summary(self.state)
        self.assertEqual(info["intent"], intent)
        self.assertIn("原快照", info["configHint"])
        self.assertIn("禁止重复提交", info["configHint"])
        self.task.update(intent=None, submission=dict(intent, jobId="J0"))
        info = sync.summary(self.state)
        self.assertIn("不占试调预算", info["configHint"])
        self.assertEqual((info["used"], info["submission"]["jobId"]), (0, "J0"))

    def test_missing_config_hint_reflects_project_permission(self):
        self.state["config"] = dict(ready=False, preview=True)
        self.assertIn("未获", sync.summary(self.state)["configHint"])
        self.task["projectConfigAllowed"] = True
        self.assertIn("已授权", sync.summary(self.state)["configHint"])

    def test_cli_preflights_and_forwards_only_agent_events(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "event.json"
            event = dict(id="A", revision=10, action="submit", intentId="I5", version="R5", jobId="J5", detail="提交回执")
            with (patch.object(sync, "call", return_value=self.state) as api,
                  patch.object(sys, "argv", ["sync.py", "--event", str(path)]),
                  patch.object(sys, "stdout", StringIO()), patch.object(sys, "stderr", StringIO())):
                prepare = dict(id="A", revision=10, action="prepare", version="R5", detail="授权和派发依据")
                for payload in (prepare, event):
                    path.write_text(json.dumps(payload))
                    sync.main()
                    api.assert_called_with(8770, payload)
                for mode in ("paused", "manual"):
                    self.task["mode"] = mode
                    api.reset_mock()
                    with self.assertRaises(SystemExit):
                        sync.main()
                    api.assert_called_once_with(8770)
                self.task["mode"] = "active"
                api.reset_mock()
                for action in ("approve", "freeze", "open", "run", "select", "upload"):
                    path.write_text(json.dumps(dict(event, action=action)))
                    with self.assertRaises(SystemExit):
                        sync.main()
                api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
