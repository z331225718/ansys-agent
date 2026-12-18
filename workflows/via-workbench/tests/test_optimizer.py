"""优化调度器与工作台联测。仅在临时目录中读写合成工程，队列全程使用内存替身。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
from threading import Lock
import unittest
from unittest.mock import patch
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
with patch.object(sys, "path", [str(HERE), str(HERE.parent), *sys.path]):
    import optimization_lab as lab
    import opt_curves
    import optimizer
    from test_configs import config_xml
    from test_via_queue import Fake, act
    import via_queue
    import workflow


class CurveQueue(Fake):
    """从派发包实际内容生成 .s4p，模拟登记成功后响应丢失。"""
    def __init__(self):
        super().__init__()
        self.lock = Lock()
        self.curves = {}
        self.lose_next = False

    def submit(self, archive, **kwargs):
        assert kwargs["mode"] == "mock"
        with ZipFile(archive) as z:
            model = json.loads(z.read(kwargs["entry"]))
        assert model["synthetic"] is True
        curve = lab.touchstone(model)
        with self.lock:
            job = super().submit(archive, **kwargs)
            self.curves[job["job_id"]] = curve
            job["returned_files"].append(dict(path="curve.s4p", size=len(curve)))
            if self.lose_next:
                self.lose_next = False
                raise ValueError("模拟提交成功后网络中断")
            return job

    def fetch(self, job_id, destination, *, mode):
        result = super().fetch(job_id, destination, mode=mode)
        (destination / "curve.s4p").write_bytes(self.curves[job_id])
        return result


class OptimizerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "workbench"
        self.wb = workflow.Workbench(self.root)
        self.client = CurveQueue()
        self.config = self.root / "jobqueue.local.json"
        lab.write_json(self.config, dict(server=self.client.server, allowReal=False))
        self.ident, self.revision, self.plan = lab.make_case(self.wb, "A")

    def grant(self, label="A", *, child=None):
        args = (self.ident, self.revision, self.plan) if label == "A" else lab.make_case(self.wb, label)
        row = optimizer.authorize(self.root, *args)
        self.assertEqual(row["state"], "ready")
        return dict(action="optimizeRun", id=row["id"], revision=row["revision"], runId=row["runId"],
                    ownerId=child or "root", rootId="root", execution="parallel" if child else "serial")

    def request(self, body):
        return optimizer.request(self.root, body)["cases"][0]

    def current(self):
        return self.request(dict(action="optimizeStatus", ids=[self.ident]))

    def tick(self, error=False):
        self.assertEqual(optimizer.tick(self.root, client=self.client), [self.ident] if error else [])

    def start_candidate(self):
        body = self.grant()
        self.request(body)
        self.tick()
        self.client.jobs[1]["status"] = "SUCCEEDED"
        self.tick()
        self.assertEqual((self.current()["best"], self.current()["used"]), ("R1", 0))
        return body

    def test_authorization_requires_frozen_version_ports_separate_inputs_and_real_opt_ins(self):
        def authorize(plan, **kwargs):
            optimizer.authorize(self.root, self.ident, self.revision, plan, **kwargs)

        self.assertEqual(self.wb.act(dict(action="optimizeStatus", ids=[self.ident])), {"cases": []})
        with self.assertRaises(ValueError):
            optimizer.authorize(self.root, self.ident, self.revision - 1, self.plan)
        with self.assertRaises(ValueError):
            authorize(dict(self.plan, ports=[1, 2, 2, 4]))
        real = dict(self.plan, mode="real")
        with self.assertRaisesRegex(ValueError, "真实"):
            authorize(real, allow_real=True)
        lab.write_json(self.config, dict(server=self.client.server, allowReal=True))
        with self.assertRaisesRegex(ValueError, "真实"):
            authorize(real)
        with self.assertRaises(ValueError):
            authorize(real, allow_real=True)
        change = self.plan["candidates"][0]
        with self.assertRaises(ValueError):
            authorize(dict(self.plan, candidates=[dict(change, entry=self.wb.read()["tasks"][self.ident]["model"])]))
        Path(change["entry"]).with_suffix(".aedb").joinpath("edb.def").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            authorize(self.plan)
        self.assertEqual(optimizer.status(self.root)["cases"], [])
        self.assertFalse(self.client.jobs)

    def test_identities_stale_revision_and_replays(self):
        body = self.grant()
        for patch_body in (dict(ownerId="child"), dict(execution="parallel"), dict(execution="other"),
                           dict(ownerId="../owner", execution="parallel"), dict(rootId=""),
                           dict(id="f"*14), dict(revision=self.revision + 1), dict(runId="f"*32),
                           dict(mode="real"), dict(allowReal=True)):
            with self.subTest(patch_body=patch_body), self.assertRaises(ValueError):
                self.request({**body, **patch_body})
        self.assertEqual(self.current()["state"], "ready")
        with self.assertRaises(ValueError):
            act(self.wb, "prepare", version="R1", detail="试图绕过优化授权")
        self.assertEqual(self.wb.act(body)["cases"][0]["state"], "requested")
        with self.assertRaises(ValueError):
            self.request(body)
        with self.assertRaises(ValueError):
            self.request(dict(body, rootId="other", ownerId="other"))
        self.assertFalse(self.client.jobs)

    def test_selected_mock_case_dashboard_survives_every_candidate_transition(self):
        self.start_candidate()
        for stage in ("prepared", "submitted", "finished"):
            if stage == "submitted":
                self.tick()
            if stage == "finished":
                self.client.jobs[2]["status"] = "SUCCEEDED"
                self.tick()
            with self.subTest(stage=stage):
                view = self.wb.state()
                self.assertIsNone(view["task"]["best"])
                self.assertFalse(view["task"]["rounds"])
                self.assertTrue(view["dag"]["headline"])
                self.assertEqual(view["optimizations"][0]["best"], "R2" if stage == "finished" else "R1")
                self.assertTrue(self.wb.state(self.ident)["dag"]["detail"])

    def test_serial_block_until_settled_and_mock_scores_stay_separate(self):
        first, second = self.grant(), self.grant("B")
        self.request(first)
        with self.assertRaisesRegex(ValueError, "未收尾"):
            self.request(second)
        with self.assertRaisesRegex(ValueError, "未收尾"):
            self.request(dict(second, execution="parallel", ownerId="child"))
        for job in (1, 2):
            self.tick()
            self.assertEqual(len(self.client.jobs), job)
            with self.assertRaisesRegex(ValueError, "未收尾"):
                self.request(second)
            self.client.jobs[job]["status"] = "SUCCEEDED"
            self.tick()
        result = self.current()
        self.assertEqual((result["state"], result["settled"], result["mode"], result["best"], result["used"]),
                         ("completed", True, "mock", "R2", 1))
        self.assertEqual(result["revision"], self.revision)
        self.assertEqual([(r["version"], r["mainOK"], r["highOK"]) for r in result["rounds"]],
                         [("R1", False, False), ("R2", True, True)])
        for key in ("intentId", "jobId", "curveHash", "projectHash"):
            self.assertEqual(len({r[key] for r in result["rounds"]}), 2)
        for row in result["rounds"]:
            result_file = self.root / "jobqueue" / row["intentId"] / "result" / "curve.s4p"
            values = self.wb.read()["tasks"][self.ident]["frozenValues"]
            expected = opt_curves.evaluate(result_file, values, ports=self.plan["ports"])
            for key in ("main", "high", "curveHash"):
                self.assertEqual(row[key], expected[key])
        self.assertFalse(set(result) & {"items", "settings", "ticket", "diagnostic"})
        self.assertNotIn("aedt", json.dumps(result))
        task = self.wb.read()["tasks"][self.ident]
        self.assertEqual([a["status"] for a in task["attempts"]], ["simulation", "simulation"])
        self.assertEqual((task["best"], task["rounds"], task["intent"], task["submission"]), (None, [], None, None))
        with self.assertRaises(ValueError):
            self.request(first)
        self.assertEqual(self.request(second)["state"], "requested")

    def test_first_run_lock_checks_redirects_under_an_existing_parent(self):
        parent = self.root / "optimizations"
        manager = via_queue.Manager(self.root)
        ident = "d" * 32
        original = Path.resolve
        def redirect(path, *args, **kwargs):
            if path == parent / ident:
                self.assertTrue(parent.is_dir())
                return parent / "redirected"
            return original(path, *args, **kwargs)
        with patch.object(Path, "resolve", redirect), self.assertRaisesRegex(ValueError, "不可为链接"):
            with optimizer._exclusive(manager, ident):
                self.fail("不应在重定向后的计划目录加锁")
        self.assertFalse((parent / ident).exists())

    def test_parallel_requires_distinct_owners_and_isolates_failure(self):
        a, b = self.grant(child="left"), self.grant("B", child="right")
        self.request(a)
        with self.assertRaises(ValueError):
            self.request(dict(b, ownerId="left"))
        self.request(b)
        self.tick()
        self.assertEqual(len(self.client.jobs), 2)
        for job in self.client.jobs.values():
            job["status"] = "FAILED" if "_A_" in job["entry_file"] else "SUCCEEDED"
        self.tick()
        left, right = self.wb.act(dict(action="optimizeStatus", ids=[a["id"], b["id"]]))["cases"]
        self.assertEqual((left["state"], left["settled"], left["used"]), ("failed", True, 0))
        self.assertEqual((right["state"], right["best"], right["ownerId"]), ("running", "R1", "right"))

    def test_frozen_config_changed_before_dispatch(self):
        self.request(self.grant())
        project, _ = self.wb.locations(self.wb.read()["tasks"][self.ident])
        (project / "config.xml").write_bytes(config_xml(limit_db=-19))
        self.tick(error=True)
        self.assertEqual(self.current()["state"], "blocked")
        self.tick()
        self.assertFalse(self.client.jobs)

    def test_changed_candidate_is_never_sent(self):
        body = self.start_candidate()
        entry = Path(self.plan["candidates"][0]["entry"])
        entry.write_bytes(entry.read_bytes() + b" ")
        self.tick(error=True)
        row = self.current()
        self.assertEqual((row["state"], row["settled"], row["used"]), ("blocked", False, 0))
        self.assertEqual(len(self.client.jobs), 1)
        with self.assertRaises(ValueError):
            optimizer.stop(self.root, self.ident, body["runId"], "")
        optimizer.stop(self.root, self.ident, body["runId"], "已核实输入被修改，候选未提交")
        self.assertEqual((self.current()["state"], self.current()["settled"]), ("failed", True))
        self.assertIsNone(self.wb.read()["tasks"][self.ident]["intent"])

    def test_pause_before_binding_retires_old_authorization(self):
        old = self.grant()
        act(self.wb, "pause")
        self.assertEqual((self.current()["state"], self.current()["settled"]), ("failed", True))
        act(self.wb, "resume")
        with self.assertRaises(ValueError):
            self.request(old)
        revision = self.wb.read()["caseVersions"][self.ident]
        new = optimizer.authorize(self.root, self.ident, revision, self.plan)
        self.assertNotEqual(new["runId"], old["runId"])
        self.assertGreater(new["revision"], self.revision)
        self.assertFalse(self.client.jobs)

    def test_pause_with_live_job_requires_resume(self):
        self.request(self.grant())
        self.tick()
        act(self.wb, "pause")
        self.client.jobs[1]["status"] = "SUCCEEDED"
        self.tick()
        self.assertEqual(self.current()["state"], "paused")
        self.assertFalse(self.current()["settled"])
        self.assertEqual(self.current()["rounds"], [])
        act(self.wb, "resume", detail="已核实模拟队列")
        self.tick()
        self.assertEqual(self.current()["best"], "R1")
        self.assertEqual(len(self.client.jobs), 1)

    def test_candidate_failure_charges_once_and_safe_stop_unlocks_serial(self):
        self.start_candidate()
        second = self.grant("B")
        self.tick()
        self.client.jobs[2]["status"] = "FAILED"
        self.tick()
        self.tick()
        row = self.current()
        self.assertEqual((row["state"], row["settled"], row["used"], row["best"]), ("failed", True, 1, "R1"))
        self.assertEqual(len(self.client.jobs), 2)
        task = self.wb.read()["tasks"][self.ident]
        self.assertEqual(task["attempts"][-1]["status"], "aborted")
        self.assertIsNone(task["submission"])
        self.assertEqual(self.request(second)["state"], "requested")

    def test_lost_candidate_reply_is_reconciled_without_repeat_submission(self):
        body = self.start_candidate()
        self.client.lose_next = True
        self.tick(error=True)
        db = self.wb.read()
        ticket = db["optimizations"][self.ident]["ticket"]
        self.assertEqual(db["queueJobs"][ticket]["state"], "UNKNOWN")
        self.assertEqual((self.current()["state"], self.current()["used"]), ("blocked", 0))
        self.tick()
        with self.assertRaises(ValueError):
            self.request(body)
        with self.assertRaises(ValueError):
            optimizer.stop(self.root, self.ident, body["runId"], "未确认远端状态")
        with self.assertRaises(ValueError):
            optimizer.review_result(self.root, self.ident, body["runId"], {"verified": True})
        with self.assertRaises(ValueError):
            optimizer.retry(self.root, self.ident, "0"*32)
        optimizer.retry(self.root, self.ident, body["runId"])
        self.client.jobs[2]["status"] = "RECONCILING"
        self.tick()
        self.assertEqual((self.current()["settled"], self.current()["used"]), (False, 1))
        second = self.grant("B")
        with self.assertRaisesRegex(ValueError, "未收尾"):
            self.request(second)
        self.client.jobs[2]["status"] = "SUCCEEDED"
        self.tick()
        row = self.current()
        self.assertEqual((row["state"], row["used"], row["rounds"][-1]["intentId"]), ("completed", 1, ticket))
        self.assertEqual(len(self.client.jobs), 2)
        self.assertEqual(len(self.wb.read()["queueReceipts"]), 2)

    def test_two_dispatchers_share_one_ticket(self):
        self.request(self.grant())
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(optimizer.tick, self.root, client=self.client) for _ in range(2)]
            self.assertEqual([f.result() for f in futures], [[], []])
        self.assertEqual(len(self.client.jobs), 1)
        self.assertEqual(len(self.wb.read()["queueJobs"]), 1)

    def test_altered_curve_after_queue_fetch_blocks_collection(self):
        self.request(self.grant())
        self.tick()
        self.client.jobs[1]["status"] = "SUCCEEDED"
        manager = via_queue.Manager(self.root, client=self.client)
        self.assertEqual(manager.tick(), [])
        ticket = self.wb.read()["optimizations"][self.ident]["ticket"]
        result = self.root / "jobqueue" / ticket / "result" / "curve.s4p"
        result.write_bytes(lab.touchstone(lab.geometry("B", "R1")))
        self.tick(error=True)
        self.assertEqual(self.current()["rounds"], [])
        self.assertEqual(self.current()["state"], "blocked")
        self.assertEqual(len(self.client.jobs), 1)

    def test_mock_cannot_be_promoted_by_human_review(self):
        body = self.start_candidate()
        baseline = self.current()["rounds"][0]
        review = dict(verified=True, converged=True, runId=body["runId"], jobId=baseline["jobId"],
                      curveHash=baseline["curveHash"], dip=False)
        with self.assertRaises(ValueError):
            optimizer.review_result(self.root, self.ident, body["runId"], review)
        self.assertFalse(self.wb.read()["tasks"][self.ident]["rounds"])
        self.assertEqual(self.current()["mode"], "mock")


if __name__ == "__main__":
    unittest.main()
