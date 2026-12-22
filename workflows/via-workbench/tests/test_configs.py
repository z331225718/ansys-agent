"""标准库测试。XML 配置只在内存和临时任务目录中改动。"""
from codecs import BOM_UTF8
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET


spec = importlib.util.spec_from_file_location("via_configs", Path(__file__).resolve().parents[1] / "configs.py")
configs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(configs)


def config_xml(*, limit_db=-17, max_trials=None):
    """填写随附示例的三个必填项，可另行调整最大试调轮数。"""
    root = ET.parse(configs.template_path()).getroot()
    root.find("bands/primary").set("limitDb", str(limit_db))
    root.find("geometry").set("minCopperGapMil", "4")
    root.find("geometry/nfp").set("maxDiameterMil", "15")
    if max_trials is not None:
        root.find("budget").set("maxTrials", str(max_trials))
    return ET.tostring(root, encoding="utf-8")


class ConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.task = self.root / "任务"
        self.local = self.task / "config.xml"
        self.model = self.root / "签收版.aedt"
        self.external = self.model.with_name("config.xml")
        self.history = self.task / "config-history"

    def test_optional_ground_patch_keeps_legacy_snapshot_and_can_be_enabled_independently(self):
        root = ET.fromstring(config_xml())
        geometry = root.find("geometry")
        node = geometry.find("groundPatch")
        geometry.remove(node)
        old = configs.import_config(self.task, "config.xml", ET.tostring(root))
        self.assertTrue(old["ready"])
        self.assertNotIn("调整参考地补铜", old["values"])
        geometry.append(node)
        for tag in ("antiPad", "nfp"):
            geometry.find(tag).set("enabled", "false")
        new = configs.import_config(self.task, "config.xml", ET.tostring(root))
        self.assertTrue(new["ready"])
        self.assertEqual(new["values"]["调整参考地补铜"], "是")
        for enabled in ("false", "", "yes"):
            node.set("enabled", enabled)
            self.assertFalse(configs.import_config(self.task, "config.xml", ET.tostring(root))["ready"])

    def test_step_is_ignored_only_on_legacy_geometry_nodes(self):
        self.assertNotIn(b"stepMil", configs.template_path().read_bytes())
        expected = configs.import_config(self.task, "config.xml", config_xml())["values"]
        root = ET.fromstring(config_xml())
        root.find("geometry/antiPad").set("stepMil", "obsolete")
        root.find("geometry/nfp").set("stepMil", "100")
        data = ET.tostring(root)
        old = configs.import_config(self.task, "config.xml", data)
        self.assertTrue(old["ready"])
        self.assertEqual(old["values"], expected)
        self.assertFalse(any("步长" in k for k in expected))
        for node, key in (("geometry", "stepMil"), ("geometry/nfp", "stepMill")):
            invalid = ET.fromstring(data)
            invalid.find(node).set(key, "1")
            with self.assertRaisesRegex(ValueError, "未知属性"):
                configs.import_config(self.task, "config.xml", ET.tostring(invalid))

    def test_legacy_snapshot_keeps_original_id_and_bytes_until_effective_change(self):
        root = ET.fromstring(config_xml())
        root.find("geometry/antiPad").set("stepMil", "1")
        root.find("geometry/nfp").set("stepMil", "0.5")
        data = ET.tostring(root)
        c = configs.import_config(self.task, "config.xml", data)
        legacy = dict(c["values"], **{"Anti-pad 半径步长": 1, "NFP 直径步长": .5})
        path = Path(configs._checker.snapshot(self.task, legacy, xml=data)["path"])
        original = {p.name: p.read_bytes() for p in self.history.iterdir()}
        for check in (configs.inspect_config, configs.freeze_config):
            result = check(self.task)
            self.assertEqual((result["snapshot"], result["changed"], result["values"]), (path.stem, [], c["values"]))
        self.assertEqual(original, {p.name: p.read_bytes() for p in self.history.iterdir()})
        self.assertEqual(self.local.read_bytes(), data)
        self.local.write_bytes(config_xml(limit_db=-18))
        changed = configs.freeze_config(self.task)
        self.assertNotEqual(changed["snapshot"], path.stem)
        self.assertEqual(changed["changed"], ["主频段门限"])

    def test_missing_only_previews_example(self):
        initial = configs.inspect_config(self.task, self.model)
        self.assertEqual(configs.freeze_config(self.task), initial)
        self.assertTrue(initial["preview"])
        self.assertFalse(initial["ready"])
        self.assertEqual((initial["source"], initial["hash"], initial["snapshot"]), ("missing", "", ""))
        issues = [item.split()[0] for group in initial["errors"].values() for item in group]
        self.assertEqual(initial["filename"], "config.example.xml")
        self.assertCountEqual(issues, [
            "bands.primary.limitDb", "geometry.nfp.maxDiameterMil", "geometry.minCopperGapMil",
        ])
        self.assertFalse(self.task.exists())

    def test_model_binding_is_sticky_and_import_explicitly_overrides_it(self):
        old = config_xml()
        self.external.write_bytes(old)
        model = configs.inspect_config(self.task, self.model)
        self.assertTrue(model["ready"])
        self.assertEqual(model["source"], "model")
        self.assertEqual(configs.inspect_config(self.task), model)
        self.assertFalse(self.history.exists())
        new = config_xml(limit_db=-19)
        current = configs.import_config(self.task, "../other.xml", new)
        self.assertEqual(current["source"], "uploaded")
        self.assertEqual(current["filename"], "config.xml")
        self.assertFalse((self.root / "other.xml").exists())
        self.assertEqual(self.external.read_bytes(), old)
        self.assertEqual(self.local.read_bytes(), new)
        self.assertEqual((self.history / (model["hash"] + ".xml")).read_bytes(), old)
        self.local.unlink()
        gone = configs.freeze_config(self.task, self.model)
        self.assertFalse(gone["ready"])
        self.assertIn("配置文件", gone["errors"])
        self.assertFalse((self.history / "events.jsonl").exists())

    def test_existing_task_file_wins_and_deleted_model_does_not_fall_back(self):
        self.external.write_bytes(config_xml())
        self.task.mkdir()
        self.local.write_bytes(configs.template_path().read_bytes())
        result = configs.inspect_config(self.task, self.model)
        self.assertEqual(result["source"], "uploaded")
        self.assertFalse(result["ready"])
        other = self.root / "另一任务"
        self.assertEqual(configs.inspect_config(other, self.model)["source"], "model")
        self.external.unlink()
        (other / "config.xml").write_bytes(config_xml())
        self.assertFalse(configs.inspect_config(other, self.model)["ready"])

    def test_legacy_model_binding_uses_sibling_xml_and_preserves_workbook(self):
        self.task.mkdir()
        legacy = self.model.with_name("config.xlsx")
        legacy.write_bytes(b"legacy")
        binding = {"source": "model", "path": str(legacy)}
        (self.task / "config-source.json").write_text(json.dumps(binding), encoding="utf-8")
        self.local.write_bytes(config_xml(limit_db=-15))
        self.assertFalse(configs.freeze_config(self.task)["ready"])
        self.external.write_bytes(config_xml(limit_db=-18))
        result = configs.freeze_config(self.task)
        self.assertTrue(result["ready"])
        self.assertEqual(result["source"], "model")
        self.assertEqual(result["values"]["主频段门限"], -18)
        self.assertEqual(legacy.read_bytes(), b"legacy")

    def test_incomplete_xml_is_preserved_but_never_frozen(self):
        partial = configs.template_path().read_bytes()
        result = configs.import_config(self.task, "待填写.xml", partial)
        self.assertFalse(result["ready"] or result["preview"])
        self.assertIn("bands.primary.limitDb", str(result["errors"]))
        self.assertEqual(self.local.read_bytes(), partial)
        self.assertEqual(result["hash"], sha256(partial).hexdigest())
        self.assertEqual(result, configs.freeze_config(self.task))
        self.assertFalse(self.history.exists())
        current = configs.import_config(self.task, "已确认.xml", config_xml())
        self.assertTrue(current["ready"])
        self.assertEqual(current["snapshot"], "")
        self.assertEqual((self.history / (result["hash"] + ".xml")).read_bytes(), partial)

    def test_freeze_rereads_and_uses_original_checker_history(self):
        configs.import_config(self.task, "config.xml", config_xml())
        self.local.write_bytes(config_xml(limit_db=-16))
        first = configs.freeze_config(self.task)
        frozen = (self.history / (first["snapshot"] + ".json")).read_bytes()
        self.assertEqual(sha256(frozen).hexdigest(), first["snapshot"])
        self.assertEqual(json.loads(frozen)["主频段门限"], -16)
        self.assertEqual(configs.inspect_config(self.task), first)
        events = self.history / "events.jsonl"
        original = events.read_bytes()
        # 文件有变化但参数不变时复用快照。
        self.local.write_bytes(BOM_UTF8 + "<!-- 复核通过 -->".encode() + config_xml(limit_db=-16))
        same = configs.freeze_config(self.task)
        self.assertTrue(same["ready"])
        self.assertNotEqual(same["hash"], first["hash"])
        self.assertEqual(same["snapshot"], first["snapshot"])
        self.local.write_bytes(config_xml(limit_db=-18, max_trials=5))
        pending = configs.inspect_config(self.task)
        self.assertEqual(pending["snapshot"], "")
        self.assertEqual(pending["changed"], ["主频段门限", "最大试调轮数"])
        self.assertEqual(len(pending["impacts"]), 2)
        self.assertEqual(events.read_bytes(), original)
        second = configs.freeze_config(self.task)
        self.assertEqual(second["changed"], pending["changed"])
        self.assertEqual(second["impacts"], pending["impacts"])
        self.assertNotEqual(second["snapshot"], first["snapshot"])
        self.local.write_bytes(b"editing")
        broken = configs.freeze_config(self.task)
        self.assertFalse(broken["ready"])
        self.assertEqual(broken["snapshot"], "")
        self.assertEqual(len(events.read_bytes().splitlines()), 2)

    def test_direct_edits_keep_each_frozen_original_even_when_values_match(self):
        raw = BOM_UTF8 + b'<?xml version="1.0" encoding="UTF-8"?>\r\n' + config_xml()
        self.external.write_bytes(raw)
        first = configs.freeze_config(self.task, self.model)
        self.assertTrue(first["ready"])
        changed = raw + "\r\n<!-- 工程师备注 -->".encode()
        self.external.write_bytes(changed)
        same = configs.freeze_config(self.task, self.model)
        self.assertEqual(same["snapshot"], first["snapshot"])
        self.assertNotEqual(same["hash"], first["hash"])
        self.external.write_bytes(config_xml(limit_db=-20))
        last = configs.freeze_config(self.task, self.model)
        self.assertNotEqual(last["snapshot"], first["snapshot"])
        for record, xml in ((first, raw), (same, changed), (last, self.external.read_bytes())):
            self.assertEqual(record["hash"], sha256(xml).hexdigest())
            self.assertEqual((self.history / (record["hash"] + ".xml")).read_bytes(), xml)

    def test_corrupt_xml_archive_cannot_be_used_for_freeze(self):
        info = configs.import_config(self.task, "config.xml", config_xml())
        self.history.mkdir()
        archive = self.history / (info["hash"] + ".xml")
        archive.write_bytes(b"wrong")
        frozen = configs.freeze_config(self.task)
        self.assertFalse(frozen["ready"])
        self.assertIn("原文", str(frozen["errors"]))
        self.assertEqual(archive.read_bytes(), b"wrong")
        self.assertFalse((self.history / "events.jsonl").exists())

    @unittest.skipUnless(hasattr(configs._checker, "archive_xml"), "需配套的 1.2.1 版独立预检器")
    def test_standalone_checker_and_workbench_share_encoding_and_archive(self):
        xml = config_xml()
        for bad in (xml.decode().encode("utf-16-le"), b'<?xml version="1.0" encoding="GBK"?>' + xml,
                    BOM_UTF8 + b"<?xml version='1.0' encoding = 'UTF-16'?>" + xml,
                    b"<!--\xff-->" + xml):
            self.external.write_bytes(bad)
            for result in (configs._checker.check(self.task, self.model, save=True),
                           configs.freeze_config(self.task, self.model)):
                self.assertFalse(result["ready"])
                self.assertIn("UTF-8", str(result["errors"]))
            self.assertFalse(self.history.exists())
        raw = BOM_UTF8 + b'<?xml version="1.0" encoding="utf-8"?>\r\n' + xml
        self.external.write_bytes(raw)
        result = configs._checker.check(self.task, self.model, save=True)
        self.assertTrue(result["ready"])
        digest = result["snapshot"]["xmlHash"]
        self.assertEqual(digest, sha256(raw).hexdigest())
        self.assertEqual((self.history / (digest + ".xml")).read_bytes(), raw)
        event = json.loads((self.history / "events.jsonl").read_text(encoding="utf8"))
        self.assertEqual(event["xmlHash"], digest)
        self.assertEqual(configs.inspect_config(self.task, self.model)["snapshot"], event["id"])

    def test_freeze_refuses_stale_confirmation_without_touching_history(self):
        initial = configs.import_config(self.task, "config.xml", config_xml())
        self.local.write_bytes(config_xml(limit_db=-18))
        stale = configs.freeze_config(self.task, expected_hash=initial["hash"])
        self.assertFalse(stale["ready"])
        self.assertIn("变化", str(stale["errors"]))
        self.assertFalse(self.history.exists())
        current = configs.inspect_config(self.task)
        frozen = configs.freeze_config(self.task, expected_hash=current["hash"])
        self.assertTrue(frozen["ready"])
        self.assertTrue(frozen["snapshot"])

    def test_failed_replace_keeps_previous_source_and_file(self):
        self.external.write_bytes(config_xml())
        original = configs.inspect_config(self.task, self.model)
        local = config_xml(limit_db=-15)
        self.local.write_bytes(local)
        replace = Path.replace

        def locked(path, destination):
            if destination == self.local:
                raise PermissionError()
            return replace(path, destination)

        with patch.object(Path, "replace", locked), self.assertRaises(ValueError):
            configs.import_config(self.task, "config.xml", config_xml(limit_db=-20))
        self.assertEqual(configs.inspect_config(self.task), original)
        self.assertEqual(self.local.read_bytes(), local)

    def test_invalid_upload_does_not_replace_or_archive_previous_xml(self):
        old = config_xml()
        original = configs.import_config(self.task, "config.xml", old)
        new = config_xml(limit_db=-21)
        bad = [
            ("config.EXAMPLE.XML", new),
            ("config.xlsx", new),
            ("改扩展名.xml", b"PK\x03\x04"),
            ("空文件.xml", b""),
            ("损坏.xml", b"<viaOptimization>"),
            ("非UTF8.xml", b"<!--\xff-->" + new),
            ("错误编码声明.xml", BOM_UTF8 + b'<?xml version="1.0" encoding="UTF-16"?>' + new),
            ("无标记UTF16.xml", new.decode("utf-8").encode("utf-16-le")),
            ("文档类型.xml", b"<!DOCTYPE viaOptimization>" + new),
            ("叠层.xml", b"<stackup/>"),
            ("无参数.xml", b'<viaOptimization version="1"/>'),
            ("版本.xml", new.replace(b'version="1"', b'version="2"')),
            ("未知节点.xml", new.replace(b"<bands ", b"<unknown/><bands ")),
            ("重复节点.xml", new.replace(b"<bands ", b"<bands/><bands ")),
            ("未知属性.xml", new.replace(b"limitDb=", b"limit=")),
            ("超大.xml", new + b" " * (configs.MAX_BYTES + 1 - len(new))),
        ]
        for name, data in bad:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "[一-龥]"):
                    configs.import_config(self.task, name, data)
                self.assertEqual(self.local.read_bytes(), old)
                self.assertEqual(configs.inspect_config(self.task), original)
                self.assertFalse(self.history.exists())

    def test_corrupt_history_blocks_freeze(self):
        configs.import_config(self.task, "config.xml", config_xml())
        result = configs.freeze_config(self.task)
        (self.history / (result["snapshot"] + ".json")).write_bytes(b"{}")
        broken = configs.freeze_config(self.task)
        self.assertFalse(broken["ready"])
        self.assertTrue(broken["errors"])
        self.assertEqual(broken["snapshot"], "")


if __name__ == "__main__":
    unittest.main()
