"""按已提取的同层障碍物计算一组 P/N 的 Anti-pad 半径上限（mil）。不读取模型或执行 DRC。"""
import argparse
from decimal import Decimal
import json
import math
from pathlib import Path
import sys


def _number(value, name, *, positive=False):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name} 必须为有限数字")
    if positive and value <= 0:
        raise ValueError(f"{name} 必须大于 0")
    # 原尺寸、净距和上限按十进制比较。
    return Decimal(str(value))


def _point(value, name):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{name} 需要 [x,y]")
    return tuple(_number(v, name) for v in value)


def _side(a, b, p):
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _point_segment(p, a, b):
    """点到有限线段的距离，含 a=b 的圆心。"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    dot = dx * (p[0] - a[0]) + dy * (p[1] - a[1])
    length2 = dx * dx + dy * dy
    if 0 < dot < length2:
        return abs(_side(a, b, p)) / length2.sqrt()
    x, y = a if dot <= 0 else b
    return ((p[0] - x) ** 2 + (p[1] - y) ** 2).sqrt()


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
        if _side(a, b, c) * _side(a, b, d) < 0 and _side(c, d, a) * _side(c, d, b) < 0:
            return Decimal(0)
        distance = min(distance, _point_segment(c, a, b), _point_segment(d, a, b))
    return max(Decimal(0), distance - radius)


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
        object_limit = tangent - gap
        geometry_limit = min(geometry_limit, object_limit)
        objects.append(dict(id=oid, tangent=float(tangent), gap=float(gap), limit=float(object_limit)))

    limit = geometry_limit
    if data.get("cap") not in (None, "", "自动"):
        limit = min(limit, _number(data["cap"], "cap", positive=True))
    reachable = reason = None
    if limit < current:
        source = "手工上限" if limit < geometry_limit else "几何净限"
        reason = f"原半径超出{source}，不自动缩小"
    else:
        reachable = limit
        if limit == current:
            reason = "已达半径上限，不能继续外扩"
    return dict(objects=objects, geometry_limit=float(geometry_limit), limit=float(limit),
                reachable=float(reachable) if reachable is not None else None, reason=reason)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("geometry", type=Path, help="同层孔心、尺寸和障碍物 JSON")
    args = parser.parse_args(argv)
    try:
        result = calculate(json.loads(args.geometry.read_bytes()))
        print(json.dumps(result, allow_nan=False, ensure_ascii=False))
    except (OSError, ValueError, ArithmeticError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
