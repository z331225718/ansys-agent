"""快速建模的孔位筛选、共用定义隔离和写后核对。无需安装原生 SDK。"""
from contextlib import nullcontext
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import fast_edb as edb


def via(net, layers=("L1", "L5"), name="shared", pin=False):
    return Obj(is_pin=pin, net_name=net, start_layer=layers[0], stop_layer=layers[1],
               padstack_definition=name, core=Obj(GetBackDrillType=Mock(return_value="NoDrill")),
               get_hole_overrides=Mock(return_value=(False, None)), set_hole_overrides=Mock(),
               set_backdrill_bottom=Mock(return_value=True), set_backdrill_top=Mock(return_value=True))


class FastEdbTests(unittest.TestCase):
    def setUp(self):
        self.task = dict(refdes="U8", p="P", n="N", pPin="P1", nPin="P2", route="L03", modelInputs=dict(
            component=dict(kind="bga", d1Um="410", dmaxUm="450", heightUm="360", reference="VSS"),
            drill=dict(signalMm="0.19", groundMm="0.23", backdrill="bottom",
                       toolMm="0.31", stubMil="0", toLayer="L3"), copper=dict(mode="keep")))
        self.inputs = self.task["modelInputs"]
        self.vias = {1: via("P"), 2: via("N"), 3: via("P", ("L1", "L2")), 4: via("P", pin=True),
                     5: via("VSS", name="ground"), 6: via("VSS", ("L1", "L4")), 7: via("NEIGHBOUR")}
        self.defs = {name: Obj(name=name, hole_diameter=0.00015, hole_type="Circle", hole_plating_ratio=100,
                               padstack_instances={i: v for i, v in self.vias.items() if v.padstack_definition == name})
                     for name in ("ground", "shared")}
        self.chip = Obj(type="IC", placement_layer="L1", pins={"P1": via("P"), "P2": via("N")},
                        solder_ball_material="existing")
        self.db = Obj(padstacks=Obj(instances=self.vias, definitions=self.defs),
                      stackup=Obj(signal_layers=["L1", "L2", "L3", "L4", "L5"]),
                      components=Obj(instances={"U8": self.chip}), save=Mock(return_value=True))

    def test_shared_definition_isolated_and_micros_skipped(self):
        plan = edb._plan(self.db, self.task)
        self.assertEqual(plan["dims"], [410, 450, 360])
        self.assertEqual(plan["signal"], [1, 2])
        self.assertEqual(plan["ground"], [5])
        edb._set_holes(plan)
        self.assertEqual(self.defs["ground"].hole_diameter, "0.23mm")
        self.assertEqual(self.defs["shared"].hole_diameter, 0.00015)
        for i, v in self.vias.items():
            if i in (1, 2):
                v.set_hole_overrides.assert_called_once_with(True, "0.19mm")
                v.set_backdrill_bottom.assert_called_once_with("L3", "0.31mm", "0mil")
            else:
                v.set_hole_overrides.assert_not_called()
                v.set_backdrill_bottom.assert_not_called()

    def test_old_route_and_drill_use_the_actual_stackup_name_without_rewriting_task(self):
        self.db.stackup.signal_layers[2] = "L03_SIG"
        self.inputs["cut"] = dict(route="l003")
        plan = edb._plan(self.db, self.task)
        self.assertEqual(plan["target"], "L03_SIG")
        self.task["route"] = ""
        plan = edb._plan(self.db, self.task)
        edb._set_holes(plan)
        for i in (1, 2):
            self.vias[i].set_backdrill_bottom.assert_called_once_with("L03_SIG", "0.31mm", "0mil")
        self.assertEqual((self.inputs["cut"]["route"], self.inputs["drill"]["toLayer"]), ("l003", "L3"))

    def test_ambiguous_route_or_drill_stops_before_writing(self):
        self.db.stackup.signal_layers[2:3] = ["L03_SIG", "L03_AUX"]
        for route, label in (("L3", "出线层"), ("L03_SIG", "背钻截止层")):
            self.task["route"] = route
            with self.subTest(route=route), patch.object(edb, "_open", return_value=nullcontext(self.db)), \
                    self.assertRaisesRegex(ValueError, label + ".*L03_SIG.*L03_AUX"):
                edb.apply(Path("test.aedb"), self.task, "version")
        self.db.save.assert_not_called()
        self.vias[1].set_backdrill_bottom.assert_not_called()
        self.inputs["drill"]["toLayer"] = "L03_SIG"
        self.assertEqual(edb._plan(self.db, self.task)["target"], "L03_SIG")

    def test_ambiguous_deep_holes_and_bad_pins_are_blocked(self):
        self.vias[8] = via("N")
        with self.assertRaisesRegex(ValueError, "2 个"):
            edb._plan(self.db, self.task)
        self.vias.pop(8)
        self.task["nPin"] = "P1"
        with self.assertRaisesRegex(ValueError, "唯一"):
            edb._plan(self.db, self.task)

    def test_j13_solder_geometry_does_not_require_or_change_ic_properties(self):
        self.task.update(refdes="J13", interface="连接器")
        self.db.components.instances = {"J13": self.chip}
        self.db.core = Obj(Definition=Obj(SolderballShape=Obj(Spheroid="Spheroid", Cylinder="Cylinder")))
        self.db.edb_value = lambda length: float(length.removesuffix("um")) * 1e-6
        for kind, shape, mid in (("bga", "Spheroid", 450), ("bump", "Cylinder", 410)):
            with self.subTest(kind=kind):
                self.inputs["component"]["kind"] = kind
                self.chip.type = "IO"
                ball = Mock()
                ball.GetMaterialName.return_value = "existing"
                # IO 只有焊球和端口属性，没有 GetDieProperty / SetDieProperty。
                prop = Obj(GetSolderBallProperty=lambda: Obj(Clone=lambda: ball), SetSolderBallProperty=Mock())
                self.chip.edbcomponent = Obj(SetComponentProperty=Mock())
                self.chip._get_component_property_clone = lambda: prop
                plan = edb._plan(self.db, self.task)
                edb._set_ball(self.db, plan)
                self.chip.edbcomponent.SetComponentProperty.assert_called_once_with(prop)
                prop.SetSolderBallProperty.assert_called_once_with(ball)
                ball.SetShape.assert_called_once_with(shape)
                ball.SetMaterialName.assert_not_called()
                self.chip.solder_ball_shape = ball.SetShape.call_args.args[0]
                self.chip.solder_ball_diameter = ball.SetDiameter.call_args.args
                self.chip.solder_ball_height = ball.SetHeight.call_args.args[0]
                self.assertEqual(edb._read_ball(plan), dict(componentType="IO", shape=shape,
                                 material="existing", dims_um=[410, mid, 360]))
                self.chip.solder_ball_height *= 2
                with self.assertRaisesRegex(ValueError, "焊球回读不符"):
                    edb._read_ball(plan)

    def test_ic_still_checks_die_but_no_solder_property_stops_before_write(self):
        plan = edb._plan(self.db, self.task)
        die = Obj(GetOrientation=lambda: "ChipDown", GetType=lambda: "FlipChip")
        prop = Obj(GetDieProperty=lambda: die, Clone=Obj)
        self.chip.edbcomponent = Obj(GetComponentProperty=lambda: prop, SetComponentProperty=Mock())
        self.chip.solder_ball_shape = "spheroid"
        self.chip.solder_ball_diameter = (410e-6, 450e-6)
        self.chip.solder_ball_height = 360e-6
        self.assertEqual(edb._read_ball(plan)["orientation"], "ChipDown")
        die.GetOrientation = lambda: "ChipUp"
        with self.assertRaisesRegex(ValueError, "朝向"):
            edb._read_ball(plan)
        self.chip.type = "Other"
        self.db.core = Obj(Definition=Obj())
        with self.assertRaisesRegex(ValueError, "不支持写入焊球"):
            edb._set_ball(self.db, plan)
        self.chip.edbcomponent.SetComponentProperty.assert_not_called()

    def test_reopen_rejects_changed_component_type(self):
        self.chip.type = "IO"
        self.db.save.side_effect = lambda: setattr(self.chip, "type", "IC") or True
        with patch.object(edb, "_open", side_effect=lambda *args: nullcontext(self.db)), \
                patch.object(edb, "_set_ball"), patch.object(edb, "_set_holes"), patch.object(edb, "_preserved"), \
                self.assertRaisesRegex(ValueError, "器件分类回读发生变化"):
            edb.apply(Path("test.aedb"), self.task, "version")

    def test_preserves_existing_overrides_and_mixed_inputs(self):
        self.vias[5].get_hole_overrides.return_value = (True, None)
        self.inputs["component"].update(kind="bump", d1Um="61", heightUm="54")
        self.inputs["drill"]["backdrill"] = "none"
        plan = edb._plan(self.db, self.task)
        self.assertEqual((plan["shape"], plan["dims"]), ("Cylinder", [61, 61, 54]))
        edb._set_holes(plan)
        self.assertEqual(self.defs["ground"].hole_diameter, 0.00015)
        self.vias[5].set_hole_overrides.assert_called_once_with(True, "0.23mm")
        self.vias[1].set_backdrill_bottom.assert_not_called()

    def test_conflicts_stop_before_writing(self):
        for group, change in (("copper", {"mode": "ground"}), ("copper", {"mode": "inspect"}),
                              ("component", {"kind": "connector"}), ("component", {"dmaxUm": "310"}),
                              ("drill", {"backdrill": "top"}), ("drill", {"toLayer": "L4"}),
                              ("drill", {"groundMm": "na"}), ("drill", {"stubMil": "-8"}),
                              ("drill", {"toolMm": "0.19"}), ("drill", {"signalMm": "nan"})):
            with self.subTest(change=change), patch.dict(self.inputs[group], change), self.assertRaises(ValueError):
                edb._plan(self.db, self.task)
        self.vias[1].core.GetBackDrillType.return_value = "DepthDrill"
        with self.assertRaisesRegex(ValueError, "深度"):
            edb._plan(self.db, self.task)
        self.db.save.assert_not_called()

    def test_reopen_compares_non_targets_and_material(self):
        with patch.object(edb, "_open", side_effect=lambda *args: nullcontext(self.db)) as opened, \
                patch.object(edb, "_set_ball"), patch.object(edb, "_set_holes"), \
                patch.object(edb, "_preserved", side_effect=[1, 2, 1, 1]), \
                patch.object(edb, "_read", return_value={"ball": {"material": "changed"}}):
            with self.assertRaisesRegex(ValueError, "非目标孔"):
                edb.apply(Path("test.aedb"), self.task, "version")
            self.assertEqual([call.args[-1] for call in opened.call_args_list], [False, True])
            with self.assertRaisesRegex(ValueError, "焊球材料"):
                edb.apply(Path("test.aedb"), self.task, "version")

    def test_stackup_uses_physical_layers_actual_thickness_and_material(self):
        xml = """<Control xmlns="http://www.ansys.com/control"><Stackup>
            <Materials><Material Name="FR"><Permittivity><Double>3.4</Double></Permittivity></Material></Materials>
            <Layers LengthUnit="mil">
              <Layer Name="L1" Type="conductor" Thickness="1" Material="CU" FillMaterial="FR"/>
              <Layer Name="core" Type="dielectric" Thickness="0.1mm" Material="FR"/>
              <Layer Name="Outline" Type="outline"/>
            </Layers></Stackup></Control>"""
        self.db.edb_value = lambda value: Obj(ToDouble=lambda: {"1mil": 25.4e-6, "0.1mm": 1e-4}[value])
        self.db.stackup.layers = dict(L1=Obj(type="signal", material="CU", dielectric_fill="FR", thickness=25.4e-6),
                                      core=Obj(type="dielectric", material="FR", thickness=1e-4))
        self.db.materials = Obj(materials={"FR": Obj(permittivity=3.4)})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.xml"
            path.write_text(xml, encoding="utf-8")
            info = dict(path=str(path))
            data = edb._stackup(self.db, info)
            self.assertEqual(len(data["stackupReadback"]["layers"]), 2)
            self.assertAlmostEqual(data["stackupReadback"]["thickness_m"], 125.4e-6)
            with self.assertRaisesRegex(ValueError, "摘要"):
                edb._stackup(self.db, dict(info, sha256="0" * 64))
            for obj, field, mismatch in [(self.db.stackup.layers["L1"], "thickness", 1e-4),
                                         (self.db.stackup.layers["L1"], "dielectric_fill", "OTHER"),
                                         (self.db.materials.materials["FR"], "permittivity", 4.5)]:
                with self.subTest(field=field), patch.object(obj, field, mismatch), self.assertRaises(ValueError):
                    edb._stackup(self.db, info)

    def test_stackup_material_lookup_ignores_case_but_requires_a_unique_match(self):
        xml = """<Stackup><Materials>
            <Material Name="Fr4"><Permittivity>3.4</Permittivity></Material>
            </Materials><Layers>
              <Layer Name="core" Type="dielectric" Thickness="0.1mm" Material="Fr4"/>
            </Layers></Stackup>"""
        self.db.edb_value = lambda value: Obj(ToDouble=lambda: 1e-4)
        self.db.stackup.layers = {"core": Obj(type="dielectric", material="Fr4", thickness=1e-4)}
        material = Obj(permittivity=3.4)
        self.db.materials = Obj(materials={"fR4": material})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.xml"
            path.write_text(xml, encoding="utf-8")
            info = dict(path=str(path))
            readback = edb._stackup(self.db, info)["stackupReadback"]
            self.assertEqual(readback["materials"], {"Fr4": {"Permittivity": 3.4}})
            with patch.object(material, "permittivity", 4.5), self.assertRaisesRegex(ValueError, "Permittivity"):
                edb._stackup(self.db, info)
            for library in ({}, {"Fr4": material, "FR4": material}):
                with self.subTest(keys=list(library)), patch.object(self.db.materials, "materials", library), \
                        self.assertRaisesRegex(ValueError, "材料 Fr4"):
                    edb._stackup(self.db, info)
            path.write_text(xml.replace("</Materials>", '<Material Name="fr4"/></Materials>'), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "重复"):
                edb._stackup(self.db, info)
