"""Offline API tests. No licensed software or customer data is needed."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import board_native as native


class BoardNative(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.full = self.root / "full.aedb"
        self.full.mkdir()
        (self.full / "edb.def").write_bytes(b"source")
        self.output = self.root / "out"
        self.target = dict(p="P", n="N", pPin="A", nPin="B", interface="BGA", refdes="U1", bbox=[1, 1, 5, 5])
        self.index = dict(design="board", layers=["TOP"], bounds=[0, 0, 10, 10], nets={
            "P": [dict(refdes="U1", pin="A", layer="TOP", x=2, y=2)],
            "N": [dict(refdes="U1", pin="B", layer="TOP", x=3, y=3)],
            "GND": [],
        })
        self.after = deepcopy(self.index)
        self.after["bounds"] = self.target["bbox"]
        self.copper = [(net, (1, 1, 4, 4)) for net in self.index["nets"]]

    def test_index_transforms_pin_to_global_mm_and_keeps_unpinned_net(self):
        def point(x, y, arc=False):
            return SimpleNamespace(X=SimpleNamespace(ToDouble=lambda: x),
                                   Y=SimpleNamespace(ToDouble=lambda: y), IsArc=lambda: arc)

        def named(name):
            return SimpleNamespace(GetName=lambda: name)

        pin, via, trace, db = Mock(), Mock(), Mock(), Mock()
        component = pin.GetComponent.return_value
        component.IsNull.return_value = False
        component.GetName.return_value = "U1"
        component.GetPlacementLayer.return_value = named("TOP")
        component.GetTransform.return_value.TransformPoint.return_value = point(.002, .003)
        pin.GetNet.return_value = named("P")
        pin.GetName.return_value = "A"
        pin.GetPositionAndRotationValue.return_value = (True, point(.001, .001), 0)
        via.IsLayoutPin.return_value = False
        via.GetNet.return_value = named("P")
        via.GetPositionAndRotationValue.return_value = (True, point(.002, .004), 0)
        via.GetLayerRange.return_value = (True, named("TOP"), named("BOTTOM"))
        trace.IsVoid.return_value = False
        trace.GetNet.return_value = named("P")
        trace.GetLayer.return_value = named("TOP")
        trace.GetCenterLine.return_value.Points = [point(.002, .003), point(1, 1, True), point(.002, .004)]
        polygon = trace.GetPolygonData.return_value
        polygon.IsNull.return_value = False
        polygon.GetBBox.return_value = SimpleNamespace(Item1=point(0, 0), Item2=point(.01, .02))
        db.active_cell = named("board")
        db.stackup.signal_layers = ["TOP", "BOTTOM"]
        db.layout.core = SimpleNamespace(Nets=[named("P"), named("GND")],
                                         Primitives=[trace], PadstackInstances=[pin, via])
        result = native._index(db)
        self.assertEqual(result["bounds"], [0, 0, 10, 20])
        self.assertEqual(result["nets"]["P"], [dict(refdes="U1", pin="A", layer="TOP", x=2, y=3)])
        self.assertEqual(result["nets"]["GND"], [])
        self.assertEqual(result["paths"]["P"], [dict(layer="TOP", points=[[2, 3], [2, 4]])])
        self.assertEqual(result["vias"]["P"], [dict(x=2, y=4, start="TOP", stop="BOTTOM")])
        self.assertTrue(result["groundComplete"])
        self.assertNotIn("groundComplete", native._index(db, include_preview=False))

    def test_ground_name_is_not_a_substring_search(self):
        for name in ("GND", "gnd1", "Gnd_1", "GND_D", "1V8_AGND", "dgnd", "PGND", "VSS", "vssq"):
            self.assertTrue(native.is_ground_net(name), name)
        for name in ("", None, "BACKGROUND", "TXGND", "SGND_SENSE", "GND_SENSE_P", "VSS_MON", "VSSENSE"):
            self.assertFalse(native.is_ground_net(name), name)

    @staticmethod
    def via(net, x):
        pad = Mock()
        pad.IsLayoutPin.return_value = False
        pad.GetComponent.return_value.IsNull.return_value = True
        pad.GetNet.return_value.GetName.return_value = net
        point, start, stop = Mock(), Mock(), Mock()
        point.X.ToDouble.return_value = x
        point.Y.ToDouble.return_value = .002
        start.GetName.return_value = "TOP"
        stop.GetName.return_value = "BOTTOM"
        pad.GetLayerRange.return_value = (True, start, stop)
        pad.GetPositionAndRotationValue.return_value = (True, point, 0)
        return pad

    def test_ground_vias_beyond_normal_preview_cap_are_indexed_and_backfilled_readonly(self):
        db = Mock()
        ground, signal = self.via("GND", .001), self.via("P", .001)
        pin, attached, single = [self.via("GND", .003) for _ in range(3)]
        pin.IsLayoutPin.return_value = True
        pin.GetComponent.return_value.IsNull.return_value = False
        pin.GetComponent.return_value.GetTransform.return_value = None
        attached.GetComponent.return_value.IsNull.return_value = False
        single.GetLayerRange.return_value[2].GetName.return_value = "TOP"
        pads = [pin, attached, single] + [ground] * 256 + [self.via("GND", .009)]
        db.stackup.signal_layers = ["TOP", "BOTTOM"]
        db.layout.core = SimpleNamespace(Nets=[signal.GetNet(), ground.GetNet()],
                                         PadstackInstances=pads + [signal] * 257)
        with patch.object(native, "_copper", return_value=self.copper):
            index = native._index(db)
        self.assertTrue(index["groundComplete"])
        self.assertEqual(index["previewTruncated"], ["P"])
        self.assertEqual(len(index["vias"]["P"]), 256)
        self.assertEqual(len(index["vias"]["GND"]), 257)
        self.assertEqual(index["vias"]["GND"][-1], dict(x=9, y=2, start="TOP", stop="BOTTOM"))

        # No walk over the entire layout or non-ground padstacks is needed.
        del db.layout.core.PadstackInstances
        ground.GetNet().PadstackInstances = pads
        with patch.object(native, "_open") as opened:
            opened.return_value.__enter__.return_value = db
            self.assertEqual(native.read_ground_vias(self.full), {"GND": index["vias"]["GND"]})
            opened.assert_called_once_with(self.full, readonly=True)
            db.save.assert_not_called()

    def test_unreadable_ground_via_does_not_look_like_empty_area(self):
        pad = self.via("GND", .001)
        pad.GetPositionAndRotationValue.return_value = (False, None, 0)
        preview = dict(vias={}, groundComplete=True)
        native._preview_via(pad, preview)
        self.assertFalse(preview["groundComplete"])
        pad.GetNet().PadstackInstances = [pad]
        with patch.object(native, "_open") as opened, self.assertRaisesRegex(ValueError, "地孔"):
            opened.return_value.__enter__.return_value.layout.core.Nets = [pad.GetNet()]
            native.read_ground_vias(self.full)

    def test_bad_input_and_missing_runtime(self):
        for name in ("absent.brd", "empty.mcm", "bad.zip"):
            source = self.root / name
            if name != "absent.brd":
                source.write_bytes(b"bad" if name == "bad.zip" else b"")
            with self.assertRaises(ValueError):
                native.import_board(source, self.output)
        with patch.dict(sys.modules, {"pyedb": None}), self.assertRaisesRegex(RuntimeError, "PyEDB"):
            native.read_index(self.full)

    def test_brd_and_mcm_use_private_copy_then_readonly_reopen(self):
        for extension in ("BRD", "MCM"):
            source = self.root / ("sample." + extension)
            source.write_bytes(b"source")
            output = self.root / extension
            aedb = output / "board.aedb"
            calls = []

            @contextmanager
            def opened(path, *, readonly):
                calls.append((path, readonly))
                if not readonly:
                    self.assertNotEqual(path, source)
                    self.assertEqual(path.read_bytes(), b"source")
                    path.write_bytes(b"changed")
                    aedb.mkdir()
                    (aedb / "edb.def").write_bytes(b"translated")
                yield SimpleNamespace(edbpath=str(aedb))
                calls.append("close")

            with patch.object(native, "_open", opened), patch.object(native, "_index", return_value=self.index):
                result = native.import_board(source, output)
            self.assertEqual(source.read_bytes(), b"source")
            self.assertEqual(result, {"aedb": str(aedb), "index": self.index})
            self.assertEqual(calls, [(aedb.with_suffix("." + extension.lower()), False), "close",
                                     (aedb, True), "close"])

    def test_translation_without_definition_fails(self):
        source = self.root / "sample.brd"
        source.write_bytes(b"source")
        with patch.object(native, "_open"), self.assertRaisesRegex(ValueError, "edb.def"):
            native.import_board(source, self.output)

    def test_invalid_cut_and_overwrite_blocked(self):
        for box in ([1, 1, float("nan"), 5], [1, 1, 1, 5], [1, 1, 5], [False, 1, 5, 5]):
            with self.assertRaises(ValueError):
                native.cut_board(self.full, self.output, dict(self.target, bbox=box))
        for output in (self.full / "inside", self.root):
            with self.assertRaises(ValueError):
                native.cut_board(self.full, output, self.target)
        self.assertFalse((self.full / "inside").exists())

    def run_cut(self):
        db = Mock()
        calls = []

        @contextmanager
        def opened(path, *, readonly):
            calls.append((path, readonly))
            if not readonly:
                (path / "edb.def").write_bytes(b"cut")
            yield db

        with patch.object(native, "_open", opened), \
                patch.object(native, "_index", side_effect=[self.index, self.after]), \
                patch.object(native, "_copper", return_value=self.copper):
            result = native.cut_board(self.full, self.output, self.target)
        return result, calls, db

    def test_full_net_cut_and_reopen(self):
        result, calls, db = self.run_cut()
        local = self.output / "cut.aedb"
        self.assertEqual(calls, [(local, False), (local, True)])
        self.assertEqual((self.full / "edb.def").read_bytes(), b"source")
        self.assertEqual((local / "edb.def").read_bytes(), b"cut")
        options = db.cutout.call_args.kwargs
        self.assertEqual(options["signal_nets"], [])
        self.assertEqual(options["reference_nets"], [])
        self.assertTrue(options["keep_voids"])
        self.assertEqual(options["custom_extent_units"], "mm")
        self.assertEqual(options["custom_extent"], [[1, 1], [5, 1], [5, 5], [1, 5], [1, 1]])
        self.assertTrue(result["verified"])
        self.assertEqual(result["copperCounts"]["GND"], 1)

    def test_reject_missing_geometry(self):
        self.copper.pop(1)
        with self.assertRaisesRegex(RuntimeError, "铜图元"):
            self.run_cut()

    def test_cut_failure_does_not_reopen(self):
        for extent, saved in (([], True), ([[1, 1]], False)):
            with patch.object(native, "_open") as opened, patch.object(native, "_index", return_value=self.index):
                db = opened.return_value.__enter__.return_value
                db.cutout.return_value = extent
                db.save.return_value = saved
                with self.assertRaisesRegex(RuntimeError, "裁剪或保存失败"):
                    native.cut_board(self.full, self.root / str(saved), self.target)
                opened.assert_called_once()

    def test_reject_moved_pin(self):
        self.after["nets"]["P"][0]["x"] += 0.01
        with self.assertRaisesRegex(RuntimeError, "位置"):
            self.run_cut()

    def test_reject_missing_reference_net(self):
        del self.after["nets"]["GND"]
        with self.assertRaisesRegex(RuntimeError, "网络表"):
            self.run_cut()

    def test_reject_wrong_refdes_or_duplicate_or_omitted_pin(self):
        for change in ({"refdes": "U2"}, {"bbox": [2, 2, 4, 4]}, {"pPin": "invalid"}):
            target = dict(self.target, **change)
            with self.assertRaises(ValueError):
                native._anchors(self.index, target, target["bbox"])
        self.index["nets"]["P"] *= 2
        with self.assertRaises(ValueError):
            native._anchors(self.index, self.target, self.target["bbox"])

    def test_reject_uncut_copper(self):
        self.after["bounds"] = [0, 0, 10, 10]
        with self.assertRaisesRegex(RuntimeError, "越界"):
            self.run_cut()
