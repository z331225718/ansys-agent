"""仅设置 IMPEDANCE_TEST_EXAMPLES 时，才对外部工具的两份示例调用本机阻抗引擎。"""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), *sys.path]):
    import impedance_match as match


XML = """<Stackup schemaVersion="1.0"><Layers LengthUnit="mil">
<Layer Name="Air" Type="dielectric" Thickness="0" Material="AIR"/>
<Layer Name="Ref1" Type="conductor" Thickness="1"/>
<Layer Name="D1" Type="dielectric" Thickness="4"/>
<Layer Name="S2" Type="conductor" Thickness="0.7"/>
<Layer Name="D2" Type="dielectric" Thickness="4"/>
<Layer Name="Ref3" Type="conductor" Thickness="1"/>
<Layer Name="Outline" Type="outline"/>
</Layers></Stackup>"""


def analysis(value):
    return dict(ZDiff=f"{value}ohm", ZComm="25ohm")


class MatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.requests = []
        self.answers = []
        self.inputs = dict(xml_text=XML, layer="s2", width_mm=.127, pitch_mm=.3048)
        for owner, key, args in [
            (match.engine, "ROOT_DIR", dict(new=self.root)),
            (match.engine, "find_wrapper_dll", dict(return_value=Path(__file__))),
            (match.engine, "find_bridge", dict(return_value=Path(__file__))),
            (subprocess, "run", dict(side_effect=self.respond)),
        ]:
            mock = patch.object(owner, key, **args)
            mock.start()
            self.addCleanup(mock.stop)

    def respond(self, argv, *, env, timeout, cwd, **kwargs):
        self.assertEqual(cwd, env["TMP"])
        self.assertEqual(cwd, env["TEMP"])
        self.assertEqual(Path(cwd).parent, self.root)
        self.assertTrue(0 < timeout <= 20)
        req = json.loads(Path(argv[2]).read_bytes())
        self.assertEqual(req["mFileContents"]["StackupData"], XML)
        self.requests.append((argv[1], req["mTLineImpedanceComputeParams"]))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        data = dict(ok=True, output=json.dumps(answer))
        Path(argv[3]).write_text(json.dumps(data), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    def test_analysis_only_and_stack_order(self):
        self.assertEqual(match.conductors(XML.encode("utf-8-sig")), ["Ref1", "S2", "Ref3"])
        self.answers = [analysis(92.25)]
        row = match.calculate(**self.inputs)
        self.assertEqual([key for key, _ in self.requests], ["compute"])
        self.assertEqual((row["layer"], row["topReference"], row["bottomReference"]), ("S2", "Ref1", "Ref3"))
        self.assertEqual((row["frequencyGHz"], row["zdiffOhm"], row["zcommOhm"]), (10, 92.25, 25))
        self.assertTrue(all(row[key] is None for key in ("targetOhm", "suggestedWidthMm", "verifiedOhm", "errorOhm")))
        self.assertNotIn("StackupData", json.dumps(row))
        self.assertNotIn(str(Path(__file__).parent.name), json.dumps(row))
        self.assertIsNone(row["ansysVersion"])
        self.assertFalse(any(self.root.iterdir()))

    def test_fixed_pitch_round_trip_and_explicit_references(self):
        self.answers = [analysis(94), {"Width": "132.2um"}, analysis(90.04)]
        row = match.calculate(**self.inputs, target_ohm=90, frequency_ghz=12.5,
                              top_reference="none", bottom_reference="ref3")
        self.assertEqual([method for method, _ in self.requests], ["compute", "synthesize", "compute"])
        for _, params in self.requests:
            self.assertTrue(params["mIsDiffPair"])
            self.assertEqual((params["mLayerAbove"], params["mLayerBelow"]), ("None", "Ref3"))
            self.assertEqual(params["mFreqs"], [12.5e9])
            self.assertAlmostEqual(params["mThickness"], 0.7 * 25.4e-6)
            self.assertAlmostEqual(params["mPitch"], .3048e-3)
        self.assertAlmostEqual(self.requests[0][1]["mTraceWidth"], .127e-3)
        synth = self.requests[1][1]
        self.assertTrue(synth["mSynthesizeWidth"])
        self.assertFalse(synth["mRequestZComm"])
        self.assertEqual(synth["mRequiredZVal"], 90)
        self.assertAlmostEqual(self.requests[2][1]["mTraceWidth"], .1322e-3)
        self.assertAlmostEqual(row["suggestedWidthMm"], .1322)
        self.assertAlmostEqual(row["errorOhm"], .04)
        self.assertEqual(row["verifiedOhm"], 90.04)
        self.assertIsNone(row["topReference"])
        self.assertFalse(any(self.root.iterdir()))

    def test_target_already_met_skips_synthesis(self):
        for z in (89.9, 90, 90.1):
            self.answers = [analysis(z)]
            row = match.calculate(**self.inputs, target_ohm=90)
            self.assertEqual((row["suggestedWidthMm"], row["verifiedOhm"]), (.127, z))
        self.assertEqual([key for key, _ in self.requests], ["compute"] * 3)

    def test_bad_input_does_not_reach_the_bridge(self):
        for change in (dict(layer="missing"), dict(layer="Air"), dict(target_ohm=0),
                       dict(top_reference="Ref3"), dict(bottom_reference="S2"),
                       dict(top_reference="none", bottom_reference="none"), dict(frequency_ghz=1e308),
                       dict(pitch_mm=.127), dict(width_mm=-1), dict(width_mm=math.nan),
                       dict(pitch_mm=True), dict(timeout_s=0), dict(target_ohm=math.inf),
                       dict(xml_text="<!DOCTYPE bogus>" + XML), dict(xml_text=XML.replace("Ref3", "s2")),
                       dict(xml_text=XML.replace("0.7", "NaN")), dict(xml_text=XML.replace("0.7", "0"))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                match.calculate(**{**self.inputs, **change})
        self.assertEqual(self.requests, [])

    def test_bad_synthesis_or_failed_recheck_never_returns_a_width(self):
        for answers, reason in (([analysis(98), {"Width": "-1"}], "反算"),
                                ([analysis(98), {"Width": "0.305mm"}], "中心距"),
                                ([analysis(98), {"Width": "0.14mm"}, analysis(90.101)], "复算"),
                                ([analysis(98), {"Width": "0.14mm"}, analysis(89.899)], "复算")):
            self.answers = answers
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                match.calculate(**self.inputs, target_ohm=90)
            self.assertFalse(any(self.root.iterdir()))

    def test_timeout_crash_and_missing_engine_hide_private_data(self):
        secret = "private-workspace"
        for answer, reason in ((subprocess.TimeoutExpired(secret, 1), "超时"),
                               (OSError(secret), "原线宽分析失败"), ({"Feedback": [secret]}, "原线宽分析失败")):
            self.answers = [answer]
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason) as error:
                match.calculate(**self.inputs)
            self.assertNotIn(secret, str(error.exception))
            self.assertFalse(any(self.root.iterdir()))
        match.engine.find_bridge.side_effect = match.engine.EngineUnavailableError(secret)
        with self.assertRaisesRegex(ValueError, "安装") as error:
            match.calculate(**self.inputs)
        self.assertNotIn(secret, str(error.exception))


@unittest.skipUnless(os.environ.get("IMPEDANCE_TEST_EXAMPLES"), "仅使用指定目录下的原生阻抗示例")
class NativeExamples(unittest.TestCase):
    def test_reference_examples_at_10ghz(self):
        directory = Path(os.environ["IMPEDANCE_TEST_EXAMPLES"])
        for file, name, above, below in (("example1.xml", "ART03", "GND02", "GND04"),
                                          ("example2.xml", "TOP", None, "L2_GND")):
            with self.subTest(file=file):
                xml = (directory / file).read_bytes()
                initial = match.calculate(xml, name, .127, .3048, None, 10)
                result = match.calculate(xml, name, .127, .3048, 90, 10)
                self.assertEqual((result["topReference"], result["bottomReference"]), (above, below))
                self.assertAlmostEqual(initial["zdiffOhm"], result["zdiffOhm"])
                self.assertGreater(abs(initial["zdiffOhm"] - 90), .1)
                self.assertNotEqual(result["suggestedWidthMm"], .127)
                check = match.calculate(xml, name, result["suggestedWidthMm"], .3048, None, 10)
                self.assertAlmostEqual(check["zdiffOhm"], result["verifiedOhm"])
                self.assertLessEqual(abs(check["zdiffOhm"] - 90), .1)


if __name__ == "__main__":
    unittest.main()
