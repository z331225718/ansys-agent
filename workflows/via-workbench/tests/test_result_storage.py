"""合成文件、内存队列，验证持久化顺序和清理边界。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
with patch.object(sys, "path", [str(HERE), str(HERE.parent), *sys.path]):
    import test_optimizer as harness
    from test_via_queue import act, prepared, fixture
    import plot_fixture
    import result_storage
    import via_queue


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.h = harness.OptimizerTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.wb, self.root = self.h.wb, self.h.root

    def first(self):
        self.h.start_candidate()
        self.ticket = self.h.current()["rounds"][0]["intentId"]
        self.directory = self.root / "jobqueue" / self.ticket
        self.curve = self.directory / "result" / "curve.s4p"
        self.h.tick()
        self.h.client.jobs[2]["status"] = "SUCCEEDED"

    def storage(self):
        return self.wb.read()["queueJobs"][self.ticket]["storage"]

    def test_pending_is_durable_before_unlink_and_retries_after_completion(self):
        self.first()
        unlink = Path.unlink
        def locked(file, **opts):
            if file == self.curve:
                self.assertEqual(self.storage()["state"], "pending")
                self.assertEqual(self.wb.read()["optimizations"][self.h.ident]["best"], "R2")
                raise PermissionError("busy")
            return unlink(file, **opts)
        with patch.object(Path, "unlink", locked):
            self.h.tick()
        self.assertEqual(self.storage()["state"], "pending")
        self.assertTrue(self.curve.is_file())
        self.assertEqual(self.h.current()["state"], "completed")
        self.h.tick()
        self.h.tick()
        self.assertEqual(len(self.h.client.jobs), 2)
        self.assertEqual(self.storage()["state"], "removed")
        self.assertFalse(self.curve.exists())
        self.h.assert_retention(self.h.current())

    def test_user_changes_and_unlisted_directories_are_protected(self):
        self.first()
        self.curve.write_bytes(b"manual")
        (self.curve.parent / "user").mkdir()
        self.h.tick()
        self.assertEqual(self.storage()["state"], "protected")
        self.assertEqual(self.curve.read_bytes(), b"manual")
        self.assertTrue((self.curve.parent / "user").is_dir())
        self.assertTrue((self.directory / "input.zip").is_file())
        self.assertEqual(self.h.current()["best"], "R2")

    def test_file_replaced_with_same_length_is_not_deleted(self):
        self.first()
        replacement = self.directory / "unrelated"
        replacement.write_bytes(b"x" * self.curve.stat().st_size)
        replacement.replace(self.curve)
        self.h.tick()
        self.assertEqual(self.storage()["state"], "protected")
        self.assertTrue(self.curve.is_file())

    def test_renamed_output_is_not_a_completed_cleanup(self):
        self.first()
        renamed = self.directory / "manual"
        self.curve.parent.rename(renamed)
        self.h.tick()
        self.assertEqual(self.storage()["state"], "protected")
        self.assertTrue((renamed / "curve.s4p").is_file())
        self.assertTrue((self.directory / "input.zip").is_file())

    def test_redirected_file_does_not_delete_an_external_copy(self):
        self.first()
        other = self.root / "external.s4p"
        other.hardlink_to(self.curve)
        self.h.tick()
        self.assertEqual(self.storage()["state"], "protected")
        self.assertEqual(other.read_bytes(), self.h.client.curves[1])
        self.assertTrue(self.curve.is_file())

    def test_missing_best_protects_previous_files_during_recovery(self):
        self.first()
        with patch.object(result_storage, "sweep"):
            self.h.tick()
        self.assertEqual(self.storage()["state"], "pending")
        winner = self.h.current()["rounds"][-1]["intentId"]
        (self.root / "jobqueue" / winner / "input.zip").unlink()
        self.h.tick()
        self.assertTrue(self.curve.exists())
        self.assertNotEqual(self.storage()["state"], "removed")

    def test_old_job_does_not_enter_retention_on_upgrade(self):
        self.first()
        db = self.wb.read()
        old = db["queueJobs"][self.ticket]
        old.pop("storage")
        old.pop("bestOnly")
        self.wb.write(db)
        self.h.tick()
        self.assertTrue(self.curve.exists())
        self.assertNotIn(self.ticket, self.wb.state()["resultStorage"])

    def test_manual_jobqueue_rounds_use_reviewed_best_and_keep_candidate_source(self):
        h = self.h
        harness.lab.write_json(h.config, dict(server=h.client.server, allowReal=True))
        args = prepared(self.root, "manual")
        manager = via_queue.Manager(self.root, client=harness.Fake())

        def complete(args, jid):
            manager.enqueue(*args, mode="real", design="Test", setup="Setup1", authorize_solve=True)
            manager.advance(args[2], dispatch=True)
            manager.client.jobs[jid]["status"] = "SUCCEEDED"
            manager.advance(args[2])
            return self.root / "jobqueue" / args[2]

        def record(ver, main, high):
            return act(self.wb, "record", version=ver, verified=True, main=main, mainFreq=20, high=high,
                       highFreq=33, result="模拟取数", direction="核对回流", tdrWindow="10–80 ps",
                       tdrOffset=-1, tdrRipple=10, evidence="模拟基线或试调", plotInputs=plot_fixture.inputs())

        first = complete(args, 1)
        state = record("R1", -15, -9)
        act(self.wb, "step", detail="判断方向")
        act(self.wb, "step", detail="预览回读")
        act(self.wb, "step", detail="独立候选", kind="antiPad", layer="L2", beforeMil=8, afterMil=9,
            limitMil=10, gapMil=4, netChanged=True, validated=True, readback="L2 合成回读")
        entry = Path(state["task"]["directory"]) / "candidates" / "R2" / "candidate.aedt"
        fixture(entry)
        intent = act(self.wb, "prepare", version="R2", detail="合成试调")["task"]["intent"]
        second = complete((args[0], self.wb.read()["caseVersions"][args[0]], intent["intentId"], "R2", entry), 2)
        act(self.wb, "step", detail="完成合成取数")
        self.assertTrue((second / "input.zip").is_file())
        state = record("R2", -10, -7)
        self.assertEqual(state["task"]["best"]["version"], "R1")
        self.assertTrue((first / "input.zip").is_file())
        self.assertFalse((second / "input.zip").exists())
        self.assertTrue(entry.is_file())
        self.assertEqual(state["resultStorage"][intent["intentId"]]["state"], "removed")
        self.assertEqual(self.wb.state(h.ident)["resultStorage"], {})
