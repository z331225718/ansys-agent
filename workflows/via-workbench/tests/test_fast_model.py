"""快速建模事务，在临时板次上替换原生进程，不依赖 AEDT。"""
from hashlib import sha256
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
        self.case_rev = next(x["revision"] for x in self.state["cases"] if x["id"] == self.task["id"])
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

    def test_case_dispatch_uses_own_board_even_when_another_board_is_open(self):
        ident = self.task["id"]
        db = self.wb.read()
        db["boards"]["b1"]["layers"] = ["L1"]
        db["boards"]["b2"] = dict(db["boards"]["b1"], id="b2", sha256="c" * 64, layers=["TOP", "BOT"])
        self.wb.write(db)
        self.act("boardOpen", boardId="b2")
        state = self.wb.act(dict(action="caseState", id=ident))
        self.assertEqual(state["modelPlan"]["boardSignalCount"], 1)
        self.assertTrue(state["nativePlan"]["available"])
        rows = self.wb.act(dict(action="caseList"))["cases"]
        self.assertTrue(next(x for x in rows if x["id"] == ident)["readyToBuild"])

    def test_legacy_wrong_stackup_blocks_status_dispatch_and_build_before_reserving(self):
        # 模拟升级前已保存、附件摘要正确但与源板不匹配的任务。必须重读 XML，不信旧层数。
        db = self.wb.read()
        ident = self.task["id"]
        db["boards"]["b1"]["layers"] = ["L1"]
        raw = flow.STACKUP.replace(b'</Layers>', b'<Layer Name="L2" Type="signal"/></Layers>')
        digest = sha256(raw).hexdigest()
        path = self.folder / "stackup" / (digest + ".xml")
        path.write_bytes(raw)
        db["tasks"][ident]["stackupFile"] = dict(name="layers.xml", size=len(raw), path=str(path),
                                                  sha256=digest, layerCount=1)
        self.wb.write(db)
        before = self.wb.file.read_bytes()
        state = self.wb.state()
        for info in (fast.sync.summary(state), self.wb.act(dict(action="caseSummary", id=ident))):
            self.assertIn("导体层数不匹配", " ".join(info["modelPlan"]["issues"]["stackup"]))
            self.assertFalse(info["nativePlan"]["available"])
            self.assertIn("导体层数不匹配", info["nativePlan"]["reason"])
        row = next(x for x in state["cases"] if x["id"] == ident)
        self.assertFalse(row["readyToBuild"])
        with self.assertRaisesRegex(ValueError, "导体层数不匹配"):
            self.act("step", detail="旧版叠层回读", modelInputHash=state["task"]["modelInputHash"])
        with patch.object(fast.sync, "call", self.api), patch.object(fast, "_admitted_build") as admitted:
            with self.assertRaisesRegex(ValueError, "导体层数不匹配"):
                fast.run(8770, ident, state["revision"], state["task"]["modelInputHash"])
            admitted.assert_not_called()
        self.assertEqual(self.wb.file.read_bytes(), before)
        self.assertEqual(path.read_bytes(), raw)
        self.assertTrue(self.act("stackupUpload", **flow.upload())["nativePlan"]["available"])

    def test_native_preflight_rejects_actual_cut_before_aedt_even_when_board_index_matches(self):
        from contextlib import nullcontext
        from unittest.mock import Mock
        with patch.object(sys, "path", [str(HERE), *sys.path]):
            import fast_edb
            import board_jobs
            db, watch = Mock(), Mock()
            db.active_cell.GetName.return_value = self.task["design"]
            db.stackup.signal_layers = ["TOP", "BOTTOM"]
            watch.launch.side_effect = AssertionError("禁止启动 AEDT")
            with fast.workspace(self.folder) as out, patch.object(board_jobs, "prepare_native_runtime"), \
                    patch.object(fast_edb, "_open", return_value=nullcontext(db)) as opened:
                with self.assertRaisesRegex(ValueError, "导体层数不匹配.*裁剪 AEDB 2 层.*XML 1 层"):
                    fast.native_build(self.task, out, watch)
                opened.assert_called_once_with(out / "Initial.aedb", fast.VERSION, readonly=True)
                watch.launch.assert_not_called()
                db.save.assert_not_called()
                self.assertEqual(self.cut.read_bytes(), b"source")
                self.assertFalse((out / "Initial.aedt").exists())
                db.stackup.signal_layers = ["TOP"]
                check = fast_edb.preflight_stackup(out / "Initial.aedb", out / "stackup.xml",
                                                   self.task["design"], fast.VERSION)
                self.assertEqual(check["aedbSignalCount"], check["xml"]["signal"])
                with self.assertRaisesRegex(ValueError, "设计与裁剪记录不符"):
                    fast_edb.preflight_stackup(out / "Initial.aedb", out / "stackup.xml", "other", fast.VERSION)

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
            self.assertEqual(result["caseRevision"], self.case_rev + 1)
            self.assertEqual(json.loads(Path(result["report"]).read_bytes())["buildCaseRevision"], self.case_rev)
            with self.assertRaises(ValueError):
                fast.run(*self.args)
        t = self.wb.state()["task"]
        self.assertEqual((t["phase"], len(t["steps"]), t["model"]), (1, 7, result["model"]))
        self.assertFalse(t.get("signed"))
        self.assertFalse(self.wb.state()["nativePlan"]["available"])
        self.assertTrue(Path(result["report"]).exists())
        self.assertEqual(self.cut.read_bytes(), b"source")
        workflow.check_source(t, Path(result["model"]))
        model = Path(t["model"])
        db = model.with_suffix(".aedb") / "edb.def"
        args = dict(version=t["version"], model=t["model"], cycleId=t["cycleId"])
        model.write_bytes(b"reviewed")
        signed = self.act("approve", **args, sha256={"Initial.aedt": "forged"})["task"]
        self.assertEqual((signed["phase"], signed["verification"]), (2, "reviewed"))
        self.assertEqual(signed["generatedSha256"], t["sha256"])
        self.assertEqual(signed["sha256"]["Initial.aedt"], fast.digest(model))
        self.assertEqual(signed["history"][-1]["changedFiles"], ["Initial.aedt"])
        workflow.check_source(signed, model)
        db.write_bytes(b"fewer layers")
        with self.assertRaisesRegex(ValueError, "重新审模"):
            workflow.check_source(signed, model)
        self.act("back")
        again = self.act("approve", **args)
        workflow.check_source(again["task"], model)
        signoff = fast.sync.summary(again)["signoff"]
        self.assertEqual(signoff["generatedSha256"], t["sha256"])
        self.assertEqual(signoff["signedSha256"]["Initial.aedb/edb.def"], fast.digest(db))
        self.assertEqual(len(signoff["changedFiles"]), 2)
        returned = self.act("return", step=1, detail="换叠层")
        self.assertTrue(returned["nativePlan"]["available"])
        self.assertNotIn("generatedSha256", returned["task"])
        self.assertEqual(returned["task"]["reviewHistory"][-1]["sha256"], signoff["signedSha256"])

    def test_review_rejects_wrong_binding_locked_incomplete_or_changing_model(self):
        with patch.object(fast.sync, "call", self.api), patch.object(fast, "build", self.fake_build):
            fast.run(*self.args)
        t = self.wb.state()["task"]
        model = Path(t["model"])
        db = model.with_suffix(".aedb") / "edb.def"
        args = dict(version=t["version"], model=t["model"], cycleId=t["cycleId"])
        before = self.wb.file.read_bytes()
        for change in (dict(cycleId=10), dict(model="other.aedt"), dict(version="Build-000000000000")):
            with self.assertRaises(ValueError):
                self.act("approve", **{**args, **change})
        lock = model.with_suffix(".aedt.lock")
        lock.touch()
        with self.assertRaisesRegex(ValueError, "关闭"):
            self.act("approve", **args)
        lock.unlink()
        original = db.read_bytes()
        db.unlink()
        for missing in (True, False):
            if not missing:
                db.touch()
            with self.assertRaises(ValueError):
                self.act("approve", **args)
        db.write_bytes(original)
        real = fast.artifacts
        def changed(folder):
            result = real(folder)
            db.write_bytes(b"incomplete save")
            return result
        with patch.object(fast, "artifacts", changed), self.assertRaisesRegex(ValueError, "签收过程中"):
            self.act("approve", **args)
        self.assertEqual(self.wb.file.read_bytes(), before)
        db.write_bytes(original)
        signed = self.act("approve", **args)["task"]
        self.assertEqual(signed["verification"], "native")
        self.assertEqual(signed["sha256"], t["sha256"])

    def test_dsh_binding_rejects_mixed_claim_stale_target_and_rollback(self):
        case_rev = self.case_rev
        with patch.object(fast.sync, "call", self.api), patch.object(fast, "_admitted_build") as admitted:
            with self.assertRaisesRegex(ValueError, "混用"):
                fast.run(*self.args, claim_key="a"*64, case_revision=case_rev)
            with self.assertRaisesRegex(ValueError, "版本已改变"):
                fast.run(self.args[0], self.args[1], self.args[2] + 1, self.args[3], case_revision=case_rev)
            # 同值保存会重写 XML 并追加历史，输入摘要不变也必须拒绝旧草稿。
            saved = self.act("modelInputs", key="drill", values=self.task["modelInputs"]["drill"])
            self.assertEqual(saved["task"]["modelInputsSha256"], self.task["modelInputsSha256"])
            self.assertEqual(saved["task"]["modelInputHash"], self.args[3])
            with self.assertRaisesRegex(ValueError, f"版本已改变.*caseRevision={case_rev + 1}.*modelInputHash={self.args[3]}"):
                fast.run(*self.args, case_revision=case_rev)
            admitted.assert_not_called()

    def test_change_during_run_and_bad_readback_do_not_commit(self):
        for issue in ("revision", "partial", "validate", "solve", "digest", "corrupt", "input", "rebind"):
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
                    if not body or body["action"] != "builtModel":
                        return self.api(port, body)
                    if issue in ("revision", "rebind"):
                        self.act("note", detail="任务变化")
                    if issue == "rebind":
                        body["buildCaseRevision"] += 1  # 不允许只改请求中的版本复用旧报告。
                    if issue == "input":
                        body["modelInputHash"] = "a" * 64
                    if issue == "digest":
                        body["reportSha256"] = "b" * 64
                    if issue == "corrupt":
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
