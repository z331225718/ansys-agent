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


def rectangle(x, y, dx, dy, rotation=0):
    polygon = Mock()
    vertices = []
    for a, b in [(x, y), (x + dx, y), (x + dx, y + dy), (x, y + dy)]:
        v = Mock()
        v.GetX.return_value = a / 1000
        v.GetY.return_value = b / 1000
        v.IsArc.return_value = False
        vertices.append(v)
    polygon.GetPoints.return_value = vertices[rotation:] + vertices[:rotation]
    return polygon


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
        terminals = [dict(name=name, net=name.split(":")[1], layer="L5", mid_mil=[x / .0254, 0])
                     for name, x in zip(self.wave, [2.1, 1.1])]
        edb = dict(bundles=[dict(details=dict(terminal_type="BundleTerminal"), terminals=terminals)])
        check = ports.verify_bundle(saved, edb, self.task)
        json.dumps([live, saved, check], allow_nan=False)
        terminals[0]["mid_mil"][1] = 1
        with self.assertRaisesRegex(ValueError, "短边"):
            ports.verify_bundle(saved, edb, self.task)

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
        self.ed.CreatePortsOnComponentsByNet.assert_not_called()

    def test_existing_and_ambiguous_geometry_refused(self):
        self.names.append("existing")
        with self.assertRaisesRegex(ValueError, "已有端口"):
            ports.apply(self.app, self.task)
        self.names.clear()
        self.nets["extra"] = "TX+"
        with self.assertRaisesRegex(ValueError, "2 个多边形"):
            ports.apply(self.app, self.task)
        self.ed.CreatePortsOnComponentsByNet.assert_not_called()

    def test_ambiguous_layer_name_prevents_port_creation(self):
        self.ed.GetStackupLayerNames.return_value = ["L05", "L5"]
        with self.assertRaisesRegex(ValueError, "唯一匹配"):
            ports.apply(self.app, self.task)
        self.ed.CreatePortsOnComponentsByNet.assert_not_called()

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
