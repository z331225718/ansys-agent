"""Exercise the skill's offline radius calculator using the documented input."""
import importlib.util
import json
from pathlib import Path
import unittest

SKILL = Path(__file__).resolve().parents[3] / ".agents/skills/hfss-via-optimization"
spec = importlib.util.spec_from_file_location("radius_limit", SKILL / "radius_limit.py")
radius = importlib.util.module_from_spec(spec)
spec.loader.exec_module(radius)


class RadiusLimitTests(unittest.TestCase):
    def setUp(self):
        doc = (SKILL / "references/geometry.md").read_text(encoding="utf-8")
        self.data = json.loads(doc.split("```json\n")[1].split("```")[0])

    def test_fractional_margin_and_legacy_step(self):
        self.assertNotIn("step", self.data)
        result = radius.calculate(self.data)
        self.assertEqual(result["geometry_limit"], 10.605)
        self.assertEqual(result["reachable"], 10.605)
        self.assertIsNone(result["reason"])
        for step in (1, 0.01, 0, None, "ignored"):
            with self.subTest(step=step):
                self.assertEqual(radius.calculate(dict(self.data, step=step)), result)

    def test_cap_and_exhausted_margin(self):
        result = radius.calculate(dict(self.data, cap=10.5527))
        self.assertEqual(result["reachable"], 10.5527)
        self.assertEqual(result["geometry_limit"], 10.605)
        result = radius.calculate(dict(self.data, cap=self.data["current"]))
        self.assertEqual(result["reachable"], self.data["current"])
        self.assertIn("不能继续外扩", result["reason"])
        result = radius.calculate(dict(self.data, cap=10.52))
        self.assertIsNone(result["reachable"])
        self.assertIn("手工上限", result["reason"])

    def test_obstacle_blocks_bridge_only(self):
        obstacle = dict(id="邻线", start=[10, -3], end=[10, 3], radius=1, gap=2)
        data = dict(axis=[[0, 0], [20, 0]], current=5, obstacles=[obstacle])
        self.assertEqual(radius.calculate(dict(data, shape="双圆形"))["reachable"], 7)
        result = radius.calculate(dict(data, shape="跑道形"))
        self.assertIsNone(result["reachable"])
        self.assertIn("几何净限", result["reason"])

    def test_positive_gap_required(self):
        self.data["obstacles"][0]["gap"] = 0
        with self.assertRaisesRegex(ValueError, "gap"):
            radius.calculate(self.data)

    def test_only_explicit_gnd_via_contact_can_use_zero_margin(self):
        via = dict(self.data["obstacles"][0], gap=0, gndViaEdge=True)
        data = dict(self.data, obstacles=[via])
        self.assertEqual(radius.calculate(data)["reachable"], 13.605)
        self.assertEqual(radius.calculate(dict(data, cap=11.32))["reachable"], 11.32)
        trace = dict(id="邻线", distance=15, gap=4)
        self.assertEqual(radius.calculate(dict(data, obstacles=[via, trace]))["reachable"], 11)
        edge = dict(id="不规则地孔焊盘", gndViaEdge=True, distance=11.65, gap=0)
        self.assertEqual(radius.calculate(dict(data, obstacles=[edge]))["reachable"], 11.65)
        for bad in (dict(gap=-1), dict(gndViaEdge=1), dict(gndViaEdge=False),
                    dict(radius=0), dict(end=[3, 6]), dict(gndViaEdge="true")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                radius.calculate(dict(data, obstacles=[dict(via, **bad)]))
