"""标准库单测。仅检查合成输入、曲线和时间证据，不启动 Worker 或桌面。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parent
with patch.object(sys, "path", [str(HERE), str(HERE.parent), *sys.path]):
    import optimization_lab as lab
    from opt_curves import compare, evaluate
    import round_curves
    import workflow


class LabTests(unittest.TestCase):
    def test_synthetic_worker_emits_passive_transmission_and_diff1_tdr(self):
        worker = Mock()
        worker._run_prototype_mock_solver.return_value = 0
        lab.install_model(worker)
        with tempfile.TemporaryDirectory() as temp:
            transmissions, dips = [], []
            for version in ("R1", "R2"):
                model = lab.geometry("A", version)
                entry = lab.project(Path(temp) / version, model)
                job = dict(solver_mode="mock", solver="ansys", entry_file=entry.name)
                self.assertEqual(worker._run_prototype_mock_solver(job, entry.parent, Mock(), Mock()), 0)
                curve = entry.with_suffix(".s4p").read_bytes()
                self.assertEqual(curve, lab.touchstone(model))
                lines = curve.splitlines()[2:]
                self.assertEqual(len(lines), 4 * 1341)
                magnitudes = []
                for i in range(0, len(lines), 4):
                    freq, r, _, _, _, re, im, *_ = map(float, lines[i].split())
                    self.assertEqual(freq, i / 80)
                    magnitude = abs(complex(re, im))
                    self.assertGreater(magnitude, 0)
                    self.assertLessEqual(r + magnitude, 1)
                    magnitudes.append(magnitude)
                self.assertGreater(magnitudes[0], magnitudes[-1])
                transmissions.append(magnitudes)
                tdr = (entry.parent / "Diff1_TDR.csv").read_bytes()
                self.assertEqual(tdr, lab.tdr_csv(dict(model, version="ignored")))
                header, *rows = tdr.decode("ascii").splitlines()
                self.assertEqual(header, "Time [ps],TDRZ(Diff1) [ohm]")
                times, ohms = zip(*(map(float, row.split(",")) for row in rows))
                self.assertEqual(times, tuple(i / 2 for i in range(321)))
                self.assertGreater(max(ohms), 100)
                self.assertLess(min(ohms), 100)
                dips.append(min(ohms))
                plot = dict(source="mock",
                            frequency=round_curves.frequency(entry.with_suffix(".s4p"), [1, 2, 3, 4]),
                            tdr=round_curves.tdr(entry.parent / "Diff1_TDR.csv"))
                lab.check_plots(plot, curve, tdr, "mock")
            self.assertGreater(transmissions[1][400], transmissions[0][400])
            self.assertGreater(dips[1], dips[0])

    def test_frozen_models_and_independent_curves(self):
        hashes = set()
        with tempfile.TemporaryDirectory() as temp:
            wb = workflow.Workbench(Path(temp) / "workbench")
            for label in "CD":
                ident, revision, plan = lab.make_case(wb, label)
                task = wb.read()["tasks"][ident]
                self.assertEqual(revision, wb.read()["caseVersions"][ident])
                self.assertEqual((task["phase"], task["intent"], task["attempts"]), (3, None, []))
                change = plan["candidates"][0]
                workflow.adjustment(change, task["frozenValues"])
                scores = []
                for version, entry in (("R1", Path(task["model"])), ("R2", Path(change["entry"]))):
                    model = json.loads(entry.read_bytes())
                    self.assertEqual(model, lab.geometry(label, version))
                    self.assertEqual(model, json.loads((entry.with_suffix(".aedb") / "edb.def").read_bytes()))
                    curve = entry.with_suffix(".s4p")
                    curve.write_bytes(lab.touchstone(model))
                    self.assertEqual(lab.touchstone(dict(model, version="ignored")), curve.read_bytes())
                    score = evaluate(curve, task["frozenValues"], ports=plan["ports"])
                    self.assertEqual(score["samples"], 801)
                    self.assertEqual(score["mainOK"], version == "R2")
                    self.assertEqual(score["highOK"], version == "R2")
                    hashes.add(score["matrixHash"])
                    scores.append(score)
                self.assertTrue(compare(*scores)["better"])
        self.assertEqual(len(hashes), 4)

    def test_serial_verification_rejects_early_submission_even_with_one_worker(self):
        def pair(t):
            return [dict(created=t+i, started=t+i+.2, finished=t+i+.9) for i in (0, 1)]

        groups = {"C": pair(0), "D": pair(2)}
        self.assertEqual(lab.check_intervals(groups)["serialGapSeconds"], .3)
        groups["D"][0]["created"] = 1.7
        with self.assertRaisesRegex(AssertionError, "未等待"):
            lab.check_intervals(groups)

    def test_serial_auto_waits_for_previous_case_and_keeps_owner(self):
        cases = [dict(id=k, label=k, revision=3, runId="plan-"+k) for k in "CD"]
        rows = {k: dict(state="ready") for k in "CD"}
        scheduler = Mock()
        with patch.dict(sys.modules, optimizer=scheduler):
            lab.auto_request(None, cases, rows, "owner")
            rows["C"]["state"] = "running"
            lab.auto_request(None, cases, rows, "owner")
            self.assertEqual(scheduler.request.call_count, 1)
            rows["C"]["state"] = "completed"
            lab.auto_request(None, cases, rows, "owner")
        calls = [call.args[1] for call in scheduler.request.call_args_list]
        self.assertEqual([body["id"] for body in calls], ["C", "D"])
        self.assertTrue(all(body["ownerId"] == body["rootId"] == "owner"
                            and body["execution"] == "serial" for body in calls))

    def test_real_solver_cannot_be_submitted(self):
        client = lab.LabClient("http://127.0.0.1:1", "test")
        with self.assertRaisesRegex(AssertionError, "真实求解"):
            client.submit(None, mode="real")
