"""合成出线段。常规回归不打开 AEDB。"""
import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), *sys.path]):
    import ground_patch
    import ground_patch_edb
    import round_plots
    import workflow


VALUES = {"调整 Anti-pad": "是", "目标差分阻抗": 90, "TDR 允许偏差": .05, "最小铜间距": 4}


def change():
    common = dict(netChanged=True, validated=True, readback="合成地铜搭接及重开回读")
    parts = [dict(common, layer=layer, startMm=[.508, 0], endMm=[1.143, 0], widthMil=w,
                  maxLengthMil=26, maxWidthMil=24, gapMil=4.5, groundConnected=True, addedAreaMil2=300)
             for layer, w in [("L06_GND", 20), ("L8", 22)]]
    return dict(common, kind="groundPatch", cause="routeReferenceLoss", routeLayer="L7", groundNet="GND",
                signalLayers=["TOP", "L06_GND", "L7", "L8", "BOTTOM"], routeWindowPs=[40, 60],
                routePeakOhm=98, referenceEvidence="Diff1 从器件端入射，走线投影在两侧开窗内", perLayer=parts)


class PatchTests(unittest.TestCase):
    task = dict(route="L7", p="TX_P", n="TX_N", frozenValues=VALUES)

    def test_both_sides_and_single_side(self):
        body = change()
        for parts in [body["perLayer"], body["perLayer"][1:]]:
            result = workflow.adjustment(dict(body, perLayer=parts), VALUES, task=self.task)
            self.assertEqual(result, workflow.adjustment(result, VALUES))
            self.assertEqual([p["layer"] for p in result["perLayer"]], [p["layer"] for p in parts])
            self.assertAlmostEqual(result["perLayer"][0]["lengthMil"], 25)
        # 导体层有删减，按实际顺序取相邻层，不能按层名做 ±1。
        body["signalLayers"].remove("L8")
        body["perLayer"][1]["layer"] = "BOTTOM"
        self.assertEqual(workflow.adjustment(body, VALUES)["perLayer"][1]["layer"], "BOTTOM")

    def test_diagnosis_and_config(self):
        for key, value in (("kind", "nfp"), ("cause", "viaBarrel"), ("referenceEvidence", "待核实"),
                           ("groundNet", "TX_P"), ("groundNet", "VDD"), ("groundNet", "GND_SENSE"),
                           ("routeLayer", "L8"), ("routeWindowPs", [60, 40]), ("routeWindowPs", [True, 30]),
                           ("routePeakOhm", 94.5), ("routePeakOhm", float("nan")), ("signalLayers", []),
                           ("perLayer", []), ("bridge", True), ("layer", "L7"), ("validated", False)):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                workflow.adjustment(dict(change(), **{key: value}), VALUES, task=self.task)
        for key in ("调整 Anti-pad", "调整参考地补铜"):
            with self.assertRaisesRegex(ValueError, "未启用"):
                workflow.adjustment(change(), dict(VALUES, **{key: "否"}))
        workflow.adjustment(change(), dict(VALUES, **{"调整 Anti-pad": "否", "调整参考地补铜": "是"}))

    def test_independent_checks_each_layer(self):
        for key, value in (("layer", "L06_GND"), ("layer", "TOP"), ("layer", "L7"), ("layer", "L9"),
                           ("kind", "antiPad"), ("validated", False), ("netChanged", False),
                           ("groundConnected", False), ("readback", ""), ("addedAreaMil2", 0),
                           ("addedAreaMil2", 600), ("gapMil", 3.99), ("widthMil", math.inf),
                           ("widthMil", 0), ("maxLengthMil", 24), ("maxWidthMil", 21),
                           ("endMm", [.508, 0]), ("startMm", [False, 0]), ("groundNet", "VSS")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                body = change()
                body["perLayer"][1][key] = value
                workflow.adjustment(body, VALUES, task=self.task)

    def test_rotated_patch_has_correct_area_and_unit(self):
        points = ground_patch.rectangle(dict(startMm=[1, 2], endMm=[1.3, 2.4], widthMil=10))
        self.assertAlmostEqual(math.dist(points[0], points[1]), .0005)
        self.assertAlmostEqual(math.dist(points[1], points[2]), .000254)
        self.assertAlmostEqual(sum(x for x, y in points) / 4, .00115)
        self.assertAlmostEqual(sum(y for x, y in points) / 4, .0022)

    def test_native_guard_before_open_or_copy(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(ground_patch_edb.board_native, "_open") as op:
            root = Path(folder).resolve()
            src = root / "base.aedt"
            src.write_bytes(b"source")
            src.with_suffix(".aedb").mkdir()
            (src.with_suffix(".aedb") / "edb.def").write_bytes(b"base")
            step = dict(action="autoTrial", baseVersion="B", baseEntry=str(src), remaining=1,
                        candidates=str(root / "candidates"), groundPatch=dict(available=True, peaksPsOhm=[[40, 98]]))
            row = dict(version="B", verified=True)
            task = dict(self.task, directory=str(root), mode="active", autoNext=step, resourceRoot=str(root),
                        id="case", rounds=[row], resumeVersion="B")
            round_plots.save(root, task, row, dict(source="native", frequency=[[1, 2]], tdr=[[40, 98], [60, 90]]), None)
            body = dict(change(), baseVersion="B", version="test")
            for status, change_ in [(dict(mode="paused"), {}), (dict(readOnly=True), {}), ({}, dict(version="../B")),
                                    ({}, dict(baseVersion="R0")), ({}, dict(cause="unknown"))]:
                with self.assertRaises(ValueError):
                    ground_patch_edb.candidate(dict(task, **status), dict(body, **change_), apply=True)
            self.assertFalse((root / "candidates").exists())
            self.assertEqual(src.read_bytes(), b"source")
            op.assert_not_called()
            with patch.object(ground_patch_edb, "_check_design"), patch.object(ground_patch_edb, "_inspect") as inspect:
                db = op.return_value.__enter__.return_value
                inspect.side_effect = [{}, ValueError("下层间距不足")]
                with self.assertRaisesRegex(ValueError, "下层间距不足"):
                    ground_patch_edb.candidate(task, dict(body, version="reject"), apply=True)
                db.modeler.create_polygon.assert_not_called()
                db.save.assert_not_called()
                op.reset_mock()
                db.modeler.create_polygon.side_effect = [SimpleNamespace(id=i) for i in (11, 12)]
                rows = [dict(addedAreaMil2=250., referenceIds=[i]) for i in (101, 201)]
                inspect.side_effect = [*rows, *(dict(r, groundConnected=True, netChanged=True) for r in rows)]
                result = ground_patch_edb.candidate(task, body, apply=True)
                copy = root / "candidates" / "test" / "base.aedb"
                self.assertEqual([(c.args[0], c.kwargs["readonly"]) for c in op.call_args_list],
                                 [(copy, False), (copy, True)])
                self.assertEqual([c.kwargs["layer_name"] for c in db.modeler.create_polygon.call_args_list],
                                 ["L06_GND", "L8"])
                db.save.assert_called_once_with()
                self.assertFalse(result["validated"])
                self.assertEqual(src.read_bytes(), b"source")
                self.assertTrue(Path(result["entry"]).is_file())
