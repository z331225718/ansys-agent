"""模拟 Layout 和 Excitations。测试不启动 AEDT，也不依赖用户工程。"""
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import fast_ports as ports


def contour(points):
    """毫米轮廓，None 模拟不占用原生边号的弧高标记。"""
    polygon = Mock()
    vertices = []
    for point in points:
        v = Mock()
        v.IsArc.return_value = point is None
        if point is None:
            v.GetX.side_effect = v.GetY.side_effect = AssertionError("弧高标记没有顶点坐标")
        else:
            v.GetX.return_value = point[0] / 1000
            v.GetY.return_value = point[1] / 1000
        vertices.append(v)
    polygon.GetPoints.return_value = vertices
    return polygon


def rectangle(x, y, dx, dy, rotation=0):
    points = [(x, y), (x + dx, y), (x + dx, y + dy), (x, y + dy)]
    return contour(points[rotation:] + points[:rotation])


def dogleg(x):
    # 内端的两个弧段夹着顶点 10。两侧直壁在距切面 0.06/0.09 mm 处各有一个共线点。
    return [None, (x - .5, 2.6), (x - .5, 2), (x, 1.5), (x, .06),
            (x, 0), (x + .2, 0), (x + .2, .09), (x + .2, 1.58),
            (x - .3, 2.08), (x - .3, 2.6), None, (x - .4, 2.7)]


class FastPorts(unittest.TestCase):
    def setUp(self):
        self.task = dict(p="TX+", n="TX-", refdes="J13", interface="连接器", pPin="J2", nPin="K2", bbox=[0, 0, 4, 4],
                         route="", modelInputs=dict(drill=dict(toLayer="L5"), component=dict(kind="bga", reference="GND"),
                         trace=dict(mode="existing", reference="L4,L6", impedanceOhm="100", trim="auto")))
        self.app = Mock()
        self.ed = self.app.odesign.SetActiveEditor.return_value
        self.ex = self.app.odesign.GetModule.return_value
        self.ed.GetActiveUnits.return_value = "mil"
        self.ed.GetStackupLayerNames.return_value = ["L4", "L5", "L6"]
        self.ed.GetComponentInfo.return_value = ["ComponentName=J13", "ComponentType=IO"]
        self.polys = {"a": rectangle(1, 0, .2, 2, 1), "b": rectangle(2, 0, .2, 2)}
        self.nets = {"a": "TX+", "b": "TX-", "ground": "GND"}
        self.ed.FindObjects.side_effect = lambda field, value: (
            [*self.nets, "other-layer"] if value == "poly" else list(self.nets) if value == "L5" else [])
        self.ed.GetPolygon.side_effect = self.polys.__getitem__
        self.coax = ["J13.K2.TX-", "J13.J2.TX+"]
        self.wave = ["Port7:TX-", "Port7:TX+"]
        self.names = []
        self.ex.GetAllPortsList.side_effect = lambda: list(self.names)
        self.ed.CreatePortsOnComponentsByNet.side_effect = lambda *a: self.names.extend(self.coax)
        self.ed.CreateEdgePort.side_effect = lambda a: self.names.extend(self.wave)
        self.props = {}
        for name in self.wave + self.coax:
            p = self.props["Excitations:" + name] = {"Boundary Type": "Port"}
            if name in self.wave:
                p.update({"HFSS Type": "Wave", "Orientation": "Vertical", "Reference": "L6:GND:g6"})
            else:
                p.update({"HFSS Type": "Gap(coax)", "Orientation": "Horizontal", "Reference Net": "GND"})
        self.ed.GetPropertyValue.side_effect = lambda tab, name, key: (
            self.nets[name] if tab == "BaseElementTab" else self.props[name][key])
        self.rows = []
        self.ex.SetDiffPairs.side_effect = self._set_pairs
        self.ex.SaveDiffPairsToFile.side_effect = self._csv
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "test.aedt"
        self.app.project_file = str(self.project)
        self.project.write_text("".join(
            f"LayoutObject='{name}'\nZReferences(R('L6', 'GND', 'g6', 0), R('L4', 'GND', 'g4', 1))\n"
            f"$end '{name}'\n" for name in self.wave), encoding="utf-8")

    def _set_pairs(self, args):
        for pair in args[2::2]:
            d = dict(zip(pair[::2], pair[1::2]))
            self.rows.append([d["Pos:="], d["Neg:="], int(d["On:="]), int(d["matched:="]),
                              d["Dif:="], d["DfZ:="][0], d["Com:="], d["CmZ:="][0]])

    def _csv(self, path):
        with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(reversed(self.rows))

    def _bundle(self):
        terminals = [dict(name=name, net=name.split(":")[1], layer="L5", mid_mil=[x / .0254, 0])
                     for name, x in zip(self.wave, [2.1, 1.1])]
        return dict(bundles=[dict(details=dict(terminal_type="BundleTerminal"), terminals=terminals)])

    def _assert_no_port_writes(self):
        self.ed.CreatePortsOnComponentsByNet.assert_not_called()
        self.ed.CreateEdgePort.assert_not_called()
        self.ex.SetDiffPairs.assert_not_called()

    def test_create_reopen_and_compare_endpoint_centres(self):
        self.task["route"] = "L05"
        live = ports.apply(self.app, self.task)
        self.ed.CreatePortsOnComponentsByNet.assert_called_once_with(
            ["NAME:Components", "J13"], ["NAME:Nets", "TX+", "TX-"], "Port", "0", "0", "0")
        self.assertEqual([e["index"] for e in live["edges"]], [3, 0])
        args = self.ed.CreateEdgePort.call_args.args[0]
        self.assertEqual(args[2][3:], ["a", "edge:=", 3])
        self.assertEqual(args[4][3:], ["b", "edge:=", 0])
        self.assertEqual(self.rows, [[*reversed(self.coax), 1, 0, "Diff1", 100, "Comm1", 25],
                                     [*reversed(self.wave), 1, 0, "Diff2", 100, "Comm2", 25]])
        saved = ports.verify(self.app, self.task)
        self.assertIn("L4:GND", saved["trace"])
        self.assertIn("J2/K2", saved["component"])
        self.ed.CreateEdgePort.assert_called_once()
        self.ex.SetDiffPairs.assert_called_once()
        edb = self._bundle()
        check = ports.verify_bundle(saved, edb, self.task)
        json.dumps([live, saved, check], allow_nan=False)
        edb["bundles"][0]["terminals"][0]["mid_mil"][1] = 1
        with self.assertRaisesRegex(ValueError, "短边"):
            ports.verify_bundle(saved, edb, self.task)

    def test_complex_traces_preserve_native_edge_indices_and_reopen(self):
        self.polys["a"] = contour(dogleg(1))
        self.polys["b"] = contour(reversed(dogleg(2)))
        live = ports.apply(self.app, self.task)
        args = self.ed.CreateEdgePort.call_args.args[0]
        self.assertEqual(args[2][3:], ["a", "edge:=", 4])
        self.assertEqual(args[4][3:], ["b", "edge:=", 5])
        saved = ports.verify(self.app, self.task)
        self.ed.CreateEdgePort.assert_called_once()
        self.assertEqual(live["edges"], saved["edges"])
        for edge, x in zip(saved["edges"], [1.1, 2.1]):
            self.assertEqual(edge["side"], "-Y")
            self.assertEqual(edge["vertices"], 11)
            self.assertAlmostEqual(edge["straight_mm"], 1.5)
            self.assertAlmostEqual(edge["width_mm"], .2)
            self.assertAlmostEqual(edge["mid_mm"][0], x)
            self.assertAlmostEqual(edge["mid_mm"][1], 0)
        edb = self._bundle()
        self.assertEqual(ports.verify_bundle(saved, edb, self.task)["side"], "-Y")
        edb["bundles"][0]["terminals"][1]["mid_mil"][0] = 2.1 / .0254
        with self.assertRaisesRegex(ValueError, "短边"):
            ports.verify_bundle(saved, edb, self.task)

    def test_width_mismatch_at_actual_cut_blocks_both_ports(self):
        self.task["cut"] = dict(traceWidthMm="0.2")
        self.polys["b"] = rectangle(2, 0, .15, 2)
        with self.assertRaisesRegex(ValueError, "TX-.*L5.*0.15 mm.*目标线宽 0.2 mm"):
            ports.apply(self.app, self.task)
        self._assert_no_port_writes()
        self.polys["b"] = rectangle(2, 0, .2, 2)
        ports.apply(self.app, self.task)
        self.ed.CreateEdgePort.assert_called_once()

    def test_multiple_same_net_polygons_only_one_meets_cut(self):
        self.nets["00_inner"] = "TX+"
        self.polys["00_inner"] = rectangle(.55, 2.9, .1, .1)
        live = ports.apply(self.app, self.task)
        self.assertEqual([e["prim"] for e in live["edges"]], ["a", "b"])
        self.assertEqual(self.ed.CreateEdgePort.call_args.args[0][2][3:], ["a", "edge:=", 3])

    def test_another_boundary_contact_cannot_be_skipped_as_interior(self):
        self.nets["extra"] = "TX+"
        for shape in ([(3, 0), (3.2, .5), (2.8, .5)],
                      [(3, 0), (3.2, 0), (3.5, 1), (3.3, 1)]):
            with self.subTest(shape=shape):
                self.polys["extra"] = contour(shape)
                with self.assertRaises(ValueError):
                    ports.apply(self.app, self.task)
                self._assert_no_port_writes()

    def test_closing_edge_with_repeated_first_point_and_chamfers(self):
        # 裁剪端边从顶点 5 指向顶点 0。显式闭合点不应贡献额外的边。
        points = [(1.2, 0), (1.2, 1.8), (1.15, 1.85), (1.05, 1.85), (1, 1.8), (1, 0)]
        for side in ("-Y", "+X", "+Y", "-X"):
            with self.subTest(side=side):
                edge = ports._short_edge(contour(points + points[:1]), self.task["bbox"])
                self.assertEqual((edge["side"], edge["index"]), (side, 5))
            points = [(4 - y, x) for x, y in points]

    def test_arc_marker_only_at_pad_end(self):
        # 内端焊盘的弧高哨兵并非端口边的顶点。
        arc = Mock()
        arc.IsArc.return_value = True
        poly = rectangle(2, 1, 2, .3)
        poly.GetPoints.return_value.append(arc)
        edge = ports._short_edge(poly, self.task["bbox"])
        self.assertEqual((edge["side"], edge["index"]), ("+X", 1))
        arc.GetY.assert_not_called()
        points = poly.GetPoints.return_value
        points.insert(2, points.pop())
        with self.assertRaisesRegex(ValueError, "圆弧"):
            ports._short_edge(poly, self.task["bbox"])

    def test_all_four_cut_sides(self):
        for x, y, w, h, side, i in [(2, 1, 2, .3, "+X", 1), (0, 1, 2, .3, "-X", 3),
                                  (1, 2, .3, 2, "+Y", 2), (1, 0, .3, 2, "-Y", 0)]:
            edge = ports._short_edge(rectangle(x, y, w, h), self.task["bbox"])
            self.assertEqual((edge["side"], edge["index"]), (side, i))

    def test_ambiguous_or_nonparallel_stops_before_mutation(self):
        for shape in [rectangle(3, 1, 1, .2), rectangle(1.1, 0, .2, 2), rectangle(1, 1, .2, 1),
                      rectangle(1, 0, .2, 4), rectangle(1, 0, 1, .2), rectangle(0, 0, 1, .2)]:
            self.polys["b"] = shape
            with self.assertRaises(ValueError):
                ports.apply(self.app, self.task)
        self._assert_no_port_writes()

    def test_unsafe_outlets_stop_before_any_port_is_created(self):
        shapes = {
            "分裂端边": [(2, 0), (2.1, 0), (2.2, 0), (2.2, 2), (2, 2)],
            "闭合端边为弧": [None, (2.2, 0), (2.2, 2), (2, 2), (2, 0)],
            "相邻侧壁为弧": [(2, 0), (2.2, 0), None, (2.2, .5), (2.2, 2), (2, 2)],
            "斜切": [(2, 0), (2.2, 0), (2.6, 1.5), (2.4, 1.5)],
            "单侧渐变": [(2, 0), (2.2, 0), (2.4, 1.5), (2, 1.5)],
            "端边紧邻变宽处": [(2, 0), (2.2, 0), (2.2, .01), (2.4, .3), (2.4, 2), (2, 2)],
            "同侧双出口": [(2, 0), (2.2, 0), (2.2, 1), (2.6, 1),
                          (2.6, 0), (2.8, 0), (2.8, 1.3), (2, 1.3)],
            "内端越界": [(2, 0), (2.2, 0), (2.2, 1), (4.1, 3), (2, 1.1)],
        }
        for reason, points in shapes.items():
            with self.subTest(reason=reason):
                self.polys["b"] = contour(points)
                with self.assertRaises(ValueError):
                    ports.apply(self.app, self.task)
                self._assert_no_port_writes()

    def test_recut_message_identifies_which_net_and_where(self):
        self.polys["b"] = contour([(2, 0), (2.2, 0), (2.2, .1), (2.5, 1), (2, 1)])
        with self.assertRaisesRegex(ValueError, r"TX- · L5 · b.*-Y.*0\.2 mm.*0\.1 mm.*等宽平行直段"):
            ports.apply(self.app, self.task)
        self._assert_no_port_writes()

    def test_existing_and_ambiguous_geometry_refused(self):
        self.names.append("existing")
        with self.assertRaisesRegex(ValueError, "已有端口"):
            ports.apply(self.app, self.task)
        self.names.clear()
        self.nets["extra"] = "TX+"
        self.polys["extra"] = rectangle(3, 0, .2, 1.5)
        with self.assertRaisesRegex(ValueError, "2 个多边形"):
            ports.apply(self.app, self.task)
        self._assert_no_port_writes()

    def test_exact_layer_wins_before_numeric_fallback(self):
        self.ed.GetStackupLayerNames.return_value = ["L4", "L05", "L5", "L6"]
        live = ports.apply(self.app, self.task)
        self.assertEqual([e["layer"] for e in live["edges"]], ["L5", "L5"])

    def test_ambiguous_route_or_reference_prevents_port_creation(self):
        for layers, reason in ((["L4", "L05_A", "L05_B", "L6"], "出线层.*L05_A.*L05_B"),
                               (["L04_A", "L04_B", "L5", "L6"], "走线端参考层.*L04_A.*L04_B")):
            self.ed.GetStackupLayerNames.return_value = layers
            with self.subTest(layers=layers), self.assertRaisesRegex(ValueError, reason):
                ports.apply(self.app, self.task)
            self._assert_no_port_writes()

    def test_old_route_and_references_are_resolved_for_live_saved_and_edb_checks(self):
        self.ed.GetStackupLayerNames.return_value = ["L04 Ground", "L04 Shield", "L05_SIG", "L06_GND"]
        self.ed.FindObjects.side_effect = lambda field, value: list(self.nets) if value in ("poly", "L05_SIG") else []
        for name in self.wave:
            self.props["Excitations:" + name]["Reference"] = "L06_GND:GND:g6"
        saved = self.project.read_text(encoding="utf-8").replace("'L4'", "'L04 Ground'").replace("'L6'", "'L06_GND'")
        self.project.write_text(saved, encoding="utf-8")
        reference = "L04 Ground，l6/GND"
        self.task["modelInputs"]["trace"]["reference"] = reference
        live = ports.apply(self.app, self.task)  # 旧任务只有 drill.toLayer=L5
        self.assertEqual(live["edges"][0]["layer"], "L05_SIG")
        self.task["route"] = "L005"
        reopened = ports.verify(self.app, self.task)
        self.assertIn("L04 Ground:GND", reopened["trace"])
        self.assertIn("L06_GND:GND", reopened["trace"])
        edb = self._bundle()
        for terminal in edb["bundles"][0]["terminals"]:
            terminal["layer"] = "L05_SIG"
        self.assertEqual(ports.verify_bundle(reopened, edb, self.task)["layer"], "L05_SIG")
        self.assertEqual(self.task["modelInputs"]["trace"]["reference"], reference)
        self.assertEqual(self.ed.GetStackupLayerNames.call_count, 2)

    def test_layer_alias_must_not_match_a_reference_network(self):
        # 板上另有名为 GND 的层，端口实际参考面仍为 L6 和 L4，网络 GND 大小写不能放宽。
        self.ed.GetStackupLayerNames.return_value.append("GND")
        trace = self.task["modelInputs"]["trace"]
        trace["reference"] = "GND"
        ports.apply(self.app, self.task)
        ports.verify(self.app, self.task)
        for reference, reason in (("gnd", "Wave 参考"), ("L6 gnd", "保存的参考层")):
            trace["reference"] = reference
            with self.subTest(reference=reference), self.assertRaisesRegex(ValueError, reason):
                ports.verify(self.app, self.task)

    def test_known_reference_network_does_not_trigger_layer_number_resolution(self):
        self.ed.GetStackupLayerNames.return_value = ["L04_A", "L04_B", "L5", "L6"]
        for side in ("trace", "component"):
            self.task["modelInputs"][side]["reference"] = "L4"
        for name in self.coax:
            self.props["Excitations:" + name]["Reference Net"] = "L4"
        for name in self.wave:
            self.props["Excitations:" + name]["Reference"] = "L6:L4:g6"
        saved = self.project.read_text(encoding="utf-8").replace("'L4'", "'L04_A'").replace("'GND'", "'L4'")
        self.project.write_text(saved, encoding="utf-8")
        ports.apply(self.app, self.task)
        self.assertIn("L04_A:L4", ports.verify(self.app, self.task)["trace"])

    def test_wrong_pin_stops_before_wave_creation(self):
        self.task["pPin"] = "J3"
        with self.assertRaisesRegex(ValueError, "引脚"):
            ports.apply(self.app, self.task)
        self.ed.CreateEdgePort.assert_not_called()

    def test_csv_reference_and_orientation_fail_closed(self):
        ports.apply(self.app, self.task)
        self.rows[0][:2] = self.coax
        with self.assertRaisesRegex(ValueError, "极性"):
            ports.verify(self.app, self.task)
        self.rows[0][:2] = self.coax[::-1]
        self.rows[1][-1] = 50
        with self.assertRaisesRegex(ValueError, "阻抗"):
            ports.verify(self.app, self.task)
        self.rows[1][-1] = 25
        self.task["modelInputs"]["trace"]["reference"] = "L3,L6"
        with self.assertRaisesRegex(ValueError, "参考层"):
            ports.verify(self.app, self.task)
        self.props["Excitations:" + self.wave[0]]["Orientation"] = "Horizontal"
        with self.assertRaisesRegex(ValueError, "垂直"):
            ports.verify(self.app, self.task)
