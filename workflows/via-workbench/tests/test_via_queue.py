"""跨宿主队列与工作台联测。只用临时工作台和合成输入。"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), str(HERE / "tests"), *sys.path]):
    from test_configs import config_xml
    from via_queue import Manager
    import agent_run
    import via_queue
    import plot_fixture
    import workflow
    import test_fast_model as models


def act(wb, op, **kwargs):
    db = wb.read()
    return wb.act(dict(action=op, id=db["current"], revision=db["revision"], **kwargs))


def fixture(entry):
    entry.parent.mkdir(exist_ok=True, parents=True)
    entry.write_bytes(b"synthetic project")
    edb = entry.with_suffix(".aedb")
    edb.mkdir()
    (edb / "edb.def").write_bytes(b"synthetic layout")
    (entry.parent / "unrelated.txt").write_bytes(b"private")


def prepared(root, label, *, candidate=False):
    wb = workflow.Workbench(root)
    entry = root / "synthetic" / label / "test.aedt"
    fixture(entry)
    external = root.parent / (root.name + "-projects") / label
    external.mkdir(exist_ok=True, parents=True)
    state = act(wb, "new", name="测试"+label, project="项目"+label, projectPath=str(external),
                refdes="U1", interface="BGA", p="TEST_P", n="TEST_N", route="L7", pins="A1,A2",
                design="Test", model=str(entry), version="R1", reviewed=True, evidence="合成测试签收")
    ident = state["task"]["id"]
    upload = act(wb, "upload", filename="config.xml", data=base64.b64encode(config_xml()).decode())
    state = act(wb, "freeze", hash=upload["config"]["hash"])
    version = "R1"
    if candidate:
        act(wb, "record", version="R1", verified=True, main=-15, mainFreq=20, high=-9, highFreq=33,
            result="模拟基线回读", direction="复核回流", tdrWindow="10–80 ps", tdrOffset=-1,
            tdrRipple=10, evidence="合成结果", plotInputs=plot_fixture.inputs())
        act(wb, "step", detail="判断方向")
        act(wb, "step", detail="预览回读")
        act(wb, "step", detail="独立候选", kind="antiPad", layer="L2", beforeMil=8, afterMil=9,
            limitMil=10, gapMil=4, netChanged=True, validated=True, readback="L2 合成回读")
        version = "R2"
        entry = Path(state["task"]["directory"]) / "candidates" / version / "candidate.aedt"
        fixture(entry)
    state = act(wb, "prepare", version=version, detail="隔离测试队列")
    return (ident, wb.read()["caseVersions"][ident], state["task"]["intent"]["intentId"], version, entry)


class Fake:
    server = "http://127.0.0.1:17777"

    def __init__(self):
        self.jobs = {}
        self.lost = False

    def submit(self, archive, *, name, entry, mode, cores, memory_gb, solver_version, queue, selector, timeout_sec):
        with ZipFile(archive) as z:
            manifest = {n: dict(sha256=hashlib.sha256(z.read(n)).hexdigest(), size=len(z.read(n))) for n in z.namelist()}
        assert set(manifest) == {entry, entry[:-5] + ".aedb/edb.def"}
        job_id = len(self.jobs)+1
        result = self.jobs[job_id] = dict(job_id=job_id, job_name=name, entry_file=entry, created_at=123.1,
                                         input_manifest=manifest, solver="ansys", solver_mode=mode, req_cores=cores,
                                         req_ram_gb=memory_gb, solver_version=solver_version, queue=queue, status="QUEUED")
        result.update(exit_code=0, extra_args=selector, timeout_sec=timeout_sec,
                      returned_files=[dict(path="_jobqueue_run_summary.json",
                                                       size=len(json.dumps(self.summary(job_id, mode))))])
        if self.lost:
            raise ValueError("lost")
        return result

    def find(self, name):
        return [r for r in self.jobs.values() if r["job_name"] == name]

    def get(self, job_id):
        return self.jobs[job_id]

    def summary(self, job_id, mode):
        return dict(execution_engine="PROTOTYPE_MOCK" if mode == "mock" else "REAL", solver="ansys",
                    job_id=job_id, status="SUCCEEDED", exit_code=0)

    def fetch(self, job_id, destination, *, mode):
        destination.mkdir()
        data = self.summary(job_id, mode)
        (destination / "_jobqueue_run_summary.json").write_text(json.dumps(data))
        return data


class ReviewedBaselineTests(unittest.TestCase):
    def test_manual_edits_become_signed_queue_input_but_later_changes_block_dispatch(self):
        h = models.FastModelTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        fast = models.fast
        with patch.object(fast.sync, "call", h.api), patch.object(fast, "build", h.fake_build):
            result = fast.run(*h.args)
        before = h.wb.state()["task"]
        self.assertEqual((before["phase"], before["verification"]), (1, "native"))
        entry = Path(result["model"])
        layout = entry.with_suffix(".aedb") / "edb.def"
        reviewed = {"Initial.aedt": b"reviewed project", "Initial.aedb/edb.def": b"trimmed signals and layers"}
        for name, data in reviewed.items():
            (entry.parent / name).write_bytes(data)
        signed = h.act("approve", version=before["version"], model=str(entry), cycleId=before["cycleId"])["task"]
        self.assertEqual((signed["phase"], signed["verification"]), (2, "reviewed"))
        expected = {k: hashlib.sha256(v).hexdigest() for k, v in reviewed.items()}
        self.assertEqual(signed["sha256"], expected)
        self.assertEqual(json.loads(Path(result["report"]).read_bytes())["sha256"], before["sha256"])

        client = Fake()
        (h.wb.root / "jobqueue.local.json").write_text(json.dumps(dict(server=client.server)))
        config = h.act("upload", filename="config.xml", data=base64.b64encode(config_xml()).decode())
        h.act("freeze", hash=config["config"]["hash"])
        task = h.act("prepare", version=signed["signed"], detail="人工审模后的合成基线")["task"]
        manager = Manager(h.wb.root, client=client)
        args = (task["id"], h.wb.read()["caseVersions"][task["id"]], task["intent"]["intentId"],
                task["signed"], entry)
        entry.write_bytes(b"unsigned project")
        with self.assertRaisesRegex(ValueError, "签收"):
            manager.enqueue(*args, mode="mock")
        entry.write_bytes(reviewed["Initial.aedt"])
        ticket = manager.enqueue(*args, mode="mock")
        with ZipFile(h.wb.root / "jobqueue" / ticket / "input.zip") as archive:
            self.assertEqual({k: archive.read(k) for k in archive.namelist()}, reviewed)
        layout.write_bytes(b"unsigned layout")
        self.assertEqual(manager.tick(dispatch=True), [ticket])
        self.assertFalse(client.jobs)
        layout.write_bytes(reviewed["Initial.aedb/edb.def"])
        self.assertEqual(manager.tick(dispatch=True), [])
        manifest = client.jobs[1]["input_manifest"]
        self.assertEqual({k: v["sha256"] for k, v in manifest.items()}, expected)


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "records"
        self.a = prepared(self.root, "A")
        self.client = Fake()
        self.config = self.root / "jobqueue.local.json"
        self.config.write_text(json.dumps(dict(server=self.client.server)))
        self.m = self.manager()

    def manager(self):
        return Manager(self.root, client=self.client)

    def authorize(self, case):
        self.config.write_text(json.dumps(dict(server=self.client.server, allowReal=True)))
        ident, _, _, version, entry = case
        with self.m.locked() as db:
            task = db["tasks"][ident]
            # 回到合成夹具中手动 prepare 之前，复用同一份试调与 Validate 依据。
            task["intent"] = None
            task["attempts"].pop()
            queue = via_queue.settings(self.root)
            auth = dict(**agent_run._binding(task), design="Test", setup="Setup1", sweep="Sweep")
            if task["phase"] == 3:
                agent_run._start(self.m.wb, task, dict(**auth, execution="jobqueue",
                                                      queueHash=agent_run._queue_hash(queue)))
            else:
                task["automation"] = dict(**auth, runId="auto-1", state="running", mode="jobqueue",
                                          queue=queue, signedHash=agent_run.digest(Path(task["model"])))
                agent_run._prepare(task, version, entry, "合成候选自动派发")
            ticket = task["intent"]["intentId"]
            self.m.save(db, task_changed=True)
        return ident, self.m.wb.read()["caseVersions"][ident], ticket, version, entry

    def test_auto_cli_is_scoped_to_one_case_and_returns_verified_result(self):
        a = self.authorize(self.a)
        args = self.m.wb.state()["autoNext"]["argv"][1:]
        b = prepared(self.root, "B")
        self.m.enqueue(*b, mode="mock")

        def cli(*extra):
            with patch.object(via_queue, "Manager", return_value=self.manager()), \
                    patch.object(sys, "argv", args + list(extra)), patch("builtins.print") as output:
                self.assertEqual(via_queue.main(), 0)
                output.assert_called_once()
                text = output.call_args.args[0]
                for secret in (b[0], b[2], self.client.server, "baselineQueue", "manifest"):
                    self.assertNotIn(secret, text)
                return json.loads(text)

        self.assertEqual(cli()["state"], "PREPARED")
        self.assertNotIn(a[2], self.m.wb.read()["queueJobs"])
        self.assertEqual(cli("--dispatch")["state"], "QUEUED")
        self.assertEqual(self.client.jobs[1]["extra_args"], "Test:Nominal:Setup1")
        self.assertEqual(self.client.jobs[1]["solver_mode"], "real")
        self.client.jobs[1]["status"] = "SUCCEEDED"
        result = cli()
        self.assertTrue(result["fetched"])
        self.assertEqual(result["state"], "SUCCEEDED")
        self.assertEqual(result["jobId"], "1")
        result_dir = self.root / "jobqueue" / a[2] / "result"
        self.assertEqual(Path(result["resultDir"]), result_dir)
        self.assertEqual(cli("--dispatch"), result)
        self.assertEqual(len(self.client.jobs), 1)
        db = self.m.wb.read()
        self.assertEqual(db["queueJobs"][b[2]]["state"], "WAITING")
        self.assertEqual(db["tasks"][a[0]]["used"], 0)
        (result_dir / "_jobqueue_run_summary.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "结果"):
            cli()

    def test_auto_rejects_wrong_scope_and_checks_settings_again_before_post(self):
        ident, _, ticket, _, _ = self.a
        with self.assertRaises(ValueError):
            self.m.baseline(ident, ticket, dispatch=True)
        a = self.authorize(self.a)
        ticket = a[2]
        for case, key in (("wrong", ticket), (ident, "f" * 32)):
            with self.assertRaises(ValueError):
                self.m.baseline(case, key, dispatch=True)
        with self.assertRaises(ValueError):
            self.m.enqueue(*a, mode="mock")
        self.config.write_text(json.dumps(dict(server=self.client.server, allowReal=True, queue="high")))
        with self.assertRaisesRegex(ValueError, "授权"):
            self.m.baseline(ident, ticket, dispatch=True)
        self.config.write_text(json.dumps(dict(server=self.client.server, allowReal=True)))
        self.m.enqueue(*a, mode="real", authorize_solve=True, design="Test", setup="Setup1")
        self.assertEqual(self.m.baseline(ident, ticket)["state"], "WAITING")
        for field, value in (("queue", "batch"), ("timeoutSec", 601), ("solverVersion", "2025.1"),
                             ("server", "http://127.0.0.1:17778"), ("allowReal", False)):
            config = dict(server=self.client.server, allowReal=True)
            config[field] = value
            self.config.write_text(json.dumps(config))
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.m.baseline(ident, ticket, dispatch=True)
        self.assertFalse(self.client.jobs)
        self.config.write_text(json.dumps(dict(server=self.client.server, allowReal=True)))
        self.assertEqual(self.manager().baseline(ident, ticket, dispatch=True)["state"], "QUEUED")
        self.assertEqual(len(self.client.jobs), 1)

    def test_general_run_cannot_bypass_local_execution_or_pause(self):
        case = self.authorize(self.a)
        ident, _, ticket, _, _ = case
        self.m.enqueue(*case, mode="real", authorize_solve=True, design="Test", setup="Setup1")
        with self.m.locked() as db:
            db["tasks"][ident]["automation"]["state"] = "paused"
            self.m.save(db, task_changed=True)
        self.assertEqual(self.m.tick(dispatch=True), [ticket])
        with self.m.locked() as db:
            db["tasks"][ident]["automation"].update(mode="local", state="running")
            self.m.save(db, task_changed=True)
        self.assertEqual(self.m.tick(dispatch=True), [ticket])
        self.assertFalse(self.client.jobs)
        self.assertEqual(self.m.wb.read()["queueJobs"][ticket]["state"], "WAITING")

    def test_auto_candidate_recovers_lost_receipt_without_resubmitting(self):
        ident, _, ticket, _, entry = self.authorize(prepared(self.root, "B", candidate=True))
        self.client.lost = True
        with self.assertRaisesRegex(ValueError, "lost"):
            self.m.baseline(ident, ticket, dispatch=True)
        self.assertEqual(self.m.wb.read()["queueJobs"][ticket]["state"], "UNKNOWN")
        self.assertEqual(self.client.jobs[1]["entry_file"], entry.name)
        with self.m.locked() as db:
            db["tasks"][ident]["automation"]["state"] = "paused"
            self.m.save(db, task_changed=True)
        self.assertEqual(self.manager().baseline(ident, ticket, dispatch=True)["state"], "QUEUED")
        self.client.jobs[1]["status"] = "SUCCEEDED"
        self.assertTrue(self.m.baseline(ident, ticket)["fetched"])
        self.assertEqual(self.m.wb.read()["tasks"][ident]["used"], 1)
        self.assertEqual(len(self.client.jobs), 1)

    def test_old_master_preflight_blocks_before_dispatch_and_releases_capacity(self):
        ident, _, ticket, _, _ = self.authorize(self.a)
        client = via_queue.Client(self.client.server, "fixture-token")
        m = Manager(self.root, client=client)
        fields = {"entry_file": {}, "archive": {}}
        form = {"schema": {"properties": fields}}
        body = {"content": {"multipart/form-data": form}}
        schema = {"paths": {"/api/jobs/submit_upload": {"post": {"requestBody": body}}}}
        with patch.object(client, "_request", return_value=schema) as get, \
                patch.object(client, "submit", side_effect=self.client.submit) as post:
            with self.assertRaisesRegex(ValueError, "未发送.*solver_version.*升级") as exc:
                m.baseline(ident, ticket, dispatch=True)
            get.assert_called_once_with("/openapi.json", probe=True)
            post.assert_not_called()
            view = m.status()
            self.assertFalse(view["entries"])
            self.assertEqual(view["jobs"][0]["detail"], str(exc.exception))
            self.assertEqual(m.baseline(ident, ticket)["state"], "WAITING")
            self.assertIsNone(m.wb.read()["tasks"][ident]["submission"])
            fields["solver_version"] = {}
            self.assertEqual(m.baseline(ident, ticket, dispatch=True)["state"], "QUEUED")
            post.assert_called_once()

    def test_unknown_receipt_reports_missing_version_and_never_reposts(self):
        ident, _, ticket, _, _ = self.authorize(self.a)
        submit = self.client.submit

        def old_submit(*args, **kwargs):
            job = submit(*args, **kwargs)
            job.pop("solver_version")
            return job

        with patch.object(self.client, "submit", side_effect=old_submit) as post:
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "缺少字段 solver_version.*升级.*禁止重投") as exc:
                    self.manager().baseline(ident, ticket, dispatch=True)
                view = self.m.status()
                self.assertEqual(view["jobs"][0]["detail"], str(exc.exception))
                self.assertEqual((view["jobs"][0]["state"], view["used"]["solve"]), ("UNKNOWN", 1))
                self.assertIsNone(self.m.wb.read()["tasks"][ident]["submission"])
            self.client.jobs[1]["solver_version"] = ""
            with self.assertRaisesRegex(ValueError, "期望 2026.1，实际 空值"):
                self.m.advance(ticket, dispatch=True)
            self.client.jobs[1]["solver_version"] = "2026.1"
            self.assertEqual(self.m.baseline(ident, ticket)["state"], "QUEUED")
            post.assert_called_once()

    def test_receipt_diagnostics_only_expose_safe_field_values(self):
        ident, _, ticket, _, _ = self.authorize(self.a)
        self.m.baseline(ident, ticket, dispatch=True)
        job = self.client.jobs[1]
        original = dict(job)
        secret = "private-token/folder"
        job.update(entry_file=secret, job_name=secret, input_manifest={secret: 1}, solver_mode=secret,
                   extra_args=secret, req_ram_gb=secret, solver_version="2025.1", req_cores=17, timeout_sec=61)
        with self.assertRaises(ValueError) as exc:
            self.m.advance(ticket)
        detail = self.m.status()["jobs"][0]["detail"]
        self.assertEqual(detail, str(exc.exception))
        for item in ("字段不匹配", "entry_file", "input_manifest", "job_name", "solver_mode", "req_ram_gb",
                     "extra_args", "solver_version（期望 2026.1，实际 2025.1）", "实际 17", "实际 61"):
            self.assertIn(item, detail)
        for item in (secret, "test.aedt", "Test:Nominal:Setup1", original["job_name"], "edb.def"):
            self.assertNotIn(item, detail)
        job.update(original)
        for key, value in (("job_id", True), ("created_at", float("inf")), ("status", []),
                           ("status", secret), ("solver_version", secret), ("req_cores", float(job["req_cores"]))):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key) as exc:
                via_queue._check_remote(self.m.wb.read()["queueJobs"][ticket], dict(job, **{key: value}))
            self.assertNotIn(secret, str(exc.exception))
        self.assertEqual(len(self.client.jobs), 1)

    def test_failed_master_receipt_maps_only_known_codes(self):
        ticket = self.m.enqueue(*self.a, mode="mock")
        self.m.advance(ticket, dispatch=True)
        job = self.client.jobs[1]
        job.update(status="FAILED", error_message="VIA_RECEIPT_INVALID[summary] private-token/path")
        self.m.advance(ticket)
        row = self.m.status()["jobs"][0]
        self.assertEqual((row["closed"], row["state"], row["fetched"]), (True, "FAILED", False))
        self.assertIn("运行摘要", row["detail"])
        self.assertNotIn("private-token", str(self.m.wb.read()))
        for text in ("VIA_RECEIPT_INVALID[private] body", "VIA_RECEIPT_INVALID[summary]x",
                     "private VIA_RECEIPT_INVALID[summary] body", None):
            self.assertEqual(via_queue._failure_detail(dict(job, error_message=text)), "远端结束，请人工收尾")
        self.assertEqual(self.m.status()["used"]["solve"], 0)

    def test_auto_rechecks_entry_and_layout_for_first_pack_and_waiting_job(self):
        case = self.authorize(prepared(self.root, "B", candidate=True))
        ident, _, ticket, _, entry = case
        original = entry.read_bytes()
        entry.write_bytes(b"modified project")
        with self.assertRaisesRegex(ValueError, "授权后工程已变化"):
            self.m.baseline(ident, ticket, dispatch=True)
        self.assertNotIn(ticket, self.m.wb.read().get("queueJobs", {}))
        entry.write_bytes(original)
        self.m.enqueue(*case, mode="real", authorize_solve=True, design="Test", setup="Setup1")
        (entry.with_suffix(".aedb") / "edb.def").write_bytes(b"modified layout")
        with self.assertRaisesRegex(ValueError, "授权后工程已变化"):
            self.manager().advance(ticket, dispatch=True)
        self.assertEqual(self.m.baseline(ident, ticket)["state"], "WAITING")
        self.assertFalse(self.client.jobs)

    def test_auto_candidate_rechecks_authorization_and_round_before_submit(self):
        case = self.authorize(prepared(self.root, "B", candidate=True))
        ident, _, ticket, _, entry = case
        other = entry.with_name("other.aedt")
        fixture(other)
        with self.assertRaises(ValueError):
            self.m.enqueue(*case[:-1], other, mode="real", authorize_solve=True, design="Test", setup="Setup1")
        self.m.enqueue(*case, mode="real", authorize_solve=True, design="Test", setup="Setup1")
        original = self.m.wb.read()
        for change in (dict(resumeVersion="other"), dict(automation=dict(runId="other", state="running")),
                       dict(automation=dict(runId="auto-1", state="paused")), dict(used=1000),
                       dict(frozenHash="other"), dict(cycleId="other")):
            with self.m.locked() as db:
                db["tasks"][ident] = dict(original["tasks"][ident], **change)
                self.m.save(db, task_changed=True)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.m.baseline(ident, ticket, dispatch=True)
        self.assertFalse(self.client.jobs)

    def test_dispatch(self):
        self.m.enqueue(*self.a, mode="mock")
        self.assertEqual(self.m.tick(), [])
        self.assertFalse(self.client.jobs)
        self.assertEqual(self.m.tick(dispatch=True), [])
        self.assertEqual(len(self.client.jobs), 1)

        self.client.jobs[1]["status"] = "SUCCEEDED"
        self.assertFalse(self.m.tick())
        self.assertTrue(self.m.status()["jobs"][0]["fetched"])
        self.assertEqual(self.m.status()["used"]["licenses"], 0)
        self.assertEqual(self.m.wb.read()["tasks"][self.a[0]]["used"], 0)
        self.assertFalse(self.m.tick(dispatch=True))
        with self.assertRaisesRegex(ValueError, "真实"):
            act(self.m.wb, "record", version="R1")
        self.assertIsNone(act(self.m.wb, "abort", detail="模拟任务收尾")["task"]["submission"])

    def test_unknown_candidate_and_restart(self):
        b = prepared(self.root, "B", candidate=True)
        self.m.enqueue(*b, mode="mock")
        self.client.lost = True
        self.assertEqual(self.m.tick(dispatch=True), [b[2]])
        self.assertEqual(self.m.status()["used"]["solve"], 1)
        self.assertEqual(self.m.status()["jobs"][0]["state"], "UNKNOWN")
        with self.assertRaises(ValueError):
            self.m.withdraw(b[2])
        act(self.m.wb, "pause")
        self.client.jobs[1]["status"] = "RECONCILING"
        for _ in range(3):
            self.assertEqual(self.manager().tick(dispatch=True), [])
        task = self.m.wb.read()["tasks"][b[0]]
        self.assertEqual((task["mode"], task["used"], len(self.client.jobs)), ("paused", 1, 1))
        self.assertEqual(self.m.status()["used"]["licenses"], 1)
        self.client.jobs[1]["status"] = "FAILED"
        self.assertEqual(self.manager().tick(), [])
        self.assertEqual(self.m.status()["used"]["licenses"], 0)
        act(self.m.wb, "resume")
        self.assertEqual(act(self.m.wb, "abort", detail="远端已失败")["task"]["used"], 1)

    def test_two_managers_compete_for_one_ticket(self):
        self.m.enqueue(*self.a, mode="mock")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.manager().tick(dispatch=True), range(2)))
        self.assertEqual(results, [[], []])
        self.assertEqual(len(self.client.jobs), 1)
        self.assertEqual(len(self.m.wb.read()["queueReceipts"]), 1)

    def test_waiting_stays_local_and_can_withdraw(self):
        (self.root / "capacity.local.json").write_text('{"limits":{"licenses":1}}')
        b = prepared(self.root, "B")
        self.m.enqueue(*self.a, mode="mock")
        self.m.advance(self.a[2], dispatch=True)
        self.m.enqueue(*b, mode="mock")
        self.m.tick(dispatch=True)
        self.assertEqual(len(self.client.jobs), 1)
        self.assertEqual([e["state"] for e in self.m.status()["entries"]], ["active", "waiting"])
        self.m.withdraw(b[2])
        self.assertIsNone(self.m.wb.read()["tasks"][b[0]]["intent"])
        self.assertEqual(len(self.m.status()["entries"]), 1)
        self.client.jobs[1]["status"] = "CANCELLED"
        self.assertFalse(self.m.tick())
        self.assertEqual(self.m.status()["used"]["solve"], 0)

    def test_identical_name_wrong_inputs_and_changed_instance_never_charge(self):
        b = prepared(self.root, "B", candidate=True)
        self.m.enqueue(*b, mode="mock")
        self.client.lost = True
        self.m.tick(dispatch=True)
        job = self.client.jobs[1]
        manifest = job.pop("input_manifest")
        self.assertEqual(self.manager().tick(dispatch=True), [b[2]])
        job["input_manifest"] = manifest
        self.config.write_text('{"server":"http://127.0.0.1:4444"}')
        self.assertEqual(self.m.tick(), [b[2]])
        self.assertEqual(self.m.wb.read()["tasks"][b[0]]["used"], 0)
        self.assertEqual(len(self.client.jobs), 1)
        self.config.write_text(json.dumps(dict(server=self.client.server)))
        with patch.object(self.client, "find", return_value=[]):
            self.assertEqual(self.m.tick(dispatch=True), [b[2]])
        self.m.advance(b[2], job_id=1)
        self.assertEqual(self.m.wb.read()["tasks"][b[0]]["used"], 1)
        job.update(created_at=301.2, status="SUCCEEDED")
        self.assertEqual(self.m.tick(), [b[2]])
        self.assertFalse(self.m.status()["jobs"][0]["fetched"])
        self.assertEqual(self.m.status()["used"]["solve"], 1)

    def test_real_requires_two_distinct_opt_ins_and_exact_version(self):
        with self.assertRaises(ValueError):
            self.m.enqueue(*self.a, mode="real", authorize_solve=True)
        self.config.write_text(json.dumps(dict(server=self.client.server, allowReal=True)))
        with self.assertRaises(ValueError):
            self.m.enqueue(*self.a, mode="real")
        for index, bad in [(1, -1), (2, "d"*32), (3, "wrong"), (4, self.root/"other.aedt")]:
            args = list(self.a)
            args[index] = bad
            with self.assertRaises(ValueError):
                self.m.enqueue(*args, mode="mock")
        self.assertFalse(self.client.jobs)
        self.assertEqual(self.m.status()["jobs"], [])

    def test_unconfirmed_engine_rejected_and_cannot_bypass(self):
        self.m.enqueue(*self.a, mode="mock")
        self.m.tick(dispatch=True)
        self.client.jobs[1]["status"] = "SUCCEEDED"
        with patch.object(self.client, "fetch", side_effect=ValueError("wrong engine")):
            self.assertEqual(self.manager().tick(), [self.a[2]])
        self.assertFalse(self.m.status()["jobs"][0]["fetched"])
        self.assertEqual(self.m.status()["used"]["solve"], 0)
        with self.assertRaises(ValueError):
            act(self.m.wb, "record")
        self.assertFalse(self.m.tick())
        self.assertTrue(self.m.status()["jobs"][0]["fetched"])

    def test_edited_archive_never_submits(self):
        ticket = self.m.enqueue(*self.a, mode="mock")
        with (self.root/"jobqueue"/ticket/"input.zip").open("ab") as stream:
            stream.write(b"changed")
        self.assertEqual(self.m.tick(dispatch=True), [ticket])
        self.assertFalse(self.client.jobs)
        self.assertFalse(self.m.status()["entries"])
        self.m.withdraw(ticket)

    def test_config_and_reserved_files_are_checked_before_post(self):
        extra = self.a[-1].with_suffix(".aedb") / "_jobqueue_ignore.bin"
        extra.write_bytes(b"excluded")
        with self.assertRaises(ValueError):
            self.m.enqueue(*self.a, mode="mock")
        extra.unlink()
        self.m.enqueue(*self.a, mode="mock")
        (Path(self.m.wb.state()["task"]["directory"]) / "config.xml").write_bytes(config_xml(limit_db=-21))
        self.assertEqual(self.m.tick(dispatch=True), [self.a[2]])
        self.assertFalse(self.client.jobs)

    def test_corrupt_result_is_not_reused_or_overwritten(self):
        ticket = self.m.enqueue(*self.a, mode="mock")
        self.m.tick(dispatch=True)
        self.client.jobs[1].update(status="SUCCEEDED", exit_code=1)
        self.assertEqual(self.m.tick(), [ticket])
        self.assertIn("exit_code", self.m.status()["jobs"][0]["detail"])
        self.client.jobs[1]["exit_code"] = 0
        folder = self.root / "jobqueue" / ticket / "result"
        folder.mkdir()
        stale = folder / "_jobqueue_run_summary.json"
        stale.write_bytes(b"old")
        self.assertEqual(self.m.tick(), [ticket])
        self.assertEqual(stale.read_bytes(), b"old")
        self.assertFalse(self.m.status()["jobs"][0]["fetched"])
        self.assertNotIn("queueTerminal", self.m.wb.read()["tasks"][self.a[0]]["submission"])
        with self.assertRaises(ValueError):
            self.m.abandon(ticket, job_id=2, reason="不能替其他作业收尾")
        self.m.abandon(ticket, job_id=1, reason="合成结果无法核对")
        self.assertIsNone(self.m.wb.read()["tasks"][self.a[0]]["submission"])
        self.assertFalse(self.m.status()["jobs"][0]["fetched"])

    def test_exact_solver_target_with_synthetic_transport(self):
        self.config.write_text(json.dumps(dict(server=self.client.server, allowReal=True, timeoutSec=7200)))
        for design, setup in [("Test", ""), ("Another", "Setup1"), ("Test", "Setup1 -other")]:
            with self.assertRaises(ValueError):
                self.m.enqueue(*self.a, mode="real", authorize_solve=True, design=design, setup=setup)
        self.m.enqueue(*self.a, mode="real", authorize_solve=True, design="Test", setup="Setup1")
        self.assertFalse(self.m.tick(dispatch=True))
        self.assertEqual(self.client.jobs[1]["extra_args"], "Test:Nominal:Setup1")
        self.assertEqual(self.client.jobs[1]["timeout_sec"], 7200)
