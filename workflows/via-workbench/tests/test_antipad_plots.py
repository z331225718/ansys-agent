"""逐轮反焊盘尺寸图：调整链累积、分支复位、SVG 尺寸标记与摘要归档。"""
from copy import deepcopy
from pathlib import Path
import json
import tempfile
import unittest

import antipad_plots


def axis(label, r, p, n, cap):
    return dict(label=label, r=r, cap=cap, p=p, n=n, obstacle="地焊盘",
                hits=[dict(id=1, hit=[n[0], n[1] + r], obstacle="地焊盘")])


def task():
    layers = [
        dict(name="L2", axes=[axis("微孔", 10, [0, 10], [20, 10], 30)], pads=[], paths=[], voids=[]),
        dict(name="L4", axes=[axis("微孔", 8, [0, 12], [20, 12], 20),
                              axis("深孔", 11, [0, 0], [20, 0], 25)], pads=[], paths=[], voids=[]),
    ]
    rounds = [
        dict(number=0, version="base", cycleId=1, baseVersion="", decision="保留基线"),
        dict(number=1, version="r1", baseVersion="base", cycleId=1,
             submission=dict(adjustment=dict(kind="antiPad", layer="L2", beforeMil=10, afterMil=12,
                                             limitMil=18, gapMil=6, bridge=True))),
        dict(number=2, version="r2", baseVersion="r1", cycleId=1,
             submission=dict(adjustment=dict(kind="antiPad", layer="L4", beforeMil=11, afterMil=13,
                                             limitMil=16, gapMil=4, bridge=False))),
        dict(number=2, version="r2b", baseVersion="base", cycleId=1,
             submission=dict(adjustment=dict(kind="antiPad", layer="L4", beforeMil=8, afterMil=9,
                                             limitMil=15, gapMil=3, bridge=False))),
    ]
    return dict(id="case", layers=layers, rounds=rounds)


class AntipadPlotTests(unittest.TestCase):
    def test_ground_patch_uses_actual_origin_and_respects_rollback(self):
        t = task()
        t["layers"][0]["originMm"] = [2, 3]
        part = dict(startMm=[2, 3], endMm=[2.254, 3], lengthMil=10, widthMil=6)
        t["rounds"][1]["submission"]["adjustment"] = dict(
            kind="groundPatch", groundNet="GND", perLayer=[dict(part, layer="L2"), dict(part, layer="L4")])
        upper, lower = antipad_plots._render(t, t["rounds"][2])["layers"]
        self.assertIn('points="0,-3 10,-3 10,3 0,3"', upper["svg"])
        self.assertIn("GND 补铜 10 × 6 mil", upper["svg"])
        self.assertEqual(upper["axes"][0]["afterMil"], 10)
        self.assertEqual(lower["patches"][0]["points"], [])
        self.assertNotIn("GND 补铜", lower["svg"])
        self.assertFalse(antipad_plots._render(t, t["rounds"][3])["layers"][0]["patches"])

    def test_lineage_applies_changes_per_axis_and_resets_on_branch(self):
        t = task()
        state = {row["name"]: row for row in antipad_plots.effective_state(t, t["rounds"][2])}
        self.assertEqual([(a["label"], a["r"], a["bridge"], a["changed"]) for a in state["L2"]["axes"]],
                         [("微孔", 12.0, True, True)])
        self.assertEqual([(a["label"], a["r"], a["bridge"], a["changed"]) for a in state["L4"]["axes"]],
                         [("微孔", 8.0, False, False), ("深孔", 13.0, False, True)])
        branch = {row["name"]: row for row in antipad_plots.effective_state(t, t["rounds"][3])}
        self.assertEqual([(a["label"], a["r"], a["changed"]) for a in branch["L4"]["axes"]],
                         [("微孔", 9.0, True), ("深孔", 11.0, False)])
        self.assertEqual(branch["L2"]["axes"][0]["r"], 10.0)
        baseline = {row["name"]: row for row in antipad_plots.effective_state(t, t["rounds"][0])}
        self.assertEqual([a["r"] for a in baseline["L4"]["axes"]], [8.0, 11.0])

    def test_record_freezes_each_layer_with_dimension_marks_and_reads_back(self):
        t = task()
        row = t["rounds"][2]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot = antipad_plots.record(root, t, row)
            self.assertIsNotNone(snapshot)
            self.assertRegex(row["antipadKey"], r"^[0-9a-f]{32}$")
            self.assertRegex(row["antipadHash"], r"^[0-9a-f]{64}$")
            self.assertEqual(snapshot["version"], "r2")
            self.assertEqual(snapshot["number"], 2)
            self.assertEqual([l["layer"] for l in snapshot["layers"]], ["L2", "L4"])
            changed = {l["layer"]: l for l in snapshot["layers"]}["L4"]
            self.assertTrue(changed["changed"])
            self.assertEqual([(a["label"], a["afterMil"], a["changed"]) for a in changed["axes"]],
                             [("微孔", 8.0, False), ("深孔", 13.0, True)])
            l2svg = snapshot["layers"][0]["svg"]
            self.assertIn("反焊盘逐层尺寸图", l2svg)
            self.assertIn("微孔 · R 12 mil", l2svg)
            self.assertIn("原 10 · 上限 18 · 净距 6 · 拟加桥", l2svg)
            self.assertIn('stroke="#ffe09a"', l2svg)
            l4svg = changed["svg"]
            self.assertIn("深孔 · R 13 mil", l4svg)
            self.assertIn("原 11 · 上限 16 · 净距 4 · 原避空", l4svg)
            self.assertNotIn("<script", l2svg.lower())
            raw = (root / "antipad-plots" / (row["antipadHash"] + ".json")).read_bytes()
            self.assertEqual(antipad_plots._digest(raw), row["antipadHash"])
            viewed = antipad_plots.view(root, t)
            self.assertEqual(viewed[row["antipadKey"]]["version"], "r2")
            # 已留存轮次按冻结档案读取，未留存历史轮次自动按调整链补齐。
            self.assertEqual(len(viewed), len(t["rounds"]))
            self.assertIn(antipad_plots.row_key(t["rounds"][0]), viewed)

    def test_round_without_preview_layers_is_skipped_and_tamper_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(antipad_plots.record(root, dict(layers=[]), dict(number=0, version="base")))
            t = task()
            row = t["rounds"][1]
            self.assertIsNotNone(antipad_plots.record(root, t, row))
            path = root / "antipad-plots" / (row["antipadHash"] + ".json")
            data = json.loads(path.read_bytes())
            data["layers"][0]["svg"] = data["layers"][0]["svg"].replace("R 12", "R 99")
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "已变化"):
                antipad_plots.read(root, row["antipadHash"])
            viewed = antipad_plots.view(root, t)
            self.assertNotIn(row["antipadKey"], viewed)
            self.assertNotIn("auto:1:1:r1", viewed)

    def test_dual_proposed_and_quantized_values_single_and_per_layer(self):
        t = task()
        t["rounds"].append(dict(
            number=3, version="r3", baseVersion="base", cycleId=1,
            adjustment=dict(
                kind="antiPad",
                layer="L2",
                beforeMil=10,
                proposedMil=12.3,
                afterMil=12.5,
                limitMil=18.2,
                limitGridMil=18.0,
                gapMil=6,
                bridge=True,
                quantized=True,
            ),
        ))
        t["rounds"].append(dict(
            number=4, version="r4", baseVersion="base", cycleId=1,
            adjustment=dict(
                kind="antiPad",
                unit="mm",
                perLayer=[
                    dict(layer="L2", beforeMil=0.254, proposedMil=0.278, afterMil=0.28,
                         limitMil=0.35, gapMil=0.10, bridge=False, quantized=True),
                    dict(layer="L4", beforeMil=0.2794, proposedMil=0.33, afterMil=0.33,
                         limitMil=0.4064, gapMil=0.1016, bridge=False, quantized=False),
                ],
            ),
        ))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap3 = antipad_plots.record(root, t, t["rounds"][4])
            l2 = {l["layer"]: l for l in snap3["layers"]}["L2"]
            self.assertIn("提议 12.3 → 下发 12.5", l2["svg"])
            self.assertIn("原 10 · 提议 12.3 → 下发 12.5 · 上限 18.2 · 净距 6 · 拟加桥", l2["svg"])
            self.assertEqual(l2["axes"][0]["proposedMil"], 12.3)
            self.assertEqual(l2["axes"][0]["afterMil"], 12.5)
            self.assertEqual(l2["axes"][0]["limitGridMil"], 18.0)
            self.assertTrue(l2["axes"][0]["quantized"])

            state4 = antipad_plots.effective_state(t, t["rounds"][5])
            state4_l2 = {l["name"]: l for l in state4}["L2"]
            expected_r_mil = 0.28 / antipad_plots.MM_PER_MIL
            self.assertAlmostEqual(state4_l2["axes"][0]["r"], expected_r_mil, places=4)
            self.assertGreater(state4_l2["axes"][0]["r"], 10.0)
            self.assertAlmostEqual(state4_l2["axes"][0]["beforeMil"], 10.0, places=4)
            self.assertTrue(state4_l2["changed"])

            snap4 = antipad_plots.record(root, t, t["rounds"][5])
            layers4 = {l["layer"]: l for l in snap4["layers"]}
            self.assertIn("微孔 · R 0.28 mm", layers4["L2"]["svg"])
            self.assertIn("原 0.254 · 提议 0.278 → 下发 0.28 · 上限 0.35 · 净距 0.1 · 原避空", layers4["L2"]["svg"])
            self.assertIn("0.254 mm (10 mil)", layers4["L2"]["svg"])
            self.assertEqual(layers4["L2"]["axes"][0]["unit"], "mm")
            self.assertEqual(layers4["L2"]["axes"][0]["afterMil"], 0.28)
            self.assertEqual(layers4["L2"]["axes"][0]["proposedMil"], 0.278)
            # proposedMil == afterMil and quantized=False keeps original detail format
            self.assertNotIn("提议 0.33", layers4["L4"]["svg"])
            self.assertIn("原 0.2794 · 上限 0.4064 · 净距 0.1016 · 原避空", layers4["L4"]["svg"])

            # Verify geometry matching with dual axes (only the matching 10 mil axis is updated)
            dual_t = deepcopy(t)
            dual_t["layers"][0]["axes"].append(dict(
                label="深孔", p=[40, 0], n=[60, 0], r=14.0, cap=20.0, hits=[],
            ))
            dual_state = antipad_plots.effective_state(dual_t, dual_t["rounds"][5])
            dual_l2 = {l["name"]: l for l in dual_state}["L2"]
            self.assertAlmostEqual(dual_l2["axes"][0]["r"], expected_r_mil, places=4)
            self.assertTrue(dual_l2["axes"][0]["changed"])
            self.assertAlmostEqual(dual_l2["axes"][1]["r"], 14.0, places=4)
            self.assertFalse(dual_l2["axes"][1]["changed"])

            # Legacy round without proposedMil retains no new keys or text
            snap_legacy = antipad_plots.record(root, t, t["rounds"][1])
            legacy_l2 = {l["layer"]: l for l in snap_legacy["layers"]}["L2"]
            self.assertNotIn("proposedMil", legacy_l2["axes"][0])
            self.assertNotIn("提议", legacy_l2["svg"])
            self.assertIn("原 10 · 上限 18 · 净距 6 · 拟加桥", legacy_l2["svg"])
            self.assertIn(">10 mil</text>", legacy_l2["svg"])


if __name__ == "__main__":
    unittest.main()
