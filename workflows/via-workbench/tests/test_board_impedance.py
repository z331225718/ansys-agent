"""从工作台预览到原生裁剪的边界。合成屏蔽后端调用，不占 Ansys 许可。"""
import base64
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

import test_boards
import test_board_native

workflow = test_boards.workflow
imp = workflow.board_impedance
native = test_board_native.native

XML = """<Stackup><Layers LengthUnit="mm">
<Layer Name="TOP" Type="conductor" Thickness=".035"/>
<Layer Name="D" Type="dielectric" Thickness=".1"/>
<Layer Name="BOTTOM" Type="conductor" Thickness=".035"/>
</Layers></Stackup>"""


def row(**kw):
    return dict(dict(layer="TOP", pWidthMm=.1, nWidthMm=.1, widthMm=.1, pitchMm=.3,
                     gapMm=.2, lengthMm=3, pPathIds=[0], nPathIds=[1], sharedPaths=False), **kw)


def upload(xml=XML):
    return dict(filename="custom.xml", data=base64.b64encode(xml.encode()).decode())


class Impedance(unittest.TestCase):
    do = test_boards.BoardTests.do
    reject = test_boards.BoardTests.reject
    start_cut = test_boards.BoardTests.start_cut
    complete_cut = test_boards.BoardTests.complete_cut

    def setUp(self):
        test_boards.BoardTests.setUp(self)
        here = str(Path(imp.__file__).parent)
        path = patch.object(sys, "path", [here, *sys.path])
        path.start()
        self.addCleanup(path.stop)
        import impedance_match
        for cache in (imp._reads, imp._sections, imp._results, imp._tokens, imp._uploads):
            cache.clear()
            self.addCleanup(cache.clear)
        self.scan = dict(groups=[row()], lines=[], source=XML, detail="", layers=self.index["layers"])
        self.sections = Mock(side_effect=lambda *args: self.scan["groups"])
        self.reader = Mock(return_value=self.scan)
        self.solver = Mock(side_effect=self.calculate)
        for module, name, mock in ((imp, "_read", self.reader), (imp.pair_geometry, "sections", self.sections),
                                   (impedance_match, "calculate", self.solver)):
            handle = patch.object(module, name, mock)
            handle.start()
            self.addCleanup(handle.stop)

    @staticmethod
    def calculate(xml, layer, width, pitch, target, freq):
        return dict(zdiffOhm=98, verifiedOhm=target, suggestedWidthMm=.125 if target else None,
                    topReference=None, bottomReference="BOTTOM", ansysVersion="2026.1")

    def preview(self, **kw):
        for _ in range(100):
            data = self.do("boardImpedance", **dict(self.fields, **kw))
            if not data.get("pending"):
                return data
            time.sleep(.005)
        self.fail("预览未返回")

    def test_auto_measure_then_target_at_10ghz_reuses_scan_and_cuts(self):
        old = self.wb.read()
        original = self.preview()["match"]
        self.assertEqual((original["actualOhm"], original["targetOhm"], original["frequencyGHz"]), (98, None, 10))
        self.assertNotIn("token", original)
        z = self.preview(targetOhm=90)["match"]
        self.assertNotIn("pPathIds", z)
        self.reader.assert_called_once()
        self.assertEqual(self.solver.call_args.args[1:], ("TOP", .1, .3, 90, 10))
        self.assertEqual(old, self.wb.read())
        t = self.do("boardTarget", **self.fields, impedanceToken=z["token"], traceWidthMm="")["task"]
        self.assertEqual((t["traceWidthMm"], t["route"]), ("0.125", "TOP"))
        self.assertNotIn("token", t["impedance"])
        self.assertEqual(Path(t["stackupFile"]["path"]).read_bytes(), XML.encode())
        job = self.start_cut()
        target = json.loads((job / "request.json").read_text())["target"]
        self.assertEqual(target["impedance"]["pPathIds"], [0])
        self.complete_cut(job)
        path = job / "result.json"
        report = json.loads(path.read_text())
        report["traceWidth"] = dict(layer="TOP", choice=z["choice"], pitchMm=.3, targetMm=.125,
                                    nets={t[k]: dict(paths=1, changed=1, originalMm=[.1]) for k in ("p", "n")})
        path.write_text(json.dumps(report))
        state = self.wb.state()
        self.assertEqual(state["dag"]["currentStep"], "model.stackup")
        report["traceWidth"]["pitchMm"] = .4
        with self.assertRaisesRegex(ValueError, "中心距"):
            workflow.boards.check_width(target, report)
        self.reject("stackupUpload", **upload(XML.replace(".035", ".036")), replaceExpected="source-stackup.xml")

    def test_layer_alias_binds_exact_source_route_and_selects_actual_conductor(self):
        index = dict(self.index, layers=["TOP", "L03_SIGNAL"])
        self.scan.update(layers=index["layers"], source=XML.replace("BOTTOM", "L03_SIGNAL"),
                         groups=[row(layer="L03_SIGNAL")])
        with patch.object(workflow.board_jobs, "load_index", return_value=index):
            data = self.preview(layer="l3", targetOhm=90)
            self.assertEqual(data["resolvedLayer"], "L03_SIGNAL")
            self.assertEqual(self.solver.call_args.args[1], "L03_SIGNAL")
            args = dict(self.fields, impedanceToken=data["match"]["token"])
            self.reject("boardTarget", **args, route="TOP")
            t = self.do("boardTarget", **args, route="L3")["task"]
            self.assertEqual(t["route"], "L03_SIGNAL")

    def test_stale_box_pair_board_or_file_and_width_override_rejected(self):
        token = self.preview(targetOhm=90)["match"]["token"]
        key = self.do("boardImpedanceStackup", **upload())["stackupKey"]
        for changes in (dict(bbox=[1, 1, 9, 9]), dict(p="RX_P", n="RX_N"), dict(stackupKey=key),
                        dict(traceWidthMm=".2"), dict(impedanceToken="stale")):
            self.reject("boardTarget", **dict(dict(self.fields, impedanceToken=token), **changes))
        self.do("boardOpen", boardId="rev2")
        self.reject("boardTarget", **self.fields, impedanceToken=token)
        self.reject("boardImpedance", **self.fields, stackupKey=key)

    def test_upload_mapped_layers_and_edit_then_cancel_auto(self):
        raw = XML.replace("TOP", "SIG")
        key = self.do("boardImpedanceStackup", **upload(raw))["stackupKey"]
        z = self.preview(targetOhm=90, stackupKey=key)["match"]
        self.assertEqual((z["layer"], z["xmlLayer"]), ("TOP", "SIG"))
        t = self.do("boardTarget", **self.fields, stackupKey=key, impedanceToken=z["token"])["task"]
        self.assertEqual(t["stackupFile"]["name"], "custom.xml")
        with patch.object(workflow.fast_model, "supervise") as run:
            workflow.fast_model.build(t, None, None)
            self.assertEqual(run.call_args.args[0]["route"], "SIG")
        self.reject("boardImpedance", **self.fields, taskId="wrong")
        z = self.preview(taskId=t["id"], targetOhm=92)["match"]
        updated = self.do("editTarget", **self.fields, impedanceToken=z["token"])["task"]
        self.assertEqual(updated["impedance"]["targetOhm"], 92)
        bbox = [2, 2, 8, 8]
        z = self.preview(taskId=t["id"], targetOhm=95, bbox=bbox)["match"]
        resized = self.do("boardBox", bbox=bbox, impedanceToken=z["token"])["task"]
        self.assertEqual(resized["impedance"]["targetOhm"], 95)
        self.reject("boardBox", bbox=bbox, impedanceToken="")
        manual = self.do("boardBox", bbox=bbox, impedanceToken="", traceWidthMm="")["task"]
        self.assertNotIn("impedance", manual)
        self.assertEqual(manual["traceWidthMm"], "")

    def test_invalid_inputs_and_layer_order_fail_before_reading(self):
        for fields in (dict(targetOhm=True), dict(targetOhm=0), dict(frequencyGHz=-1),
                       dict(frequencyGHz=float("inf")), dict(bbox=[])):
            self.reject("boardImpedance", **dict(self.fields, **fields))
        for raw in (XML.replace("TOP", "X").replace("BOTTOM", "TOP"), XML.replace("conductor", "dielectric")):
            self.reject("boardImpedanceStackup", **upload(raw))
        self.reader.assert_not_called()

    def test_choose_section_or_prefer_unique_cut_edge(self):
        self.scan["groups"].append(row(pitchMm=.5, gapMm=.4, pPathIds=[3], nPathIds=[4]))
        whole = self.preview(overview=True, bbox=self.index["bounds"])["match"]
        self.assertEqual(whole["pitchMm"], .3)
        self.assertNotIn("token", whole)
        self.reject("boardImpedance", **dict(self.fields, overview=True, bbox=self.index["bounds"], targetOhm=90))
        result = self.preview()
        self.reader.assert_called_once()
        self.assertEqual(self.sections.call_count, 2)
        self.assertIsNone(result["match"])
        choice = result["choices"][1]["choice"]
        self.assertEqual(self.preview(choice=choice)["match"]["pitchMm"], .5)
        self.scan["groups"][1]["reachesEdge"] = True
        self.assertEqual(self.preview(targetOhm=90)["match"]["choice"], choice)

    def test_bad_geometry_and_ambiguous_paths(self):
        for changes in (dict(widthMm=None), dict(sharedPaths=True),
                        dict(sharedPaths=True, reachesEdge=True, branched=True)):
            self.scan["groups"][:] = [row(**changes)]
            self.assertIsNone(self.preview(targetOhm=90)["match"])
        self.scan["groups"][:] = [row(sharedPaths=True, reachesEdge=True), row(pitchMm=.12, sharedPaths=True)]
        self.assertIsNone(self.preview(targetOhm=90)["match"])
        self.scan["groups"][1]["pitchMm"] = .17
        self.assertTrue(self.preview(targetOhm=90)["match"]["token"])

    def test_xml_can_replace_unavailable_source_and_solver_failure_does_not_change_task(self):
        self.scan.update(source="", detail="请选择 XML")
        self.assertIsNone(self.preview()["match"])
        key = self.do("boardImpedanceStackup", **upload())["stackupKey"]
        self.solver.side_effect = ValueError("引擎不可用")
        self.assertEqual(self.preview(stackupKey=key)["detail"], "引擎不可用")
        self.assertFalse(self.wb.read()["tasks"])
        manual = self.do("boardTarget", **self.fields, traceWidthMm=".16")["task"]
        self.assertEqual(manual["traceWidthMm"], "0.16")


class NativeScope(unittest.TestCase):
    trace_board = test_board_native.BoardNative.trace_board
    run_cut = test_board_native.BoardNative.run_cut

    def setUp(self):
        test_board_native.BoardNative.setUp(self)
        self.db, self.paths = self.trace_board()
        self.paths["n"].GetWidth.return_value = .0001
        self.paths["same"].GetWidth.return_value = .0003
        for i, net in enumerate(("p", "n")):
            points = []
            for x in (.002, .004):
                point = Mock()
                point.IsArc.return_value = False
                point.X.ToDouble.return_value = x
                point.Y.ToDouble.return_value = .002 + .0003 * i
                points.append(point)
            self.paths[net].GetCenterLine.return_value.Points = points
        self.paths["same"].GetCenterLine.return_value.Points = []
        self.paths["outside"].GetCenterLine.return_value.Points = []
        self.target.update(impedance=row(lengthMm=2, choice="abc", frequencyGHz=10, actualOhm=98,
                                         targetOhm=90, finalOhm=90, finalWidthMm=.125, stackupSha256="digest"))

    def test_only_selected_ids_written_and_centers_verified(self):
        arc = Mock()
        arc.IsArc.return_value = True
        arc.Y.ToDouble.return_value = float("nan")
        arc.GetArcHeight.return_value.ToDouble.return_value = .00001
        self.paths["p"].GetCenterLine.return_value.Points += [arc, self.paths["p"].GetCenterLine.return_value.Points[0]]
        result, _, _ = self.run_cut(self.db)
        self.assertEqual(arc.GetArcHeight.call_count, 2)
        self.assertEqual(result["traceWidth"]["pitchMm"], .3)
        self.paths["same"].SetWidth.assert_not_called()
        for key in ("p", "n"):
            self.paths[key].SetWidth.assert_called_once_with(.000125)

    def test_stale_pitch_rejected_before_first_write(self):
        self.target["impedance"]["pitchMm"] = .4
        with self.assertRaisesRegex(ValueError, "中心距"):
            self.run_cut(self.db)
        self.paths["p"].SetWidth.assert_not_called()

    def test_center_shift_after_save_rejected_before_cut(self):
        def shift():
            self.paths["p"].GetCenterLine.return_value.Points[0].Y.ToDouble.return_value = .003
            return True
        self.db.save.side_effect = shift
        with self.assertRaisesRegex(RuntimeError, "中心线"):
            self.run_cut(self.db)
        self.db.cutout.assert_not_called()
