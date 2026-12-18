"""离线合成四端口结果，所有样本均写入临时目录。"""
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


here = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(here), *sys.path]):
    import opt_curves as curves


FREQ = (0, 14, 28, 34, 40)
PORTS = [1, 2, 3, 4]


def block(freq, entries, *, multiline=True):
    """entries 的键为从 1 开始的 (行, 列)，值为 Touchstone 数对。"""
    rows = [" ".join(entries.get((i, j), "0 0") for j in range(1, 5)) for i in range(1, 5)]
    return str(freq) + " " + (" ! 行尾注释\n  " if multiline else " ").join(rows) + "\n"


def sample(freqs=FREQ, *, unit="GHz", form="RI", levels=None, multiline=True):
    levels = levels or [0.1] * len(freqs)
    return f"# {unit} S {form} R 50\n" + "".join(
        block(f, {(i, i): f"{x} 0" for i in range(1, 5)}, multiline=multiline)
        for f, x in zip(freqs, levels))


class CurveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "双端.S4P"
        self.values = {
            "起始频率": 0, "分界频率": 28, "截止频率": 40,
            "主频段门限": -20, "高频段门限": -20, "主频段比较符": "<", "高频段比较符": "≤",
            "扫频上限": 67,
        }

    def score(self, text, ports=PORTS, **changes):
        self.path.write_bytes(text.encode("utf-8"))
        return curves.evaluate(self.path, dict(self.values, **changes), ports=ports)

    def test_db_multiline_phase_shared_boundary_and_hash(self):
        text = "\ufeff! 一组仿真结果\r\n# GHz S dB R 50.000 ! 注释\r\n"
        for f in (*FREQ, 67):
            # 对角项和反相的互耦项幅值相等，差模幅值为单项的两倍。
            level = {28: -30, 67: -2}.get(f, -40)
            text += block(f, {(i, j): f"{level} {0 if i == j else 180}"
                              for i in range(1, 5) for j in range(1, 5)})
        got = self.score(text)
        self.assertEqual(got["samples"], 5)
        self.assertEqual(got["maxGapGHz"], 14)
        self.assertEqual(got["curveHash"], sha256(text.encode()).hexdigest())
        self.assertEqual(got["ports"], PORTS)
        self.assertEqual(got["referenceOhm"], 50)
        self.assertEqual(got["metric"], "max(SDD11,SDD22)")
        for k in ("main", "high"):
            self.assertEqual(got[k + "Freq"], 28)
            self.assertAlmostEqual(got[k], -30 + 20 * math.log10(2))
            self.assertTrue(got[k + "OK"])
        self.assertEqual(got, json.loads(json.dumps(got, allow_nan=False)))
        for k in ("flatter", "verified", "dip", "bandBetter", "tdrOffset"):
            self.assertNotIn(k, got)

    def test_nonadjacent_ports_and_asymmetric_complex_entries(self):
        text = "# GHz S RI R 45\n"
        for f in FREQ:
            entries = {(1, 1): ".1 0", (3, 3): ".1 0", (2, 2): "0 .1", (4, 4): "0 .1"}
            if f == 14:
                entries.update({(1, 3): "0 -.3", (3, 1): "0 -.1"})
            if f == 40:
                entries.update({(4, 2): "0 -.2", (2, 4): "0 -.4"})
            text += block(f, entries)
        got = self.score(text, ports=[1, 3, 4, 2])
        self.assertEqual((got["mainFreq"], got["highFreq"]), (14, 40))
        self.assertAlmostEqual(got["main"], 20 * math.log10(abs(.1 + .2j)))
        self.assertAlmostEqual(got["high"], 20 * math.log10(.4))
        self.assertEqual(got["referenceOhm"], 45)
        self.assertAlmostEqual(self.score(text)["worst"], 20 * math.log10(abs(.05 + .05j)))

    def test_units_single_line_equal_threshold_and_unrounded_limit(self):
        for unit, factor in (("Hz", 10**9), ("kHz", 10**6), ("MHz", 1000), ("GHz", 1)):
            with self.subTest(unit=unit):
                freqs = [x * factor for x in FREQ]
                got = self.score(sample(freqs, unit=unit, form="MA", multiline=False))
                self.assertEqual((got["mainFreq"], got["highFreq"]), (0, 28))
                self.assertFalse(got["mainOK"])
                self.assertTrue(got["highOK"])
        got = self.score(sample(levels=[.099999999, 0, .09, .100000001, .09]))
        self.assertTrue(got["mainOK"])
        self.assertFalse(got["highOK"])

    def test_custom_limits_and_edges(self):
        got = self.score(sample([0, 3, 4, 5, 6, 7, 8], levels=[1, .2, .1, .1, .2, .3, 1]),
                         起始频率=3, 分界频率=5, 截止频率=7, 主频段门限=-12, 高频段门限=-11)
        self.assertEqual((got["samples"], got["mainFreq"], got["highFreq"]), (5, 3, 7))
        self.assertTrue(got["mainOK"])
        self.assertFalse(got["highOK"])

    def test_reject_incomplete_grid_and_zero_band(self):
        for i in range(len(FREQ)):
            with self.subTest(missing=FREQ[i]), self.assertRaisesRegex(ValueError, "边界|采样"):
                self.score(sample(FREQ[:i] + FREQ[i+1:]))
        for frequencies in ((0, 14, 28, 34, 34, 40), (0, 14, 28, 40, 34), (-1, *FREQ)):
            with self.assertRaisesRegex(ValueError, "频率"):
                self.score(sample(frequencies))
        with self.assertRaisesRegex(ValueError, "差分反射为零"):
            self.score(sample(levels=[0, 0, 0, .3, .3]))
        with self.assertRaisesRegex(ValueError, "下溢"):
            self.score(sample([1e-320, 14e9, 28e9, 34e9, 40e9], unit="Hz"))

    def test_reject_configuration_and_mapping_errors(self):
        for ports in (None, [], [1, 2, 3], [0, 1, 2, 3], [4, 4, 1, 2], [True, 2, 3, 4], [1., 2, 3, 4]):
            with self.subTest(ports=ports), self.assertRaisesRegex(ValueError, "端口"):
                self.score(sample(), ports)
        for changes in (dict(metric="S11"), dict(指标="SDD21"), dict(起始频率=-1),
                        dict(分界频率=40), dict(截止频率=math.inf), dict(主频段比较符=">"),
                        dict(主频段门限=math.nan), dict(高频段门限=0), dict(分界频率=True)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.score(sample(), **changes)
        self.path = self.path.with_suffix(".s2p")
        with self.assertRaisesRegex(ValueError, "s4p"):
            self.score(sample())

    def test_reject_bad_header_data_and_truncated_tail(self):
        raw = sample()
        for bad in ("", raw.partition("\n")[2], raw + raw, raw + "50 0 0\n",
                    raw.replace("GHz", "THz"), raw.replace("GHz", "MHz"), raw.replace(" S ", " Y "),
                    raw.replace(" RI ", " X "), raw.replace("R 50", "R 0"), raw.replace("R 50", "R nan"),
                    raw.replace("0.1 0", "0.1", 1), sample(form="MA", levels=[-1]*5),
                    raw + block(67, {(4, 1): "nan 0"}), raw.replace("0.1 0", "1e9999 0"),
                    sample(form="DB", levels=[9000]*5), raw.replace("0.1 0", "1e-999 0")):
            with self.subTest(prefix=bad[:25]), self.assertRaises(ValueError):
                self.score(bad)

    def test_compare_rejects_duplicates_and_condition_changes(self):
        old = self.score(sample())
        raw = sample(levels=[.09]*5)
        for other in (old, self.score("! 注释变化\n" + sample(multiline=False)),
                      self.score(raw, [1, 3, 2, 4]), self.score(raw, 主频段门限=-17),
                      self.score(raw.replace("R 50", "R 45")), self.score(raw.replace("14 ", "12 "))):
            with self.assertRaises(ValueError):
                curves.compare(old, other)

    def test_compare_preserves_primary_priority_and_requires_full_band_review(self):
        def outcome(main, high, floor=.01):
            return self.score(sample(levels=[floor, main, floor, high, floor]))

        a, b, c = outcome(.1, .08), outcome(.09, .2), outcome(.08, .09)
        self.assertTrue(curves.compare(a, b)["better"])
        self.assertFalse(curves.compare(c, b)["better"])
        self.assertEqual(curves.compare(c, outcome(.07, .08)),
                         dict(better=True, tied=False, needsBandReview=True))
        self.assertEqual(curves.compare(c, outcome(.07, .09)),
                         dict(better=False, tied=True, needsBandReview=True))
        self.assertEqual(curves.compare(b, outcome(.09, .2, .02)),
                         dict(better=False, tied=True, needsBandReview=False))


if __name__ == "__main__":
    unittest.main()
