"""建模输入的纯本地测试，不接触 AEDT 和工程目录。"""
import base64
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import model_inputs as mi


STACK = b'''<?xml version="1.0" encoding="UTF-8"?>
<Control xmlns="http://www.ansys.com/control"><Stackup>
<Materials/><Layers LengthUnit="mm"><Layer Name="L1" Type="conductor"/></Layers>
</Stackup></Control>'''


def upload(xml, op="modelImport", name="test.xml"):
    raw = xml if isinstance(xml, bytes) else xml.encode()
    return dict(action=op, filename=name, data=base64.b64encode(raw).decode())


class ModelInputs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve() / "task"
        self.config = self.folder / "model-inputs.xml"
        self.task = dict(phase=0, steps=[], mode="active")

    def apply(self, body):
        return mi.apply(self.task, self.folder, body)

    def save(self, key, **values):
        return self.apply(dict(action="modelInputs", key=key, values=values))

    def plan(self):
        return mi.plan(self.task, self.folder)

    def reject(self, body):
        old = deepcopy(self.task)
        before = self.config.read_bytes() if self.config.exists() else None
        with self.assertRaises(ValueError):
            self.apply(body)
        self.assertEqual(old, self.task)
        self.assertEqual(before, self.config.read_bytes() if self.config.exists() else None)

    def test_blank_template_matches_contract_and_never_persists_on_read(self):
        plan = self.plan()
        self.assertEqual(plan["nextKey"], "cut")
        self.assertFalse(self.folder.exists())
        self.assertIn("bottom/top/none", plan["template"])
        root = ET.fromstring(plan["template"])
        self.assertEqual(tuple(el.tag for el in root), mi.KEYS)
        self.assertTrue(all(value == "" for el in root for value in el.attrib.values()))
        self.task.update(boardId="source")
        self.assertEqual(self.plan()["nextKey"], "stackup")
        self.assertIsNone(ET.fromstring(self.plan()["template"]).find("cut"))
        self.reject(upload('<viaModel version="1"><cut model="forged"/></viaModel>'))
        self.task.update(steps=["原生回读"] * 7)
        self.assertTrue(self.plan()["ready"])
        self.assertEqual(self.plan()["nextKey"], "")

    def test_omitted_setup_uses_preset_and_round_trips_without_manual_fields(self):
        for old in ({}, {"setup": {}}, {"setup": {"mode": " ", "setupName": ""}}):
            with self.subTest(old=old):
                self.task["modelInputs"] = deepcopy(old)
                plan = self.plan()
                self.assertIn("setup", plan["readyKeys"])
                self.assertEqual(ET.fromstring(plan["xml"]).find("setup").attrib, {"mode": "serdes112g"})
                self.assertEqual(self.task["modelInputs"], old)
        self.assertFalse(self.config.exists())
        self.apply(upload('<viaModel version="1"><copper mode="keep"/></viaModel>'))
        self.assertEqual(self.task["modelInputs"]["setup"], dict(mode="serdes112g", setupName="Setup1",
                         sweepName="Sweep1", startGHz="0", stopGHz="67", stepMHz="50", adaptiveGHz="5,67"))
        before = self.config.read_bytes()
        self.apply(upload(before))
        self.assertEqual(self.config.read_bytes(), before)
        self.reject(upload('<viaModel version="1"><setup mode="serdes112g" stopGHz="30"/></viaModel>'))
        self.reject(dict(action="modelInputs", key="setup", values=dict(mode="serdes112g", setupName="Other")))

    def test_setup_preset_switch_never_patches_existing_or_partial_inputs(self):
        self.save("copper", mode="keep")
        for attr in (dict(mode="existing", setupName="A", sweepName="B"),
                     dict(mode="custom", startGHz="2"), dict(stopGHz="20")):
            with self.subTest(attr=attr):
                self.save("setup", mode="serdes112g")
                xml = ET.Element("viaModel", version="1")
                ET.SubElement(xml, "setup", attr)
                self.apply(upload(ET.tostring(xml)))
                self.apply(upload('<viaModel version="1"><setup mode="" sweepName=""/></viaModel>'))
                self.apply(upload('<viaModel version="1"><copper mode="keep"/></viaModel>'))
                self.assertEqual(self.task["modelInputs"]["setup"], attr)
                self.assertEqual(bool(self.plan()["issues"]["setup"]), attr.get("mode") != "existing")
        example = Path(mi.__file__).with_name("model-inputs.example.xml").read_bytes()
        self.assertEqual(ET.fromstring(example).find("setup").attrib, dict(mode="serdes112g"))
        self.apply(upload(example))
        self.assertEqual(self.task["modelInputs"]["setup"], mi.SERDES_112G)

    def test_form_replaces_group_and_import_merges_nonempty_values(self):
        self.task.update(model="已有工程", route="L3")
        self.save("drill", signalMm=".18", groundMm="na", backdrill="none")
        self.apply(upload('<viaModel version="1"><drill signalMm="" groundMm="0.23"/></viaModel>'))
        self.assertEqual(self.task["modelInputs"]["drill"],
                         dict(signalMm=".18", groundMm="0.23", backdrill="none"))
        self.save("drill", signalMm="na")
        self.assertEqual(self.task["modelInputs"]["drill"], dict(signalMm="na"))
        self.assertEqual(self.plan()["nextKey"], "stackup")
        self.assertEqual(self.task["steps"], [])
        self.assertEqual(self.task["modelInputsSha256"], sha256(self.config.read_bytes()).hexdigest())
        self.assertEqual(self.plan()["xml"], self.config.read_text(encoding="utf-8"))
        self.task.update(steps=["完成"])
        self.apply(upload('<viaModel version="1"><cut route="L3"/><copper mode="keep"/></viaModel>'))
        self.reject(upload('<viaModel version="1"><drill signalMm=".20"/><cut route="L4"/></viaModel>'))
        self.reject(dict(action="modelInputs", key="cut", values={}))
        self.task.update(phase=1)
        self.reject(upload(STACK, "stackupUpload"))

    def test_layer_shorthand_uses_verified_stackup_for_forms_xml_and_late_attachment(self):
        layers = b'<Layer Name="L02_GND" Type="conductor"/><Layer Name="L03_SIG" Type="conductor"/>'
        stack = STACK.replace(b"</Layers>", layers + b"</Layers>")
        self.save("cut", model="example.aedt", route="l3")
        self.apply(upload(stack, "stackupUpload"))
        self.assertEqual(self.plan()["conductorLayers"], ["L1", "L02_GND", "L03_SIG"])
        self.assertEqual(self.task["modelInputs"]["cut"]["route"], "L03_SIG")
        self.apply(upload('<viaModel version="1"><drill toLayer="L3"/><trace reference="L2 / VSS"/></viaModel>'))
        self.assertEqual(self.task["modelInputs"]["drill"]["toLayer"], "L03_SIG")
        self.assertEqual(self.task["modelInputs"]["trace"]["reference"], "L02_GND / VSS")
        self.assertIn('toLayer="L03_SIG"', self.config.read_text(encoding="utf-8"))
        self.save("drill", toLayer="layer003")
        self.assertEqual(self.task["modelInputs"]["drill"]["toLayer"], "L03_SIG")
        mi.apply(self.task, self.folder, dict(action="modelInputs", key="trace", values=dict(reference="L2")),
                 index=dict(nets={"L2": []}))
        self.assertEqual(self.task["modelInputs"]["trace"]["reference"], "L2")

    def test_ambiguous_layer_rejects_without_publishing_configuration(self):
        layers = b'<Layer Name="L03_SIG" Type="conductor"/><Layer Name="L03_GND" Type="conductor"/>'
        self.apply(upload(STACK.replace(b"</Layers>", layers + b"</Layers>"), "stackupUpload"))
        self.reject(dict(action="modelInputs", key="drill", values=dict(toLayer="L3")))
        self.reject(upload('<viaModel version="1"><trace reference="L3"/></viaModel>'))
        self.save("drill", toLayer="l03_sig")
        self.assertEqual(self.task["modelInputs"]["drill"]["toLayer"], "L03_SIG")

    def test_full_reference_with_spaces_and_exact_networks(self):
        values = {"reference": "L2 GND, L3 / L4 VSS / gnd"}
        mi._layer_values("trace", values, ["L02 GND", "L02_SIG", "L03_REF", "L04_GND", "GND"], {"L4", "GND"})
        self.assertEqual(values["reference"], "L02 GND, L03_REF / L4 VSS / gnd")

    def test_conditional_fields_and_units(self):
        self.task.update(steps=["局部工程", "叠层回读"])
        self.save("drill", signalMm="na", groundMm="0.2", backdrill="bottom", toolMm=".4", stubMil="0", toLayer="L3")
        self.assertTrue(self.plan()["issues"]["drill"])
        self.save("drill", signalMm=".22", groundMm="na", backdrill="top", toolMm=".4", stubMil="0", toLayer="L3")
        self.save("copper", mode="ground")
        self.assertEqual(len(self.plan()["issues"]["copper"]), 2)
        self.save("copper", mode="ground", nets="P1,P2", reference="GND")
        self.save("component", kind="bga", d1Um="250", heightUm="240", reference="GND")
        self.assertTrue(self.plan()["issues"]["component"])
        self.save("component", kind="bump", d1Um="250", heightUm="240", reference="GND")
        self.assertFalse(self.plan()["issues"]["component"])
        self.save("component", kind="bga", d1Um="250", dmaxUm="330", heightUm="240", reference="A&B")
        self.save("trace", mode="synthesize", impedanceOhm="100", reference="GND", trim="auto")
        self.assertEqual(len(self.plan()["issues"]["trace"]), 2)
        self.save("trace", mode="synthesize", impedanceOhm="100", reference="GND", trim="auto", pitchMil="1", frequencyGHz="5")
        setup = dict(mode="custom", setupName="S", sweepName="W", startGHz="10", stopGHz="2", stepMHz="1", adaptiveGHz="1, 2")
        self.save("setup", **setup)
        self.assertEqual(self.plan()["nextKey"], "setup")
        self.save("setup", **dict(setup, startGHz="0"))
        self.assertTrue(self.plan()["ready"])
        self.assertIn("A&amp;B", self.plan()["xml"])

    def test_port_geometry_is_independent_of_device_and_target_interface(self):
        self.task.update(refdes="J13", interface="连接器")
        template = self.plan()["template"]
        self.assertNotIn("model", ET.fromstring(template).find("component").attrib)
        self.assertNotIn("connector", template)
        for kind in ("bga", "bump"):
            values = dict(kind=kind, d1Um="250", heightUm="240", reference="GND")
            if kind == "bga":
                values["dmaxUm"] = "330"
            self.save("component", **values)
            self.assertIn("component", self.plan()["readyKeys"])
            self.assertEqual(ET.parse(self.config).find("component").attrib["kind"], kind)
            self.assertEqual((self.task["refdes"], self.task["interface"]), ("J13", "连接器"))
        for values in (dict(kind="connector", model="A&B"), dict(kind="connector"),
                       dict(kind="bga", model="A&B"), dict(model="A&B")):
            with self.assertRaisesRegex(ValueError, "第 5 步.*BGA.*Bump"):
                self.save("component", **values)
        self.reject(upload('<viaModel version="1"><component kind="connector" model="A"/></viaModel>'))

    def test_legacy_empty_model_keeps_unchanged_xml_and_digest(self):
        self.apply(upload('<viaModel version="1"><component kind="bga" d1Um="250" dmaxUm="330" '
                          'heightUm="240" model="" reference="GND"/></viaModel>'))
        self.assertNotIn("model", self.task["modelInputs"]["component"])
        self.assertNotIn("model", ET.parse(self.config).find("component").attrib)
        old = self.config.read_bytes().replace(b'heightUm="240"', b'heightUm="240" model=""')
        self.config.write_bytes(old)
        self.task["modelInputsSha256"] = sha256(old).hexdigest()
        before = deepcopy(self.task)
        self.assertEqual(self.plan()["xml"].encode(), old)
        self.assertIn("component", self.plan()["readyKeys"])
        self.apply(upload(old))
        self.assertEqual(self.task, before)
        self.assertEqual(self.config.read_bytes(), old)
        self.save("copper", mode="keep")
        self.assertNotIn("model", ET.parse(self.config).find("component").attrib)

    def test_legacy_connector_needs_explicit_port_choice(self):
        self.task.update(refdes="J13", interface="连接器", steps=["完成"] * 4,
                         modelInputs=dict(component=dict(kind="connector", model="A&B", reference="GND")))
        before = deepcopy(self.task)
        plan = self.plan()
        self.assertEqual(plan["nextKey"], "component")
        self.assertRegex(plan["issues"]["component"][0], "第 5 步.*BGA.*Bump")
        self.assertEqual(self.task, before)
        self.assertFalse(self.config.exists())
        self.save("trace", mode="existing")
        self.assertEqual(ET.parse(self.config).find("component").get("model"), "A&B")
        self.apply(upload('<viaModel version="1"><component kind="bga" d1Um="250" dmaxUm="330" '
                          'heightUm="240"/></viaModel>'))
        self.assertIn("component", self.plan()["readyKeys"])
        self.assertNotIn("model", self.task["modelInputs"]["component"])
        self.assertNotIn("model", ET.parse(self.config).find("component").attrib)
        self.assertEqual(self.task["modelInputs"]["component"]["reference"], "GND")
        self.assertEqual(self.task["interface"], "连接器")

    def test_legacy_port_form_requires_a_choice_before_replacing_the_group(self):
        for old in (dict(kind="connector"), dict(model="A&B"), dict(kind="connector", model="A&B")):
            with self.subTest(old=old):
                self.task["modelInputs"] = dict(component=dict(old, reference="GND"))
                self.save("trace", mode="existing")
                for values in ({}, dict(reference="GND2"), dict(kind="", reference="GND2")):
                    self.reject(dict(action="modelInputs", key="component", values=values))
                self.save("component", kind="bump", reference="GND2")
                self.assertEqual(self.task["modelInputs"]["component"], dict(kind="bump", reference="GND2"))
                self.assertNotIn("model", ET.parse(self.config).find("component").attrib)

    def test_xml_port_change_requires_new_geometry_but_keeps_reference(self):
        for old, new in (("bga", "bump"), ("bump", "bga"), ("connector", "bga"), ("connector", "bump")):
            with self.subTest(old=old, new=new):
                previous = dict(kind=old, d1Um="250", dmaxUm="330", heightUm="240", reference="GND")
                if old == "connector":
                    previous["model"] = "A&B"
                self.task["modelInputs"] = dict(component=previous)
                self.apply(upload(f'<viaModel version="1"><component kind="{new}" d1Um="80"/></viaModel>'))
                self.assertEqual(self.task["modelInputs"]["component"], dict(kind=new, d1Um="80", reference="GND"))
                self.assertNotIn("component", self.plan()["readyKeys"])

    def test_xml_port_partial_updates_allow_same_kind_or_first_choice(self):
        self.apply(upload('<viaModel version="1"><component d1Um="250" reference="GND"/></viaModel>'))
        self.apply(upload('<viaModel version="1"><component kind="bga" dmaxUm="330"/></viaModel>'))
        self.apply(upload('<viaModel version="1"><component kind="bga" heightUm="240" reference="GND2"/></viaModel>'))
        self.assertEqual(self.task["modelInputs"]["component"],
                         dict(kind="bga", d1Um="250", dmaxUm="330", heightUm="240", reference="GND2"))
        self.assertIn("component", self.plan()["readyKeys"])

    def test_invalid_attributes_and_xml_safety(self):
        self.save("copper", mode="inspect")
        for key, values in [
            ("drill", dict(signalMm="0")), ("drill", dict(groundMm="-1")),
            ("drill", dict(backdrill="both")), ("trace", dict(impedanceOhm="1e9999")),
            ("trace", dict(trim="skip")), ("setup", dict(adaptiveGHz="1,,3")),
            ("setup", dict(startGHz="nan")), ("setup", dict(solve="yes")),
            ("component", dict(d1Um=3)), ("cut", dict(scope="x\0y")),
            ("stackup", dict(file="../path.xml")), ("extra", {}),
        ]:
            with self.subTest(key=key, values=values):
                self.reject(dict(action="modelInputs", key=key, values=values))
        for raw in [
            b"\xff", b"", b"<broken", b"\0<xml/>", b"x" * (mi.MAX_BYTES + 1),
            '<?xml version="1.0" encoding="UTF-16"?><viaModel version="1"/>',
            '<!DOCTYPE viaModel [<!ENTITY x SYSTEM "file:///none">]><viaModel version="1"/>',
            '<viaModel version="2"/>', '<viaModel version="1"><cut/><cut/></viaModel>',
            '<viaModel version="1"><drill><cut/></drill></viaModel>',
            '<viaModel version="1"><setup mode="existing" solve="true"/></viaModel>',
            '<viaModel version="1"><stackup file="D:\\x.xml"/></viaModel>', STACK,
        ]:
            self.reject(upload(raw))
        self.reject(dict(action="modelImport", filename="test.xml", data="===="))
        self.reject(upload(STACK, "stackupUpload", "../file.xml"))
        self.reject(upload("<Stackup><Layers/></Stackup>", "stackupUpload"))
        self.reject(upload('<viaModel version="1"/>', "stackupUpload"))

    def test_stackup_with_namespace_reset(self):
        stack = STACK.replace(b"<Stackup>", b'<Stackup xmlns="" schemaVersion="1.0">')
        self.apply(upload(stack, "stackupUpload"))
        self.assertIn("stackup", self.plan()["readyKeys"])
        self.reject(upload(stack.replace(b'xmlns=""', b'xmlns="urn:unrelated"'), "stackupUpload"))

    def test_stackup_counts_only_conductors_against_board(self):
        entries = ['<Layer Name="Mask" Type="dielectric"/>']
        for i in range(1, 35):
            kind = "Conductor" if i % 2 else "SIGNAL"
            entries += [f'<Layer Name="L{i:02}" Type="{kind}"/>', f'<Layer Name="D{i}" Type="Dielectric"/>']
        entries.append('<Layer Name="Outline" Type="outline"/>')
        for namespace in ("", ' xmlns=""'):
            root = ET.fromstring(f'<Control xmlns="http://www.ansys.com/control"><Stackup{namespace}>'
                                 f'<Layers>{"".join(entries)}</Layers></Stackup></Control>')
            with self.subTest(namespace=namespace):
                for expected in (34, None):
                    self.assertEqual(mi.stackup_counts(root, expected), dict(entries=70, signal=34, dielectric=35))
                for expected in (33, 35, 70):
                    with self.assertRaisesRegex(ValueError, "导体层数不匹配"):
                        mi.stackup_counts(root, expected)

    def test_stackup_invalid_layer_map_cannot_be_uploaded(self):
        conductor = '<Layer Name="L1" Type="conductor"/>'
        for layers in ('<Layer Name="L1"/>', '<Layer Name="D" Type="dielectric"/>',
                       conductor * 2, conductor + '</Layers><Layers><Layer Name="L2" Type="signal"/>'):
            with self.subTest(layers=layers):
                self.reject(upload(f'<Stackup><Layers>{layers}</Layers></Stackup>', "stackupUpload"))

    def test_stackup_cannot_be_forged_or_redirected(self):
        self.save("stackup", file="expected.xml")
        self.reject(upload(STACK, "stackupUpload"))
        self.apply(upload(STACK, "stackupUpload", "expected.xml"))
        info = self.task["stackupFile"]
        self.assertEqual(info["layerCount"], 1)
        path = Path(info["path"])
        self.assertEqual(path.read_bytes(), STACK)
        self.assertIn("stackup", self.plan()["readyKeys"])
        path.write_bytes(STACK.replace(b"L1", b"L2"))
        self.assertTrue(self.plan()["issues"]["stackup"])
        self.apply(upload(STACK, "stackupUpload", "expected.xml"))
        self.assertFalse(self.plan()["issues"]["stackup"])
        self.task["stackupFile"]["path"] = str(self.config)
        self.assertTrue(self.plan()["issues"]["stackup"])

    def test_external_config_requires_explicit_reimport_of_the_modified_file(self):
        self.save("drill", signalMm=".21")
        changed = self.config.read_bytes().replace(b".21", b".25")
        self.config.write_bytes(changed)
        self.assertIn("重新导入", self.plan()["issues"]["cut"][0])
        self.reject(dict(action="modelInputs", key="drill", values=dict(signalMm=".24")))
        self.reject(upload('<viaModel version="1"/>'))
        self.reject(upload(STACK, "stackupUpload"))
        self.apply(upload(changed))
        self.assertEqual(self.task["modelInputs"]["drill"]["signalMm"], ".25")
        self.config.unlink()
        self.assertIn("缺失", self.plan()["issues"]["drill"][0])
        self.apply(upload(changed))
        self.assertEqual(self.config.read_bytes(), changed)

    def test_rejects_hardlinks_and_directory_redirects(self):
        self.save("copper", mode="inspect")
        link = self.folder.parent / "other.xml"
        os.link(self.config, link)
        self.reject(upload(STACK, "stackupUpload"))
        link.unlink()
        elsewhere = self.folder.parent / "foreign"
        elsewhere.mkdir()
        target = self.folder / "stackup"
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(elsewhere), str(target))
        else:
            target.symlink_to(elsewhere, target_is_directory=True)
        self.reject(upload(STACK, "stackupUpload"))
        self.assertFalse(list(elsewhere.iterdir()))

    def test_failed_publish_preserves_existing_task_and_file(self):
        self.save("copper", mode="inspect")
        with patch.object(Path, "replace", side_effect=OSError("disk unavailable")):
            self.reject(dict(action="modelInputs", key="copper", values=dict(mode="keep")))
        self.assertEqual(list(self.folder.iterdir()), [self.config])
        self.apply(upload(STACK, "stackupUpload"))
        original = Path(self.task["stackupFile"]["path"])
        replace = Path.replace

        def locked_config(tmp, target):
            if target == self.config:
                raise PermissionError("configuration locked")
            return replace(tmp, target)

        with patch.object(Path, "replace", locked_config):
            self.reject(upload(STACK.replace(b"L1", b"L2"), "stackupUpload"))
        self.assertEqual(list(original.parent.iterdir()), [original])
        self.assertEqual(original.read_bytes(), STACK)
