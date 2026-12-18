"""面板调度仅消费已分派的优化计划。全部使用隔离目录和合成队列。"""
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
with patch.object(sys, "path", [str(HERE), str(HERE.parent), *sys.path]):
    import optimizer
    import queue_config
    import queue_runner
    from test_optimizer import CurveQueue, lab
    from test_via_queue import prepared
    import via_queue
    import workflow


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "workbench"
        self.wb = workflow.Workbench(self.root)
        self.client = CurveQueue()
        self.config = self.root / "jobqueue.local.json"
        lab.write_json(self.config, dict(server=self.client.server))
        self.runner = queue_runner.Runner()
        self.auth = self.enter_patch(patch.object(queue_config, "saved_token", return_value="test-secret"))
        self.make_client = self.enter_patch(patch.object(queue_runner, "Client", return_value=self.client))
        self.enter_patch(patch.object(queue_runner, "_INTERVAL", .02))
        self.addCleanup(self.stop)

    def enter_patch(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def wait(self, state):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            if self.runner.status()["state"] == state:
                return
            time.sleep(.01)
        self.fail(f"等待 {state} 超时，状态为 {self.runner.status()}")

    def stop(self):
        if self.runner.stop()["state"] != "failed":
            self.wait("stopped")

    def start(self):
        return self.runner.start(self.root, self.root.parent, self.client.server)

    def test_saved_token_required_and_errors_never_echo_credentials(self):
        self.auth.side_effect = ValueError("test-secret")
        with patch.dict(os.environ, VIA_JOBQUEUE_TOKEN="env-secret"):
            with self.assertRaises(ValueError) as error:
                self.start()
        self.assertNotIn("secret", str(error.exception))
        self.make_client.assert_not_called()
        self.auth.side_effect = None
        with patch.object(optimizer, "tick", side_effect=RuntimeError("test-secret")):
            self.start()
            self.wait("failed")
        self.assertNotIn("test-secret", str(self.runner.status()))

    def test_stop_does_not_interrupt_current_tick_or_start_another(self):
        entered, unblock = threading.Event(), threading.Event()

        def busy(*args, **kwargs):
            entered.set()
            unblock.wait(5)
            return []

        with patch.object(optimizer, "tick", side_effect=busy) as tick:
            self.assertEqual(self.start()["state"], "running")
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(ValueError):
                    self.start()
                self.assertEqual(self.runner.stop()["state"], "stopping")
                with self.assertRaises(ValueError):
                    self.start()
            finally:
                unblock.set()
            self.wait("stopped")
            tick.assert_called_once_with(self.root, client=self.client, project_root=self.root.parent)
            self.make_client.assert_called_once_with(self.client.server, "test-secret")

    def test_config_change_stops_before_next_tick(self):
        def change(*args, **kwargs):
            lab.write_json(self.config, dict(server="http://127.0.0.1:9999"))
            return []

        with patch.object(optimizer, "tick", side_effect=change) as tick:
            self.start()
            self.wait("failed")
            tick.assert_called_once()
        self.assertIn("变化", self.runner.status()["message"])
        self.make_client.assert_called_once_with(self.client.server, "test-secret")

    def test_close_drains_current_round_and_refuses_late_launch(self):
        entered = threading.Event()

        def finish(*args, **kwargs):
            entered.set()
            self.runner._stop.wait(5)
            return []

        with patch.object(optimizer, "tick", side_effect=finish) as tick:
            self.start()
            self.assertTrue(entered.wait(5))
            self.runner.close()
            self.assertEqual(self.runner.status()["state"], "stopped")
            tick.assert_called_once()
            with self.assertRaises(ValueError):
                self.start()

    def test_only_requested_plan_dispatches_and_restart_reconciles(self):
        manager = via_queue.Manager(self.root, client=self.client)
        manual = prepared(self.root, "manual")
        manager.enqueue(*manual, mode="mock")
        ident, rev, plan = lab.make_case(self.wb, "A")
        authorized = optimizer.authorize(self.root, ident, rev, plan)
        tick = optimizer.tick
        done = threading.Event()

        def once(*args, **kwargs):
            result = tick(*args, **kwargs)
            self.runner.stop()
            done.set()
            return result

        def run_once():
            done.clear()
            with patch.object(optimizer, "tick", side_effect=once):
                self.start()
                self.assertTrue(done.wait(8))
                self.wait("stopped")

        run_once()
        self.assertEqual(self.client.jobs, {})
        optimizer.request(self.root, dict(action="optimizeRun", id=ident, runId=authorized["runId"],
                                         revision=rev, ownerId="root", rootId="root", execution="serial"))
        run_once()
        self.assertEqual(len(self.client.jobs), 1)
        run_once()
        self.assertEqual(len(self.client.jobs), 1)
        self.assertEqual(self.wb.read()["queueJobs"][manual[2]]["state"], "WAITING")
