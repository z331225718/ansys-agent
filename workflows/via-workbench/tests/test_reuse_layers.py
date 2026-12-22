"""Offline checks. The documentation's sample doubles as an executable example."""
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

SKILL = Path(__file__).resolve().parents[3] / ".agents/skills/hfss-via-optimization"
spec = importlib.util.spec_from_file_location("reuse_layers", SKILL / "reuse_layers.py")
reuse = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reuse)


class ReuseTests(unittest.TestCase):
    def setUp(self):
        doc = (SKILL / "references/reuse.md").read_text(encoding="utf-8")
        self.data = json.loads(doc.split("```json\n")[1].split("```")[0])
        self.src = self.data["source"]
        self.dst = self.data["target"]

    def rows(self):
        return reuse.propose(self.data)["candidates"]

    def test_units_inherit_and_exact_ratio(self):
        row = self.src["adjustments"][0]
        self.assertEqual(self.rows()[0]["sourceRadiusMil"], 11)
        row.update(afterMil=1, unit="mm")
        self.assertEqual(self.rows()[0]["gridRadiusMil"], 39.5)
        self.assertAlmostEqual(self.rows()[0]["sourceRadiusMil"], 5000/127)
        for invalid in ("inch", "", None):
            row.update(unit=invalid)
            self.assertTrue(reuse.propose(self.data)["held"])

    def test_cli_decimal_grid(self):
        row = self.src["adjustments"][0]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "input.json"
            for literal, unit, grid in (
                ("11", None, 11), ("9007199254740993", None, None),
                ("9007199254740993.0", None, None), ("9007199254740993e0", None, None),
                ("0.28574999999999999", "mm", 11), ("0.28575", "mm", 11.5),
                ("0.28575000000000001", "mm", 11.5),
            ):
                with self.subTest(literal=literal):
                    row["afterMil"] = "RAW"
                    if unit:
                        row["unit"] = unit
                    path.write_text(json.dumps(self.data).replace('"RAW"', literal), encoding="utf-8")
                    output = subprocess.check_output([sys.executable, "-X", "utf8",
                                                      str(SKILL / "reuse_layers.py"), str(path)])
                    result = json.loads(output)
                    self.assertEqual([r["sourceLayer"] for r in result["held"]],
                                     ["L2"] if grid is None else [])
                    self.assertEqual([r["gridRadiusMil"] for r in result["candidates"]
                                      if r["sourceLayer"] == "L2"], [] if grid is None else [grid])
                    self.assertEqual(result["candidates"][-1]["layer"], "L6")
                    if unit:
                        first = result["candidates"][0]
                        self.assertEqual(first.get("sourceValueText", str(first["sourceValue"])), literal)

    def test_lossy_grid(self):
        row = self.src["adjustments"][0]
        row.update(afterMil=9007199254740993, unit="mil")
        result = reuse.propose(self.data)
        self.assertEqual([r["sourceLayer"] for r in result["held"]], [row["layer"]])
        self.assertFalse(any(r["sourceLayer"] == row["layer"] for r in result["candidates"]))

    def test_zero_grid_and_overflow_held(self):
        row = self.src["adjustments"][0]
        for value in (.005, 1e308):
            with self.subTest(value=value):
                row.update(afterMil=value, unit="mm")
                result = reuse.propose(self.data)
                self.assertEqual([r["sourceLayer"] for r in result["held"]], [row["layer"]])
                self.assertFalse(any(r["sourceLayer"] == row["layer"] for r in result["candidates"]))

    def test_exit_neighbors_and_nonuniform_stack(self):
        a, b, c, pad = self.rows()
        self.assertEqual([(x["sourceLayer"], x["layer"]) for x in (a,b,c)],
                         [("L2","L2"), ("L6","L8"), ("L8","L10")])
        self.assertAlmostEqual(pad["projectedZMm"], .50)
        self.assertEqual(pad["layer"], "L6")
        self.assertAlmostEqual(pad["distanceMm"], .01)
        self.assertNotIn("afterMil", pad)
        self.assertAlmostEqual(reuse.propose(self.data)["pitchMm"], .8)

    def test_l3_to_l5_role_not_layer_number(self):
        self.src.update(route="L3")
        self.dst.update(route="L5", antiPadLayers=["L1","L2","L4","L6"])
        first = self.src["adjustments"][0]
        self.src["adjustments"] = [dict(first, layer="L1"), first, dict(first, layer="L4",role="exit")]
        self.assertEqual([x["layer"] for x in self.rows()], ["L1","L2","L6"])
        first.update(role="exit")
        self.assertEqual([x["layer"] for x in self.rows()], ["L1","L4","L6"])
        first.pop("role")
        self.assertEqual([x["layer"] for x in self.rows()], ["L1","L6"])
        self.assertIn("用途", reuse.propose(self.data)["held"][0]["reason"])

    def test_reversed_stack_and_blind_segment(self):
        self.data["layers"].reverse()
        self.src.update(span=["L2","L7"],zMm={"L2":-.1,"L4":-.35,"L7":-.6})
        self.dst.update(span=["L2","L9"],zMm={"L2":-.1,"L5":-.39,"L6":-.51,"L7":-.60,"L9":-1})
        self.assertEqual([x["layer"] for x in self.rows()], ["L2","L8","L10","L6"])
        self.assertAlmostEqual(self.rows()[-1]["projectedZMm"], -.55)
        self.dst.update(span=["L2","L10"])
        self.assertFalse(any(x["kind"] == "nfp" for x in self.rows()))

    def test_protected_layers_ties_and_missing_height(self):
        self.dst.update(antiPadLayers=["L2","L10"],nfpLayers=["L5","L7"])
        self.assertEqual([x["layer"] for x in self.rows()], ["L2","L10","L7"])
        self.dst["zMm"]["L5"] = .4
        self.assertEqual([x["layer"] for x in self.rows()], ["L2","L10"])
        self.assertIn("等距", reuse.propose(self.data)["held"][-1]["reason"])
        del self.dst["zMm"]["L9"]
        self.assertEqual([x["layer"] for x in self.rows()], ["L2","L10"])

    def test_target_evidence_required_and_collisions_held(self):
        self.dst.update(entryLow=False,exitLow=False,barrelHigh=False)
        self.assertFalse(self.rows())
        self.dst.update(entryLow=True)
        self.src["adjustments"].append(dict(self.src["adjustments"][0],afterMil=14))
        self.assertFalse(self.rows())
        self.assertEqual(sum("同层" in x["reason"] for x in reuse.propose(self.data)["held"]),2)

    def test_unrelated_cases_and_fake_pitch(self):
        for change in (dict(board="B"),dict(refdes="J14"),dict(interface="Bump"),
                       dict(entry="L2"),dict(route="L7"),dict(viaCentersMm=[[0,0],[0,.81]]),
                       dict(viaCentersMm=None, pitchMm=.8),dict(viaCentersMm=[[0,0],[0,0]])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                reuse.propose(dict(self.data, target=dict(self.dst, **change)))

    def test_role_mapping_uses_physical_order_and_no_wraparound(self):
        self.data["layers"][7] = "PWR_REF"
        self.src["adjustments"][2]["layer"] = "PWR_REF"
        self.dst.update(antiPadLayers=["PWR_REF","L10"])
        self.assertEqual([x["layer"] for x in self.rows()][:2], ["PWR_REF","L10"])
        self.dst.update(route="L10",antiPadLayers=["L9","L1"])
        self.assertEqual([x["layer"] for x in self.rows()], ["L9"])

    def test_grid_reference_fields_preserve_raw_source_values(self):
        self.src["adjustments"][0]["afterMil"] = 10.625
        self.src["adjustments"][-1]["afterMil"] = 14.8
        a, _b, _c, pad = self.rows()
        self.assertEqual((a["sourceRadiusMil"], a["gridRadiusMil"]), (10.625, 10.5))
        self.assertEqual((pad["sourceDiameterMil"], pad["gridDiameterMil"]), (14.8, 15.0))
        self.assertNotIn("afterMil", pad)
