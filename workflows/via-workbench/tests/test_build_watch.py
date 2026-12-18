"""在独立进程复现 gRPC 等待、异常退出和正常收尾，不加载 Ansys。"""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(HERE), *sys.path]):
    import build_watch as watch
    import fast_model as fast
    import capacity


# 保留实际 stdin、stdout、venv 和桌面进程生命周期。仅替换原生 API。
SIMULATE = r"""
import os, subprocess, sys, time
from types import SimpleNamespace as Obj
import build_watch, fast_model

def simulate(t, out, watch):
    assert not any(os.getenv(n) for n in ('VIA_CASE_CLAIM_KEY','VIA_JOBQUEUE_TOKEN','PYAEDT_DESKTOP_PORT',
                                          'PYAEDT_PROCESS_ID','PYAEDT_DESKTOP_VERSION'))
    print('native stdout must not become a receipt')
    mode = t['design']
    if mode == 'python':
        os._exit(29)
    if mode == 'preflight':
        watch.step('只读核对裁剪板与 XML 导体层数','preflight')
        raise ValueError('导体层数不匹配，裁剪 AEDB 4 层，XML 6 层')
    watch.step('启动 AEDT 2026.1','startup')
    if mode == 'unknown':
        raise RuntimeError("启动状态未知")
    def spawn(args):
        assert args == ['ansysedt.exe', '-grpcsrv', 'fixture']
        script = ("import sys; sys.stdin.readline()" if mode == 'success'
                  else "import sys,time; time.sleep(.25); sys.exit(23)")
        return subprocess.Popen([sys.executable,'-c',script], stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def desktop(**kwargs):
        assert kwargs['new_desktop'] and kwargs['non_graphical'] and not kwargs['close_on_exit']
        proc = api.subprocess.Popen(['ansysedt.exe','-grpcsrv','fixture'])
        if mode == 'startup':
            time.sleep(14)
        return Obj(launched_by_pyaedt=True, aedt_process_id=proc.pid)
    original = Obj(Popen=spawn)
    api = Obj(subprocess=original, Desktop=desktop)
    watch.launch(api, '2026.1')
    assert api.subprocess is original
    watch.step('打开局部副本','active')
    if mode == 'success':
        watch.step('关闭 AEDT','closing')
        watch.process.communicate(b'end\n',timeout=4)
        watch.step('独立回读最终 AEDB','closed')
        return dict(validated=True, solved=False, sample='长回读'*60000)
    if mode == 'locked':
        (out/'Initial.aedt.lock').touch()
    if mode == 'stackup':
        watch.step('导入叠层','stackup')
        (out/'Initial.aedt.lock').touch()
    if mode == 'edb':
        watch.step('写入并复核深孔、背钻和焊球','edb')
        time.sleep(3.7)
        (out/'edb-finished').touch()
        raise RuntimeError('结束独立写入')
    time.sleep(14)

fast_model.native_build = simulate
sys.exit(build_watch.worker())
"""


class BuildWatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "tasks" / "abcd"
        self.folder.mkdir(parents=True)
        self.task = dict(id="abcd", directory=str(self.folder), mode="active", modelInputHash="abc")
        self.steps = []

    def simulate(self, mode):
        self.task["design"] = mode
        launch = subprocess.Popen

        def spawn(cmd, **kwargs):
            self.assertEqual(Path(cmd[-1]).name, "build_watch.py")
            return launch([*cmd[:-1], "-c", SIMULATE], cwd=HERE, **kwargs)

        with patch.object(watch.subprocess, "Popen", spawn), patch.dict(os.environ, {
            "VIA_CASE_CLAIM_KEY": "private", "VIA_JOBQUEUE_TOKEN": "private", "PYAEDT_PROCESS_ID": "999",
            "PYAEDT_DESKTOP_PORT": "50000", "PYAEDT_DESKTOP_VERSION": "2024.1"
        }), fast.workspace(self.folder) as out:
            self.out = out
            return fast._admitted_build(self.root, self.task, out, self.steps.append, lambda: None)

    def report(self):
        return json.loads((self.out / "build-state.json").read_bytes())

    def test_startup_crash_interrupts_wait_and_releases_only_own_slot(self):
        start = time.monotonic()
        with self.assertRaisesRegex(watch.BuildFailure, "连接 AEDT.*退出码 23"):
            self.simulate("startup")
        self.assertLess(time.monotonic() - start, 11)
        state = self.report()
        self.assertEqual((state["phase"], state["exitCode"]), ("failed", 23))
        self.assertTrue(state["desktopPid"])
        self.assertFalse((self.out.parent / "build.lock").exists())
        self.assertEqual(capacity.snapshot(self.root)["entries"], [])

    def test_crash_with_project_lock_keeps_evidence_and_prevents_reuse(self):
        with self.assertRaisesRegex(watch.DesktopUnconfirmed, "打开局部副本.*退出码 23"):
            self.simulate("locked")
        row, = capacity.snapshot(self.root)["entries"]
        state = self.report()
        self.assertEqual(row["workerPid"], state["workerPid"])
        self.assertNotEqual(row["workerPid"], os.getpid())
        self.assertEqual(row["desktopPid"], state["desktopPid"])
        self.assertTrue((self.out / "Initial.aedt.lock").exists())
        self.assertTrue((self.out.parent / "build.lock").exists())

    def test_stackup_crash_unblocks_host_during_hung_rpc_and_keeps_lock(self):
        start = time.monotonic()
        log = StringIO()
        with redirect_stdout(log), self.assertRaisesRegex(watch.DesktopUnconfirmed, "导入叠层.*退出码 23"):
            self.simulate("stackup")
        self.assertLess(time.monotonic() - start, 11)
        messages = [json.loads(line.removeprefix("VIA_STAGE ")) for line in log.getvalue().splitlines()]
        self.assertEqual(messages, [dict(id="abcd", phase=p) for p in ("stackup", "crash")])
        state = self.report()
        self.assertEqual((state["phase"], state["step"], state["desktopExitCode"]), ("unknown", "导入叠层", 23))
        self.assertEqual(capacity.snapshot(self.root)["used"]["build"], 1)
        self.assertTrue((self.out.parent / "build.lock").exists())

    def test_preflight_error_without_desktop_releases_only_this_batch(self):
        with self.assertRaisesRegex(watch.BuildFailure, "导体层数不匹配"):
            self.simulate("preflight")
        self.assertNotIn("desktopPid", self.report())
        self.assertFalse((self.out.parent / "build.lock").exists())
        self.assertEqual(capacity.snapshot(self.root)["entries"], [])

    def test_stackup_timeout_preserves_live_process_and_stops_late_continuation(self):
        for phase, step in (("preflight", "只读预检"), ("stackup", "导入叠层")):
            with self.subTest(phase=phase):
                proc, events, notified = Mock(), queue.Queue(), []
                proc.poll.return_value = None
                if phase == "stackup":
                    events.put(("desktop", os.getpid()))
                events.put(("step", [step, phase]))
                self.assertEqual(watch.LIMITS[phase], 60)
                with patch.dict(watch.LIMITS, {phase: 0}), self.assertRaisesRegex(
                        watch.DesktopUnconfirmed, step + ".*等待超时"):
                    watch._monitor(proc, events, self.folder, self.steps.append, notified.append)
                self.assertEqual(notified, [phase])
                proc.terminate.assert_not_called()
                proc.kill.assert_not_called()
                native = watch.NativeWatch(self.root, "unused", Mock())
                with patch.object(watch.time, "monotonic", side_effect=[1, 62, 63]):
                    native.step(step, phase)
                    with self.assertRaisesRegex(TimeoutError, "停止后续建模"):
                        native.step("下一步", "active")
                    native.step("关闭 AEDT", "closing")

    def test_late_editor_or_replaced_xml_never_reaches_import(self):
        xml = self.folder / "stackup.xml"
        xml.write_bytes(b"fixture")
        expected = fast.digest(xml)
        for problem in ("late", "changed", "dead", "healthy"):
            with self.subTest(problem=problem):
                app = Mock()
                native = watch.NativeWatch(self.root, "unused", Mock())
                native.process = Mock()
                native.process.poll.return_value = 23 if problem == "dead" else None
                call = app.modeler.oeditor.ImportStackupXML
                if problem == "healthy":
                    fast._import_stackup(app, xml, expected, native)
                    call.assert_called_once_with(str(xml))
                    self.assertEqual(native.phase, "active")
                    continue
                with patch.object(watch.time, "monotonic", side_effect=[0, 61 if problem == "late" else 2]):
                    with self.assertRaises({"late": TimeoutError, "changed": ValueError, "dead": RuntimeError}[problem]):
                        fast._import_stackup(app, xml, "changed" if problem == "changed" else expected, native)
                call.assert_not_called()

    def test_healthy_stackup_resets_host_deadline_and_progress_does_not_extend_crash(self):
        proc, events, notified = Mock(), queue.Queue(), []
        proc.poll.return_value = 0
        events.put(("step", ["预检", "preflight"]))
        events.put(("step", ["启动", "startup"]))
        events.put(("desktop", 127))
        events.put(("step", ["导入叠层", "stackup"]))
        events.put(("step", ["核对叠层材料", "active"]))
        events.put(("crash", 23))
        events.put(("step", ["关闭 AEDT", "closing"]))
        events.put(("step", ["回读", "closed"]))
        events.put(("result", {"validated": True}))
        events.put(("eof", None))
        with patch.object(watch, "_gone", return_value=True), self.assertRaisesRegex(watch.BuildFailure, "退出码 23"):
            watch._monitor(proc, events, self.folder, self.steps.append, notified.append)
        self.assertEqual(notified, ["preflight", "active", "stackup", "active", "crash"])

    def test_never_interrupt_independent_edb_writes(self):
        with self.assertRaisesRegex(watch.BuildFailure, "退出码 23"):
            self.simulate("edb")
        self.assertTrue((self.out / "edb-finished").exists())

    def test_worker_exit_before_launch_reports_code_and_releases(self):
        with self.assertRaisesRegex(watch.BuildFailure, "Python 退出码 29"):
            self.simulate("python")
        self.assertEqual(capacity.snapshot(self.root)["used"]["build"], 0)

    def test_unknown_before_pid_keeps_lock(self):
        with self.assertRaisesRegex(watch.DesktopUnconfirmed, "启动状态未知"):
            self.simulate("unknown")
        self.assertTrue((self.out.parent / "build.lock").exists())
        self.assertEqual(capacity.snapshot(self.root)["used"]["build"], 1)

    def test_no_pid_or_silent_native_call_cannot_hang_supervisor(self):
        proc, events = Mock(), queue.Queue()
        proc.poll.return_value = None
        events.put(("step", ["启动 AEDT 2026.1", "startup"]))
        with patch.dict(watch.LIMITS, startup=0), self.assertRaisesRegex(watch.DesktopUnconfirmed, "等待超时"):
            watch._monitor(proc, events, self.folder, self.steps.append)
        proc.terminate.assert_not_called()
        proc.kill.assert_not_called()
        self.assertEqual(json.loads((self.folder / "build-state.json").read_bytes())["phase"], "unknown")

    def test_desktop_alive_after_python_crash_never_releases(self):
        proc, events = Mock(), queue.Queue()
        proc.poll.return_value = 29
        events.put(("desktop", os.getpid()))
        events.put(("step", ["打开局部副本", "active"]))
        events.put(("eof", None))
        with self.assertRaisesRegex(watch.DesktopUnconfirmed, "Python 退出码 29"):
            watch._monitor(proc, events, self.folder, self.steps.append)

    def test_closing_crash_overrides_result(self):
        proc, events = Mock(), queue.Queue()
        proc.poll.return_value = 0
        events.put(("desktop", 127))
        events.put(("step", ["关闭 AEDT", "closing"]))
        events.put(("crash", 0xc0000005))
        events.put(("step", ["独立回读最终 AEDB", "closed"]))
        events.put(("result", {"validated": True, "solved": False}))
        events.put(("eof", None))
        with patch.object(watch, "_gone", return_value=True), self.assertRaisesRegex(watch.BuildFailure, "0xC0000005"):
            watch._monitor(proc, events, self.folder, self.steps.append)

    def test_normal_release_receives_large_result_and_ignores_native_stdout(self):
        result = self.simulate("success")
        self.assertEqual(result["sample"], "长回读" * 60000)
        self.assertTrue(result["validated"])
        self.assertIn("native stdout", (self.out / "native.log").read_text())
        self.assertEqual(self.report()["phase"], "done")
        self.assertEqual(capacity.snapshot(self.root)["entries"], [])
        self.assertFalse((self.out.parent / "build.lock").exists())
