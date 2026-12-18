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
    import agent_run
    import local_solve
    import round_plots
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

    def local_pair(self, *, winner=1):
        """仅合成工程和终态回执，独立核验工作台回收边界。"""
        db = self.wb.read()
        task = db["tasks"][self.h.ident]
        folder = self.wb.locations(task)[0]
        self.local = []
        running = patch.object(local_solve.capacity, "running", return_value=False)
        running.start()
        self.addCleanup(running.stop)
        for i in range(2):
            ticket, version = f"{i+1:032x}", f"R{i+1}"
            source = folder / "candidates" / version / "source.aedt"
            entry = folder / "measurements" / ticket / "solve" / source.name
            fixture(source)
            fixture(entry)
            original = source.with_suffix(".aedtresults")
            original.mkdir()
            (original / "user").write_bytes(b"engineering")
            results = entry.with_suffix(".aedtresults")
            (results / "sub" / "empty").mkdir(parents=True)
            (results / "sub" / "field").write_bytes(b"solve")
            stamps, dirs = result_storage.local_manifest(results)
            fields = dict(version=version, number=i, autoRunId=f"test-{i}", entry=str(source),
                          entryHash=agent_run.digest(source), cycleId=task["cycleId"])
            sub = dict(fields, intentId=ticket, jobId="local-" + ticket, autoBaseline=True,
                       baselineDesign="Via", baselineSetup="Setup", baselineSweep="Sweep",
                       roundStart=task["roundStart"])
            receipt = dict(sub, id=task["id"], entry=str(entry), resultStamps=stamps, resultDirs=dirs,
                           state="SUCCEEDED", desktopPid=33333, solvedHash=agent_run.digest(entry))
            local_solve._write(entry.parent.parent / "local-solve.json", receipt)
            task["submission"] = sub
            self.assertEqual(local_solve.completed(self.wb, task), entry)
            task["submission"] = None
            row = dict(fields, submission=sub, verified=True, execution="local", solveEntry=str(entry))
            task["rounds"].append(row)
            round_plots.save(self.root, task, row, dict(frequency=[[0, 0, 0]], tdr=[[0, 90]]), None)
            task["best"] = task["rounds"][min(i, winner)]
            result_storage.schedule(db, task)
            self.local.append((ticket, results, entry, source))
        self.wb.write(db)
        return self.wb.read()

    def test_local_only_nonbest_copy_results_after_durable_score(self):
        db = self.local_pair()
        old, results, _, _ = self.local[0]
        best, kept, _, _ = self.local[1]
        self.assertEqual(result_storage.view(db)[old]["state"], "pending")
        with patch.object(Path, "unlink", side_effect=PermissionError("busy")):
            result_storage.sweep(self.wb, db)
        db = self.wb.read()
        self.assertEqual(result_storage.view(db)[old]["state"], "pending")
        result_storage.sweep(self.wb, db)
        db = self.wb.read()
        states = result_storage.view(db, self.h.ident)
        self.assertEqual(result_storage.view(db, "other"), {})
        self.assertEqual(states[old]["state"], "removed")
        self.assertEqual(states[old]["bytes"], 5)
        self.assertEqual(states[best]["state"], "kept")
        self.assertFalse(results.exists())
        self.assertTrue((kept / "sub" / "field").is_file())
        self.assertEqual(len(round_plots.view(self.root, db["tasks"][self.h.ident], None)), 2)
        for _, _, entry, source in self.local:
            self.assertTrue(entry.is_file() and source.is_file())
            self.assertTrue((entry.with_suffix(".aedb") / "edb.def").is_file())
            self.assertTrue((source.with_suffix(".aedtresults") / "user").is_file())

    def test_local_changed_best_protects_previous_copy(self):
        db = self.local_pair(winner=0)
        _, kept, _, _ = self.local[0]
        key, pending, _, _ = self.local[1]
        (kept / "sub" / "field").write_bytes(b"modified")
        result_storage.sweep(self.wb, db)
        self.assertEqual(result_storage.view(db)[key]["state"], "protected")
        self.assertTrue((pending / "sub" / "field").exists())

    def test_local_damaged_plot_protects_loser(self):
        db = self.local_pair()
        key, pending, _, _ = self.local[0]
        plot = db["tasks"][self.h.ident]["best"]["plotHash"]
        (self.root / "round-plots" / (plot + ".json")).write_bytes(b"{}")
        result_storage.sweep(self.wb, db)
        self.assertEqual(result_storage.view(db)[key]["state"], "protected")
        self.assertTrue((pending / "sub" / "field").is_file())

    def test_local_hardlink_or_extra_empty_directory_protected(self):
        db = self.local_pair()
        key, pending, _, _ = self.local[0]
        link = self.root / "external"
        link.hardlink_to(pending / "sub" / "field")
        with self.assertRaises(ValueError):
            result_storage.local_manifest(pending)
        link.unlink()
        (pending / "user").mkdir()
        result_storage.sweep(self.wb, db)
        self.assertEqual(result_storage.view(db)[key]["state"], "protected")
        self.assertTrue((pending / "sub" / "field").is_file())
        self.assertTrue((pending / "user").is_dir())

    def test_local_receipt_replacement_prevents_cleanup(self):
        db = self.local_pair()
        key, pending, entry, _ = self.local[0]
        receipt = entry.parent.parent / "local-solve.json"
        receipt.write_bytes(receipt.read_bytes() + b" ")
        result_storage.sweep(self.wb, db)
        self.assertEqual(result_storage.view(db)[key]["state"], "protected")
        self.assertTrue((pending / "sub" / "field").is_file())

    def test_local_wrong_entry_does_not_delete_anything(self):
        db = self.local_pair()
        key, pending, _, source = self.local[0]
        row = db["tasks"][self.h.ident]["rounds"][0]
        row["solveEntry"] = str(source)
        result_storage.sweep(self.wb, db)
        self.assertEqual(result_storage.view(db)[key]["state"], "protected")
        self.assertTrue((pending / "sub" / "field").is_file())
        self.assertTrue((source.with_suffix(".aedtresults") / "user").is_file())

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
