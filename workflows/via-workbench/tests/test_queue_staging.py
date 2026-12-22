"""内存中模拟 Master。覆盖真实客户端的请求、鉴权、作业归属与回执。"""
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import jq_client
    import queue_staging
    import result_storage
    import via_queue


SERVER = "https://queue.invalid:8443"
TOKEN = "synthetic-api-secret"
SUMMARY = "_jobqueue_run_summary.json"


class StagingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / via_queue.CONFIG).write_text(json.dumps({"server": SERVER}))
        via_queue.workflow.Workbench(root)
        self.manager = via_queue.Manager(root, client=jq_client.Client(SERVER, TOKEN))
        sizes = {SUMMARY: 203, "result/board.s4p": 902}
        manifest = {"board.aedt": {"sha256": "a" * 64, "size": 1024}}
        ticket = "a" * 32
        self.row = dict(purgeStaging=True, bestOnly=True, runId="b" * 32, storage={"state": "removed"},
                        closed=True, fetched=True, state="SUCCEEDED", intentId=ticket, name="via-" + ticket,
                        server=SERVER, jobId=42, createdAt="126.0", entry="board.aedt", mode="real",
                        manifest=manifest, demand=dict(cores=4, memoryGB=8), solverVersion="2026.1",
                        queue="normal", timeoutSec=900, selector="Board:Nominal:Setup1",
                        outputSizes=sizes, outputHashes={name: "c" * 64 for name in sizes})
        self.job = dict(job_id=42, created_at=126.0, job_name="via-" + ticket, entry_file="board.aedt",
                        solver="ansys", solver_mode="real", req_cores=4, req_ram_gb=8.0, queue="normal",
                        solver_version="2026.1", input_manifest=manifest, extra_args="Board:Nominal:Setup1",
                        timeout_sec=900, status="SUCCEEDED", submit_user="owner", exit_code=0,
                        cancel_requested=False, submit_mode="upload", operator_dir="", return_mode="outputs_only",
                        result_zip_path=r"C:\jobqueue\staging\42\result.zip",
                        returned_files=[dict(path=name, size=size) for name, size in sizes.items()],
                        return_status="READY_FOR_DOWNLOAD", returned_at=None)
        self.account = {"user": {"username": "owner"}}
        self.ack = dict(self.job, return_status="PULLED_BY_CLI", returned_at=189.0)
        self.events = [dict(ts=189.001, event="RETURN_ACK",
                            detail="Operator acknowledged result delivery (PULLED_BY_CLI, staging_purged=True)")]
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.conn = stack.enter_context(patch.object(jq_client.http.client, "HTTPSConnection"))
        stack.enter_context(patch.object(jq_client.http.client, "HTTPConnection", side_effect=AssertionError))
        self.calls = []
        self.conn.return_value.request.side_effect = self.request
        self.conn.return_value.getresponse.side_effect = self.respond
        self.code = 200

    def request(self, method, path, *, body=None, headers):
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn(TOKEN, path)
        self.assertNotIn(TOKEN.encode(), body or b"")
        if method == "POST":
            self.assertEqual(headers["Content-Type"], "application/json")
        self.calls.append((method, path, body and json.loads(body)))

    def respond(self):
        method, path, _ = self.calls[-1]
        confirmed = len(self.calls) > 1 and self.calls[-2][0] == "POST"
        # 作业详情还有随轮询变化的统计字段，与交付回执不能逐字典等同。
        detail = {"job": dict(self.ack, elapsed=99), "events": self.events} if confirmed else {"job": self.job}
        reply = {"/api/auth/me": self.account, "/api/jobs/42": detail,
                 "/api/jobs/42/ack_return": {"job": self.ack}}[path]
        if method == "POST" and self.code is None:
            raise OSError(TOKEN)
        response = BytesIO(json.dumps(reply).encode())
        response.status = self.code if method == "POST" else 200
        response.length = None
        return response

    def test_ack_purges_only_the_confirmed_job(self):
        self.assertIsNone(queue_staging.purge(self.manager, self.row))
        self.assertEqual(self.calls, [
            ("GET", "/api/auth/me", None), ("GET", "/api/jobs/42", None),
            ("POST", "/api/jobs/42/ack_return", {"return_status": "PULLED_BY_CLI", "purge_staging": True}),
            ("GET", "/api/jobs/42", None)])
        for call in self.conn.call_args_list:
            self.assertEqual(call.args, ("queue.invalid", 8443))

    def test_unapproved_or_wrong_origin_never_connects(self):
        for changes in (dict(purgeStaging=1), dict(bestOnly=False), dict(runId=None), dict(storage={}),
                        dict(storage={"state": "best"}), dict(closed=False), dict(fetched=False),
                        dict(state="RECONCILING"), dict(intentId="c" * 32), dict(jobId=True),
                        dict(server="https://other.invalid:8443"), dict(outputSizes={}), dict(outputHashes={})):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                queue_staging.purge(self.manager, self.row | changes)
        self.conn.assert_not_called()

    def test_admin_cannot_purge_someone_elses_job_or_unknown_identity(self):
        for self.account in ({}, {"user": {"username": "admin", "role": "admin"}}):
            with self.assertRaises(ValueError):
                queue_staging.purge(self.manager, self.row)
        self.assertTrue(all(method == "GET" for method, *_ in self.calls))

    def test_missing_fields_wrong_job_changed_manifest_and_previous_ack_are_rejected(self):
        original = self.job
        files = original["returned_files"]
        missing = [{k: v for k, v in original.items() if k != key} for key in original]
        for self.job in missing + [original | change for change in (
                dict(job_id=43), dict(created_at=129.0), dict(job_name="other"), dict(input_manifest={}),
                dict(submit_mode="server_path"), dict(operator_dir="writeback"), dict(return_mode="all"),
                dict(status="FAILED"), dict(exit_code=False), dict(cancel_requested=True),
                dict(result_zip_path="/staging/43/result.zip"), dict(return_status="PULLED_BY_CLI"),
                dict(returned_at=129.0), dict(returned_files=files * 2), dict(returned_files=files[:1]),
                dict(returned_files=[files[0], dict(files[1], size=901)]))]:
            with self.subTest(keys=list(self.job)), self.assertRaisesRegex(ValueError, "未发送"):
                queue_staging.purge(self.manager, self.row)
        self.assertTrue(all(method == "GET" for method, *_ in self.calls))

    def test_no_retry_or_secret_on_unconfirmed_ack(self):
        for self.code, changes in ((307, {}), (403, {}), (None, {}), (200, dict(job_id=50)),
                                   (200, dict(submit_user=TOKEN)), (200, dict(returned_at=None)),
                                   (200, dict(return_status="READY_FOR_DOWNLOAD")), (200, dict(returned_files=[]))):
            self.ack = dict(self.job, return_status="PULLED_BY_CLI", returned_at=189.0) | changes
            self.calls.clear()
            with self.assertRaisesRegex(ValueError, "勿重复发送") as raised:
                queue_staging.purge(self.manager, self.row)
            self.assertNotIn(TOKEN, str(raised.exception))
            self.assertEqual([method for method, *_ in self.calls], ["GET", "GET", "POST"])

    def test_pulled_status_alone_does_not_prove_purge(self):
        event = self.events[0]
        for self.events in ([], [dict(event, ts=187.0)], [dict(event, event="OTHER")],
                            [event, dict(event, detail="(PULLED_BY_CLI, staging_purged=False)")]):
            self.calls.clear()
            with self.assertRaisesRegex(ValueError, "勿重复发送"):
                queue_staging.purge(self.manager, self.row)
            self.assertEqual([method for method, *_ in self.calls], ["GET", "GET", "POST", "GET"])

    def test_drain_saves_ack_or_uncertainty_and_never_reposts(self):
        key = self.row["intentId"]
        for self.code, expected in ((200, "acknowledged"), (None, "unconfirmed")):
            self.calls.clear()
            self.row["storage"]["staging"] = "pending"
            with self.manager.locked() as db:
                # A pending remote purge must still be attributable to a scored loser.
                from workflow import create
                task = create(dict(name="合成", project="测试", refdes="J1", interface="BGA",
                                   p="P", n="N", route="L7", pins="A1,A2"))
                db["tasks"][task["id"]] = task
                db["queueJobs"] = {}
                for n, ticket in enumerate((key, "d"*32)):
                    job = dict(self.row, id=task["id"], cycleId=task["cycleId"], roundStart=0,
                               version=str(n), intentId=ticket)
                    if n:
                        job.update(storage={"state":"kept"}, jobId=43)
                    db["queueJobs"][ticket] = job
                    sub = dict(intentId=ticket, jobId=job["jobId"], optimization=dict(runId=job["runId"]),
                               queueReportHash=job["outputHashes"][SUMMARY])
                    task["rounds"].append(dict(number=n, version=str(n), submission=sub, cycleId=task["cycleId"]))
                task.update(best=task["rounds"][-1], resumeVersion="1")
                self.manager.save(db)
            result_storage.drain(self.manager)
            result_storage.drain(self.manager)
            with self.manager.locked() as db:
                self.assertEqual(db["queueJobs"][key]["storage"]["staging"], expected)
            self.assertEqual(sum(method == "POST" for method, *_ in self.calls), 1)
