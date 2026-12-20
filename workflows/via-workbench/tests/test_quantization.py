"""工程步进量化模块及 v2.1.18 适配（quantize / radius_limit / check_config / configs / sync）的离线单元测试。"""

from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET


WORKBENCH_DIR = Path(__file__).resolve().parents[1]
SKILL_DIR = (
    WORKBENCH_DIR.parents[1]
    / ".agents"
    / "skills"
    / "hfss-via-optimization"
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


quantize = _load_module("hfss_via_quantize", SKILL_DIR / "quantize.py")
radius_limit = _load_module("hfss_via_radius_limit", SKILL_DIR / "radius_limit.py")
check_config = _load_module("hfss_via_check_config", SKILL_DIR / "check_config.py")
via_configs = _load_module("hfss_via_configs", WORKBENCH_DIR / "configs.py")

with patch.dict(sys.modules), patch.object(sys, "path", [str(WORKBENCH_DIR), *sys.path]):
    for _mod in ("sync", "scoring", "dag", "agent_run"):
        sys.modules.pop(_mod, None)
    import sync as via_sync


class UnitAndParsingTests(unittest.TestCase):
    def test_extreme_exponents_rejected_before_expansion(self):
        for value in ("1e1000000", "1e-1000000", "-1e1000000"):
            for func, args, kwargs in (
                (quantize.convert_length, (value, "mm", "mil"), {}),
                (quantize.convert_length, (value, "mil", "mm"), {}),
                (quantize.quantize_value, (value,), {}),
                (quantize.quantize_value, (10,), {"step": value}),
                (quantize.is_on_grid, (value,), {}),
                (quantize.is_on_grid, (10,), {"step": value}),
                (quantize.is_step_multiple, (value,), {}),
                (quantize.format_decimal, (value,), {}),
                (quantize.to_exact_float, (value,), {}),
            ):
                with self.subTest(value=value, func=func.__name__, kwargs=kwargs):
                    with self.assertRaises(ValueError) as error:
                        func(*args, **kwargs)
                    self.assertLess(len(str(error.exception)), 200)

    def test_normalize_unit_and_step_for_unit(self):
        self.assertEqual(quantize.normalize_unit("mil"), "mil")
        self.assertEqual(quantize.normalize_unit("  MILS "), "mil")
        self.assertEqual(quantize.normalize_unit("MM"), "mm")
        self.assertEqual(quantize.step_for_unit("mil"), Decimal("0.5"))
        self.assertEqual(quantize.step_for_unit("mm"), Decimal("0.01"))
        self.assertEqual(quantize.STEP_BY_UNIT["mil"], Decimal("0.5"))
        self.assertEqual(quantize.STEP_BY_UNIT["mm"], Decimal("0.01"))

    def test_to_decimal_valid_and_zero_normalization(self):
        self.assertEqual(quantize.to_decimal(Decimal("9.50")), Decimal("9.50"))
        self.assertEqual(quantize.to_decimal(12), Decimal("12"))
        self.assertEqual(quantize.to_decimal("  0.25  "), Decimal("0.25"))
        neg_zero = quantize.to_decimal(-0.0)
        self.assertEqual(neg_zero, Decimal("0"))
        self.assertFalse(neg_zero.is_signed())

    def test_reject_invalid_inputs(self):
        for bad_value in (
            True, False, None, math.nan, math.inf, -math.inf,
            Decimal("NaN"), Decimal("Infinity"), "", "abc",
        ):
            with self.subTest(bad_value=bad_value):
                with self.assertRaises(ValueError):
                    quantize.to_decimal(bad_value)

        for bad_unit in ("um", "inch", "", "   ", None, 123):
            with self.subTest(bad_unit=bad_unit):
                with self.assertRaises(ValueError):
                    quantize.normalize_unit(bad_unit)

        with self.assertRaises(ValueError):
            quantize.quantize_value(10, "mil", mode="bankers")

        for bad_step in (0, -0.5, Decimal("0"), math.nan):
            with self.subTest(bad_step=bad_step):
                with self.assertRaises(ValueError):
                    quantize.quantize_value(10, "mil", step=bad_step)


class RoundingModeTests(unittest.TestCase):
    def test_long_mil_tail_never_crosses_original_bounds(self):
        for digits in (32, 100, 5000):
            with self.subTest(digits=digits):
                x = "11." + "9" * digits
                self.assertEqual(quantize.quantize_value(x, "mil", mode="floor").quantized, Decimal("11.5"))
                self.assertEqual(quantize.quantize_value(x, "mil", mode="ceil").quantized, Decimal("12"))
                self.assertEqual(quantize.quantize_in_bounds(x, "mil", high=x).quantized, Decimal("11.5"))
                self.assertEqual(quantize.quantize_in_bounds("-" + x, "mil", low="-" + x).quantized,
                                 Decimal("-11.5"))
                self.assertEqual(quantize.quantize_bounds("-" + x, x), (Decimal("-11.5"), Decimal("11.5")))
                self.assertFalse(quantize.is_on_grid(x, "mil"))
                self.assertFalse(quantize.is_step_multiple(x, "mil"))
                with self.assertRaisesRegex(ValueError, "高于安全上限"):
                    quantize.quantize_in_bounds(x, "mil", high=x, clamp=False)

    def test_long_mm_tails_align_inward(self):
        for digits in (32, 100):
            with self.subTest(digits=digits):
                high = "0.24" + "9" * digits
                low = "0.25" + "0" * (digits - 1) + "1"
                self.assertEqual(quantize.quantize_in_bounds(high, "mm", high=high).quantized, Decimal("0.24"))
                self.assertEqual(quantize.quantize_in_bounds(low, "mm", low=low).quantized, Decimal("0.26"))
                self.assertEqual(quantize.quantize_bounds(high, low, "mm"), (Decimal("0.25"), Decimal("0.25")))
                self.assertEqual(quantize.quantize_bounds("-" + low, "-" + high, "mm"),
                                 (Decimal("-0.25"), Decimal("-0.25")))
                self.assertFalse(quantize.is_on_grid(low, "mm"))
                self.assertFalse(quantize.is_step_multiple(high, "mm"))

    def test_exact_grid_math_under_low_decimal_precision(self):
        with localcontext() as ctx:
            ctx.prec = 2
            ctx.traps[Inexact] = True
            for raw, expected in (
                ("-1.25", "-1.5"), ("1.25", "1.5"), ("-1.24" + "9" * 100, "-1"),
                ("1.24" + "9" * 100, "1"), ("-1.25" + "0" * 100 + "1", "-1.5"),
                ("1E+80", "1E+80"), ("-0.1", "0"),
            ):
                with self.subTest(raw=raw):
                    self.assertEqual(quantize.quantize_value(raw).quantized, Decimal(expected))
            self.assertTrue(quantize.is_step_multiple("1E+80"))
            self.assertTrue(quantize.is_on_grid("1E+80", step="2.5E+3"))
            self.assertEqual(quantize.quantize_value("-1250", step="2.5E+3").quantized, Decimal("-2500"))
            step = "0.123456789012345678901234567890123456789"
            self.assertEqual(quantize.quantize_value("0.25", step=step).quantized,
                             Decimal("0.246913578024691357802469135780246913578"))

    def test_half_up_mil_and_mm(self):
        cases = [
            (9.25, "mil", Decimal("9.5"), True),
            (9.24, "mil", Decimal("9.0"), True),
            (9.75, "mil", Decimal("10.0"), True),
            (10.0, "mil", Decimal("10.0"), False),
            (0.125, "mm", Decimal("0.13"), True),
            (0.124, "mm", Decimal("0.12"), True),
            (0.1 + 0.2, "mm", Decimal("0.30"), True),
            ("0.30", "mm", Decimal("0.30"), False),
        ]
        for raw, unit, expected, changed in cases:
            with self.subTest(raw=raw, unit=unit):
                res = quantize.quantize_value(raw, unit, mode="half_up")
                self.assertEqual(res.quantized, expected)
                self.assertEqual(res.unit, unit)
                self.assertEqual(res.mode, "half_up")
                self.assertEqual(res.changed, changed)

    def test_floor_and_ceil_inward_alignment(self):
        self.assertEqual(quantize.quantize_value(14.87, "mil", mode="floor").quantized, Decimal("14.5"))
        self.assertEqual(quantize.quantize_value(0.359, "mm", mode="floor").quantized, Decimal("0.35"))
        self.assertEqual(quantize.quantize_value(7.875, "mil", mode="ceil").quantized, Decimal("8.0"))
        self.assertEqual(quantize.quantize_value(0.121, "mm", mode="ceil").quantized, Decimal("0.13"))

    def test_quantize_bounds_and_in_bounds(self):
        self.assertEqual(
            quantize.quantize_bounds(7.875, 14.87, "mil"),
            (Decimal("8.0"), Decimal("14.5")),
        )
        self.assertEqual(
            quantize.quantize_bounds(10.1, 10.4, "mil"),
            (Decimal("10.5"), Decimal("10.0")),
        )
        with self.assertRaises(ValueError):
            quantize.quantize_bounds(12.0, 10.0, "mil")
        with self.assertRaises(ValueError):
            quantize.quantize_in_bounds(10.2, "mil", low=10.1, high=10.4)

        clamped = quantize.quantize_in_bounds(14.9, "mil", low=7.875, high=14.87, clamp=True)
        self.assertEqual(clamped.quantized, Decimal("14.5"))
        self.assertTrue(clamped.changed)
        with self.assertRaises(ValueError):
            quantize.quantize_in_bounds(14.9, "mil", low=7.875, high=14.87, clamp=False)

    def test_grid_step_and_formatting(self):
        self.assertTrue(quantize.is_on_grid(10.5, "mil"))
        self.assertFalse(quantize.is_on_grid(10.25, "mil"))
        self.assertTrue(quantize.is_on_grid("0.30", "mm"))
        self.assertFalse(quantize.is_on_grid(0.1 + 0.2, "mm"))
        self.assertTrue(quantize.is_step_multiple(1.0, "mil"))
        self.assertFalse(quantize.is_step_multiple(0.3, "mil"))
        self.assertFalse(quantize.is_step_multiple(0, "mil"))
        self.assertEqual(quantize.format_decimal(Decimal("10.000")), "10")
        self.assertEqual(quantize.format_decimal(quantize.quantize_value(0.1 + 0.2, "mm").quantized), "0.3")
        self.assertEqual(quantize.format_quantity(Decimal("9.50"), "MILS"), "9.5mil")
        self.assertEqual(quantize.format_quantity(Decimal("0.250"), "MM"), "0.25mm")


class GeometrySignatureTests(unittest.TestCase):
    def test_single_layer_collision_and_normalization(self):
        a = dict(kind="antiPad", layer=" L2 ", afterMil=10.4, bridge=False)
        b = dict(kind="antipad", layer="l2", afterMil=10.6, bridge=False)
        c = dict(kind="antiPad", layer="L2", afterMil=10.5, bridge=True)
        # 10.5 mil * 0.0254 = 0.2667 mm
        self.assertEqual(quantize.geometry_signature(a), "antiPad:l2=0.2667mm:b0")
        self.assertEqual(quantize.geometry_signature(a), quantize.geometry_signature(b))
        self.assertNotEqual(quantize.geometry_signature(a), quantize.geometry_signature(c))
        # 14 mil * 0.0254 = 0.3556 mm
        self.assertEqual(
            quantize.geometry_signature(dict(kind="nfp", layer="L4", afterMil=14.1)),
            "nfp:l4=0.3556mm:b0",
        )

    def test_unit_conversion_and_mm_vs_mil_signature_distinct(self):
        self.assertEqual(quantize.MM_PER_MIL, Decimal("0.0254"))
        self.assertEqual(quantize.convert_length(10, "mil", "mm"), Decimal("0.254"))
        self.assertEqual(quantize.convert_length("0.254", "mm", "mil"), Decimal("10"))
        self.assertEqual(quantize.convert_length(4, "mil", "mm"), Decimal("0.1016"))
        sig_mil = quantize.geometry_signature(dict(kind="antiPad", layer="L2", afterMil=0.5, unit="mil"))
        sig_mm = quantize.geometry_signature(dict(kind="antiPad", layer="L2", afterMil=0.5, unit="mm"))
        self.assertEqual(sig_mil, "antiPad:l2=0.0127mm:b0")
        self.assertEqual(sig_mm, "antiPad:l2=0.5mm:b0")
        self.assertNotEqual(sig_mil, sig_mm)

    def test_lengths_equal_high_precision_same_and_cross_unit(self):
        self.assertTrue(quantize.lengths_equal(Decimal("12"), "mil", Decimal("12.0"), "mil"))
        self.assertTrue(quantize.lengths_equal("12", "mil", "0.3048", "mm"))
        self.assertTrue(quantize.lengths_equal("0.3048", "mm", 12, "mil"))
        self.assertFalse(quantize.lengths_equal("11.9999999999999999", "mil", 12, "mil"))
        almost_12 = "11." + "9" * 32
        self.assertFalse(quantize.lengths_equal(almost_12, "mil", 12, "mil"))
        self.assertFalse(quantize.lengths_equal(almost_12, "mil", "0.3048", "mm"))
        self.assertFalse(quantize.lengths_equal("0.3048", "mm", almost_12, "mil"))
        # convert_length mil->mm 必须无损保留 32 个 9，不得被默认 28 位上下文舍入为 0.3048
        converted = quantize.convert_length(almost_12, "mil", "mm")
        self.assertNotEqual(converted, Decimal("0.3048"))
        self.assertLess(converted, Decimal("0.3048"))

    def test_lengths_equal_extreme_exponents(self):
        equal = quantize.lengths_equal
        self.assertFalse(equal("1e1000000", "mm", 10, "mil"))
        self.assertTrue(equal("1e1000000", "mm", "1e1000000", "mm"))
        with localcontext() as ctx:
            ctx.prec = 2
            ctx.traps[Inexact] = True
            for exp in (1000000, -1000000):
                mil, mm = f"1e{exp}", f"2540e{exp - 5}"
                self.assertTrue(equal(mil, "mil", mm, "mm"))
                self.assertTrue(equal("-" + mm, "mm", "-" + mil, "mil"))
                self.assertFalse(equal(mil, "mil", "-" + mm, "mm"))
                self.assertFalse(equal(mil, "mil", f"2541e{exp - 5}", "mm"))
                self.assertFalse(equal(mil, "mil", 0, "mm"))
            self.assertTrue(equal("-0e1000000", "mm", 0, "mil"))

    def test_to_exact_float_rejects_ieee754_overflow_and_drift(self):
        self.assertEqual(quantize.to_exact_float(Decimal("10.50")), 10.5)
        self.assertEqual(quantize.to_exact_float(0), 0.0)
        with self.assertRaisesRegex(ValueError, "IEEE-754"):
            quantize.to_exact_float(9007199254740995)
        with self.assertRaisesRegex(ValueError, "IEEE-754"):
            quantize.to_exact_float(Decimal("9007199254740996"))
        with self.assertRaisesRegex(ValueError, "IEEE-754"):
            quantize.to_exact_float(Decimal("10.1234567890123456789"))

    def test_per_layer_list_and_dict_order_independence(self):
        list_ab = dict(
            kind="antiPad",
            perLayer=[
                dict(kind="antiPad", layer="L3", afterMil=11.1, bridge=True),
                dict(kind="antiPad", layer=" L2 ", afterMil=10.4, bridge=False),
            ],
        )
        list_ba = dict(
            kind="antiPad",
            perLayer=[
                dict(layer="l2", afterMil=10.6, bridge=False),
                dict(layer="l3", afterMil=10.9, bridge=True),
            ],
        )
        dict_form = dict(
            kind="antiPad",
            perLayer={
                "L3": dict(afterMil=11.0, bridge=True),
                "l2": dict(afterMil=10.5, bridge=False),
            },
        )
        sig = quantize.geometry_signature(list_ab)
        # 10.5 mil = 0.2667 mm, 11 mil = 0.2794 mm
        self.assertEqual(sig, "antiPad[l2=0.2667mm:b0,l3=0.2794mm:b1]")
        self.assertEqual(sig, quantize.geometry_signature(list_ba))
        self.assertEqual(sig, quantize.geometry_signature(dict_form))

    def test_per_layer_inherits_top_unit_and_rejects_conflict(self):
        mm_joint = dict(
            kind="antiPad",
            unit="mm",
            perLayer=[
                dict(layer="L2", afterMil=0.5),
                dict(layer="L3", afterMil=0.5),
            ],
        )
        self.assertEqual(
            quantize.geometry_signature(mm_joint),
            "antiPad[l2=0.5mm:b0,l3=0.5mm:b0]",
        )
        # 字典简写同样继承顶层单位
        dict_mm = dict(kind="antiPad", unit="mm", perLayer={"L3": 0.25, "L2": 0.5})
        self.assertEqual(
            quantize.geometry_signature(dict_mm),
            "antiPad[l2=0.5mm:b0,l3=0.25mm:b0]",
        )
        # 顶层 mm 与子层 mil 冲突必须返回 None
        conflict = dict(
            kind="antiPad",
            unit="mm",
            perLayer=[
                dict(layer="L2", afterMil=0.5),
                dict(layer="L3", afterMil=0.5, unit="mil"),
            ],
        )
        self.assertIsNone(quantize.geometry_signature(conflict))

    def test_exact_signature_does_not_requantize_legacy_values(self):
        legacy = dict(kind="antiPad", layer="L2", afterMil=10.625, bridge=False)
        current = dict(kind="antiPad", layer="L2", afterMil=10.5, bridge=False)
        # 默认 quantize_values=True 会将 10.625 量化到 10.5
        self.assertEqual(
            quantize.geometry_signature(legacy),
            quantize.geometry_signature(current),
        )
        # 历史去重模式 quantize_values=False 保留精确物理值，绝不误撞
        # 10.625 mil = 0.269875 mm, 10.5 mil = 0.2667 mm
        self.assertEqual(
            quantize.geometry_signature(legacy, quantize_values=False),
            "antiPad:l2=0.269875mm:b0",
        )
        self.assertEqual(
            quantize.geometry_signature(current, quantize_values=False),
            "antiPad:l2=0.2667mm:b0",
        )

    def test_missing_or_invalid_adjustment_returns_none(self):
        for bad in (
            None,
            "legacy text",
            {},
            dict(kind="antiPad", layer="L2"),
            dict(kind="antiPad", afterMil=10.5),
            dict(kind="antiPad", layer="L2", afterMil="bad"),
            dict(kind="antiPad", perLayer=[]),
            dict(kind="antiPad", perLayer={}),
            dict(kind="antiPad", perLayer=[dict(layer="L2", afterMil=10.5), dict(layer="L3")]),
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(quantize.geometry_signature(bad))


class RadiusLimitQuantizationTests(unittest.TestCase):
    def setUp(self):
        doc = (SKILL_DIR / "references/geometry.md").read_text(encoding="utf-8")
        self.data = json.loads(doc.split("```json\n")[1].split("```")[0])

    def _cli(self, raw, expected_exit=0):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "geometry.json"
            path.write_text(raw, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", str(SKILL_DIR / "radius_limit.py"), str(path)],
                capture_output=True, text=True, encoding="utf-8",
            )
        self.assertEqual(proc.returncode, expected_exit, proc.stderr or proc.stdout)
        return json.loads(proc.stdout)

    def _check_below_grid(self, raw):
        data = json.loads(raw, parse_float=Decimal)
        result = radius_limit.calculate(data)
        self.assertEqual(self._cli(raw), result)
        self.assertEqual(result["quantized_limit"], 10.0)
        self.assertIsNone(result["quantized_reachable"])
        self.assertIn("不自动缩小", result["quantized_reason"])
        self.assertIsNone(result["reason"])
        return result

    def test_high_precision_cap(self):
        raw = ('{"axis":[[0,0],[20,0]],"shape":"跑道形","current":10.25,'
               '"cap":10.4999999999999999,"obstacles":[{"id":1,"distance":12,"gap":1}]}')
        result = self._check_below_grid(raw)
        self.assertEqual(result["quantized_geometry_limit"], 11.0)
        self.assertEqual(result["reachable"], 10.499999999999998)
        conflict = radius_limit.calculate(dict(self.data, current=10.5, cap=Decimal("10.4999999999999999")))
        self.assertIn("手工上限", conflict["reason"])
        self.assertIsNone(conflict["reachable"])
        self.assertIsNone(conflict["quantized_reason"])

    def _check_unrepresentable_reachable(self, current):
        raw = ('{"axis":[[0,0],[20,0]],"shape":"跑道形","current":' + current +
               ',"cap":10.4999999999999999,"obstacles":[{"id":1,"distance":12,"gap":1}]}')
        with self.assertRaisesRegex(ValueError, "可达上限") as error:
            radius_limit.calculate(json.loads(raw, parse_float=Decimal))
        self.assertEqual(self._cli(raw, 2)["error"], str(error.exception))

    def test_no_float_between_current_and_cap(self):
        self._check_unrepresentable_reachable("10.4999999999999998")

    def test_current_equals_unrepresentable_cap(self):
        self._check_unrepresentable_reachable("10.4999999999999999")

    def test_tiny_positive_gap(self):
        raw = ('{"axis":[[0,0],[20,0]],"shape":"跑道形","current":10.25,'
               '"cap":"自动","obstacles":[{"id":1,"distance":10.5,"gap":1e-27}]}')
        self.assertEqual(self._check_below_grid(raw)["quantized_geometry_limit"], 10.0)

    def test_exact_grid_cap(self):
        for current, reason in ((10.25, None), (10.5, "已达 0.5mil 网格对齐上限")):
            with self.subTest(current=current):
                data = dict(self.data, current=current, cap=10.5)
                result = radius_limit.calculate(data)
                self.assertEqual(self._cli(json.dumps(data)), result)
                self.assertEqual(result["reachable"], 10.5)
                self.assertEqual(result["quantized_limit"], 10.5)
                self.assertEqual(result["quantized_reachable"], 10.5)
                self.assertEqual(result["quantized_reason"], reason)

    def test_invalid_radius_numbers_and_duplicate_keys(self):
        raw = ('{"axis":[[0,0],[20,0]],"shape":"跑道形","current":10.25,'
               '"obstacles":[{"id":1,"distance":12,"gap":1}]}')
        duplicate = raw.replace('"gap":1', '"gap":2,"gap":1')
        self.assertIn("重复键", self._cli(duplicate, 2)["error"])
        for token in ("1e1000000", "1e-1000000", "1e400", "1e-400", "NaN", "Infinity", "-Infinity"):
            with self.subTest(token=token):
                invalid = raw.replace('"distance":12', '"distance":' + token)
                self.assertTrue(self._cli(invalid, 2)["error"])
                with self.assertRaises(ValueError):
                    radius_limit.calculate(dict(self.data, obstacles=[dict(id=1, distance=Decimal(token), gap=1)]))
        for value in (True, None, Decimal("sNaN"), Decimal("1." + "2" * 10000)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                radius_limit.calculate(dict(self.data, current=value))

    def test_segment_distance_rounds_inward(self):
        origin = (Decimal(0), Decimal(0))
        for point, end, square in (
            ((1, 1), (0, 0), Fraction(2)),
            ((1, 2), (0, 0), Fraction(5)),
            ((0, 1), (2, 1), Fraction(4, 5)),
            ((0, 1), (3, 1), Fraction(9, 10)),
        ):
            with self.subTest(point=point, end=end):
                distance = radius_limit._point_segment(tuple(map(Decimal, point)), origin, tuple(map(Decimal, end)))
                error = square - Fraction(distance) ** 2
                self.assertGreaterEqual(error, 0)
                self.assertLess(error, Fraction(1, 10**60))

    def test_segment_preserves_tiny_clearances(self):
        data = dict(self.data, axis=[[0, 0], [20, 0]], current=10.25)
        with localcontext() as ctx:
            ctx.prec = 5
            ctx.traps[Inexact] = True
            for x in (0, 10):
                via = dict(id=1, start=[x, 10.5], radius=0, gap=Decimal("1e-80"))
                for obj in (via, dict(via, radius=Decimal("1e-80"), gap=0, gndViaEdge=True)):
                    with self.subTest(obj=obj):
                        result = radius_limit.calculate(dict(data, obstacles=[obj]))
                        self.assertEqual(result["quantized_geometry_limit"], 10.0)
                        self.assertIsNone(result["quantized_reachable"])

    def test_preserves_continuous_values_and_adds_floor_fields(self):
        res = radius_limit.calculate(self.data)
        self.assertEqual(res["geometry_limit"], 10.605)
        self.assertEqual(res["limit"], 10.605)
        self.assertEqual(res["reachable"], 10.605)
        self.assertIsNone(res["reason"])
        self.assertEqual(res["step_mil"], 0.5)
        self.assertEqual(res["quantized_geometry_limit"], 10.5)
        self.assertEqual(res["quantized_limit"], 10.5)
        # references/geometry.md 示例中 current=10.53 > 10.5，向内对齐后不自动缩小
        self.assertIsNone(res["quantized_reachable"])
        self.assertIn("不自动缩小", res["quantized_reason"])
        # JSON 可严格序列化
        encoded = json.dumps(res, allow_nan=False, ensure_ascii=False)
        self.assertEqual(json.loads(encoded), res)

    def test_floor_limit_below_current_reports_quantized_reason(self):
        payload = dict(
            axis=[[0, 0], [20, 0]],
            shape="双圆形",
            current=10.2,
            obstacles=[dict(id="T1", distance=14.4, gap=4.0)],
        )
        res = radius_limit.calculate(payload)
        self.assertAlmostEqual(res["geometry_limit"], 10.4, places=9)
        self.assertAlmostEqual(res["reachable"], 10.4, places=9)
        self.assertIsNone(res["reason"])
        self.assertEqual(res["quantized_limit"], 10.0)
        self.assertIsNone(res["quantized_reachable"])
        self.assertIn("0.5mil", res["quantized_reason"])
        self.assertIn("不自动缩小", res["quantized_reason"])


class CheckConfigConfigsSyncTests(unittest.TestCase):
    @staticmethod
    def _build_xml(
        *,
        antipad_step=None,
        nfp_step=None,
        max_radius="auto",
        nfp_max_diam="15",
    ) -> bytes:
        root = ET.parse(SKILL_DIR / "config.example.xml").getroot()
        root.find("bands/primary").set("limitDb", "-17")
        root.find("geometry").set("minCopperGapMil", "4")
        root.find("geometry/antiPad").set("maxRadiusMil", max_radius)
        root.find("geometry/nfp").set("maxDiameterMil", nfp_max_diam)
        if antipad_step is not None:
            root.find("geometry/antiPad").set("stepMil", antipad_step)
        if nfp_step is not None:
            root.find("geometry/nfp").set("stepMil", nfp_step)
        return ET.tostring(root, encoding="utf-8")

    def test_legacy_step_and_off_grid_limits_only_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            cfg = run_dir / "config.xml"
            cfg.write_bytes(
                self._build_xml(
                    antipad_step="0.3",
                    nfp_step="0.2",
                    max_radius="14.87",
                    nfp_max_diam="15",
                )
            )
            result = check_config.check(run_dir, config=cfg, save=True)
            self.assertTrue(result["ready"])
            self.assertEqual(result["errors"], {})
            self.assertEqual(len(result["warnings"]), 3)
            joined = "\n".join(result["warnings"])
            self.assertIn("geometry.antiPad.stepMil", joined)
            self.assertIn("geometry.nfp.stepMil", joined)
            self.assertIn("14.87mil", joined)
            self.assertIn("14.5mil", joined)
            self.assertIn("ROUND_FLOOR", joined)
            # stepMil 不进入有效快照，原始 maxRadiusMil 保留
            self.assertFalse(any("步长" in k for k in result["values"]))
            self.assertEqual(result["values"]["Anti-pad 最大半径"], 14.87)

            # CLI --json 实测
            proc = subprocess.run(
                [sys.executable, "-B", str(SKILL_DIR / "check_config.py"),
                 "--run-dir", str(run_dir), "--config", str(cfg), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ready"])
            self.assertEqual(payload["errors"], {})
            self.assertEqual(len(payload["warnings"]), 3)

    def test_invalid_legacy_step_does_not_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            cfg = run_dir / "config.xml"
            cfg.write_bytes(self._build_xml(antipad_step="obsolete", nfp_step="-1"))
            result = check_config.check(run_dir, config=cfg, save=False)
            self.assertTrue(result["ready"])
            self.assertEqual(result["errors"], {})
            self.assertEqual(len(result["warnings"]), 2)
            self.assertIn("不是有效正数", result["warnings"][0])
            self.assertIn("须为正数", result["warnings"][1])

    def test_clean_v2_xml_has_no_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            cfg = run_dir / "config.xml"
            cfg.write_bytes(self._build_xml(max_radius="14.5", nfp_max_diam="15"))
            result = check_config.check(run_dir, config=cfg, save=False)
            self.assertTrue(result["ready"])
            self.assertEqual(result["errors"], {})
            self.assertEqual(result["warnings"], [])

    def test_configs_and_sync_passthrough_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "task"
            xml = self._build_xml(antipad_step="0.3", nfp_step="0.2", max_radius="14.87")
            imported = via_configs.import_config(task, "config.xml", xml)
            self.assertTrue(imported["ready"])
            self.assertEqual(imported["errors"], {})
            self.assertEqual(len(imported["warnings"]), 3)
            frozen = via_configs.freeze_config(task, expected_hash=imported["hash"])
            self.assertTrue(frozen["ready"])
            self.assertTrue(frozen["snapshot"])
            self.assertEqual(len(frozen["warnings"]), 3)

            hint_with_warn = via_sync._config_hint({}, frozen)
            self.assertIn("非阻断提示", hint_with_warn)
            self.assertIn("geometry.antiPad.stepMil", hint_with_warn)

            hint_clean = via_sync._config_hint({}, dict(ready=True, warnings=[]))
            self.assertEqual(hint_clean, "当前 XML 已通过预检，配置确认由工程师完成。")


if __name__ == "__main__":
    unittest.main()
