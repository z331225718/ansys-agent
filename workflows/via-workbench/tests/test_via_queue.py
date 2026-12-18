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
