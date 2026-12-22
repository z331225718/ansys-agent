"""仅合成证据。验证补交原生曲线、归属、留存与人工登记边界。"""
import base64
from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
with patch.object(sys, "path", [str(HERE), str(HERE.parent), *sys.path]):
    import plot_fixture
    import test_optimizer as harness
    import optimizer
    import round_plots
    import workflow
    from test_via_queue import act, prepared


class PlotTests(unittest.TestCase):
    def setUp(self):
        self.h = harness.OptimizerTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.wb, self.root = self.h.wb, self.h.root

    def _submitted(self, candidate=False):
        root = self.root.parent / ("trial" if candidate else "baseline")
        _, _, ticket, version, _ = prepared(root, "A", candidate=candidate)
        wb = workflow.Workbench(root)
        task = act(wb, "submit", intentId=ticket, version=version, jobId="17", detail="合成回执")["task"]
        folder = Path(task["directory"]) / "measurements" / ticket
        folder.mkdir(parents=True)
        inputs = plot_fixture.inputs()
        (folder / "channel.s4p").write_bytes(base64.b64decode(inputs["s4p"]))
        (folder / "Diff1_TDR.csv").write_bytes(base64.b64decode(inputs["tdr"]))
        return wb, task, folder, dict(folder=ticket, ports=inputs["ports"])

    def test_automatic_measurement_of_submitted_baseline_and_candidate_never_writes(self):
        for candidate in (False, True):
            wb, task, folder, inputs = self._submitted(candidate)
            before = wb.read()
            values = task["frozenValues"]
            scores, plots = round_plots.automatic(wb, wb.read(), task, inputs, [10, 80])
            expected = harness.opt_curves.evaluate(folder / "channel.s4p", values, ports=inputs["ports"])
            self.assertEqual({key: scores[key] for key in expected}, expected)
            self.assertEqual(scores["tdrWindow"], "10–80 ps")
            self.assertAlmostEqual(scores["tdrOffset"], 6235/70 - values["目标差分阻抗"])
            self.assertEqual(plots["curveHash"], expected["curveHash"])
            self.assertEqual(plots["tdrHash"], sha256((folder / "Diff1_TDR.csv").read_bytes()).hexdigest())
            self.assertEqual(plots["tdrOrigin"], "manual")
            self.assertEqual(wb.read(), before)

    def test_automatic_disallows_mismatched_folder_overrides_and_mock(self):
        wb, task, folder, inputs = self._submitted()
        for data in (None, {}, dict(inputs, folder="../bad"), dict(inputs, folder="old"),
                     dict(inputs, ports=[1, 1, 3, 4]), dict(inputs, s4p="manual"), dict(inputs, main=-20)):
            with self.subTest(data=data), self.assertRaises(ValueError):
                round_plots.automatic(wb, wb.read(), task, data, [10, 80])
        for receipt in (None, dict(task["submission"], queueManaged=True, queueMode="real"),
                        dict(task["submission"], queueMode="mock")):
            with self.assertRaises(ValueError):
                round_plots.automatic(wb, wb.read(), dict(task, submission=receipt), inputs, [10, 80])

    def test_automatic_uses_fetched_files_first_and_checks_both_digests(self):
        wb, task, folder, inputs = self._submitted()
        receipt = task["submission"]
        receipt.update(queueManaged=True, queueMode="real", queueTerminal="SUCCEEDED", queueReportHash="a" * 64)
        ticket = receipt["intentId"]
        result = wb.root / "jobqueue" / ticket / "result"
        result.mkdir(parents=True)
        s4p, tdr = result / "curve.s4p", result / "Diff1_TDR.csv"
        s4p.write_bytes((folder / "channel.s4p").read_bytes())
        (folder / "channel.s4p").write_bytes(b"invalid supplement")
        hashes = {"_jobqueue_run_summary.json": receipt["queueReportHash"], s4p.name: sha256(s4p.read_bytes()).hexdigest()}
        job = dict(intentId=ticket, id=task["id"], version=receipt["version"], jobId=17, mode="real",
                   state="SUCCEEDED", fetched=True, closed=True, outputHashes=hashes)

        def measure(**changes):
            db = dict(queueJobs={ticket: dict(job, **changes)})
            return round_plots.automatic(wb, db, task, inputs, [10, 80])

        self.assertEqual(measure()[1]["tdrOrigin"], "manual")
        tdr.write_bytes((folder / tdr.name).read_bytes())
        hashes[tdr.name] = sha256(tdr.read_bytes()).hexdigest()
        (folder / tdr.name).unlink()
        self.assertEqual(measure()[1]["tdrOrigin"], "queue")
        for change in (dict(mode="mock"), dict(fetched=False), dict(closed=False), dict(jobId=42),
                       dict(state="FAILED"), dict(id="other"), dict(version="R8"), dict(intentId="other")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                measure(**change)
        for filename in hashes:
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                measure(outputHashes={**hashes, filename: "f" * 64})

    def test_dsh_uses_fixed_files_under_case_and_never_embeds_raw_attachments(self):
        t = self.wb.state()["task"]
        folder = Path(t["directory"]) / "measurements" / "base"
        folder.mkdir(parents=True)
        files = plot_fixture.inputs()
        for name, key in (("channel.s4p", "s4p"), ("Diff1_TDR.csv", "tdr")):
            (folder / name).write_bytes(base64.b64decode(files[key]))
        def record(name):
            return act(self.wb, "record", version="R1", main=-14, mainFreq=23, high=-10, highFreq=37,
                       verified=True, result="已核对", direction="检查回流", evidence="合成",
                       plotInputs=dict(ports=[1, 2, 3, 4], folder=name))
        for name in ("../base", str(folder), "sub/base", "missing"):
            with self.assertRaises(ValueError):
                record(name)
        state = record("base")
        row = state["task"]["rounds"][0]
        sample = self.wb.read()["tasks"][t["id"]]["memoryV1"]["samples"][row["memorySample"]]
        self.assertEqual(sample["coverage"], "baseline")
        self.assertTrue(sample["metricMismatch"])
        self.assertIsNone(sample["intentId"])
        self.assertEqual(sample["location"]["verdict"], "unknown")
        self.assertEqual(sample["response"]["dipSource"], "unknown")
        self.assertEqual(sample["submittedDb"][0], -14)
        self.assertEqual(state["roundPlots"][row["plotKey"]]["tdr"][0], [0, 90])
        self.assertEqual(self.wb.state()["roundPlots"], state["roundPlots"])
        self.assertNotIn(files["s4p"], self.wb.file.read_text(encoding="utf-8"))

    def test_review_without_native_tdr_needs_supplement_and_never_reposts(self):
        h = self.h
        client = h.client = harness.CurveQueue(mode="real")
        harness.lab.write_json(h.config, dict(server=client.server, allowReal=True))
        for change in h.plan["candidates"]:
            change.update(preview="合成预览", direction="改半径")
        plan = dict(h.plan, mode="real", reviewed=True, design="ViaA", setup="Setup1")
        grant = optimizer.authorize(self.root, h.ident, h.revision, plan, allow_real=True)
        run = grant["runId"]
        h.request(dict(action="optimizeRun", id=h.ident, revision=h.revision, runId=run,
                       ownerId="root", rootId="root", execution="serial"))
        h.tick()
        job = client.jobs[1]
        job["returned_files"] = [f for f in job["returned_files"] if not f["path"].endswith(".csv")]
        job["status"] = "SUCCEEDED"
        fetch = client.fetch
        def no_tdr(jid, path, **kwargs):
            result = fetch(jid, path, **kwargs)
            (path / "Diff1_TDR.csv").unlink()
            return result
        with patch.object(client, "fetch", no_tdr):
            h.tick()
        result = optimizer.details(self.root, h.ident)["awaitReview"]
        evidence = dict(verified=True, converged=True, runId=run, jobId=1, curveHash=result["curveHash"],
                        dip=False, direction="核对", evidence="合成曲线", result="已核对",
                        tdrWindow="10–80 ps", tdrOffset=0, tdrRipple=8)
        before = self.wb.read()
        with self.assertRaisesRegex(ValueError, "Diff1"):
            optimizer.review_result(self.root, h.ident, run, evidence)
        csv = self.root / "native.csv"
        csv.write_bytes(client.tdr[1].replace(b"Diff1", b"Diff2"))
        with self.assertRaisesRegex(ValueError, "Diff1"):
            optimizer.review_result(self.root, h.ident, run, evidence, tdr_csv=csv)
        self.assertEqual(self.wb.read(), before)
        csv.write_bytes(client.tdr[1])
        optimizer.review_result(self.root, h.ident, run, evidence, tdr_csv=csv)
        self.assertEqual(len(client.jobs), 1)
        csv.unlink()
        state = workflow.Workbench(self.root).state(h.ident)
        key = result["intentId"]
        self.assertEqual(state["roundPlots"][key]["tdrOrigin"], "review")
        self.assertEqual(state["roundPlots"][key]["curveHash"], result["curveHash"])
        self.assertEqual(state["task"]["rounds"][0]["plotKey"], key)
        self.assertNotIn("roundPlots", optimizer.status(self.root)["cases"][0])

    def test_corrupt_plot_blocks_cleanup_and_keeps_both_original_jobs(self):
        h = self.h
        h.start_candidate()
        first = h.current()["rounds"][0]["intentId"]
        j = self.wb.read()["queueJobs"][first]
        path = self.root / "round-plots" / (j["plotHash"] + ".json")
        path.write_bytes(b"{}")
        h.tick()
        h.client.jobs[2]["status"] = "SUCCEEDED"
        h.tick()
        state = self.wb.state(h.ident)
        self.assertEqual(state["resultStorage"][first]["state"], "protected")
        self.assertNotIn(first, state["roundPlots"])
        self.assertEqual(len(state["roundPlots"]), 1)
        for key in state["resultStorage"]:
            folder = self.root / "jobqueue" / key
            self.assertTrue((folder / "input.zip").is_file())
            self.assertTrue((folder / "result" / "Diff1_TDR.csv").is_file())

    def test_no_cross_case_plot_and_no_cleanup_on_persist_failure(self):
        h = self.h
        h.start_candidate()
        first = h.current()["rounds"][0]["intentId"]
        with self.assertRaises(ValueError):
            round_plots.verify(self.root, dict(self.wb.read()["queueJobs"][first], id="different"))
        h.tick()
        h.client.jobs[2]["status"] = "SUCCEEDED"
        with patch.object(round_plots, "save", side_effect=OSError("disk")):
            h.tick(error=True)
        self.assertEqual(len(h.current()["rounds"]), 1)
        for key in self.wb.read()["queueJobs"]:
            self.assertTrue((self.root / "jobqueue" / key / "result" / "curve.s4p").is_file())
