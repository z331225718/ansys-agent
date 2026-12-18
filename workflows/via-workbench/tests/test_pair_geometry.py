"""合成 PyEDB dotnet 中心线。数值接口均返回米，无写入或求解接口。"""
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    from pair_geometry import measure


def point(xy):
    if xy is None:
        return Obj(IsArc=lambda: True)
    x, y = xy
    return Obj(IsArc=lambda: False, X=Obj(ToDouble=lambda: x / 1000), Y=Obj(ToDouble=lambda: y / 1000))


def trace(ident, points, width=.1, layer="L3", *, kind="Path", negative=False, void=False):
    return Obj(GetLayer=lambda: Obj(GetName=lambda: layer), GetId=lambda: ident,
               GetPrimitiveType=lambda: Obj(ToString=lambda: kind),
               IsVoid=lambda: void, GetIsNegative=lambda: negative, GetWidth=lambda: width / 1000,
               GetCenterLine=lambda: Obj(Points=[point(xy) for xy in points]))


def board(p, n):
    nets = [Obj(GetName=lambda: "DP", Primitives=p), Obj(GetName=lambda: "DN", Primitives=n),
            Obj(GetName=lambda: "OTHER", Primitives=[trace(999, [(0, .2), (8, .2)])])]
    return Obj(stackup=Obj(signal_layers={"TOP": None, "L3": None}), layout=Obj(core=Obj(Nets=nets)))


def create_example(path):
    """仅用于手工原生联测，在不存在的新 AEDB 建微带对。单元测试不调用。"""
    path = Path(path).absolute()
    if path.suffix.lower() != ".aedb" or path.exists() or path.resolve() != path:
        raise ValueError("请指定独立的新 .aedb 路径")
    from pyedb import Edb
    db = Edb(edbpath=str(path), version="2026.1", grpc=False)
    try:
        db.stackup.add_layer("GND", layer_type="signal", thickness="35um")
        db.stackup.add_layer("D1", layer_type="dielectric", material="FR4_epoxy", thickness="0.1mm")
        db.stackup.add_layer("TOP", layer_type="signal", thickness="35um")
        db.modeler.create_polygon([["-1mm", "-1mm"], ["6mm", "-1mm"], ["6mm", "1mm"], ["-1mm", "1mm"]],
                                  layer_name="GND", net_name="GND")
        for name, y in (("P", "0mm"), ("N", "0.3mm")):
            db.modeler.create_trace([["0mm", y], ["5mm", y]], "TOP", width="0.1mm", net_name=name)
        rows = measure(db, "P", "N")
        if not rows or not db.save():
            raise RuntimeError("合成差分对未能创建或保存")
        return rows
    finally:
        db.close()


class PairTests(unittest.TestCase):
    def measure(self, db, **kw):
        return measure(db, "DP", "DN", **kw)

    def test_physical_units_reversed_route_and_unequal_widths(self):
        db = board([trace(0, [(0, -1), (8, -1)], .12)],
                   [trace(7, [(10, -.7), (1, -.7)], .16)])
        rows = self.measure(db)
        self.assertEqual(json.loads(json.dumps(rows, allow_nan=False)), [
            dict(layer="L3", pWidthMm=.12, nWidthMm=.16, widthMm=None,
                 pitchMm=.3, gapMm=.16, lengthMm=7, pPathIds=[0], nPathIds=[7], sharedPaths=False)])
        self.assertEqual(measure(db, "DN", "DP")[0]["pWidthMm"], .16)

    def test_layer_and_remeasurement_after_crop_change(self):
        db = board([trace(1, [(0, 0), (10, 0)]),
                    trace(3, [(0, 0), (4, 0)], .08, "TOP")],
                   [trace(2, [(0, .3), (10, .3)]),
                    trace(4, [(0, .2), (4, .2)], .08, "TOP")])
        self.assertEqual([r["layer"] for r in self.measure(db)], ["L3", "TOP"])
        self.assertEqual(self.measure(db, layer="TOP")[0]["pPathIds"], [3])
        box = [1, -.1, 3, .25]
        first, = self.measure(db, bbox=box)
        self.assertEqual((first["layer"], first["lengthMm"], first["gapMm"]), ("TOP", 2, .12))
        self.assertEqual(self.measure(db, layer="L3", bbox=box), [])
        box[:] = [6, -.1, 9.5, .4]
        second, = self.measure(db, bbox=box)
        self.assertEqual((second["layer"], second["lengthMm"], second["pitchMm"]), ("L3", 3.5, .3))
        self.assertEqual(self.measure(db, layer="TOP", bbox=box), [])

    def test_parallel_bends_merge_only_equal_geometry_and_sum_split_paths(self):
        db = board([trace(1, [(0, 0), (6, 0), (6, 5)])],
                   [trace(2, [(0, .3), (2, .3)]), trace(3, [(2, .3), (5.7, .3), (5.7, 5)])])
        row, = self.measure(db)
        self.assertEqual((row["widthMm"], row["pitchMm"], row["lengthMm"]), (.1, .3, 10.4))
        self.assertEqual((row["pPathIds"], row["nPathIds"], row["sharedPaths"]), ([1], [2, 3], False))
        self.assertEqual(self.measure(db, bbox=[2, 2, 3, 3]), [])

    def test_shared_path_changes_pitch_and_width_at_neck(self):
        db = board([trace(1, [(0, 0), (1, 0), (10, 0)])],
                   [trace(2, [(0, .2), (1, .2)], .08),
                    trace(3, [(1, .2), (1.4, .3), (10, .3)])])
        main, neck = self.measure(db)
        self.assertEqual((main["pitchMm"], main["lengthMm"], main["nPathIds"]), (.3, 8.6, [3]))
        self.assertEqual((neck["pitchMm"], neck["nWidthMm"], neck["lengthMm"]), (.2, .08, 1))
        self.assertTrue(main["sharedPaths"] and neck["sharedPaths"])
        self.assertNotIn("branched", main)
        self.assertNotIn("branched", neck)
        selected, = self.measure(db, bbox=(2, -1, 6, 1))
        self.assertFalse(selected["sharedPaths"])
        self.assertEqual(selected["lengthMm"], 4)
        self.assertTrue(selected["reachesEdge"])

    def test_same_pitch_distinct_widths_stay_separate(self):
        db = board([trace(1, [(0, 0), (3, 0)]), trace(3, [(3, 0), (7, 0)], .15)],
                   [trace(2, [(0, .3), (3, .3)]), trace(4, [(3, .3), (7, .3)], .15)])
        self.assertEqual([(r["widthMm"], r["pPathIds"], r["gapMm"]) for r in self.measure(db)],
                         [(.15, [3], .15), (.1, [1], .2)])

    def test_diagonal_normal_pitch_and_clipped_longitudinal_overlap(self):
        db = board([trace(1, [(0, 0), (9, 9)])], [trace(2, [(9, 9.4), (0, .4)])])
        row, = self.measure(db, bbox=[1, 1, 5, 5])
        self.assertAlmostEqual(row["pitchMm"], .4 / math.sqrt(2))
        self.assertAlmostEqual(row["lengthMm"], 3.6 * math.sqrt(2))

    def test_tapered_exit_is_separate_from_longer_internal_section(self):
        db = board([trace(1, [(0, 0), (4, 0)]), trace(3, [(4, 0), (6, 0)], .16)],
                   [trace(2, [(0, .2), (3, .2), (3.5, .4), (4, .4)]),
                    trace(4, [(6, .4), (4, .4)], .16)])
        main, exit_row, neck = self.measure(db, bbox=[-1, -1, 5, 1])
        self.assertEqual(exit_row["pPathIds"], [3])
        self.assertTrue(exit_row["reachesEdge"])
        for row in (main, neck):
            self.assertNotIn("reachesEdge", row)
            self.assertNotIn("branched", row)
            self.assertTrue(row["sharedPaths"])

    def test_diagonal_same_side_and_different_sides(self):
        db = board([trace(1, [(0, 0), (5, 5)])], [trace(2, [(5, 5.4), (0, .4)])])
        self.assertTrue(self.measure(db, bbox=[-1, -1, 4, 5])[0]["reachesEdge"])
        self.assertNotIn("reachesEdge", self.measure(db, bbox=[-1, -1, 4, 4.2])[0])
        self.assertNotIn("reachesEdge", self.measure(db)[0])

    def test_one_sided_exit_is_not_a_pair_exit(self):
        db = board([trace(1, [(0, 0), (5, 0)])], [trace(2, [(0, .25), (3.9, .25)])])
        self.assertNotIn("reachesEdge", self.measure(db, bbox=[-1, -1, 4, 1])[0])

    def test_meander_does_not_create_cross_branch_pairs(self):
        db = board([trace(1, [(0, 0), (5, 0), (5, 2), (0, 2)])],
                   [trace(2, [(0, .3), (4.7, .3), (4.7, 1.7), (0, 1.7)])])
        row, = self.measure(db)
        self.assertEqual((row["pitchMm"], row["lengthMm"]), (.3, 10.8))

    def test_equidistant_forks_do_not_silently_pick_one_path(self):
        db = board([trace(1, [(1, 0), (5, 0)])],
                   [trace(2, [(1, .2), (5, .2)]), trace(3, [(1, -.2), (5, -.2)])])
        row, = self.measure(db)
        self.assertTrue(row["sharedPaths"])
        self.assertTrue(row["branched"])
        self.assertEqual(row["nPathIds"], [2, 3])

    def test_fork_blocks_other_sections_sharing_a_path_but_not_independent_sections(self):
        db = board([trace(1, [(0, 0), (6, 0)]), trace(5, [(6, 0), (8, 0)])],
                   [trace(2, [(0, .2), (3, .2)]), trace(3, [(0, -.2), (3, -.2)]),
                    trace(4, [(3, .4), (6, .4)]), trace(6, [(6, .3), (8, .3)])])
        rows = {r["pitchMm"]: r for r in self.measure(db, bbox=[-1, -1, 7, 1])}
        for pitch in (.2, .4):
            self.assertTrue(rows[pitch]["branched"])
            self.assertTrue(rows[pitch]["sharedPaths"])
        self.assertNotIn("branched", rows[.3])
        self.assertTrue(rows[.3]["reachesEdge"])

    def test_unequal_pitch_forks_are_distinct_and_shared(self):
        db = board([trace(1, [(1, 0), (5, 0)])],
                   [trace(2, [(1, .2), (5, .2)]), trace(3, [(1, -.3), (5, -.3)])])
        rows = self.measure(db)
        self.assertEqual([r["pitchMm"] for r in rows], [.2, .3])
        self.assertTrue(all(r["sharedPaths"] for r in rows))

    def test_separate_parallel_pairs_do_not_measure_the_space_between_lanes(self):
        db = board([trace(1, [(0, 0), (5, 0)]), trace(3, [(0, 1), (5, 1)])],
                   [trace(2, [(0, .2), (5, .2)]), trace(4, [(0, 1.2), (5, 1.2)])])
        row, = self.measure(db)
        self.assertEqual((row["lengthMm"], row["pitchMm"], row["sharedPaths"]), (10, .2, False))

    def test_skip_arcs_void_planes_other_layers_and_invalid_correspondences(self):
        parallel = [(0, .3), (5, .3)]
        for n in (trace(2, [parallel[0], None, parallel[1]]), trace(2, parallel, kind="Polygon"),
                  trace(2, parallel, layer="TOP"), trace(2, parallel, layer="MASK"),
                  trace(2, parallel, void=True), trace(2, parallel, negative=True),
                  trace(2, [(5, .3), (8, .3)]), trace(2, [(1, -.3), (3, .3)]),
                  trace(2, [(1, .1), (5, .1)]), trace(2, [(1, .02), (5, .02)])):
            with self.subTest(path=n):
                self.assertEqual(self.measure(board([trace(1, [(0, 0), (5, 0)])], [n])), [])

    def test_invalid_inputs_are_not_treated_as_whole_board(self):
        for box in ([1, 1, 0, 2], [0, 0, 1, math.nan], [False, 0, 1, 1], []):
            with self.subTest(box=box), self.assertRaises(ValueError):
                self.measure(None, bbox=box)
        with self.assertRaises(ValueError):
            measure(None, "DP", "DP")
        with self.assertRaises(ValueError):
            self.measure(board([trace(1, [(0, 0), (3, 0)], width=0)], []))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--create-example":
        print(json.dumps(create_example(sys.argv[2])))
    else:
        unittest.main()
