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
        self.save("component", kind="connector", reference="GND", model="A&B")
        self.save("trace", mode="synthesize", impedanceOhm="100", reference="GND", trim="auto")
        self.assertEqual(len(self.plan()["issues"]["trace"]), 2)
        self.save("trace", mode="synthesize", impedanceOhm="100", reference="GND", trim="auto", pitchMil="1", frequencyGHz="5")
        setup = dict(mode="custom", setupName="S", sweepName="W", startGHz="10", stopGHz="2", stepMHz="1", adaptiveGHz="1, 2")
        self.save("setup", **setup)
        self.assertEqual(self.plan()["nextKey"], "setup")
        self.save("setup", **dict(setup, startGHz="0"))
        self.assertTrue(self.plan()["ready"])
        self.assertIn("A&amp;B", self.plan()["xml"])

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
