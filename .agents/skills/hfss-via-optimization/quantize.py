"""纯标准库 Decimal 工程步进量化与规范化几何签名模块。

统一提供 `mil`（0.5 mil）与 `mm`（0.01 mm）工程网格的精确解析、
分区舍入量化、边界向内对齐、网格/倍数校验、无尾差格式化工具，
以及面向 v2.1.18 单层/联合开窗（`perLayer`）的规范化去重签名。
"""

from dataclasses import dataclass
from decimal import (
    Decimal,
    Inexact,
    InvalidOperation,
    localcontext,
)
import math
import re
from typing import Any


STEP_BY_UNIT: dict[str, Decimal] = {
    "mil": Decimal("0.5"),
    "mm": Decimal("0.01"),
}

MM_PER_MIL = Decimal("0.0254")
MAX_EXACT_FLOAT_INT = Decimal(2**53)

_UNIT_ALIASES: dict[str, str] = {
    "mil": "mil",
    "mils": "mil",
    "mm": "mm",
}

_ROUNDING_MODES = ("half_up", "floor", "ceil")


def _normalize_zero(value: Decimal) -> Decimal:
    """将负零等各类零值统一归一化为 `Decimal("0")`。"""
    return Decimal("0") if value == 0 else value


def normalize_unit(unit: str) -> str:
    """归一化长度单位名称，仅支持 `mil`/`mils` 与 `mm`（忽略大小写与首尾空白）。"""
    if not isinstance(unit, str):
        raise ValueError(f"单位必须是字符串，当前类型：{type(unit).__name__}")
    key = unit.strip().lower()
    if key not in _UNIT_ALIASES:
        raise ValueError(f"不支持的长度单位：{unit!r}（仅支持 mil / mm）")
    return _UNIT_ALIASES[key]


def step_for_unit(unit: str) -> Decimal:
    """返回指定单位对应的工程步进值（`mil -> 0.5`，`mm -> 0.01`）。"""
    return STEP_BY_UNIT[normalize_unit(unit)]


def to_decimal(value: Any, name: str = "数值") -> Decimal:
    """将输入精确解析为有限 `Decimal`，拒绝 `bool`、`None`、`NaN`、`±Infinity` 及非法字符串。"""
    if isinstance(value, bool):
        raise ValueError(f"{name}不能是布尔值：{value!r}")
    if value is None:
        raise ValueError(f"{name}不能为空")

    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{name}必须是有限数值，当前为：{value!r}")
        result = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(f"{name}不能为空字符串")
        try:
            result = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"{name}无法解析为十进制数值：{value!r}") from exc
    else:
        raise ValueError(f"{name}类型不支持：{type(value).__name__}")

    if not result.is_finite():
        raise ValueError(f"{name}必须是有限数值，当前为：{value!r}")
    return _normalize_zero(result)


def _bounded_decimal(value: Any, name: str = "数值") -> Decimal:
    """限制工程运算和定点输出的数量级，不限制有效位数或精确比较。"""
    dec = to_decimal(value, name=name)
    order = dec.adjusted()
    if abs(order) > 1000:
        raise ValueError(f"{name}的十进制数量级 {order} 超出支持范围 [-1000, 1000]")
    return dec


def convert_length(value: Any, from_unit: str, to_unit: str) -> Decimal:
    """按精确定义 `1 mil = 0.0254 mm` 在 `mil` 与 `mm` 之间换算长度值。"""
    src = normalize_unit(from_unit)
    dst = normalize_unit(to_unit)
    dec = _bounded_decimal(value, name="长度值")
    if src == dst:
        return dec
    try:
        with localcontext() as ctx:
            ctx.prec = max(64, len(dec.as_tuple().digits) + 24)
            if src == "mil":
                ctx.traps[Inexact] = True
                result = dec * MM_PER_MIL
            else:
                result = dec / MM_PER_MIL
    except ArithmeticError as exc:
        raise ValueError(f"长度换算 {src} 到 {dst} 超出当前十进制运算范围") from exc
    return _bounded_decimal(result, name="换算结果")


def lengths_equal(val_a: Any, unit_a: str, val_b: Any, unit_b: str) -> bool:
    """精确判断两个带单位的长度是否相等。

    - 同单位直接用 `Decimal` 比较，零换算零舍入；
    - 跨单位先排除数量级不匹配的值，再按相对指数对齐整数系数，
      精确判断 `mil * 254 == mm * 10000`，不受 Decimal 上下文限制。
    """
    norm_a = normalize_unit(unit_a)
    norm_b = normalize_unit(unit_b)
    dec_a = to_decimal(val_a, name="长度值")
    dec_b = to_decimal(val_b, name="长度值")
    if dec_a.is_zero() or dec_b.is_zero():
        return dec_a.is_zero() and dec_b.is_zero()
    if dec_a.is_signed() != dec_b.is_signed():
        return False
    if norm_a == norm_b:
        return dec_a == dec_b
    mil_dec, mm_dec = (dec_a, dec_b) if norm_a == "mil" else (dec_b, dec_a)
    if abs((mil_dec.adjusted() - 2) - mm_dec.adjusted()) > 2:
        return False
    mil, mil_exp = _coefficient(mil_dec)
    mm, mm_exp = _coefficient(mm_dec)
    # 只展开指数差，两个极大或极小的共同指数直接抵消。
    delta = mil_exp - 4 - mm_exp
    return mil * 254 * 10 ** max(delta, 0) == mm * 10 ** max(-delta, 0)


def to_exact_float(value: Any, name: str = "数值") -> float:
    """将数值精确转换为 IEEE-754 float64；超出安全范围或转 float 产生漂移则抛 ValueError。"""
    dec = _bounded_decimal(value, name=name)
    if dec.copy_abs() > MAX_EXACT_FLOAT_INT:
        raise ValueError(
            f"{name} {format_decimal(dec)} 超出 IEEE-754 双精度精确表示范围（绝对值不得超过 2^53）"
        )
    f = float(dec)
    if not math.isfinite(f) or Decimal(str(f)) != dec:
        raise ValueError(
            f"{name} {format_decimal(dec)} 超出 IEEE-754 双精度精确表示范围，转 float 会发生精度漂移（变为 {f!r}）"
        )
    return 0.0 if f == 0.0 else f


def _resolve_grid_step(unit: str, step: Any = None) -> tuple[str, Decimal]:
    """解析并校验归一化单位与工程步进值。"""
    norm_unit = normalize_unit(unit)
    if step is None:
        return norm_unit, STEP_BY_UNIT[norm_unit]
    grid = _bounded_decimal(step, name="步进值")
    if grid <= 0:
        raise ValueError(f"步进值必须为正数，当前为：{format_decimal(grid)}")
    return norm_unit, grid


def _coefficient(value: Decimal) -> tuple[int, int]:
    """按位累积，避免 Decimal 上下文舍入和超长整数字符串的转换限制。"""
    sign, digits, exponent = value.as_tuple()
    coefficient = 0
    for digit in digits:
        coefficient = coefficient * 10 + digit
    return (-coefficient if sign else coefficient), exponent


def _grid_ratio(value: Decimal, grid: Decimal) -> tuple[int, int]:
    """将有限数值和正步进精确缩放到相同的十进制指数。"""
    num, value_exp = _coefficient(value)
    den, grid_exp = _coefficient(grid)
    common_exp = min(value_exp, grid_exp, 0)
    return num * 10 ** (value_exp - common_exp), den * 10 ** (grid_exp - common_exp)


def is_on_grid(value: Any, unit: str = "mil", *, step: Any = None) -> bool:
    """精确判断数值是否落在指定工程网格上（余数为零）。"""
    _, grid = _resolve_grid_step(unit, step)
    dec = _bounded_decimal(value)
    num, den = _grid_ratio(dec, grid)
    return num % den == 0


def is_step_multiple(step_value: Any, unit: str = "mil") -> bool:
    """判断配置步长是否为对应单位工程步进的正整数倍。"""
    grid = step_for_unit(unit)
    dec = _bounded_decimal(step_value, name="步长")
    if dec <= 0:
        return False
    return is_on_grid(dec, unit, step=grid)


@dataclass(frozen=True)
class QuantizedValue:
    """单次工程步进量化的完整结果。"""

    raw: Decimal
    quantized: Decimal
    unit: str
    step: Decimal
    mode: str
    changed: bool

    def as_dict(self) -> dict[str, Any]:
        """返回 JSON 友好的纯标量字典（不包含 `Decimal` 对象，兼容 `allow_nan=False`）。"""
        return {
            "raw": to_exact_float(self.raw, name="原始值"),
            "quantized": to_exact_float(self.quantized, name="量化值"),
            "unit": self.unit,
            "step": to_exact_float(self.step, name="步进值"),
            "mode": self.mode,
            "changed": self.changed,
        }


def quantize_value(
    value: Any,
    unit: str = "mil",
    *,
    mode: str = "half_up",
    step: Any = None,
) -> QuantizedValue:
    """按指定舍入模式将数值精确量化到工程步进网格。

    支持的 `mode`：
    - `"half_up"`（默认）：`ROUND_HALF_UP`，适用于安全区间内普通提议值；
    - `"floor"`：`ROUND_FLOOR`，适用于安全上限 / 几何净限向内对齐；
    - `"ceil"`：`ROUND_CEILING`，适用于安全下界向内对齐。
    """
    if mode not in _ROUNDING_MODES:
        raise ValueError(f"不支持的舍入模式：{mode!r}（仅支持 half_up / floor / ceil）")
    norm_unit, grid = _resolve_grid_step(unit, step)
    raw = _bounded_decimal(value)
    num, den = _grid_ratio(raw, grid)
    index, remainder = divmod(num, den)
    if mode == "ceil" and remainder:
        index += 1
    elif mode == "half_up":
        # divmod 总是向下取整，负数恰好一半时保留下方网格点即可远离零。
        if 2 * remainder > den or (2 * remainder == den and num >= 0):
            index += 1
    # 用步进自身的指数重建，避免小数乘法舍入，也不携带输入的冗长尾零。
    coefficient, exponent = _coefficient(grid)
    product = Decimal(index * coefficient).as_tuple()
    quantized = _normalize_zero(Decimal((product.sign, product.digits, exponent)))
    return QuantizedValue(
        raw=raw,
        quantized=quantized,
        unit=norm_unit,
        step=grid,
        mode=mode,
        changed=(quantized != raw),
    )


def quantize_bounds(
    low: Any = None,
    high: Any = None,
    unit: str = "mil",
    *,
    step: Any = None,
) -> tuple[Decimal | None, Decimal | None]:
    """将连续区间 `[low, high]` 向内对齐到工程网格。

    - 下界 `low` 使用 `ROUND_CEILING` 向内向上对齐；
    - 上界 `high` 使用 `ROUND_FLOOR` 向内向下对齐；
    - 若同时提供 `low`、`high` 且原下界大于原上界，抛出 `ValueError`；
    - 若原区间有效但向内对齐后 `low_grid > high_grid`（区间内无合法网格点），
      仍原样返回 `(low_grid, high_grid)` 供调用方判定，`quantize_in_bounds` 会显式报错。
    """
    norm_unit, grid = _resolve_grid_step(unit, step)
    low_dec = to_decimal(low, name="下界") if low is not None else None
    high_dec = to_decimal(high, name="上界") if high is not None else None
    if low_dec is not None and high_dec is not None and low_dec > high_dec:
        raise ValueError(
            f"区间下界不能大于上界：{format_quantity(low_dec, norm_unit)} > "
            f"{format_quantity(high_dec, norm_unit)}"
        )

    low_grid = (
        quantize_value(low_dec, norm_unit, mode="ceil", step=grid).quantized
        if low_dec is not None
        else None
    )
    high_grid = (
        quantize_value(high_dec, norm_unit, mode="floor", step=grid).quantized
        if high_dec is not None
        else None
    )
    if low_dec is not None and low_grid < low_dec:
        raise ValueError("对齐后的下界低于原始下界")
    if high_dec is not None and high_grid > high_dec:
        raise ValueError("对齐后的上界高于原始上界")
    return low_grid, high_grid


def quantize_in_bounds(
    value: Any,
    unit: str = "mil",
    *,
    low: Any = None,
    high: Any = None,
    clamp: bool | None = None,
    step: Any = None,
) -> QuantizedValue:
    """先按 `half_up` 量化数值，再按向内对齐的 `[low_grid, high_grid]` 校验或钳位。

    - 若向内对齐后 `low_grid > high_grid`，抛出 `ValueError`（区间内无合法工程网格点）；
    - 省略 `clamp` 时，恰在原始边界的输入随该边界向内对齐，其余提议严格校验；
    - `clamp=True` 时将量化值钳位至 `[low_grid, high_grid]`，绝不突破原始边界；
    - `clamp=False` 时若量化值越界，抛出 `ValueError`，不静默篡改越界提议。
    """
    norm_unit, grid = _resolve_grid_step(unit, step)
    result = quantize_value(value, norm_unit, mode="half_up", step=grid)
    low_dec = to_decimal(low, name="下界") if low is not None else None
    high_dec = to_decimal(high, name="上界") if high is not None else None
    low_grid, high_grid = quantize_bounds(low=low_dec, high=high_dec, unit=norm_unit, step=grid)

    if low_grid is not None and high_grid is not None and low_grid > high_grid:
        raise ValueError(
            f"区间 [{format_quantity(low, norm_unit)}, {format_quantity(high, norm_unit)}] "
            f"按步进 {format_quantity(grid, norm_unit)} 向内对齐后为 "
            f"[{format_quantity(low_grid, norm_unit)}, {format_quantity(high_grid, norm_unit)}]，"
            "不存在合法工程网格点"
        )

    target = result.quantized
    if low_grid is not None and target < low_grid:
        if not clamp and not (clamp is None and result.raw == low_dec):
            raise ValueError(
                f"量化结果 {format_quantity(target, norm_unit)} 低于安全下界 "
                f"{format_quantity(low_grid, norm_unit)}"
            )
        target = low_grid
    if high_grid is not None and target > high_grid:
        if not clamp and not (clamp is None and result.raw == high_dec):
            raise ValueError(
                f"量化结果 {format_quantity(target, norm_unit)} 高于安全上限 "
                f"{format_quantity(high_grid, norm_unit)}"
            )
        target = high_grid

    target = _normalize_zero(target)
    if (low_dec is not None and target < low_dec) or (high_dec is not None and target > high_dec):
        raise ValueError("量化结果超出原始安全区间")
    return QuantizedValue(
        raw=result.raw,
        quantized=target,
        unit=norm_unit,
        step=grid,
        mode="half_up",
        changed=(target != result.raw),
    )


def format_decimal(value: Any) -> str:
    """将数值格式化为无多余尾零、无科学计数法的十进制字符串。"""
    dec = _bounded_decimal(value)
    if dec == 0:
        return "0"
    text = format(dec, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def format_quantity(value: Any, unit: str) -> str:
    """格式化带归一化单位的数值字符串，如 `'9.5mil'`、`'0.25mm'`。"""
    norm_unit = normalize_unit(unit)
    return f"{format_decimal(value)}{norm_unit}"


def _norm_layer(layer: Any) -> str | None:
    """将物理层名归一化为压缩空白且小写的形式，缺失或空串返回 `None`。"""
    if not isinstance(layer, str):
        return None
    text = re.sub(r"\s+", " ", layer.strip()).casefold()
    return text or None


def _norm_kind(kind: Any, default: str = "antiPad") -> str:
    """归一化调整类型标签（如 `antiPad` / `nfp`）。"""
    if not isinstance(kind, str):
        return default
    text = kind.strip()
    if not text:
        return default
    key = text.casefold()
    if key == "antipad":
        return "antiPad"
    if key == "nfp":
        return "nfp"
    return text


def _norm_bridge(bridge: Any) -> str:
    """归一化加桥标记为 `'b1'` 或 `'b0'`。"""
    if isinstance(bridge, bool):
        return "b1" if bridge else "b0"
    if isinstance(bridge, str):
        return "b1" if bridge.strip().casefold() in ("true", "1", "yes") else "b0"
    if isinstance(bridge, (int, float)) and not isinstance(bridge, bool):
        return "b1" if bridge else "b0"
    return "b0"


def _signature_entry(
    item: Any,
    *,
    default_kind: str = "antiPad",
    layer_hint: str | None = None,
    default_unit: str = "mil",
    top_unit: str | None = None,
    quantize_values: bool = True,
) -> tuple[str, str, str, str] | None:
    """将单层调整记录归一化为可排序的 `(layer, kind, value_mm, bridge)` 元组。"""
    if isinstance(item, dict):
        raw_layer = item.get("layer") if item.get("layer") is not None else layer_hint
        layer = _norm_layer(raw_layer)
        if layer is None:
            return None
        kind = _norm_kind(item.get("kind"), default=default_kind)
        if "afterMil" not in item:
            return None
        raw_after = item.get("afterMil")
        unit = default_unit
        if "unit" in item and item.get("unit") is not None:
            try:
                unit = normalize_unit(item["unit"])
            except ValueError:
                return None
            if top_unit is not None and unit != top_unit:
                return None
        try:
            target_after = (
                quantize_value(raw_after, unit, mode="half_up").quantized
                if quantize_values
                else to_decimal(raw_after)
            )
            phys_mm = convert_length(target_after, unit, "mm")
        except ValueError:
            return None
        bridge = _norm_bridge(item.get("bridge", False))
        return (layer, kind, f"{format_decimal(phys_mm)}mm", bridge)

    # 兼容字典形式 perLayer 中直接传数值：{"L2": 10.5}
    if layer_hint is not None:
        layer = _norm_layer(layer_hint)
        if layer is None:
            return None
        try:
            target_after = (
                quantize_value(item, default_unit, mode="half_up").quantized
                if quantize_values
                else to_decimal(item)
            )
            phys_mm = convert_length(target_after, default_unit, "mm")
        except ValueError:
            return None
        return (layer, default_kind, f"{format_decimal(phys_mm)}mm", "b0")

    return None


def geometry_signature(adjustment: Any, *, quantize_values: bool = True) -> str | None:
    """生成单层或联合开窗（`perLayer`）的规范化物理尺寸去重签名（统一换算至 `mm`）。

    - 单层调整格式：`<kind>:<layer>=<after_mm>mm:<b0|b1>`，
      如 `'antiPad:l2=0.2667mm:b0'`、`'nfp:l4=0.3556mm:b0'`；
    - 联合开窗 `perLayer` 支持列表（v2.1.18 `workflow.py` 原生格式）及字典格式，
      按归一化层名稳定排序，格式：
      `<kind>[<layer1>=<val1_mm>mm:<b0|b1>,<layer2>=<val2_mm>mm:<b0|b1>]`；
    - `perLayer` 子层省略 `unit` 时继承顶层 `unit`（顶层也缺省时默认 `mil`）；
      若顶层与子层同时指定 `unit` 且归一化后冲突，返回 `None`；
    - `quantize_values=True`（默认）用于预检连续提议是否撞到同一量化网格点；
      `quantize_values=False` 按实测/已落盘精确物理值生成签名，避免对历史旧值再次量化；
    - `0.5 mm` 与 `0.5 mil` 统一换算为物理毫米值后签名绝不相同（`0.5mm` vs `0.0127mm`）；
    - 对缺失关键字段、旧格式或非法输入返回 `None`，不抛出未捕获异常。
    """
    if not isinstance(adjustment, dict):
        return None
    top_kind = _norm_kind(adjustment.get("kind"), default="antiPad")
    top_unit: str | None = None
    if "unit" in adjustment and adjustment.get("unit") is not None:
        try:
            top_unit = normalize_unit(adjustment["unit"])
        except ValueError:
            return None
    default_unit = top_unit or "mil"

    if "perLayer" in adjustment:
        per_layer = adjustment.get("perLayer")
        entries: list[tuple[str, str, str, str]] = []
        if isinstance(per_layer, list):
            if not per_layer:
                return None
            for part in per_layer:
                entry = _signature_entry(
                    part,
                    default_kind=top_kind,
                    default_unit=default_unit,
                    top_unit=top_unit,
                    quantize_values=quantize_values,
                )
                if entry is None:
                    return None
                entries.append(entry)
        elif isinstance(per_layer, dict):
            if not per_layer:
                return None
            for layer_key, part in per_layer.items():
                entry = _signature_entry(
                    part,
                    default_kind=top_kind,
                    layer_hint=str(layer_key),
                    default_unit=default_unit,
                    top_unit=top_unit,
                    quantize_values=quantize_values,
                )
                if entry is None:
                    return None
                entries.append(entry)
        else:
            return None

        entries.sort(key=lambda row: (row[0], row[1], row[2], row[3]))
        body = ",".join(f"{layer}={after}:{bridge}" for layer, _k, after, bridge in entries)
        return f"{top_kind}[{body}]"

    entry = _signature_entry(
        adjustment,
        default_kind=top_kind,
        default_unit=default_unit,
        top_unit=top_unit,
        quantize_values=quantize_values,
    )
    if entry is None:
        return None
    layer, kind, after, bridge = entry
    return f"{kind}:{layer}={after}:{bridge}"


__all__ = [
    "MAX_EXACT_FLOAT_INT",
    "MM_PER_MIL",
    "STEP_BY_UNIT",
    "QuantizedValue",
    "convert_length",
    "format_decimal",
    "format_quantity",
    "geometry_signature",
    "is_on_grid",
    "is_step_multiple",
    "lengths_equal",
    "normalize_unit",
    "quantize_bounds",
    "quantize_in_bounds",
    "quantize_value",
    "step_for_unit",
    "to_decimal",
    "to_exact_float",
]
