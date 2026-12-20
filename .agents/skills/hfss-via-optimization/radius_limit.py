"""按已提取的同层障碍物计算一组 P/N 的 Anti-pad 半径上限（mil）。不读取模型或执行 DRC。"""
import argparse
from contextlib import contextmanager
from decimal import Context, Decimal, Inexact, InvalidOperation, ROUND_FLOOR, localcontext
import importlib.util
import json
import math
from pathlib import Path
import sys


def _load_quantize():
    path = Path(__file__).resolve().parent / "quantize.py"
    spec = importlib.util.spec_from_file_location("_hfss_via_quantize", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载量化模块：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_quantize = _load_quantize()


def _loads_strict_json(raw):
    def unique_object(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"几何 JSON 含重复键 {key!r}")
            obj[key] = value
        return obj

    def invalid_constant(token):
        raise ValueError(f"几何 JSON 含非有限数值 {token}")

    try:
        return json.loads(raw, parse_float=Decimal, object_pairs_hook=unique_object,
                          parse_constant=invalid_constant)
    except (InvalidOperation, RecursionError) as exc:
        raise ValueError("几何 JSON 数值或嵌套深度超出支持范围") from exc


def _number(value, name, *, positive=False):
    if type(value) not in (int, float, Decimal):
        raise ValueError(f"{name} 必须为有限数字")
    value = Decimal(str(value)) if type(value) is float else Decimal(value)
    if not value.is_finite():
        raise ValueError(f"{name} 必须为有限数字")
    if abs(value.adjusted()) > 1000 or len(value.as_tuple().digits) > 10000:
        raise ValueError(f"{name} 超出支持的十进制数量级或精度范围")
    if positive and value <= 0:
        raise ValueError(f"{name} 必须大于 0")
    return value


@contextmanager
def _exact(*values, degree=1):
    # 对齐到共同的最低位后，每个坐标差最多多一位。叉积的平方为四次式。
    width = max(v.adjusted() for v in values) - min(v.as_tuple().exponent for v in values) + 1
    precision = degree * (width + 2)
    if precision > 50000:
        raise ValueError("几何计算所需十进制精度过高，无法保证净距")
    try:
        with localcontext(Context(prec=precision)) as ctx:
            ctx.traps[Inexact] = True
            yield
    except ArithmeticError as exc:
        raise ValueError("无法精确计算几何净距") from exc


def _subtract(left, right):
    with _exact(left, right):
        return left - right


def _sqrt_ratio_floor(numerator, denominator=Decimal(1)):
    # 对非负距离的平方向下做除法，避免把向下舍入的根用作分母。
    with localcontext() as ctx:
        ctx.prec = max(64, ctx.prec + 24)
        ctx.rounding = ROUND_FLOOR
        ctx.traps[Inexact] = False
        square = numerator / denominator
        root = square.sqrt()
        # Decimal.sqrt 固定按最近偶数舍入，需用精确平方检查是否高估。
        with localcontext() as check:
            check.prec *= 2
            check.traps[Inexact] = True
            if root * root > square:
                return root.next_minus(context=ctx)
        return root


def _output(value):
    """兼容连续量的 JSON 数字输出，避免十进制回读时上限向上跳到网格点。"""
    result = float(value)
    if not math.isfinite(result) or (result == 0 and value != 0):
        raise ValueError("几何结果超出浮点数输出范围")
    if Decimal(str(result)) > value:
        result = math.nextafter(result, -math.inf)
        if not math.isfinite(result) or result == 0:
            raise ValueError("无法安全输出几何上限")
    return result


def _reachable_output(value, current, limit):
    result = _output(value)
    if not current <= Decimal(str(result)) <= limit:
        raise ValueError("可达上限转为浮点数后低于原半径或超出上限，无法安全表示")
    return result


def _point(value, name):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{name} 需要 [x,y]")
    return tuple(_number(v, name) for v in value)


def _side(a, b, p):
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _point_segment(p, a, b):
    """点到有限线段的距离，含 a=b 的圆心。"""
    with _exact(*p, *a, *b, degree=4):
        dx, dy = b[0] - a[0], b[1] - a[1]
        dot = dx * (p[0] - a[0]) + dy * (p[1] - a[1])
        length2 = dx * dx + dy * dy
        if 0 < dot < length2:
            cross = _side(a, b, p)
            return _sqrt_ratio_floor(cross * cross, length2)
        x, y = a if dot <= 0 else b
        return _sqrt_ratio_floor((p[0] - x) ** 2 + (p[1] - y) ** 2)


def _tangent(a, b, shape, obj):
    if "distance" in obj:
        if any(key in obj for key in ("start", "end", "radius")):
            raise ValueError("distance 已到实体外缘，请勿混用 start、end 或 radius")
        distance = _number(obj["distance"], "distance")
        if distance < 0:
            raise ValueError("distance 不能为负")
        return distance

    c = _point(obj.get("start"), "start")
    d = _point(obj.get("end", obj["start"]), "end")
    radius = _number(obj.get("radius"), "radius")
    if radius < 0:
        raise ValueError("radius 不能为负")
    distance = min(_point_segment(a, c, d), _point_segment(b, c, d))
    if shape == "跑道形":
        # 真交点在两段内部。端点接触和共线重叠由点到线段距离覆盖。
        with _exact(*a, *b, *c, *d, degree=4):
            if _side(a, b, c) * _side(a, b, d) < 0 and _side(c, d, a) * _side(c, d, b) < 0:
                return Decimal(0)
        distance = min(distance, _point_segment(c, a, b), _point_segment(d, a, b))
    return max(Decimal(0), _subtract(distance, radius))


def calculate(data):
    if not isinstance(data, dict) or data.get("shape") not in ("跑道形", "双圆形"):
        raise ValueError("shape 需要跑道形或双圆形")
    axis = data.get("axis")
    if not isinstance(axis, list) or len(axis) != 2:
        raise ValueError("axis 需要一组 P/N 孔心")
    a, b = (_point(p, "axis") for p in axis)
    if a == b:
        raise ValueError("P/N 孔心不能重合")
    current = _number(data.get("current"), "current", positive=True)
    # 兼容旧 JSON，忽略其中的 step。
    obstacles = data.get("obstacles")
    if not isinstance(obstacles, list) or not obstacles:
        raise ValueError("obstacles 需要至少一个限制对象")
    objects = []
    geometry_limit = Decimal("Infinity")
    for index, obj in enumerate(obstacles):
        oid = obj.get("id") if isinstance(obj, dict) else None
        if type(oid) not in (int, str) or not str(oid).strip():
            raise ValueError(f"obstacles[{index}] 需要对象 id")
        # 仅在同网地铜允许挖到已核实的地孔铜边时，开窗到地孔的留边可为零。
        # 异网信号铜到地铜的最小净距仍须用实际铜形另行检查。
        edge = obj.get("gndViaEdge", False)
        if type(edge) is not bool:
            raise ValueError(f"{oid} 的 gndViaEdge 必须为布尔值")
        gap = _number(obj.get("gap"), f"{oid} 的 gap", positive=not edge)
        if gap < 0:
            raise ValueError(f"{oid} 的 gap 不能为负")
        if edge and "distance" not in obj:
            if "end" in obj:
                raise ValueError(f"{oid} 的 gndViaEdge 只接受孔心和外半径或到铜外缘的距离")
            _number(obj.get("radius"), f"{oid} 的地孔铜外半径", positive=True)
        try:
            tangent = _tangent(a, b, data["shape"], obj)
        except ValueError as exc:
            raise ValueError(f"对象 {oid} 的几何输入无效，{exc}") from exc
        object_limit = _subtract(tangent, gap)
        geometry_limit = min(geometry_limit, object_limit)
        objects.append(dict(id=oid, tangent=_output(tangent), gap=_output(gap), limit=_output(object_limit)))

    limit = geometry_limit
    if data.get("cap") not in (None, "", "自动"):
        limit = min(limit, _number(data["cap"], "cap", positive=True))
    step_mil = _quantize.STEP_BY_UNIT["mil"]
    quantized_geometry_limit = _quantize.quantize_value(geometry_limit, "mil", mode="floor").quantized
    quantized_limit = _quantize.quantize_value(limit, "mil", mode="floor").quantized
    reachable = reason = None
    quantized_reachable = quantized_reason = None
    if limit < current:
        source = "手工上限" if limit < geometry_limit else "几何净限"
        reason = f"原半径超出{source}，不自动缩小"
    else:
        reachable = _reachable_output(limit, current, limit)
        if limit == current:
            reason = "已达半径上限，不能继续外扩"
        if quantized_limit < current:
            quantized_reason = (
                f"按 0.5mil 工程步进向内对齐后上限 {_quantize.format_quantity(quantized_limit, 'mil')} "
                f"低于原半径 {_quantize.format_quantity(current, 'mil')}，不自动缩小"
            )
        else:
            quantized_reachable = _reachable_output(quantized_limit, current, limit)
            if quantized_limit == current:
                quantized_reason = "已达 0.5mil 网格对齐上限"
    return dict(
        objects=objects,
        geometry_limit=_output(geometry_limit),
        limit=_output(limit),
        reachable=reachable,
        reason=reason,
        step_mil=float(step_mil),
        quantized_geometry_limit=_quantize.to_exact_float(quantized_geometry_limit),
        quantized_limit=_quantize.to_exact_float(quantized_limit),
        quantized_reachable=quantized_reachable,
        quantized_reason=quantized_reason,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("geometry", type=Path, help="同层孔心、尺寸和障碍物 JSON")
    args = parser.parse_args(argv)
    try:
        result = calculate(_loads_strict_json(args.geometry.read_bytes()))
        print(json.dumps(result, allow_nan=False, ensure_ascii=False))
    except (OSError, ValueError, ArithmeticError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
