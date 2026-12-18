"""本机自动求解的单意图、进程和回执保护。全程临时目录和模拟原生接口。"""
from contextlib import ExitStack, redirect_stdout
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
            sweep = Obj(name="W", props={"Sweeps": {"Data": "LINC 0GHz 1GHz 21"}}, is_solved=True)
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
            sweep.is_solved = False
            with self.assertRaisesRegex(ValueError, "指定扫频"):
                local._native(entry, row, row.update, recheck)
            self.assertEqual(desktop.release_desktop.call_count, 3)


if __name__ == "__main__":
    unittest.main()
