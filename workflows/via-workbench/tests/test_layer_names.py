"""离线验证层名匹配、歧义处理和单次读取层表。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    from layer_names import candidates, resolve


class LayerNameTests(unittest.TestCase):
    def test_exact_and_case_insensitive_full_names_take_priority(self):
        names = ["L03_SIG", "l3", "L3GND", "L3"]
        self.assertEqual(candidates("L3", names), ["L3"])
        self.assertEqual(resolve("  l3  ", names), "l3")
        self.assertEqual(resolve("L3", names[:-1]), "l3")
        self.assertEqual(resolve("Top", ["TOP", "BOTTOM"]), "TOP")
        self.assertEqual(candidates("L3_sig", ["L03_SIG", "L3_SIG"]), ["L3_SIG"])

    def test_plain_number_variants_keep_original_order_and_spelling(self):
        expected = ["SIG_L3", "L03_SIG", "L3GND", "Layer03", "L-03", "board.L0003-Plane"]
        names = ["L30", "L13", *expected, "L030", "L3_L4", "SIGNAL3"]
        self.assertEqual(candidates("L3", names), expected)
        for name in expected:
            with self.subTest(name=name):
                self.assertEqual(resolve("l003", [name]), name)
        self.assertEqual(resolve("layer03", ["L3GND"]), "L3GND")
        self.assertEqual(resolve("L-03", ["L3"]), "L3")

    def test_explicit_prefix_or_suffix_is_preserved(self):
        names = ["L03_SIG", "L3GND", "SIG_L03", "L-03_GND", "L3"]
        self.assertEqual(resolve("l3_sig", names), "L03_SIG")
        self.assertEqual(resolve("LAYER003GND", names), "L3GND")
        self.assertEqual(resolve("sig_l3", names), "SIG_L03")
        self.assertEqual(resolve("L003_GND", names), "L-03_GND")
        for value in ("L3_SGI", "SIG_L3_GND", "L3_PWR", "L3-GND", "OTHER_L3"):
            with self.subTest(value=value):
                self.assertEqual(candidates(value, names), [])
                self.assertEqual(resolve(value, names, required=False), value)

    def test_ambiguity_reports_only_matching_options_even_for_optional_fields(self):
        for required in (True, False):
            with self.subTest(required=required), self.assertRaises(ValueError) as error:
                resolve("L3", iter(["L03_SIG", "L30", "SIG_L3"]), label="出线层", required=required)
            self.assertIn("出线层", str(error.exception))
            self.assertIn("L03_SIG、SIG_L3", str(error.exception))
            self.assertNotIn("L30", str(error.exception))
        self.assertEqual(candidates("Top", ["top", "TOP"]), ["top", "TOP"])
        with self.assertRaises(ValueError):
            resolve("Top", ["top", "TOP"], required=False)

    def test_missing_number_and_optional_reference_net(self):
        for value in ("L3", "3", "", None):
            with self.subTest(value=value):
                self.assertEqual(candidates(value, ["L30", "L13", "SIGNAL3", "L3_L4"]), [])
                with self.assertRaisesRegex(ValueError, "背钻层"):
                    resolve(value, ["L30", "L13"], label="背钻层")
        self.assertEqual(resolve(" GND ", ["L03_GND"], required=False), " GND ")
        self.assertEqual(resolve("REF_L3_L4", ["REF_L3_L4"]), "REF_L3_L4")

    def test_layer_source_is_iterated_once(self):
        class Once:
            consumed = False

            def __iter__(self):
                if self.consumed:
                    raise AssertionError("不应重复读取原生层表")
                self.consumed = True
                return iter(["L30", "L03_SIG"])

        self.assertEqual(resolve("l3", Once()), "L03_SIG")
        self.assertEqual(candidates("L3", Once()), ["L03_SIG"])


if __name__ == "__main__":
    unittest.main()
