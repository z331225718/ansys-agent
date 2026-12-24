"""临时工作台验证 JobQueue 托管边界。回执和容量用替身，不连接队列或 AEDT。"""
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1]), *sys.path]):
    import test_workflow as flow
    import sync

workflow = flow.workflow


class QueueWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.queue, self.capacity = Mock(), Mock()
        self.queue.dashboard.return_value = {"jobs": []}
        self.capacity.snapshot.return_value = {"entries": []}
        modules = patch.dict(sys.modules, via_queue=self.queue, capacity=self.capacity)
        modules.start()
        self.addCleanup(modules.stop)
        self.h = flow.WorkflowTests()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()

    def save(self, db):
        db["revision"] += 1
        self.h.wb.write(db)

    def manage(self, version, instance="http://localhost:8800", mode="real"):
        intent = self.h.prepare(version)
        db = self.h.wb.read()
        task = db["tasks"][db["current"]]
        task["intent"].update(queueManaged=True, queueInstance=instance, queueMode=mode)
        self.save(db)
        return dict(instance=instance, job_id=17, intent_id=intent["intentId"],
                    version=version, created_at="1734567890.0")

    def bind(self, receipt, *, replay=False):
        db = self.h.wb.read()
        before = deepcopy(db)
        task = db["tasks"][db["current"]]
        self.assertIs(workflow.queue_bind(db, task, **receipt), not replay)
        self.assertEqual(self.h.wb.read(), before, "队列调用方负责原子写入")
        self.assertEqual(db["revision"], before["revision"])
        if replay:
            self.assertEqual(db, before)
        else:
            self.save(db)
        return task

    def reject_bind(self, receipt):
        db = self.h.wb.read()
        before = deepcopy(db)
        with self.assertRaises(ValueError):
            workflow.queue_bind(db, db["tasks"][db["current"]], **receipt)
        self.assertEqual(db, before)

    def terminal(self, status):
        db = self.h.wb.read()
        db["tasks"][db["current"]]["submission"]["queueTerminal"] = status
        self.save(db)

    def check_hint(self, expected):
        state = self.h.wb.state()
        info = sync.summary(state)
        self.assertIn(expected, state["dag"]["detail"])
        self.assertIn(expected, info["configHint"])
        self.assertNotIn("绑定作业编号", info["configHint"])
        if state["task"]["mode"] != "active":
            self.assertNotIn("next", info)
        else:
            self.assertIn(info["next"], state["dag"]["headline"])

    def test_replay_after_restart_and_close_under_original_snapshot(self):
        h = self.h
        base = h.baseline()
        h.trial(3)
        receipt = self.manage("R2")
        self.check_hint("queueStatus 只读")
        h.act("manual", detail="工程师接手")
        h.configure(主频段门限=-22)
        task = self.bind(receipt)
        self.assertEqual((task["mode"], task["used"]), ("manual", 1))
        for item in (task["submission"], task["attempts"][-1]):
            self.assertTrue(item["queueManaged"])
            self.assertEqual((item["jobId"], item["queueInstance"], item["intentId"]),
                             ("17", receipt["instance"], receipt["intent_id"]))
        h.wb = workflow.Workbench(h.wb.root)
        self.bind(receipt, replay=True)
        self.check_hint("试调已计一轮")
        self.reject_bind(dict(receipt, created_at="1734567891.0"))
        self.reject_bind(dict(receipt, intent_id="other"))
        self.reject_bind(dict(receipt, version="R3"))
        h.reject("step", detail="接手期间不能继续")
        h.act("resume", detail="已复核远端回执")
        for state in ("RUNNING", "RECONCILING"):
            self.terminal(state)
            h.reject("abort", detail="不能中断在途作业")
            h.reject("step", detail="未结束", queueTerminal="SUCCEEDED")
        self.terminal("SUCCEEDED")
        self.check_hint("复核并登记取数")
        h.act("step", detail="回读曲线")
        self.check_hint("对比保留版并登记判定")
        done = h.act("record", **h.result("R2"))
        self.assertEqual(done["rounds"][-1]["snapshot"], base["frozen"])
        self.assertEqual(self.bind(receipt, replay=True)["used"], 1)

    def test_managed_baseline_protects_intent_and_blocks_mock_results(self):
        h = self.h
        h.reviewed()
        h.freeze()
        receipt = self.manage("R0", mode="mock")
        self.check_hint("via_queue.py run --watch")
        h.reject("submit", intentId=receipt["intent_id"], version="R0", jobId="17",
                 detail="手工伪造", queueManaged=True, queueTerminal="SUCCEEDED")
        h.reject("abort", notSubmitted=True, detail="无法凭声明撤销托管作业")
        for invalid in (dict(job_id=True), dict(job_id=0), dict(instance="http://localhost:8801"),
                        dict(intent_id="other"), dict(version="R9"), dict(created_at="")):
            self.reject_bind(dict(receipt, **invalid))
        h.act("pause")
        self.assertEqual(self.bind(receipt)["used"], 0)
        h.act("resume")
        self.check_hint("via_queue.py sync 仅对账")
        h.reject("record", **h.result("R0"))
        self.terminal("SUCCEEDED")
        self.check_hint("模拟结果")
        h.reject("record", **h.result("R0"), queueMode="real")
        self.assertEqual(h.act("abort", detail="模拟作业到此结束")["used"], 0)

    def test_failed_jobs_keep_budget_and_same_number_on_another_instance_is_distinct(self):
        h = self.h
        h.baseline()
        for i, state in enumerate(("FAILED", "CANCELLED"), 1):
            h.trial(3)
            receipt = self.manage(f"R{i + 1}", instance=f"http://localhost:880{i}")
            self.bind(receipt)
            self.terminal(state)
            self.check_hint("人工记录中断")
            h.reject("step", detail="失败无结果")
            self.assertEqual(h.act("abort", detail="外部作业已终止")["used"], i)
            self.assertEqual(self.bind(receipt, replay=True)["used"], i)
        self.assertEqual(len(h.wb.read()["queueReceipts"]), 2)

    def test_cross_case_reuse_blocked_even_after_deletion(self):
        h = self.h
        h.reviewed()
        h.freeze()
        first = self.manage("R0")
        self.bind(first)
        self.terminal("SUCCEEDED")
        self.check_hint("复核并登记基线")
        h.act("record", **h.result("R0"))
        task = h.task
        h.act("deleteTask", confirmDelete=True)
        self.assertIs(workflow.queue_bind(h.wb.read(), task, **first), False)
        # 只删除记录时仍保留原工程，同名新任务不能接管这个目录。
        with self.assertRaisesRegex(ValueError, "同名任务目录"):
            h.reviewed()
        h.info["name"] = "第二个任务"
        h.reviewed()
        h.freeze()
        second = self.manage("R0")
        self.reject_bind(first)
        self.reject_bind(second)
        self.assertEqual(self.bind(dict(second, job_id=18))["used"], 0)

    def test_manual_events_cannot_claim_queue_provenance(self):
        h = self.h
        h.reviewed()
        h.freeze()
        forged = dict(queueManaged=True, queueInstance="spoof", queueTerminal="SUCCEEDED", queueMode="real")
        intent = h.act("prepare", detail="手工计划", version="R0", **forged)["intent"]
        self.reject_bind(dict(instance="spoof", intent_id=intent["intentId"], job_id=17,
                              version="R0", created_at="1734567890"))
        submitted = h.act("submit", intentId=intent["intentId"], jobId="17", version="R0",
                          detail="手工回执", **forged)["submission"]
        self.assertFalse(forged.keys() & submitted.keys())
        self.assertFalse(h.wb.read().get("queueReceipts"))

    def test_claim_and_agent_cli_cannot_close_managed_job_on_behalf_of_engineer(self):
        h = self.h
        ident = h.reviewed()["id"]
        h.freeze()
        self.bind(self.manage("R0"))
        self.terminal("CANCELLED")
        state = h.wb.state()
        event = dict(id=ident, action="abort", revision=state["revision"], detail="队列已取消")
        path = h.root / "abort.json"
        path.write_text(json.dumps(event))
        with (patch.object(sync, "call", return_value=state) as api,
              patch.object(sys, "argv", ["sync.py", "--event", str(path)]),
              patch.object(sys, "stderr", StringIO()), self.assertRaises(SystemExit)):
            sync.main()
        api.assert_called_once_with(8770)
        auth = dict(id=ident, caseId=ident, claimKey="a" * 64)
        claimed = h.wb.act(dict(auth, action="caseClaim", revision=h.wb.state(ident)["revision"], owner="测例"))
        with self.assertRaisesRegex(ValueError, "工程师"):
            h.wb.act(dict(event, **auth, revision=claimed["revision"]))
        self.assertEqual(h.task["submission"]["queueTerminal"], "CANCELLED")

    def test_queue_status_is_read_only_and_scoped_state_hides_dashboard(self):
        h = self.h
        ident = h.reviewed()["id"]
        before = h.wb.file.read_bytes()
        self.assertEqual(h.wb.state()["queue"], {"jobs": []})
        self.queue.dashboard.reset_mock()
        scoped = h.wb.state(ident)
        self.assertEqual(scoped["resourceRoot"], str(h.wb.root.resolve()))
        self.assertNotIn("queue", scoped)
        self.queue.dashboard.assert_not_called()
        with patch.object(h.wb, "refreshed", side_effect=AssertionError):
            self.assertEqual(h.wb.act(dict(action="queueStatus")), {"jobs": []})
        self.queue.dashboard.assert_called_once_with(h.wb.root, h.wb.read())
        self.assertEqual(before, h.wb.file.read_bytes())

    def test_capacity_and_pending_receipts_block_both_delete_modes(self):
        h = self.h
        ident = h.reviewed()["id"]
        h.freeze()
        for state in ("waiting", "running", "uncertain"):
            self.capacity.snapshot.return_value = {"entries": [dict(id=ident, state=state)]}
            for files in (True, False):
                h.reject("deleteTask", confirmDelete=True, removeFiles=files)
        self.capacity.snapshot.return_value = {"entries": [dict(id="peer")]}
        receipt = self.manage("R0")
        for files in (True, False):
            h.reject("deleteTask", confirmDelete=True, removeFiles=files)
        self.bind(receipt)
        for files in (True, False):
            h.reject("deleteTask", confirmDelete=True, removeFiles=files)
        self.terminal("FAILED")
        h.act("abort", detail="外部作业失败")
        h.act("deleteTask", confirmDelete=True)
        self.assertNotIn(ident, h.wb.read()["tasks"])
