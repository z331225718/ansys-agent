"""快速建模事务，在临时板次上替换原生进程，不依赖 AEDT。"""
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(HERE), str(HERE / "tests"), *sys.path]):
    import test_model_flow as flow

workflow = flow.workflow
fast = workflow.fast_model


class FastModelTests(unittest.TestCase):
    def setUp(self):
        harness = flow.ModelFlowTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        harness.board_target()
        self.wb = harness.wb
        self.act = harness.act
        self.act("stackupUpload", **flow.upload())
        with patch.object(workflow.board_jobs.subprocess, "Popen"):
            task = self.act("boardCut", boardId="b1")["task"]
        self.folder = Path(task["directory"])
        job = self.folder / "cuts" / task["cut"]["jobId"]
        source = job / "output" / "local.aedb"
        source.mkdir(parents=True)
        self.cut = source / "edb.def"
        self.cut.write_bytes(b"source")
        (job / "result.json").write_text(json.dumps(dict(
            aedb=str(source), aedbSha256=fast.digest(self.cut), evidence="fixture", verified=True)))
        self.assertFalse(self.wb.state()["nativePlan"]["available"])
        self.state = self.act("modelImport", **flow.inputs(
            stackup=dict(file="layers.xml"),
            drill=dict(signalMm="0.21", groundMm="0.29", backdrill="top", toLayer="L3", toolMm="0.32", stubMil="6"),
            copper=dict(mode="keep"),
            component=dict(kind="bga", d1Um="250", dmaxUm="330", heightUm="260", reference="GND"),
            trace=dict(mode="existing", impedanceOhm="95", reference="L2", trim="keep")))
        self.assertTrue(self.state["nativePlan"]["available"], self.state["nativePlan"])
        self.task = self.state["task"]
        self.args = (8770, self.task["id"], self.state["revision"], self.task["modelInputHash"])

    def api(self, port, body=None):
        return self.wb.act(body) if body else self.wb.state()

    def fake_build(self, task, out, mark):
        fast.sources(task, self.folder)
        (out / "Initial.aedt").write_text("project")
        db = out / "Initial.aedb"
        db.mkdir()
        (db / "edb.def").write_bytes(b"modified")
        mark("写入叠层")
        state = self.wb.state()
        self.assertTrue(state["nativePlan"]["running"])
        self.assertIn("写入叠层", state["dag"]["headline"])
        return dict(details=list(fast.FIELDS), validated=True, solved=False)

    def test_custom_override_remains_available_and_invalidates_preset_receipt(self):
        custom = dict(mode="custom", setupName="S", sweepName="F", startGHz="0", stopGHz="20",
                      stepMHz="100", adaptiveGHz="2,15")
        state = self.act("modelImport", **flow.inputs(setup=custom))
        info = fast.sync.summary(state)
        self.assertNotEqual(info["modelInputHash"], self.args[-1])
        self.assertTrue(info["nativePlan"]["available"], info["nativePlan"])
        self.assertEqual(info["modelInputs"]["setup"], custom)
        with patch.object(fast.sync, "call", self.api), patch.object(fast, "build", self.fake_build):
            with self.assertRaises(ValueError):
                fast.run(8770, info["id"], info["revision"], self.args[-1])
            result = fast.run(8770, info["id"], info["revision"], info["modelInputHash"])
        self.assertTrue(result["validated"])
        self.assertFalse(result["solved"])
        self.assertEqual(self.wb.state()["task"]["phase"], 1)

    def test_commit_and_review(self):
        info = fast.sync.summary(self.state)
        self.assertTrue(info["nativePlan"]["available"])
        self.assertEqual(info["modelInputs"]["setup"]["mode"], "serdes112g")
        self.assertIn("via_workbench_build", info["configHint"])
        with patch.object(fast.sync, "call", self.api), patch.object(fast, "build", self.fake_build):
            result = fast.run(*self.args)
            self.assertEqual(result["revision"], self.args[2] + 1)
            with self.assertRaises(ValueError):
                fast.run(*self.args)
        t = self.wb.state()["task"]
        self.assertEqual((t["phase"], len(t["steps"]), t["model"]), (1, 7, result["model"]))
        self.assertFalse(t.get("signed"))
        self.assertFalse(self.wb.state()["nativePlan"]["available"])
        self.assertTrue(Path(result["report"]).exists())
        self.assertEqual(self.cut.read_bytes(), b"source")
        workflow.check_source(t, Path(result["model"]))
        Path(result["model"]).write_text("changed")
        with self.assertRaisesRegex(ValueError, "变化"):
            self.act("approve", version=t["version"], model=t["model"], cycleId=t["cycleId"])
        self.assertTrue(self.act("return", step=1, detail="换叠层")["nativePlan"]["available"])

    def test_change_during_run_and_bad_readback_do_not_commit(self):
        for issue in ("revision", "partial", "validate", "solve", "digest", "corrupt", "input"):
            with self.subTest(issue=issue):
                def build(t, out, mark):
                    data = self.fake_build(t, out, mark)
                    if issue == "partial":
                        data["details"][4] = "待确认"
                    if issue == "validate":
                        data["validated"] = False
                    if issue == "solve":
                        data["solved"] = True
                    return data

                def api(port, body=None):
                    if body and issue == "revision":
                        self.act("note", detail="任务变化")
                    if body and issue == "input":
                        body["modelInputHash"] = "a" * 64
                    if body and issue == "digest":
                        body["reportSha256"] = "b" * 64
                    if body and issue == "corrupt":
                        (self.folder / "modeling" / body["run"] / "Initial.aedt").write_text("changed")
                    return self.api(port, body)

                with patch.object(fast.sync, "call", api), patch.object(fast, "build", build):
                    args = list(self.args)
                    args[2] = self.wb.state()["revision"]
                    with self.assertRaises(RuntimeError):
                        fast.run(*args)
                t = self.wb.state()["task"]
                self.assertEqual((len(t["steps"]), t["model"]), (1, self.task["model"]))
                self.assertFalse((self.folder / "modeling/build.lock").exists())

    def test_interrupted_build_shows_diagnostics_and_no_dispatch(self):
        with patch.object(fast.sync, "call", self.api), \
                patch.object(fast, "build", side_effect=fast.DesktopUnconfirmed("连接 AEDT 超时")):
            with self.assertRaisesRegex(fast.DesktopUnconfirmed, "已保留"):
                fast.run(*self.args)
        state = self.wb.state()
        self.assertTrue(state["nativePlan"]["interrupted"])
        self.assertFalse(state["nativePlan"]["available"])
        self.assertFalse(state["nativePlan"]["running"])
        self.assertIn("build_diagnostics.py", fast.sync.summary(state)["configHint"])
        row = next(x for x in state["cases"] if x["id"] == self.task["id"])
        self.assertFalse(row["readyToBuild"])
        self.assertIn("建模中断", row["error"])
        self.assertEqual(state["task"]["steps"], self.task["steps"])
        self.assertEqual(self.cut.read_bytes(), b"source")

    def test_lock_and_paths(self):
        with fast.workspace(self.folder) as out:
            self.assertTrue(out.is_dir())
            with self.assertRaises(ValueError), fast.workspace(self.folder):
                self.fail("parallel entry")
        with self.assertRaises(ValueError):
            fast.report_for(self.task, self.folder, dict(run="../another"))
        self.cut.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            fast.sources(self.task, self.folder)

    def test_j13_can_use_either_port_form_and_legacy_needs_explicit_choice(self):
        self.task.update(refdes="J13", interface="连接器")
        values = self.task["modelInputs"]["component"]
        for kind in ("bga", "bump"):
            values["kind"] = kind
            self.assertTrue(fast.plan(self.task, self.state["modelPlan"])["available"])
        values["kind"] = "connector"
        plan = fast.plan(self.task, {"ready": False})
        self.assertFalse(plan["available"])
        self.assertIn("第 5 步", plan["reason"])

    def test_manual_routes(self):
        for group, key, value in [("trace", "mode", "synthesize"),
                                  ("copper", "mode", "ground"), ("setup", "mode", "existing")]:
            with patch.dict(self.task["modelInputs"][group], {key: value}):
                self.assertFalse(fast.plan(self.task, self.state["modelPlan"])["available"])
