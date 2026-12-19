"""本机自动求解的单意图、进程和回执保护。全程临时目录和模拟原生接口。"""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), str(HERE / "tests"), *sys.path]):
    import agent_run
    import local_solve as local
    from test_via_queue import prepared

real_native, real_spawn = local._native, local._spawn


class Example(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.wb = local.workflow.Workbench(Path(folder) / "work")
        self.stack.enter_context(patch.object(sys, "path", [str(HERE), str(HERE / "tests"), *sys.path]))

    def prepare(self, candidate=False):
        ident, _, ticket, _, self.entry = prepared(self.wb.root, "local", candidate=candidate)
        self.args = self.wb, ident, ticket
        db = self.wb.read()
        t = db["tasks"][ident]
        t["automation"] = dict(**agent_run._binding(t), mode="local", state="running", runId="a" * 32,
                               signedHash=agent_run.digest(Path(t["model"])), design="Test", setup="S", sweep="W")
        for event in (t["intent"], t["attempts"][-1]):
            event.update(autoBaseline=True, autoRunId=t["automation"]["runId"], entry=str(self.entry),
                         entryHash=agent_run.digest(self.entry), baselineDesign="Test", baselineSetup="S",
                         baselineSweep="W")
        self.wb.write(db)

    def task(self):
        return self.wb.read()["tasks"][self.args[1]]


class TestLocalSolve(Example):
    def setUp(self):
        super().setUp()
        self.spawn = self.stack.enter_context(patch.object(local, "_spawn", return_value=os.getpid()))
        self.native = self.stack.enter_context(patch.object(local, "_native", side_effect=self.solve))
        self.stack.enter_context(patch.object(local.capacity, "running", side_effect=lambda pid: pid == os.getpid()))

    def solve(self, entry, row, mark, recheck):
        self.assertNotEqual(entry, self.entry)
        self.assertEqual(entry.read_bytes(), self.entry.read_bytes())
        self.assertFalse((entry.parent / "unrelated.txt").exists())
        recheck()
        mark(desktopPid=123456789, step="求解")
        entry.write_bytes(b"saved solved copy")
        out = entry.with_suffix(".aedtresults")
        (out / "nested").mkdir(parents=True)
        (out / "data").write_bytes(b"synthetic result")

    def test_one_shot_dispatch_then_verify_receipt(self):
        self.prepare()
        self.assertEqual(local.run(*self.args)["state"], "PREPARED")
        self.spawn.assert_not_called()
        first = local.run(*self.args, dispatch=True)
        self.assertEqual(first["state"], "RUNNING")
        self.assertEqual(first, local.run(*self.args, dispatch=True))
        self.assertEqual(self.task()["used"], 0)
        with self.assertRaises(ValueError):
            local.completed(self.wb, self.task())
        self.assertEqual(local._worker(*self.args), 0)
        status = local.run(*self.args, dispatch=True)
        self.assertEqual(status["state"], "SUCCEEDED")
        self.spawn.assert_called_once()
        self.native.assert_called_once()
        with self.assertRaises(ValueError):
            local._worker(*self.args)
        t = self.task()
        entry = local.completed(self.wb, t)
        self.assertEqual(entry.name, self.entry.name)
        self.assertEqual(entry.parent, Path(status["resultDir"]))
        self.assertEqual(self.entry.read_bytes(), b"synthetic project")
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])
        row = local.receipt(self.wb, t, t["submission"])
        self.assertEqual(row["resultDirs"], [".", "nested"])
        self.assertEqual(list(row["resultStamps"]), ["data"])
        self.assertEqual(row["receiptHash"], t["submission"]["localReceiptHash"])
        rec = entry.parent.parent / "local-solve.json"
        rec.write_bytes(rec.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "回执已改变"):
            local.receipt(self.wb, t, t["submission"])

    def test_candidate_capacity_waiting_does_not_consume_budget(self):
        self.prepare(candidate=True)
        with patch.object(local.capacity, "acquire", return_value=False):
            self.assertEqual(local.run(*self.args, dispatch=True)["state"], "WAITING")
        self.assertEqual(self.task()["used"], 0)
        self.spawn.assert_not_called()
        local.run(*self.args, dispatch=True)
        self.assertEqual(local._worker(*self.args), 0)
        self.assertEqual(local.run(*self.args, dispatch=True)["state"], "SUCCEEDED")
        self.assertEqual(self.task()["used"], 1)
        self.spawn.assert_called_once()

    def test_changed_entry_and_config_and_pause_reject_before_launch(self):
        self.prepare()
        src = self.entry.read_bytes()
        self.entry.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "工程已变化"):
            local.run(*self.args, dispatch=True)
        self.entry.write_bytes(src)
        with patch.object(local.configs, "inspect_config", return_value={"ready": False}):
            with self.assertRaisesRegex(ValueError, "配置"):
                local.run(*self.args, dispatch=True)
        db = self.wb.read()
        db["tasks"][self.args[1]]["mode"] = "paused"
        self.wb.write(db)
        with self.assertRaisesRegex(ValueError, "暂停"):
            local.run(*self.args, dispatch=True)
        self.spawn.assert_not_called()

    def test_pause_while_copying_stops_before_aedt(self):
        self.prepare()
        local.run(*self.args, dispatch=True)
        db = self.wb.read()
        db["tasks"][self.args[1]]["automation"]["state"] = "paused"
        self.wb.write(db)
        with patch.object(local.traceback, "print_exc"):
            self.assertEqual(local._worker(*self.args), 1)
        self.native.assert_not_called()
        self.assertEqual(local.run(*self.args, dispatch=True)["state"], "FAILED")
        self.spawn.assert_called_once()
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])

    def test_lost_worker_or_hung_rpc_never_relaunch(self):
        self.prepare()
        first = local.run(*self.args, dispatch=True)
        rec = Path(first["entry"]).parent.parent / "local-solve.json"
        row = json.loads(rec.read_bytes())
        with patch.object(local.time, "time", return_value=row["updated"] + 601):
            self.assertEqual(local.run(*self.args, dispatch=True)["state"], "UNKNOWN")
        with patch.object(local.capacity, "running", return_value=False):
            self.assertEqual(local.run(*self.args, dispatch=True)["state"], "UNKNOWN")
        self.spawn.assert_called_once()
        with self.assertRaises(ValueError):
            local.completed(self.wb, self.task())

    def test_native_failure_or_missing_results_is_not_success(self):
        self.prepare()
        local.run(*self.args, dispatch=True)
        self.native.side_effect = lambda *args: None
        with patch.object(local.traceback, "print_exc"):
            self.assertEqual(local._worker(*self.args), 1)
        self.assertEqual(local.run(*self.args, dispatch=True)["state"], "FAILED")
        with self.assertRaises(ValueError):
            local.completed(self.wb, self.task())
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])

    def test_modified_solve_results_do_not_count_as_original(self):
        self.prepare()
        local.run(*self.args, dispatch=True)
        self.assertEqual(local._worker(*self.args), 0)
        t = self.task()
        entry = local.completed(self.wb, t)
        (entry.with_suffix(".aedtresults") / "data").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "原生求解结果"):
            local.completed(self.wb, t)

    def test_spawn_failed_does_not_charge_or_run(self):
        self.prepare(candidate=True)
        self.spawn.side_effect = OSError("unavailable")
        with self.assertRaises(OSError):
            local.run(*self.args, dispatch=True)
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])
        self.assertIsNone(self.task()["submission"])
        self.assertEqual(self.task()["used"], 0)
        self.native.assert_not_called()

    def interrupted(self, *, candidate=False, state="RUNNING", control=None):
        self.prepare(candidate)
        status = local.run(*self.args, dispatch=True)
        entry = Path(status["entry"])
        local._copy(self.entry, entry, agent_run.digest(self.entry))
        rec = entry.parent.parent / "local-solve.json"
        local._write(rec, json.loads(rec.read_bytes()), state=state, step="求解",
                     workerPid=10101119, desktopPid=10101120)
        if control:
            self.wb.act(dict(action=control, id=self.args[1], revision=self.wb.read()["revision"]))
        return rec, entry

    def release_event(self):
        state = self.wb.state()
        hint = state["localInterruption"]
        self.assertTrue(hint["reason"])
        return dict(action="releaseInterrupted", id=self.args[1], revision=state["revision"],
                    intentId=hint["intentId"], jobId=hint["jobId"], receiptHash=hint["receiptHash"])

    def test_one_click_releases_dead_running_baseline_and_only_its_own_capacity(self):
        rec, entry = self.interrupted()
        entry.with_suffix(".aedt.lock").write_bytes(b"stale")
        (entry.with_suffix(".aedb") / "edb.lock").touch()
        entry.with_suffix(".aedtresults").mkdir()
        (entry.with_suffix(".aedtresults") / "data").write_bytes(b"partial result")
        rec.with_name("local-solve.log").write_bytes(b"interrupted")
        def files():
            return {p: p.read_bytes() for p in rec.parent.rglob("*") if p.is_file()}
        before = files()
        self.assertTrue(local.capacity.acquire(self.wb.root, "another-job", "another-task", "solve"))
        self.assertEqual(local.run(*self.args)["state"], "UNKNOWN")
        import sync
        view = self.wb.state()
        self.assertIn("一键解除中断", sync.summary(view)["next"])
        self.assertIn("仅核对", view["baselinePlan"]["prompt"])
        event = self.release_event()
        self.assertEqual(event["receiptHash"], local.workflow.sha(rec))
        old = self.task()
        self.assertEqual(event["jobId"], old["submission"]["jobId"])
        self.assertEqual(event["intentId"], self.args[2])
        result = self.wb.act(event)
        t = result["task"]
        self.assertEqual(result["revision"], event["revision"] + 1)
        self.assertFalse(result.get("localInterruption"))
        self.assertEqual([x["key"] for x in local.capacity.snapshot(self.wb.root)["entries"]], ["another-job"])
        self.assertEqual((t["phase"], t["mode"], t["automation"]["state"], t["used"]),
                         (3, "active", "interrupted", 0))
        self.assertIsNone(t["submission"])
        self.assertIsNone(t["intent"])
        self.assertEqual(t["attempts"][-1]["status"], "aborted")
        self.assertEqual(t["attempts"][-1]["jobId"], event["jobId"])
        self.assertEqual(t["attempts"][-1]["interruptedReceiptHash"], event["receiptHash"])
        for key in ("signed", "model", "frozen", "frozenValues", "frozenHash", "best", "rounds", "cycleId"):
            self.assertEqual(t[key], old[key])
        self.assertEqual(files(), before)
        for call in (lambda: self.wb.act(event), lambda: self.wb.act(dict(event, revision=result["revision"])),
                     lambda: local._worker(*self.args), lambda: local.run(*self.args, dispatch=True)):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(result["baselinePlan"]["kind"], "start")
        fresh = self.wb.act(dict(action="autoStart", id=t["id"], revision=result["revision"],
                                 execution="local", design="Test", setup="S", sweep="W", **agent_run._binding(t)))
        self.assertNotEqual(fresh["task"]["intent"]["intentId"], event["intentId"])
        self.assertEqual(fresh["task"]["intent"]["number"], 0)
        self.assertEqual(fresh["task"]["used"], 0)
        self.spawn.assert_called_once()
        self.native.assert_not_called()

    def test_one_click_from_pause_aborts_trial_without_refund_or_losing_best(self):
        self.interrupted(candidate=True, state="UNKNOWN", control="pause")
        old = self.task()
        self.assertEqual(old["used"], 1)
        result = self.wb.act(self.release_event())
        t = result["task"]
        self.assertEqual((t["phase"], t["mode"], t["automation"]["state"]), (4, "active", "interrupted"))
        for key in ("best", "rounds", "used", "signed", "frozen"):
            self.assertEqual(t[key], old[key])
        self.assertEqual(t["resumeVersion"], old["best"]["version"])
        self.assertEqual(t["trial"], [])
        self.assertIsNone(t["adjustment"])
        self.assertIsNone(t["observation"])
        self.assertIsNone(t["submission"])
        self.assertEqual(t["attempts"][-1]["status"], "aborted")
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])
        self.spawn.assert_called_once()
        self.native.assert_not_called()

    def test_one_click_handles_failed_receipt_after_takeover_with_capacity_already_released(self):
        rec, _ = self.interrupted(state="FAILED", control="manual")
        before = rec.read_bytes()
        local.capacity.release(self.wb.root, self.task()["submission"]["jobId"])
        t = self.wb.act(self.release_event())["task"]
        self.assertEqual(t["mode"], "active")
        self.assertEqual(t["attempts"][-1]["status"], "aborted")
        self.assertIsNone(t["submission"])
        self.assertEqual(before, rec.read_bytes())
        self.spawn.assert_called_once()

    def test_release_rechecks_each_pid_and_rejects_a_hung_but_live_job(self):
        rec, _ = self.interrupted()
        event = self.release_event()
        before = self.wb.read()
        row = json.loads(rec.read_bytes())
        for alive in ({row["desktopPid"]}, {row["workerPid"]}, {row["workerPid"], row["desktopPid"]}):
            with self.subTest(alive=alive), patch.object(local.capacity, "running", side_effect=alive.__contains__), \
                 patch.object(local.time, "time", return_value=row["updated"] + 90000):
                self.assertEqual(local.run(*self.args)["state"], "UNKNOWN")
                self.assertFalse(self.wb.state().get("localInterruption"))
                with self.assertRaises(ValueError):
                    self.wb.act(event)
        self.assertEqual(before, self.wb.read())
        self.assertEqual(len(local.capacity.snapshot(self.wb.root)["entries"]), 1)

    def test_release_refuses_capacity_rebound_to_another_task_or_kind(self):
        self.interrupted()
        event = self.release_event()
        before = self.wb.read()
        key = event["jobId"]
        for ident, kind in (("other-task", "solve"), (event["id"], "build")):
            local.capacity.release(self.wb.root, key)
            self.assertTrue(local.capacity.acquire(self.wb.root, key, ident, kind))
            with self.subTest(ident=ident, kind=kind), self.assertRaises(ValueError):
                self.wb.act(event)
            self.assertEqual(self.wb.read(), before)
            slot, = local.capacity.snapshot(self.wb.root)["entries"]
            self.assertEqual((slot["id"], slot["kind"], slot["key"]), (ident, kind, key))

    def test_release_preserves_capacity_on_record_failure_and_missing_desktop_pid(self):
        rec, _ = self.interrupted()
        event = self.release_event()
        before = self.wb.read()
        with patch.object(self.wb, "write", side_effect=OSError("read only")), self.assertRaises(ValueError):
            self.wb.act(event)
        self.assertEqual(self.wb.read(), before)
        self.assertEqual(local.capacity.snapshot(self.wb.root)["entries"][0]["key"], event["jobId"])
        row = json.loads(rec.read_bytes())
        local._write(rec, row, desktopPid=None)
        self.assertFalse(self.wb.state().get("localInterruption"))
        local._write(rec, row, step="复制工程")
        self.assertTrue(self.wb.state()["localInterruption"])

    def test_release_requires_current_task_revision_job_and_unmodified_receipt(self):
        rec, _ = self.interrupted()
        event = self.release_event()
        before = self.wb.read()
        for key, value in (("id", "b"*14), ("revision", event["revision"]-1), ("intentId", "b"*32),
                           ("jobId", "local-"+"b"*32), ("receiptHash", "b"*64)):
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.wb.act(dict(event, **{key: value}))
        rec.write_bytes(rec.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.wb.act(event)
        for fields in (dict(state="SUCCEEDED"), dict(state="FAILED", id="b"*14)):
            local._write(rec, json.loads(rec.read_bytes()), **fields)
            self.assertFalse(self.wb.state().get("localInterruption"))
            with self.assertRaises(ValueError):
                self.wb.act(dict(event, receiptHash=local.workflow.sha(rec)))
        self.assertEqual(before, self.wb.read())
        self.assertEqual(len(local.capacity.snapshot(self.wb.root)["entries"]), 1)

    def test_release_rejects_claim_and_managed_queue_even_with_matching_local_receipt(self):
        self.interrupted()
        event = self.release_event()
        ident = event["id"]
        for scenario in ("claim", "managed", "queue"):
            db = self.wb.read()
            db["claims"] = {}
            t = db["tasks"][ident]
            t["submission"]["queueManaged"] = scenario == "managed"
            t["automation"]["mode"] = "jobqueue" if scenario == "queue" else "local"
            if scenario == "claim":
                db["claims"][ident] = dict(owner="other", digest="a"*64)
            self.wb.write(db)
            with self.subTest(scenario=scenario):
                self.assertFalse(self.wb.state().get("localInterruption"))
                with self.assertRaises(ValueError):
                    self.wb.act(event)
                self.assertEqual(self.task()["submission"]["jobId"], event["jobId"])
        self.assertEqual(len(local.capacity.snapshot(self.wb.root)["entries"]), 1)

    def legacy_failure(self, candidate=False):
        self.prepare(candidate)
        status = local.run(*self.args, dispatch=True)
        entry = Path(status["entry"])
        folder = entry.parent.parent
        local._copy(self.entry, entry, agent_run.digest(self.entry))
        entry.with_suffix(".aedtresults").mkdir()
        (entry.with_suffix(".aedtresults") / "network").write_bytes(b"synthetic existing result")
        rec = folder / "local-solve.json"
        row = json.loads(rec.read_bytes())
        local._write(rec, row, state="FAILED", workerPid=10101119, desktopPid=10101120, step="本机求解中断")
        (folder / "local-solve.log").write_bytes(
            b"  and any(s.is_solved for setup in app.setups\n"
            b"AttributeError: 'Setup3DLayout' object has no attribute 'post'\n")
        local.capacity.release(self.wb.root, status["jobId"])
        return rec, entry

    def test_recover_keeps_receipt_identity_and_does_not_copy_submit_or_solve(self):
        rec, entry = self.legacy_failure(candidate=True)
        original = rec.read_bytes()
        db = self.wb.read()
        self.assertEqual(self.task()["used"], 1)
        self.assertTrue(local.run(*self.args, dispatch=True)["canRecover"])
        self.assertEqual(self.spawn.call_count, 1)

        def verify(path, row, mark, recheck):
            self.assertEqual(entry, path)
            self.assertTrue(row["recoveryOf"])
            mark(desktopPid=10101121, sweepEvidence=dict(solution="S : W", points=1341))

        self.native.side_effect = verify
        with patch.object(local, "_copy", side_effect=AssertionError("不可复制覆盖")), \
             patch.object(local.workflow, "submit", side_effect=AssertionError("不可重投")):
            first = local.run(*self.args, recover=True)
            self.assertEqual(first["state"], "RUNNING")
            self.assertEqual(local.run(*self.args, recover=True), first)
            self.assertEqual(local._worker(*self.args), 0)
            self.assertEqual(local.run(*self.args, recover=True)["state"], "SUCCEEDED")
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.wb.read(), db)
        self.assertEqual(rec.with_name("local-solve.failed.json").read_bytes(), original)
        self.assertEqual(local.completed(self.wb, self.task()), entry)
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])

    def test_recovery_rejects_unrelated_failure_live_process_lock_or_changed_input(self):
        rec, entry = self.legacy_failure()
        raw = rec.read_bytes()
        log = rec.with_name("local-solve.log")
        tail = log.read_bytes()
        log.write_bytes(b"Setup1 solved correctly")
        self.assertEqual(local.run(*self.args, recover=True)["state"], "FAILED")
        log.write_bytes(tail)
        with patch.object(local.capacity, "running", return_value=True), self.assertRaisesRegex(ValueError, "进程"):
            local.run(*self.args, recover=True)
        lock = entry.with_suffix(".aedt.lock")
        lock.touch()
        with self.assertRaisesRegex(ValueError, "锁"):
            local.run(*self.args, recover=True)
        lock.unlink()
        entry.write_bytes(b"unrelated")
        with self.assertRaisesRegex(ValueError, "原求解副本"):
            local.run(*self.args, recover=True)
        self.assertEqual(rec.read_bytes(), raw)
        self.native.assert_not_called()
        self.assertEqual(self.spawn.call_count, 1)

    def mock_layout(self, entry):
        desktop = Mock(aedt_process_id=12345, launched_by_pyaedt=True)
        app = Mock(project_file=str(entry), design_name="Test", desktop_class=desktop)
        app.odesktop.GetMessages.return_value = []
        app.setup_names = ["S"]
        sweep = Obj(name="W", props={"Sweeps": {"Data": "LINC 0GHz 67GHz 1341"}})
        app.setups = [Obj(name="S", props={}, sweeps=[sweep])]
        app.post.available_report_quantities.return_value = ["S(P1,P1)"]
        api = Obj(Hfss3dLayout=Mock(return_value=app), settings=Obj(),
                  desktop=Obj(subprocess=Obj(), Desktop=Mock(return_value=desktop)))
        self.stack.enter_context(patch.dict(sys.modules, {"ansys.aedt.core": api}))
        self.native.side_effect = real_native
        return app

    def test_recovery_can_read_1341_points_without_analyze_or_save(self):
        rec, entry = self.legacy_failure()
        before = rec.read_bytes()
        snapshot = self.wb.read()
        app = self.mock_layout(entry)
        app.export_touchstone.return_value = False
        app.post.get_solution_data.return_value = Obj(primary_sweep="Freq", units_sweeps={"Freq": "GHz"},
            get_expression_data=lambda expr, formula: ([i/20 for i in range(1341)], [.01]*1341))
        local.run(*self.args, recover=True)
        self.assertEqual(local._worker(*self.args), 0)
        status = local.run(*self.args)
        self.assertEqual(status["state"], "SUCCEEDED")
        self.assertEqual(status["sweepEvidence"], dict(solution="S : W", expression="S(P1,P1)",
                                                        points=1341, startGHz=0., stopGHz=67.))
        app.analyze_setup.assert_not_called()
        app.save_project.assert_not_called()
        self.assertEqual(self.wb.read(), snapshot)
        self.assertEqual(rec.with_name("local-solve.failed.json").read_bytes(), before)
        self.assertEqual(local.completed(self.wb, self.task()), entry)

    def test_new_failure_after_save_and_recovery_blocked_by_pause(self):
        self.prepare()
        local.run(*self.args, dispatch=True)
        def fail_after_save(entry, row, mark, recheck):
            self.solve(entry, row, mark, recheck)
            mark(probeFailed=True)
            raise ValueError("读取扫频失败")
        self.native.side_effect = fail_after_save
        with patch.object(local.traceback, "print_exc"):
            self.assertEqual(local._worker(*self.args), 1)
        self.assertTrue(local.run(*self.args)["canRecover"])
        db = self.wb.read()
        db["tasks"][self.args[1]]["mode"] = "paused"
        self.wb.write(db)
        with self.assertRaisesRegex(ValueError, "暂停"):
            local.run(*self.args, recover=True)
        self.spawn.assert_called_once()

    def test_recovery_cannot_accept_an_unreadable_sweep_or_retry_it(self):
        rec, _ = self.legacy_failure()
        self.native.side_effect = ValueError("指定扫频无结果")
        local.run(*self.args, recover=True)
        with patch.object(local.traceback, "print_exc"):
            self.assertEqual(local._worker(*self.args), 1)
        self.assertEqual(local.run(*self.args, recover=True)["state"], "FAILED")
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.task()["used"], 0)
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])
        self.assertTrue(rec.with_name("local-solve.failed.json").exists())
        with self.assertRaises(ValueError):
            local.completed(self.wb, self.task())
        self.assertEqual(self.task()["submission"]["intentId"], self.args[2])
        self.native.assert_called_once()

    def failed_211(self, candidate=False):
        """按 2.1.1 留下的实际字段构造现场，不调用新版 --recover。"""
        rec, entry = self.legacy_failure(candidate)
        original = rec.with_name("local-solve.failed.json")
        original.write_bytes(rec.read_bytes())
        row = json.loads(original.read_bytes())
        local._write(rec, row, recoveryOf=local.workflow.sha(original), recoveryInput=agent_run.digest(entry),
                     probeFailed=True, workerPid=10101121, desktopPid=10101122,
                     step="原单核验失败，保留原回执，检查 local-recovery.log，禁止重发")
        rec.with_name("local-recovery.log").write_bytes(
            ('  File "solve_probe.py", in verify\r\n'
             'ValueError: S : W 原生取数核验失败，保留已有解并核对原单，勿重投。'
             '未返回可核对的 Freq 频率轴\r\n').encode())
        return rec, entry

    def test_reprobe_211_via_cli_reads_touchstone_once_and_preserves_original_job(self):
        rec, entry = self.failed_211()
        before = self.wb.read()
        history = {p: p.read_bytes() for p in rec.parent.iterdir() if p.is_file() and p != rec}
        failed = rec.read_bytes()
        failed_hash = local.workflow.sha(rec)
        app = self.mock_layout(entry)
        app.post.get_solution_data.return_value = False

        def spawn(argv, **options):
            self.assertEqual(argv[-1], "--worker")
            options["stdout"].write(b"reprobe")
            return Obj(pid=os.getpid())

        def export(*, setup, sweep, output_file, renormalization):
            rows = (f"{i / 20}" + " 0.01 0" * 16 + "\n" for i in range(1341))
            with Path(output_file).open("x", encoding="ascii") as out:
                out.write("! Design: Test\n# GHz S RI R 50\n")
                out.writelines(rows)
            return output_file

        app.export_touchstone.side_effect = export
        for flags in ({}, {"recover": True}, {"dispatch": True}):
            status = local.run(*self.args, **flags)
            self.assertTrue(status["canReprobe"])
            self.assertFalse(status.get("canRecover"))
        self.spawn.assert_called_once()
        args = ["local_solve.py", "--root", str(self.wb.root), "--id", self.args[1],
                "--intent", self.args[2], "--reprobe"]
        for flag in ("--dispatch", "--recover", "--worker"):
            with patch.object(sys, "argv", [*args, flag]), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                local.main()
        self.spawn.side_effect = real_spawn
        with patch.object(local, "_copy", side_effect=AssertionError("不可复制覆盖")), \
             patch.object(local.workflow, "submit", side_effect=AssertionError("不可重投")), \
             patch.object(local.subprocess, "Popen", side_effect=spawn), \
             patch.object(sys, "argv", args), redirect_stdout(StringIO()) as out:
            self.assertEqual(local.main(), 0)
            running = json.loads(out.getvalue())
            self.assertEqual(running["state"], "RUNNING")
            self.assertEqual(rec.with_name("local-reprobe.log").read_bytes(), b"reprobe")
            self.assertEqual(local.run(*self.args, reprobe=True), running)
            self.assertEqual(local._worker(*self.args), 0)
        status = local.run(*self.args, reprobe=True)
        self.assertEqual(status["state"], "SUCCEEDED")
        evidence = status["sweepEvidence"]
        self.assertEqual(evidence["method"], "export_touchstone")
        self.assertRegex(evidence["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual([evidence[k] for k in ("solution", "points", "startGHz", "stopGHz")],
                         ["S : W", 1341, 0., 67.])
        app.export_touchstone.assert_called_once()
        export_args = app.export_touchstone.call_args.kwargs
        self.assertEqual((export_args["setup"], export_args["sweep"]), ("S", "W"))
        self.assertIs(export_args["renormalization"], False)
        self.assertFalse(Path(export_args["output_file"]).exists())
        app.post.get_solution_data.assert_not_called()
        app.odesign.ValidateCircuit.assert_not_called()
        app.analyze_setup.assert_not_called()
        app.save_project.assert_not_called()
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.wb.read(), before)
        self.assertEqual(local.completed(self.wb, self.task()), entry)
        self.assertEqual(rec.with_name("local-solve.recovery-failed.json").read_bytes(), failed)
        row = json.loads(rec.read_bytes())
        self.assertEqual(row["recoveryOf"], json.loads(failed)["recoveryOf"])
        self.assertEqual(row["reprobeOf"], failed_hash)
        for path, original in history.items():
            self.assertEqual(path.read_bytes(), original)

    def test_reprobe_requires_known_211_error_and_matching_job_in_both_receipts(self):
        rec, _ = self.failed_211()
        row = json.loads(rec.read_bytes())
        log = rec.with_name("local-recovery.log")
        message = log.read_bytes()
        backup = rec.with_name("local-solve.failed.json")
        raw = backup.read_bytes()
        log.unlink()
        self.assertFalse(local.run(*self.args).get("canReprobe"))
        log.write_bytes(b"ValueError: Freq")
        self.assertFalse(local.run(*self.args).get("canReprobe"))
        log.write_bytes(message)
        prior = rec.with_name("local-reprobe.log")
        prior.touch()
        self.assertFalse(local.run(*self.args).get("canReprobe"))
        prior.unlink()
        for change in ({"probeFailed": False}, {"probeVersion": "2.1.2"}, {"reprobeOf": "a" * 64},
                     {"recoveryInput": {"other.aedt": "1" * 64}}, {"step": "AEDT 意外退出 1"}):
            local._write(rec, row.copy(), **change)
            self.assertFalse(local.run(*self.args).get("canReprobe"))
        local._write(rec, row)
        backup.write_bytes(raw + b" ")
        self.assertFalse(local.run(*self.args).get("canReprobe"))
        backup.write_text(json.dumps(dict(json.loads(raw), baselineSweep="Other")), encoding="utf-8")
        local._write(rec, row, recoveryOf=local.workflow.sha(backup))
        self.assertFalse(local.run(*self.args, reprobe=True).get("canReprobe"))
        self.spawn.assert_called_once()
        self.native.assert_not_called()

    def test_reprobe_stops_on_lock_process_change_or_pause_before_start(self):
        rec, entry = self.failed_211()
        before = rec.read_bytes()
        lock = entry.with_suffix(".aedt.lock")
        lock.touch()
        with self.assertRaisesRegex(ValueError, "锁"):
            local.run(*self.args, reprobe=True)
        lock.unlink()
        with patch.object(local.capacity, "running", return_value=True), self.assertRaisesRegex(ValueError, "进程"):
            local.run(*self.args, reprobe=True)
        data = entry.read_bytes()
        entry.write_bytes(b"different project")
        with self.assertRaises(ValueError):
            local.run(*self.args, reprobe=True)
        entry.write_bytes(data)
        with patch.object(local.capacity, "acquire", return_value=False):
            self.assertTrue(local.run(*self.args, reprobe=True)["canReprobe"])
        db = self.wb.read()
        db["tasks"][self.args[1]]["automation"]["state"] = "paused"
        self.wb.write(db)
        with self.assertRaisesRegex(ValueError, "暂停"):
            local.run(*self.args, reprobe=True)
        self.spawn.assert_called_once()
        self.assertEqual(rec.read_bytes(), before)

    def test_failed_reprobe_preserves_budget_and_never_retries(self):
        rec, _ = self.failed_211(candidate=True)
        before = self.wb.read()
        self.assertEqual(self.task()["used"], 1)
        failed = rec.read_bytes()
        self.native.side_effect = ValueError("无可核对的原始扫频")
        local.run(*self.args, reprobe=True)
        with patch.object(local.traceback, "print_exc"):
            self.assertEqual(local._worker(*self.args), 1)
        for flags in ({}, {"dispatch": True}, {"recover": True}, {"reprobe": True}):
            status = local.run(*self.args, **flags)
            self.assertEqual(status["state"], "FAILED")
            self.assertFalse(status.get("canReprobe") or status.get("canRecover"))
        self.assertEqual(rec.with_name("local-solve.recovery-failed.json").read_bytes(), failed)
        self.assertEqual(self.spawn.call_count, 2)
        self.native.assert_called_once()
        with self.assertRaises(ValueError):
            local.completed(self.wb, self.task())
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])
        self.assertEqual(self.wb.read(), before)

    def test_reprobe_worker_rechecks_recovery_backup_after_launch(self):
        rec, _ = self.failed_211()
        self.assertEqual(local.run(*self.args, reprobe=True)["state"], "RUNNING")
        backup = rec.with_name("local-solve.recovery-failed.json")
        backup.write_bytes(backup.read_bytes() + b" ")
        with patch.object(local.traceback, "print_exc"):
            self.assertEqual(local._worker(*self.args), 1)
        self.native.assert_not_called()
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])
        self.assertEqual(local.run(*self.args, reprobe=True)["state"], "FAILED")
        self.assertEqual(self.spawn.call_count, 2)


class TestWorkerCLI(Example):
    def test_spawn_worker_then_read_same_receipt_in_new_interpreter(self):
        self.prepare()
        # 隔离解释器禁用 site-packages。单独替换子进程的原生函数，保留工作台锁和回执通道。
        program = """
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv.pop(1)).parent))
import local_solve
def synthetic(entry, row, mark, recheck):
    recheck()
    mark(desktopPid=123456789)
    results = entry.with_suffix('.aedtresults')
    results.mkdir()
    (results / 'data').write_bytes(b'synthetic')
local_solve._native = synthetic
local_solve.capacity.running = lambda pid: pid == os.getpid()
raise SystemExit(local_solve.main())
"""
        children = []

        def spawn(argv, **options):
            self.assertEqual(Path(argv[4]), HERE / "local_solve.py")
            self.assertEqual(argv[-1], "--worker")
            proc = subprocess.Popen([argv[0], "-I", "-S", *argv[1:4], "-c", program, *argv[4:]], **options)
            children.append(proc)
            return proc

        launcher = Obj(Popen=spawn, DEVNULL=subprocess.DEVNULL, STDOUT=subprocess.STDOUT,
                       CREATE_NO_WINDOW=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        args = [str(HERE / "local_solve.py"), "--root", str(self.wb.root),
                "--id", self.args[1], "--intent", self.args[2]]
        with patch.object(local, "subprocess", launcher), redirect_stdout(StringIO()) as out:
            with patch.object(sys, "argv", [*args, "--dispatch"]):
                self.assertEqual(local.main(), 0)
            first = json.loads(out.getvalue())
            self.assertEqual(first["state"], "RUNNING")
            self.assertEqual(children[0].wait(timeout=20), 0)
            self.assertEqual(local.run(*self.args, dispatch=True)["state"], "SUCCEEDED")
            self.assertEqual(len(children), 1)
        status = subprocess.run([sys.executable, "-S", "-B", "-X", "utf8", *args],
                                capture_output=True, timeout=20, check=True)
        final = json.loads(status.stdout)
        self.assertEqual((final["state"], final["jobId"]), ("SUCCEEDED", first["jobId"]))
        self.assertEqual(self.task()["submission"]["jobId"], final["jobId"])
        self.assertFalse(local.capacity.snapshot(self.wb.root)["entries"])


class TestNativeContract(unittest.TestCase):
    def test_hfss_validates_then_solves_only_selected_setup_and_checks_sweep(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            stack.enter_context(patch.object(sys, "path", [str(HERE), *sys.path]))
            stack.enter_context(patch.object(local.capacity, "running", return_value=False))
            entry = Path(folder).resolve() / "tasks/case/measurements/ticket/solve/test.aedt"
            desktop = Mock(aedt_process_id=123, launched_by_pyaedt=True)
            app = Mock(project_file=str(entry), design_name="Test", desktop_class=desktop)
            app.odesktop.GetMessages.return_value = []
            class Sweep(Obj):
                @property
                def is_solved(self):
                    raise AttributeError("'Setup3DLayout' object has no attribute 'post'")
            sweep = Sweep(name="W", props={"Sweeps": {"Data": "LINC 0GHz 1GHz 21"}})
            app.post.available_report_quantities.return_value = ["S(P1,P1)"]
            app.post.get_solution_data.return_value = Obj(primary_sweep="Freq", units_sweeps={"Freq": "GHz"},
                get_expression_data=lambda expr, formula: ([0., .5, 1.], [.01, .02, .03]))
            app.setup_names = ["S"]
            app.setups = [Obj(name="S", props={}, sweeps=[sweep])]
            api = Obj(Hfss3dLayout=Mock(return_value=app), settings=Obj(),
                      desktop=Obj(subprocess=Obj(), Desktop=Mock(return_value=desktop)))
            stack.enter_context(patch.dict(sys.modules, {"ansys.aedt.core": api}))
            row = dict(jobId="test", baselineDesign="Test", baselineSetup="S", baselineSweep="W", cores=2)
            recheck = Mock()
            app.odesign.ValidateCircuit.return_value = 0
            with self.assertRaisesRegex(ValueError, "Validate"):
                local._native(entry, row, row.update, recheck)
            app.analyze_setup.assert_not_called()
            app.odesign.ValidateCircuit.return_value = 1
            local._native(entry, row, row.update, recheck)
            recheck.assert_called_once()
            app.analyze_setup.assert_called_once_with(name="S", cores=2, blocking=True)
            app.save_project.assert_called_once()
            self.assertEqual(row["sweepEvidence"]["solution"], "S : W")
            self.assertEqual(app.post.get_solution_data.call_args.kwargs["setup_sweep_name"], "S : W")
            calls = [c[0] for c in app.mock_calls]
            self.assertLess(calls.index("save_project"), calls.index("export_touchstone"))
            self.assertLess(calls.index("save_project"), calls.index("post.get_solution_data"))
            app.post.get_solution_data.return_value = None
            with self.assertRaisesRegex(ValueError, "取数核验"):
                local._native(entry, row, row.update, recheck)
            self.assertEqual(app.save_project.call_count, 2)
            self.assertTrue(row["probeFailed"])
            before = app.odesign.ValidateCircuit.call_count
            row["recoveryOf"] = "digest"
            with self.assertRaisesRegex(ValueError, "取数核验"):
                local._native(entry, row, row.update, recheck)
            self.assertEqual(app.odesign.ValidateCircuit.call_count, before)
            self.assertEqual(app.save_project.call_count, 2)
            self.assertEqual(app.analyze_setup.call_count, 2)
            self.assertEqual(desktop.release_desktop.call_count, 4)


if __name__ == "__main__":
    unittest.main()
