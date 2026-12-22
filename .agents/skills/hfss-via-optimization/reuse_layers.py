"""把一个已核实的最佳版映射为本案候选。只处理 Agent 提取的 JSON，不读写 AEDT。"""
from decimal import Decimal
from fractions import Fraction
import argparse
import importlib.util
import json
import math
from collections import Counter
from pathlib import Path


def _load_quantize():
    path = Path(__file__).resolve().with_name("quantize.py")
    spec = importlib.util.spec_from_file_location("_reuse_layers_quantize", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载量化模块：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_quantize = _load_quantize()


def _number(v):
    return type(v) in (int, float, Decimal) and math.isfinite(v)


def _pitch(case):
    xy = case.get("viaCentersMm")
    if not (isinstance(xy, list) and len(xy) == 2 and
            all(isinstance(p, list) and len(p) == 2 and all(map(_number, p)) for p in xy)):
        raise ValueError("需要同一孔段实际 P、N 孔心坐标，单位 mm")
    pitch = math.dist(*xy)
    if not 0 < pitch < math.inf:
        raise ValueError("P、N 孔心距无效")
    return pitch


def _span(case, layers):
    start, end = case.get("span", [case["entry"], case["route"]])
    z = case.get("zMm", {})
    if not isinstance(z, dict) or any(k not in layers or not _number(v) for k, v in z.items()):
        raise ValueError("请核对物理层与 z 坐标")
    # 孔深投影沿用浮点坐标，源尺寸单独保留十进制直至取格。
    z = {k: float(v) for k, v in z.items()}
    lo, hi = layers.index(start), layers.index(end)
    i, j = layers.index(case["entry"]), layers.index(case["route"])
    if not (min(i, j) <= min(lo, hi) < max(lo, hi) <= max(i, j) and (hi-lo)*(j-i) > 0):
        raise ValueError("有效孔段必须沿入口至出线方向且不含残桩")
    depth = z[end] - z[start]
    if not math.isfinite(depth) or not depth:
        raise ValueError("有效孔深无效")
    interior = [k for k in layers[lo:hi:1 if hi > lo else -1] if k in z and k != start]
    positions = {k: (z[k]-z[start])/depth for k in interior}
    u = [0, *positions.values(), 1]
    if not all(a < b for a, b in zip(u, u[1:])):
        raise ValueError("孔段 z 坐标与物理层序不符")
    return positions, z[start], depth


def _nfp(src, dst, layers, layer):
    old, _, _ = _span(src, layers)
    new, start, depth = _span(dst, layers)
    if layer not in old:
        raise ValueError("源 NFP 不在有效孔段或缺少实测高度")
    # 只在已排除功能层、背钻区及无净增铜处的目标层中找最近位置。
    allowed = dst.get("nfpLayers", [])
    if not allowed or any(k not in new for k in allowed):
        raise ValueError("没有合格的 NFP 层或目标孔段、层高未核实")
    ratio = old[layer]
    errors = {k: abs((new[k]-ratio)*depth) for k in allowed}
    closest = min(errors.values())
    selected = [k for k, d in errors.items() if math.isclose(d, closest, abs_tol=1e-10)]
    if len(selected) != 1:
        raise ValueError("等距可选层 " + "、".join(selected) + "，用本案回流和 TDR 分辨")
    return dict(layer=selected[0], fraction=ratio, projectedZMm=start+ratio*depth,
                distanceMm=closest)


def propose(data):
    """同一对孔、同一段逐项映射。候选仅供选方向，绝不直接作为修改指令。"""
    src, dst, layers = data["source"], data["target"], data["layers"]
    if not (isinstance(layers, list) and all(isinstance(k, str) and k.strip() for k in layers)
            and len(set(layers)) == len(layers)):
        raise ValueError("需要完整、不重复的物理导体层序")
    for case in (src, dst):
        if case["entry"] not in layers or case["route"] not in layers or case["entry"] == case["route"]:
            raise ValueError("请核实入口与实际出线层")
    for key in ("board", "refdes", "interface", "entry"):
        if not isinstance(src[key], str) or not src[key].strip() or src[key] != dst[key]:
            raise ValueError("不同板次、器件或入口，禁止借用")
    if src["route"] == dst["route"]:
        raise ValueError("需要两个不同的出线层")
    a, b = _pitch(src), _pitch(dst)
    if not math.isclose(a, b, rel_tol=0, abs_tol=1e-6):
        raise ValueError("同一孔段的 P/N 中心距不匹配")
    for key in ("antiPadLayers", "nfpLayers"):
        allowed = dst.get(key, [])
        if not isinstance(allowed, list) or any(k not in layers for k in allowed):
            raise ValueError("目标可用层未绑定物理层序")
    result = dict(pitchMm=b, candidates=[], held=[])
    source_exit, target_exit = layers.index(src["route"]), layers.index(dst["route"])
    entry = layers.index(src["entry"])
    if (source_exit-entry)*(target_exit-entry) <= 0:
        raise ValueError("入口至出线的方向不同")
    for item in src["adjustments"]:
        layer, kind, role = item["layer"], item["kind"], item.get("role")
        row = dict(sourceLayer=layer, kind=kind, role=role)
        try:
            if layer not in layers or not _number(item["afterMil"]) or item["afterMil"] <= 0:
                raise ValueError("缺少源层或有效尺寸")
            unit = _quantize.normalize_unit(item.get("unit", src.get("unit", "mil")))
            if "unit" in src and unit != _quantize.normalize_unit(src["unit"]):
                raise ValueError("源尺寸单位冲突")
            value = _quantize.to_decimal(item["afterMil"])
            ratio = Fraction(value) * (Fraction(5000, 127) if unit == "mm" else 1)
            ticks = (ratio * 2 + Fraction(1, 2)) // 1
            if not ticks:
                raise ValueError("源尺寸量化后为零")
            grid = ticks / 2
            if Fraction(grid) != Fraction(ticks, 2):
                raise ValueError("源尺寸量化结果无法无损表示")
            converted = _quantize.convert_length(value, unit, "mil")
            if not math.isfinite(float(converted)):
                raise ValueError("源尺寸换算超出范围")
            source = item["afterMil"]
            if isinstance(source, Decimal):
                source = float(value)
                if Decimal(str(source)) != value:
                    row["sourceValueText"] = str(value)
            row.update(sourceValue=source, sourceUnit=unit, sourceMilText=str(converted))
            if kind == "antiPad" and role in ("entry", "exit"):
                index = layers.index(layer)
                if role == "exit":
                    offset = index-source_exit
                    if abs(offset) != 1 or not 0 <= target_exit+offset < len(layers):
                        raise ValueError("出线口对应侧没有相邻导体层")
                    index = target_exit+offset
                elif index not in range(entry, source_exit, 1 if source_exit > entry else -1) or (
                        abs(index-entry) >= abs(target_exit-entry)):
                    raise ValueError("该层不在两案共用的入口段")
                target = layers[index]
                if target not in dst.get("antiPadLayers", []):
                    raise ValueError(f"{target} 无可调参考铜或未通过目标几何检查")
                row.update(layer=target, sourceRadiusMil=float(converted),
                           gridRadiusMil=grid,
                           sourceBridge=item.get("bridge"))
                signal = "entryLow" if role == "entry" else "exitLow"
            elif kind == "nfp" and role == "barrel":
                row.update(_nfp(src, dst, layers, layer), sourceDiameterMil=float(converted),
                           gridDiameterMil=grid)
                signal = "barrelHigh"
            else:
                raise ValueError("结构用途不明确或不支持自动映射")
            if dst.get(signal) is not True:
                raise ValueError("本案 TDR 尚未支持该方向")
        except (ValueError, KeyError, OverflowError) as exc:
            result["held"].append(dict(row, reason=str(exc)))
            continue
        result["candidates"].append(row)

    # 一组孔同一层有多个来源时不叠加几何，连窗口与 NFP 的相互影响也须复核。
    hits = result["candidates"]
    counts = Counter(row["layer"] for row in hits)
    for row in hits:
        if counts[row["layer"]] > 1:
            result["held"].append(dict(row, reason="同层多个建议，先核对是否共用铜面及联动"))
    result["candidates"] = [r for r in hits if counts[r["layer"]] == 1]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    try:
        result = propose(json.loads(args.input.read_bytes(), parse_float=Decimal))
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    except (KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
        parser.error(f"无法映射，按本案原流程选层。{exc}")
