"""只读临时生成的解析样例，不启动 AEDT 或接触工作台记录。"""
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
with patch.dict(sys.modules), patch.object(sys, "path", [str(HERE), str(HERE.parent), *sys.path]):
    from test_opt_curves import block, sample
    from round_curves import frequency, measure_tdr, tdr


PORTS = [1, 2, 3, 4]


class RoundCurvesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "数据.S4P"
        self.csv = self.path.with_suffix(".CSV")

    def test_forward_complex_transfer_nonadjacent_ports_and_full_sweep(self):
        # 输入 3/1，输出 4/2。反向块全零，不能用互易假设掩盖行列颠倒。
        matrix = {(3, 3): ".3 .4", (3, 1): "-.1 0", (1, 3): "0 -.2", (1, 1): ".2 0",
                  (4, 3): ".5 .4", (4, 1): ".1 -.2", (2, 3): ".2 .1", (2, 1): ".3 .3"}
        raw = ("\ufeff! 完整扫频\n# MHz S RI R 45\n" + block(0, {}) + block(67000, matrix)).encode()
        self.path.write_bytes(raw)
        rows = frequency(str(self.path), [3, 1, 4, 2], sha256(raw).hexdigest())
        self.assertEqual(rows[0], [0, None, None])
        self.assertEqual(rows[1][0], 67)
        self.assertAlmostEqual(rows[1][1], 20 * math.log10(abs(.3 + .3j)), places=12)
        self.assertAlmostEqual(rows[1][2], 20 * math.log10(abs(.25 + .4j)), places=12)
        self.assertEqual(frequency(self.path, [4, 2, 3, 1])[-1], [67, None, None])
        self.assertEqual(rows, json.loads(json.dumps(rows, allow_nan=False)))
        self.path.write_bytes(raw + b"! different source\n")
        with self.assertRaisesRegex(ValueError, "摘要"):
            frequency(self.path, [3, 1, 4, 2], expected_hash=sha256(raw).hexdigest())

    def test_phase_formats_and_no_decibel_floor(self):
        for form, value in (("MA", ".1"), ("DB", "-20")):
            row = {(i, j): f"{value} {180 if (i+j) % 2 else 0}"
                   for i in range(1, 5) for j in range(1, 5)}
            self.path.write_text(f"# Hz S {form} R 50\n" + block(5e8, row))
            f, reflection, transmission = frequency(self.path, PORTS)[0]
            self.assertEqual(f, .5)
            self.assertAlmostEqual(reflection, 20 * math.log10(.2))
            self.assertAlmostEqual(transmission, reflection)
        self.path.write_text("# GHz S RI R 50\n" + block(1, {(3, 1): "2e-100 0"}))
        self.assertEqual(frequency(self.path, PORTS), [[1, None, -2000]])

    def test_invalid_sweep_and_mapping(self):
        self.path.write_text(sample())
        for ports in ([1, 1, 3, 4], [1, 2], [True, 2, 3, 4], None):
            with self.subTest(ports=ports), self.assertRaisesRegex(ValueError, "端口"):
                frequency(self.path, ports)
        for text in ("# GHz S RI R 50\n", sample() + "90 0 0\n", sample([0, 1, 1]),
                     sample() + block(90, {(3, 1): "Inf 0"}), sample() + block(90, {(3, 1): "5e-324 0"}),
                     sample() + block(90, {(3, 1): "1e308 0", (3, 2): "-1e308 0"})):
            self.path.write_text(text)
            with self.assertRaises(ValueError):
                frequency(self.path, PORTS)

    def test_both_series_keep_peaks_troughs_and_nulls_when_compacted(self):
        n = 9001
        with self.path.open("w") as stream:
            stream.write("# MHz S RI R 50\n")
            for i in range(n):
                reflection = {1841: 1.2, 1842: .0002, 1843: 0}.get(i, .2)
                transmission = {1844: 1.9, 1845: .002, 1846: 0}.get(i, 1)
                stream.write(block(i, {(1, 1): f"{reflection} 0", (3, 1): f"{transmission} 0"}, multiline=False))
        points = frequency(self.path, PORTS)
        self.assertTrue(200 < len(points) <= 1000)
        keyed = {round(f * 1000): (a, b) for f, a, b in points}
        self.assertEqual(list(keyed), sorted(keyed))
        self.assertEqual(len(keyed), len(points))
        self.assertEqual((points[0][0], points[-1][0]), (0, 9))
        self.assertAlmostEqual(keyed[1841][0], 20 * math.log10(.6))
        self.assertAlmostEqual(keyed[1842][0], -80)
        self.assertIsNone(keyed[1843][0])
        self.assertAlmostEqual(keyed[1844][1], 20 * math.log10(.95))
        self.assertAlmostEqual(keyed[1845][1], -60)
        self.assertIsNone(keyed[1846][1])

    def test_compacted_marker_keeps_original_sample_or_its_two_immediate_neighbors(self):
        for hit in (26560, math.nextafter(26560, math.inf), None):
            with self.subTest(hit=hit):
                with self.path.open("w") as stream:
                    stream.write("# MHz S RI R 50\n")
                    for mhz in range(25005, 29006):
                        if mhz == 26560 and hit is None:
                            continue
                        # 目标附近为平坦段，标记点本身不会作为桶内峰谷被保留。
                        matrix = {(1, 1): ".2 0", (3, 1): "1 0"}
                        if hit is None and mhz in (26558, 26559):
                            del matrix[1, 1]
                        stream.write(block(hit if mhz == 26560 else mhz, matrix, multiline=False))
                points = frequency(self.path, PORTS)
                self.assertLessEqual(len(points), 1000)
                keyed = {f: (a, b) for f, a, b in points}
                self.assertEqual([p[0] for p in points], sorted(keyed))
                if hit is None:
                    self.assertNotIn(26.56, keyed)
                    self.assertIsNone(keyed[26.559][0])
                    self.assertAlmostEqual(keyed[26.561][0], -20)
                    self.assertAlmostEqual(keyed[26.559][1], 20 * math.log10(.5))
                else:
                    self.assertAlmostEqual(keyed[hit / 1000][0], -20)
                    self.assertAlmostEqual(keyed[hit / 1000][1], 20 * math.log10(.5))

    def test_diff1_native_time_units_quotes_and_variations(self):
        for unit, value in (("s", "3.5e-12"), ("ms", "3.5E-9"), ("us", "3.5e-6"), ("µs", ".0000035"),
                            ("ns", ".0035"), ("ps", "3.5"), ("fs", "3500")):
            for trace in ("TDRZ(Diff1) [ohm]", "Diff1_TDR [Ω]", "TDRZ(Diff1) [Ohms] - Setup1 : Sweep1",
                          "TDRZ(Diff1) [Ohm] - $via_r='5mil'"):
                with self.subTest(unit=unit, trace=trace):
                    self.csv.write_bytes(f'\ufeff"Time [{unit}]","{trace}"\r\n-{value},90.125\r\n'
                                         f'0,89\r\n{value},9.3e1\r\n'.encode())
                    self.assertEqual(tdr(self.csv), [[-3.5, 90.125], [0, 89], [3.5, 93]])
        self.csv.write_text('Time [ns],"TDRZ(Diff1) [Ω]"\n0,90\n0.01,87\n', encoding="utf-16")
        self.assertEqual(tdr(self.csv), [[0, 90], [10, 87]])

    def test_tdr_rejects_ambiguous_wrong_quantity_or_missing_units(self):
        for header in ("Time,TDRZ(Diff1) [ohm]", "Time [ps],TDRZ(Diff1)", "Time [ps],TDRZ(Diff1) [mOhm]",
                       "Time [ps],TDRZ(Diff1) [V]", "Time [Hz],TDRZ(Diff1) [ohm]", "Time [ps],Z(Diff1) [Ω]",
                       "Time [ps],TDRZ(Diff2) [ohm]", "Time [ps],TDRZ(Diff10) [ohm]", "Time [ps],Diff2_TDR [Ω]",
                       "Time [ps],dB(TDRZ(Diff1)) [ohm]", "Time [ps],TDRZ(Diff1) [ohm],TDRZ(Diff2) [ohm]",
                       "Time [ns],TDRZ(Diff1) [ohm] - impulse", "time_ps,impedance_ohm"):
            with self.subTest(header=header), self.assertRaises(ValueError):
                self.csv.write_bytes(f"{header}\n0,90\n1,91\n".encode())
                tdr(self.csv)

    def test_tdr_rejects_bad_rows_even_at_tail(self):
        for tail in ("", "0,90", "-1,90", ".5,NaN", "inf,90", "1e300,90", "1,1e-900", "1,1e999",
                     "2,9_0", "1,", '1,"91', "1,90,91"):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                self.csv.write_text(f"Time [s],Diff1_TDR [ohm]\n0,90\n{tail}")
                tdr(self.csv)

    def test_tdr_measurement_uses_original_samples_before_plot_compaction(self):
        n = 8000
        self.csv.write_text("Time [ps],Diff1_TDR [ohm]\n" +
                            "".join(f"{i},{94 if i % 4 == 0 else 86}\n" for i in range(n)))
        scores, points = measure_tdr(self.csv, [-0.0, n-1], 90)
        self.assertLessEqual(len(points), 1000)
        self.assertEqual(points, tdr(self.csv))
        self.assertEqual(scores["tdrWindow"], "0–7999 ps")
        self.assertAlmostEqual(scores["tdrOffset"], -2)
        self.assertAlmostEqual(scores["tdrRipple"], math.sqrt(12))

    def test_tdr_irregular_time_weighted_window_and_target(self):
        self.csv.write_text("Time [ns],Diff1_TDR [ohm]\n-1,10\n-.0015,88\n0,92\n.0045,96\n1,20\n")
        # 窗内三点按相邻时间分配权重 1:4:3，均值 93 Ω，偏移以目标 85 Ω 为准。
        result, points = measure_tdr(self.csv, [-1.5, 4.5], 85)
        self.assertEqual(len(points), 5)
        self.assertEqual(result["tdrWindow"], "-1.5–4.5 ps")
        self.assertAlmostEqual(result["tdrOffset"], 8)
        self.assertAlmostEqual(result["tdrRipple"], math.sqrt(7))
        self.csv.write_text("Time [s],Diff1_TDR [ohm]\n31e-12,88\n61e-12,92\n")
        scores, _ = measure_tdr(self.csv, [31, 61], 90)
        self.assertEqual(scores, dict(tdrWindow="31–61 ps", tdrOffset=0, tdrRipple=2))

    def test_measurement_requires_covered_window_and_at_least_two_raw_samples(self):
        source = "Time [ps],Diff1_TDR [ohm]\n0,90\n5,91\n10,89\n"
        self.csv.write_text(source)
        for window in (None, "0–10 ps", [0], [0, 10, 20], [0, True], [0, math.nan], [0, math.inf],
                       [10, 0], [0, 0], [-1, 10], [0, 11], [2, 4], [4, 6]):
            with self.subTest(window=window), self.assertRaisesRegex(ValueError, "时间窗"):
                measure_tdr(self.csv, window, 90)
        for target in (None, 0, False, -1, math.inf, math.nan):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "阻抗"):
                measure_tdr(self.csv, [0, 5], target)
        self.csv.write_text(source + "11,invalid\n")
        with self.assertRaises(ValueError):
            measure_tdr(self.csv, [0, 5], 90)

    def test_tdr_at_limit_and_peak_preservation(self):
        for n in (1000, 18001):
            with self.csv.open("w") as stream:
                stream.write("Time [ps],TDRZ(Diff1) [ohm]\n")
                for i in range(n):
                    value = {734: 69, 735: 121}.get(i, 90)
                    stream.write(f"{i},{value}\n")
            points = tdr(str(self.csv))
            self.assertTrue(200 < len(points) <= 1000)
            if n == 1000:
                self.assertEqual(len(points), n)
            self.assertEqual((points[0], points[-1]), ([0, 90], [n - 1, 90]))
            self.assertIn([734, 69], points)
            self.assertIn([735, 121], points)
            # 图上标记全曲线极值，评分仍只统计配置的时间窗。
            score, automatic = measure_tdr(self.csv, [0, 60], 90)
            self.assertEqual(automatic, points)
            self.assertEqual((score["tdrOffset"], score["tdrRipple"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
