"""Synthetic TDR data only. No AEDT session or exported project is needed."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path


SCRIPT = (Path(__file__).resolve().parents[3] / ".agents" / "skills"
          / "hfss-via-optimization" / "tdr_locate.py")
_spec = importlib.util.spec_from_file_location("tdr_locate", SCRIPT)
tdr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tdr)


class TdrLocateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        # Each 0.299792458 mm contributes 1 ps one way at Dk=1.
        self.case = dict(unit="mm", source="A", zero_ps=3, target_ps=44, tolerance_ps=2,
                         path=[["A", "TOP", "line", .299792458, 1, 4],
                               ["TOP", "L2", "via", .299792458, 4, 4],
                               ["L2", "L3", "via", .299792458, 4, 9],
                               ["L3", "B", "line", 2.99792458, 4, 4]],
                         stubs=[["L3", "tip", "stub", .299792458, 4, 4]])

    def test_direction_axis_and_branch(self):
        forward = tdr.locate(self.case)
        self.assertEqual(forward["axis"], "roundtrip")
        self.assertEqual(forward["main_end_ps"], [53, 57])
        self.assertEqual(forward["candidates"], ["出线 L3 → B"])
        self.assertEqual(forward["rows"][-1]["end_ps"], [17, 21])
        one = tdr.locate(dict(self.case, axis="oneway", target_ps=11, tolerance_ps=0))
        self.assertEqual(one["main_end_ps"], [28, 30])
        self.assertEqual(one["candidates"], ["出线 L3 → B", "残桩分支 L3 → tip"])
        back = tdr.locate(dict(self.case, source="B"))
        self.assertEqual(back["destination"], "A")
        self.assertEqual(back["rows"][0]["region"], "入线 B → L3")
        self.assertEqual(back["rows"][-1]["start_ps"], [43, 43])
        self.assertIn("过孔 L3 → L2", back["candidates"])

    def test_missing_or_invalid_evidence(self):
        for key in self.case:
            with self.subTest(key=key), self.assertRaises(KeyError):
                tdr.locate({k: v for k, v in self.case.items() if k != key})
        for change in (dict(source="L2"), dict(zero_ps=45), dict(axis="unknown"),
                       dict(path=[["A", "B", "via", 1, 4, 3]]),
                       dict(stubs=[["X", "tip", "stub", 1, 3, 4]])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                tdr.locate(dict(self.case, **change))

    def curve(self, name, times, changes, unit="ps"):
        file = self.root / (name + ".csv")
        scale = 1000 if unit == "ns" else 1
        rows = [f"Time [{unit}],TDRZ(Diff1) [ohm]"]
        for time in times:
            rows.append(f"{Decimal(str(time)) / scale},{changes.get(time, 100)}")
        file.write_text("\n".join(rows), encoding="utf-8")
        return file

    def test_nonuniform_sampling_and_resolution(self):
        times = [0, 6, 8, 9, 43, 44, 47, 60]
        base = self.curve("base", times, {})
        trial = self.curve("trial", times, {8: 90})
        result = tdr.compare(self.case, base, trial, True)
        self.assertEqual(result["verdict"], "打偏")
        self.assertEqual(result["target_step_ps"], 3)
        self.assertEqual(result["anchor_step_ps"], 2)
        self.assertEqual(result["uncertainty_ps"], 2.5)
        wide = tdr.compare(dict(self.case, resolution_ps=35), base, trial, True)
        self.assertEqual(wide["verdict"], "证据不足")
        self.assertEqual(wide["uncertainty_ps"], 35)

    def test_cli_miss_hit_confirmation_and_bad_grid(self):
        case = self.root / "case.json"
        case.write_text(json.dumps(self.case), encoding="utf-8")
        base = self.curve("base", range(51), {44: 106.352})

        def run(trial, *flags, code=0):
            p = subprocess.run([sys.executable, "-B", str(SCRIPT), str(case),
                                "--base", str(base), "--trial", str(trial), *flags],
                               capture_output=True, encoding="utf-8")
            self.assertEqual(p.returncode, code, p.stdout + p.stderr)
            return json.loads(p.stdout)

        trial = self.curve("trial", range(51), {8: 84.88, 44: 106.602})
        self.assertEqual(run(trial)["delta"]["verdict"], "证据不足")
        miss = run(trial, "--same-condition")["delta"]
        self.assertEqual((miss["verdict"], miss["anchors_ps"], miss["offset_ps"]),
                         ("打偏", [8], -36))
        self.assertAlmostEqual(miss["delta_ohm"], -15.12)
        hit = run(self.curve("hit", range(51), {44: 101}, "ns"), "--same-condition")["delta"]
        self.assertEqual((hit["verdict"], hit["anchors_ps"]), ("命中", [44]))
        grid = list(range(51))
        grid[7] = 7.01
        self.assertIn("未逐点对齐", run(self.curve("bad", grid, {}), "--same-condition", code=2)["error"])

    def test_window_and_reference_thresholds(self):
        for unit in ("ps", "ns"):
            times = [10, 11, 12, 48, 49, 50]
            base = self.curve("base", times, {}, unit)
            for edge, anchor in (("head", 11), ("tail", 49), ("tail_far", 11), ("zero", 11)):
                trial = self.curve("trial", times, {anchor: 98}, unit)
                for n in (9, 10, 11):
                    with self.subTest(unit=unit, edge=edge, multiplier=n/10):
                        eps = Decimal("1e-7") * n
                        case = dict(self.case, tolerance_ps=3)
                        if edge == "zero":
                            case.update(zero_ps=float(11 + eps), target_ps=49)
                            expected = "打偏" if n <= 10 else "证据不足"
                            reason = "早于参考面"
                        else:
                            case["target_ps"] = float(10 + eps if edge == "head" else 50 - eps)
                            expected = "证据不足" if n <= 10 else ("打偏" if edge == "tail_far" else "命中")
                            reason = "目标在原始时间窗外或窗边"
                        result = tdr.compare(case, base, trial, True)
                        self.assertEqual(result["verdict"], expected)
                        if expected == "证据不足":
                            self.assertIn(reason, result["reason"])


if __name__ == "__main__":
    unittest.main()
