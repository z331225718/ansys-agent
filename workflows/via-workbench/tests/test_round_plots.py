"""仅合成证据。验证补交原生曲线、归属、留存与人工登记边界。"""
import base64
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
    from test_via_queue import act


class PlotTests(unittest.TestCase):
    def setUp(self):
        self.h = harness.OptimizerTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.wb, self.root = self.h.wb, self.h.root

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
