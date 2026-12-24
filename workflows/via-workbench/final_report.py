"""离线 Final 报告。build 返回 ok/status/error，render 对无效工程轮抛 ValueError。

只信任调用方给出的目录。storage_root 为 tasks 的父目录，task_dir 为
Workbench.locations(task)[0]，queue_root 为工作台根目录或其 jobqueue 目录。
无目录时只用 case_state 内的缓存。所有几何计算使用 mil，频率 GHz，时间 ps。
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from html import escape
import json
import math
from pathlib import Path
import re
import sys

from board_native import is_ground_net
import antipad_extract
from antipad_extract import _point_in_poly, _dist_point_to_segment
import ground_patch
import layer_names
import opt_curves
import round_curves
import round_plots
import scoring
from project_paths import task_folder_name

EDGE = 26.56
RL = "#03639b"
IL = "#a64012"
TEAL = "#00766b"


def _esc(value):
    return escape(str(value), quote=True)


# 轮廓求交和插值会相乘两个坐标差，为中间积保留浮点余量。
_MAX_INPUT = math.sqrt(sys.float_info.max) / 16


def _finite(x):
    try:
        value = float(x) if type(x) in (int, float) else None
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value is not None and math.isfinite(value) else None


def _num(x):
    value = _finite(x)
    return value is not None and abs(value) <= _MAX_INPUT


def _mil(x, unit):
    value = _finite(x)
    if value is None or unit not in ("mil", "mm"):
        return None
    return _finite(value / .0254) if unit == "mm" else value


def _fmt(x):
    return f"{x:.6f}".rstrip("0").rstrip(".")


def _same(x, y):
    return _num(x) and _num(y) and math.isclose(x, y, rel_tol=0, abs_tol=1e-4)


def _series(task):
    best = task.get("best") or {}
    if not isinstance(best.get("version"), str) or not best["version"].strip():
        raise ValueError("缺有效工程最佳轮 task.best")
    rows = scoring.current_rounds(task)
    if not rows or not isinstance(rows[0].get("version"), str) or not rows[0]["version"].strip():
        raise ValueError("当前系列缺 T0 基线")
    hits = [r for r in rows if r.get("version") == best["version"]]
    if len(hits) != 1:
        raise ValueError("当前系列最佳版本缺失或有歧义")
    final = hits[0]
    if type(final["number"]) is not int or final["number"] < 0:
        raise ValueError("最佳工程轮编号无效")
    for key in ("number", "cycleId"):
        if key in best and best[key] != final.get(key, 1):
            raise ValueError(f"最佳轮 {key} 冲突")
    if any(x.get("verified") is False for x in (best, final, rows[0])):
        raise ValueError("工程轮未经核验")
    if sum(r.get("version") == rows[0]["version"] for r in rows) != 1:
        raise ValueError("T0 版本有歧义")
    return rows, final


def _submission(row):
    value = row.get("submission")
    return value if isinstance(value, dict) else {}


def _submission_conflict(row):
    submission = _submission(row)
    if "submission" in row and not isinstance(row["submission"], dict):
        return "submission"
    for field in ("version", "cycleId", "number"):
        expected = row.get(field, 1)
        if field in submission and (type(submission[field]) is not type(expected)
                                    or submission[field] != expected):
            return field
    key = None
    for source in (row, submission):
        for field in ("plotKey", "intentId", "key"):
            if field not in source:
                continue
            value = source[field]
            if not isinstance(value, str) or not value.strip() or key is not None and key != value:
                return field
            key = value
    return ""


def _chain(rows, final, notes):
    chain = []
    seen = set()
    row = final
    while row is not rows[0]:
        seen.add(row["version"])
        chain.append(row)
        submitted = _submission(row).get("baseVersion")
        base = row.get("baseVersion") or submitted
        if "baseVersion" in _submission(row) and submitted != base:
            notes.append(f"待核：{row['version']} 的 baseVersion 与提交记录冲突")
            return []
        hits = [r for r in rows if base and r.get("version") == base]
        if (not isinstance(base, str) or not base.strip() or len(hits) != 1 or base in seen
                or type(hits[0].get("number")) is not int or hits[0]["number"] >= row["number"]):
            notes.append(f"待核：{row['version']} 的 baseVersion 断链、成环或有歧义，无法统计净改动")
            return []
        row = hits[0]
    return reversed(chain)


def _point(v):
    return isinstance(v, (tuple, list)) and len(v) == 2 and all(map(_num, v))


def _geometry(layer, axis):
    p, n = axis.get("p"), axis.get("n")
    pitch = axis.get("pitchMm", layer.get("pitchMm"))
    pitch_mil = _mil(pitch, "mm")
    if (any(v is not None and (not _num(v) or v < 0) for v in (axis.get("r"), axis.get("nfpMil")))
            or (pitch is not None and (not _num(pitch_mil) or pitch_mil < 0))
            or any(v is not None and not _point(v) for v in (p, n))):
        return None
    for field in ("pads", "voids"):
        items = layer.get(field, [])
        if not isinstance(items, (list, tuple)) or any(not isinstance(x, dict) for x in items):
            return None
    for void in layer.get("voids", []):
        points = void.get("points", [])
        if not isinstance(points, (list, tuple)) or not all(map(_point, points)):
            return None
    if any(pad.get(k) is not None and (not _num(pad[k]) or k in ('r', 'drillR') and pad[k] < 0)
           for pad in layer.get("pads", []) for k in ("x", "y", "r", "drillR")):
        return None
    if not (_point(p) and _point(n)):
        return dict(pitchMil=pitch_mil, source="pitchMm")
    pads = [pad for pad in layer.get("pads", [])
            if _point([pad.get("x"), pad.get("y")])]
    grounds = [pad for pad in pads if is_ground_net(pad.get("net")) and not pad.get("sig")]
    contours = []
    for void in layer.get("voids", []):
        points = void.get("points", [])
        if len(points) < 3:
            continue
        polygon = [*points, points[0]]
        if any(_point_in_poly(*center, polygon) for center in (p, n)):
            contours.append(polygon)
    result = dict(p=p, n=n, pitchMil=math.dist(p, n), source="坐标", grounds=grounds,
                  contours=contours)
    for side, center in (("P", p), ("N", n)):
        def distance(pad):
            return math.dist(center, (pad["x"], pad["y"]))
        result[side + "Pad"] = next((pad for pad in pads if distance(pad) < 1e-6), {})
        if grounds:
            g = min(grounds, key=distance)
            result[side] = dict(distanceMil=distance(g), id=g.get("id"), xy=[g["x"], g["y"]],
                                drilled=_num(g.get("drillR")) and g["drillR"] > 0)
    return result


def _unit(value):
    key = value.strip().lower() if isinstance(value, str) else ""
    return "mil" if key == "mils" else key


def _parts(adj):
    if not isinstance(adj, dict):
        yield dict(layer="", invalid=True)
        return
    parts = adj.get("perLayer", [adj])
    invalid = "perLayer" in adj and (
        not isinstance(parts, list) or len(parts) != 2
        or adj.get("kind", "antiPad") != "antiPad"
        or any(k in adj for k in ("layer", "beforeMil", "afterMil", "bridge"))
        or any(not isinstance(x, dict) or "perLayer" in x
               or x.get("kind", "antiPad") != "antiPad" for x in parts))
    if "perLayer" in adj and not invalid:
        top = _unit(adj["unit"]) if adj.get("unit") is not None else None
        # 与工作台一致：只有非空父单位能覆盖子层的显式 null。
        units = [top if top is not None and x.get("unit") is None
                 else _unit(x.get("unit", "mil")) for x in parts]
        invalid = (top not in (None, "mil", "mm")
                   or any(u not in ("mil", "mm") or top is not None and u != top for u in units))
        parts = [dict(x, unit=u) for x, u in zip(parts, units)]
    if not isinstance(parts, list) or not parts:
        parts = [{}]
    elif invalid and any(adj.get(k) for k in ("physicalLayers", "layers", "layer")):
        parts = [{}, *parts]
    for part in parts:
        if not isinstance(part, dict):
            part = {}
        part = {**adj, **part}
        names = part.get("physicalLayers") or part.get("layers") or part.get("layer")
        if isinstance(names, str):
            names = re.split(r"[,，、；;]|\+(?=\s*[Ll]\d)", names)
        if not isinstance(names, (list, tuple)) or not all(isinstance(n, str) for n in names):
            names = []
        for name in names or [""]:
            yield dict(part, layer=name.strip(), invalid=invalid)


def _shape(bridge, shape):
    if bridge or shape in ("跑道", "跑道形", "racetrack", "oblong"):
        return "跑道"
    return "双圆" if not shape or shape in ("双圆形", "doubleCircle") else str(shape)


def _full_bridge(geom, radius):
    """仅在共用轮廓的桥段两侧均等宽时抵消加桥。缺证据时保留登记改动。"""
    contours = geom.get("contours", [])
    pitch = geom.get("pitchMil")
    if len(contours) != 1 or not pitch or radius <= 0:
        return False
    poly = contours[0]
    p, n = geom["p"], geom["n"]
    if not all(_point_in_poly(*center, poly) for center in (p, n)):
        return False
    ux, uy = ((b-a)/pitch for a, b in zip(p, n))
    def local(point):
        x, y = point[0]-p[0], point[1]-p[1]
        return x*ux+y*uy, y*ux-x*uy
    # 裁出两中心之间的边界线段。直线两端等宽才保证段内无凹腰。
    points = list(map(local, poly))
    crossings = []
    for (a, y), (b, z) in zip(points, points[1:]):
        if a > b:
            a, b, y, z = b, a, z, y
        if b <= 0 or a >= pitch:
            continue
        if a == b:
            if y != z:
                return False
            continue
        def height(x):
            return y + (z-y)*(x-a)/(b-a)
        lo, hi = height(max(0, a)), height(min(pitch, b))
        if lo*hi <= 0 or any(abs(abs(h)-radius) > .001 for h in (lo, hi)):
            return False
        if a <= pitch/2 < b:
            crossings.append(height(pitch/2))
    return len(crossings) == 2 and min(crossings) < 0 < max(crossings)


def _layer_matches(name, names):
    return (layer_names.candidates(name, names)
            or [x for x in names if layer_names.candidates(x, [name])])


def _same_layer(a, b, names):
    return (bool(_layer_matches(a, [b]))
            or bool(set(_layer_matches(a, names)).intersection(_layer_matches(b, names))))


def _outline(geom, axis, route):
    """改过开窗的轴只用回读值。未改的轴保留原始多边形，不把到边界的最短距离当作圆半径。"""
    radius = route.get("afterMil", axis.get("r"))
    contours = [] if route else geom.get("contours", [])
    size = None
    if contours:
        p, n = geom["p"], geom["n"]
        points = [pt for poly in contours for pt in poly]
        xs, ys = zip(*points)
        size = [max(xs) - min(xs), max(ys) - min(ys)]
        shape = "异形"
        if radius and len(contours) == 1 and _full_bridge(geom, radius):
            if all(abs(_dist_point_to_segment(*pt, *p, *n)[0] - radius) < .02 for pt in points):
                shape = "跑道"
        elif len(contours) == 2:
            # 两个独立圆必须分别与 P、N 同心且等径。
            circles = sorted(contours, key=lambda poly: math.dist(p, poly[0]))
            distances = [math.dist(c, pt) for c, poly in zip((p, n), circles) for pt in poly]
            if min(map(len, circles)) >= 9 and max(distances) - min(distances) < .002:
                radius = sum(distances) / len(distances)
                shape = "双圆"
        if shape == "异形":
            radius = None
    elif route:
        shape = route["shape"]
    elif axis.get("bridge") is True or axis.get("shape") or axis.get("bridge") is False:
        shape = _shape(axis.get("bridge"), axis.get("shape"))
    else:
        shape = "待核" if radius else "—"
    pitch = geom.get("pitchMil")
    if radius and shape == "跑道" and pitch:
        size = [pitch + 2 * radius, 2 * radius]
    elif radius and shape == "双圆":
        size = [2 * radius, 2 * radius]
    return dict(shape=shape, radiusMil=radius, sizeMil=size, contours=contours)


def _layer_rows(layers, groups, uncertain, uncertain_layers, *, native=False):
    """每一行是一个物理层的一个孔轴，包含未调整及恢复到原尺寸的层。"""
    output = []
    names = [layer["name"] for layer in layers]
    by_layer = {}
    for (name, index), group in groups.items():
        if (name, index) in uncertain or name in uncertain_layers:
            continue
        matches = _layer_matches(name, names)
        if native and len(matches) != 1:
            continue
        by_layer.setdefault(matches[0] if matches else name, {})[index] = group
    if not native:
        layers = [*layers, *(dict(name=name) for name in [*by_layer, *sorted(uncertain_layers)]
                              if name not in names)]
    for layer in layers:
        name = layer["name"]
        axes = layer.get("axes")
        known = by_layer.get(name, {})
        pending = dict(layer=name, axis="", pending=True)
        if (names.count(name) > 1 or not native and name in uncertain_layers
                or axes is not None and (not isinstance(axes, (list, tuple)) or not axes)):
            if pending not in output:
                output.append(pending)
            continue
        if not axes and not known:
            output.append(pending)
            continue
        options = enumerate(axes) if axes else ((i, {}) for i in known)
        for i, axis in options:
            group = known.get(i, {})
            if not isinstance(axis, dict) or (not native and (name, i) in uncertain):
                output.append(dict(pending, axis=f"轴 {i+1}"))
                continue
            geom = _geometry(layer, axis) if axes else group.get("geometry")
            if geom is None:
                output.append(pending)
                continue
            if native:
                # 原生层表可能比预览多出孔轴。仅对唯一对应轴补用已登记的 NFP。
                hits = [g for g in known.values() if all(geom.get(s) is not None
                        and geom[s] == g["geometry"].get(s) for s in ("p", "n"))]
                group = hits[0] if len(hits) == 1 else {}
            params = group.get("params", {})
            route = {} if native else params.get("routekeepout", {})
            nfp = axis.get("nfpMil")
            pair = axis.get("nfpPairMil")
            if not (isinstance(pair, list) and len(pair) == 2
                    and all(d is None or _num(d) and d >= 0 for d in pair)):
                pair = None
            if "nfp" in params and (not native or nfp is None and pair is None):
                nfp, pair = params["nfp"]["afterMil"], None
            grounds = sorted({(pad["x"], pad["y"]) for pad in geom.get("grounds", [])
                              if not pad.get("pin") and (pad.get("drillR") or
                              _num(pad.get("span")) and pad["span"] > 0)})
            label = axis.get("label") or group.get("axis") or ""
            if axes and len(axes) > 1 and sum(a.get("label") == label for a in axes if isinstance(a, dict)) != 1:
                label = f"{label} {i+1}".strip()
            output.append(dict(layer=name, axis=label, multiple=len(axes or known) > 1, pending=False,
                               pitchMil=geom.get("pitchMil"), p=geom.get("p"), n=geom.get("n"),
                               grounds=grounds, nfpMil=nfp, nfpPairMil=pair,
                               **_outline(geom, axis, route)))
    return output


def prepare_geometry(root, task):
    """仅在用户导出已归档任务时按需异步读取最佳工程。"""
    if task.get("phase") != 5:
        raise ValueError("请先选择已归档任务")
    _, final = _series(task)
    return antipad_extract.final_geometry(root, task, final, prepare=True)["state"]


def _resolve_geometry(rows, final, layers, notes, owners, state, snapshot):
    # 每个轴单独维护执行尺寸，只有唯一匹配才推进该轴的状态。
    groups = {}
    patches = []
    uncertain = set()
    uncertain_layers = set()
    raw = layers if isinstance(layers, (list, tuple)) else [None]
    layers = [dict(layer, name=layer["name"].strip()) for layer in raw
              if isinstance(layer, dict) and isinstance(layer.get("name"), str) and layer["name"].strip()]
    incomplete = len(raw) != len(layers)
    if incomplete:
        notes.append("待核：几何层记录或层名无效，已隔离")
    names = [layer["name"] for layer in layers]
    geometry_names = names
    # 先收集整条链的完整层名，避免先遇到短名时过早确认归属。
    chain = []
    inferred = {}
    full_names = {}
    def register(name):
        token = layer_names._parts(name.casefold())
        if token and (token[0] or token[2]):
            full_names.setdefault(token[1], set()).add(token)
            return token

    for name in names:
        register(name)
    def unresolved():
        return [], (_layer_rows(snapshot, {}, set(), set(), native=True) if snapshot else
                    [dict(layer=name, axis="", pending=True) for name in dict.fromkeys(names)])

    lineage = list(_chain(rows, final, notes))
    if final is not rows[0] and not lineage:
        return unresolved()
    for row in lineage:
        adj = row.get("adjustment") or _submission(row).get("adjustment")
        if not adj:
            notes.append(f"待核：{row['version']} 缺登记改动")
            return unresolved()
        ownership = _ownership(state, owners, row, final)
        _, _, competitor, conflict = ownership
        if competitor and not conflict:
            # 同键时，改动链和曲线均须由本轮存档独立证明归属。
            conflict = _sources(state, ownership, row, final, None, None, None)[-1]
        if conflict:
            notes.append(f"待核：{row['version']} 提交记录 {conflict}，涉及层待核")
        # 补铜按实际中轴和原地网登记，没有可对应的孔轴或开窗半径。
        if isinstance(adj, dict) and adj.get("kind") == "groundPatch":
            if not conflict:
                try:
                    task = state["task"]
                    patch = ground_patch.validate(adj, task["frozenValues"], task)
                except (ValueError, TypeError, KeyError, OverflowError):
                    notes.append(f"待核：{row['version']} 补铜回读或冻结配置无效")
                    continue
                for part in patch["perLayer"]:
                    patches.append(dict(kind="groundPatch", version=row["version"], routeLayer=patch["routeLayer"],
                                        groundNet=patch["groundNet"], **part))
            continue
        parts = list(_parts(adj))
        chain.append((row, parts, conflict))
        for part in parts:
            name = part["layer"]
            token = register(name)
            if token and not layer_names.candidates(name, names):
                inferred.setdefault(token, name)
    # 多个全名共享层号时，短名几何不能证明属于其中任何一层。
    # 移除该短名，防止精确命中遮蔽歧义。唯一全名仍可复用短名几何。
    def ambiguous_short(name):
        token = layer_names._parts(name.casefold())
        return token and not token[0] and not token[2] and len(full_names.get(token[1], ())) > 1

    layers = [layer for layer in layers if not ambiguous_short(layer["name"])]
    names = [layer["name"] for layer in layers]
    for name in inferred.values():
        if not _layer_matches(name, names):
            layers.append({"name": name})
            names.append(name)
    aliases = {}
    for row, parts, conflict in chain:
        if "perLayer" in parts[0] and not any(p["invalid"] for p in parts):
            if len(parts) != 2 or _same_layer(parts[0]["layer"], parts[1]["layer"], names):
                for part in parts:
                    part["invalid"] = True
        for part in parts:
            name = part["layer"]
            if part["invalid"]:
                notes.append(f"待核：{name} {row['version']} adjustment/perLayer 结构、单位或物理层无效")
            if incomplete and not _layer_matches(name, geometry_names):
                notes.append(f"待核：{name} 无法对应有效几何层")
                if name:
                    continue
            matches = _layer_matches(name, names)
            if not name or len(matches) > 1:
                notes.append(f"待核：{name} 物理层缺失或有歧义")
                if not name:
                    return unresolved()
                uncertain_layers.update(matches)
                continue
            if not matches:
                token = layer_names._parts(name.casefold())
                canonical = "L" + token[1] if token and not token[0] and not token[2] else name
                name = aliases.setdefault(token or name.casefold(), canonical)
            layer = layers[names.index(matches[0])] if matches else {"name": name}
            name = layer["name"]
            if conflict or part["invalid"]:
                uncertain_layers.add(name)
            if name in uncertain_layers:
                continue
            kind = part.get("kind", "antiPad")
            route = isinstance(kind, str) and kind.lower() in ("antipad", "routekeepout")
            kind = "routekeepout" if route else kind
            unit = _unit(part.get("unit", "mil"))
            before, after = (_mil(part.get(k), unit) for k in ("beforeMil", "afterMil"))
            valid = (kind in ("routekeepout", "nfp") and _num(before) and _num(after)
                     and _num(after-before) and after > 0 and (before > 0 if route else before >= 0)
                     and (route or not part.get("bridge"))
                     and all(isinstance(part[k], bool) for k in ("bridge", "beforeBridge") if k in part))
            hints = {k: part[k] for k in ("axisLabel", "axisId", "axis", "label")
                     if part.get(k) is not None}
            axes = layer.get("axes", [])
            if "axes" in layer and (not isinstance(axes, (list, tuple)) or not axes):
                uncertain_layers.add(name)
                notes.append(f"待核：{name} {row['version']} 轴集合无效，整层待核")
                continue
            if any(not isinstance(a, dict) or "label" in a and (
                    not isinstance(a["label"], str) or not a["label"].strip()) for a in axes):
                uncertain_layers.add(name)
                notes.append(f"待核：{name} {row['version']} 轴标签无效，整层待核")
                continue
            options = list(enumerate(axes))
            index = part.get("axisIndex")
            if (any(type(v) not in (str, int) or not str(v).strip() for v in hints.values())
                    or "axisIndex" in part and (type(index) is not int or index < 0)):
                options = []
            elif not axes:
                hint = next(iter(hints.values()), index)
                options = [(index if index is not None else hint,
                            {"label": str(hint) if hint is not None else "",
                             "pitchMm": part.get("pitchMm", layer.get("pitchMm"))})]
                if len(set(hints.values())) > 1:
                    options = []
            elif hints or index is not None:
                if index is not None:
                    options = [(i, a) for i, a in options if i == index]
                for field, value in hints.items():
                    attr = {"axisId": "id", "axisLabel": "label"}.get(field)
                    # 旧归档可能只存 label 或 id。存在对应字段时优先按本字段核对。
                    if attr and any(a.get(attr) is not None for a in axes):
                        options = [(i, a) for i, a in options if a.get(attr) == value]
                    else:
                        options = [(i, a) for i, a in options if value in (a.get("label"), a.get("id"))]
            if not options:
                uncertain_layers.add(name)
                notes.append(f"待核：{name} {row['version']} 轴标识无效或冲突，整层待核")
                continue
            if len(options) > 1 and valid and not hints and index is None:
                # 已失去尺寸依据的轴也可能是本步目标，不能仅凭尺寸排除。
                if any((name, i) in uncertain for i, _ in options):
                    uncertain_layers.add(name)
                    notes.append(f"待核：{name} {row['version']} 前序轴尺寸不确定")
                    continue
                def current(i, axis):
                    params = groups.get((name, i), {}).get("params", {})
                    baseline = axis.get("r") if route else axis.get("nfpMil") if kind == "nfp" else None
                    return params.get(kind, {}).get("afterMil", baseline)
                options = [(i, a) for i, a in options if _same(current(i, a), before)]
            if not valid:
                notes.append(f"待核：{name} {row['version']} 登记参数、尺寸、单位或换算差值无效")
                if axes and len(options) == 1:
                    uncertain.add((name, options[0][0]))
                else:
                    uncertain_layers.add(name)
                continue
            if len(options) != 1:
                uncertain_layers.add(name)
                reason = "无候选"
                if options:
                    labels = []
                    for i, axis in options:
                        labels.append(axis.get("label") or f"轴 {i+1}")
                    reason = "存在歧义，以下轴的最终改动均待核：" + "、".join(labels)
                notes.append(f"待核：{name} {row['version']} 无法唯一匹配孔组轴，{reason}")
                continue
            i, axis = options[0]
            key = (name, i)
            if key in uncertain:
                continue
            if key not in groups:
                geometry = _geometry(layer, axis)
                if geometry is None:
                    notes.append(f"待核：{name} 几何尺寸或坐标无效")
                    if axes:
                        uncertain.add(key)
                    else:
                        uncertain_layers.add(name)
                    continue
                groups[key] = dict(layer=name, axis=axis.get("label") or (f"轴 {i+1}" if len(axes)>1 else ""),
                                   geometry=geometry, radiusMil=axis.get("r"), params={})
            params = groups[key]["params"]
            if kind in params and not _same(params[kind]["afterMil"], before):
                uncertain.add(key)
                notes.append(f"待核：{name} {kind} 回读尺寸不连续")
                continue
            item = params.setdefault(kind, dict(beforeMil=before))
            delta = after-item["beforeMil"]
            if not _num(delta):
                uncertain.add(key)
                notes.append(f"待核：{name} 累计差值无效")
                continue
            item.update(afterMil=after, deltaMil=delta)
            if route:
                geom = groups[key]["geometry"]
                if "beforeBridge" not in item:
                    item["beforeBridge"] = _full_bridge(geom, before)
                    if not item["beforeBridge"] and (axis.get("bridge") or part.get("beforeBridge")):
                        notes.append(f"{name} 基线桥接标志与轮廓冲突或缺少轮廓证明，保留登记改动")
                old = item["beforeBridge"]
                item.setdefault("beforeShape", _shape(old, part.get("beforeShape", axis.get("shape"))))
                bridge = bool(part.get("bridge", item.get("bridge", old)))
                shape = part.get("afterShape", part.get("shape"))
                if shape is None and "bridge" not in part:
                    shape = item.get("shape", item["beforeShape"])
                item.update(bridge=bridge, shape=_shape(bridge, shape))
    resolved = _layer_rows(snapshot or layers, groups, uncertain, uncertain_layers, native=bool(snapshot))
    changes = []
    for key, group in groups.items():
        if key in uncertain or key[0] in uncertain_layers:
            continue
        params = group["params"]
        for k, item in list(params.items()):
            if (_same(item["beforeMil"], item["afterMil"])
                    and item.get("beforeBridge") == item.get("bridge")
                    and item.get("beforeShape") == item.get("shape")):
                del params[k]
        if params:
            changes.append(group)
    return changes + patches, resolved


def _folders(task, ticket, storage_root, task_dir, queue_root):
    ident = task.get("id", "")
    if not task_dir and storage_root and re.fullmatch(r"[\w-][\w.-]*", ident):
        task_dir = Path(storage_root) / "tasks" / task_folder_name(task)
    if not isinstance(ticket, str) or not re.fullmatch(r"[\w-]{1,100}", ticket):
        return
    if task_dir:
        yield Path(task_dir).absolute() / "measurements" / ticket
    if queue_root or storage_root:
        root = Path(queue_root or storage_root).absolute()
        yield (root if root.name == "jobqueue" else root / "jobqueue") / ticket / "result"


def _frequency(path, ports, expected):
    ip, inn, op, on = opt_curves.port_indices(ports)
    digest = sha256()
    with opt_curves.sweep(path, digest) as (_, sweep):
        points = [[f, round_curves._db(opt_curves.differential(s, ip, inn, ip, inn)),
                   round_curves._db(opt_curves.differential(s, op, on, ip, inn))] for f, s in sweep]
    if expected and digest.hexdigest() != expected:
        raise ValueError("S4P 摘要不符")
    return points


def _records(*items):
    # 提交和曲线封装可交替嵌套。按对象去重以兼容内存中的循环引用。
    pending = list(reversed(items))
    seen = set()
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        if isinstance(item, (list, tuple)):
            # 非法容器只用于追溯归属，绝不作为有效封装。
            seen.add(id(item))
            pending.extend(item)
        elif isinstance(item, dict):
            seen.add(id(item))
            yield item
            pending.extend((item.get("plots"), item.get("submission")))


def _keys(records):
    return [r[k] for r in records for k in ("intentId", "plotKey", "key") if r.get(k) is not None]


def _owners(state):
    # view 先读工程全历史，再读同任务计划。optimizer._brief 仅保留 intentId。
    task = state["task"]
    owners = {}
    def add(row, plan=None):
        for key in _keys(_records(row)):
            if isinstance(key, str) and key.strip():
                owners.setdefault(key, []).append((row, plan))

    for row in task["rounds"]:
        if isinstance(row, dict):
            add(row)
    plans = state.get("optimizations") or []
    if isinstance(plans, dict):
        plans = [plans.get(task.get("id"))]
    if isinstance(plans, (list, tuple)):
        for plan in plans:
            if not isinstance(plan, dict) or plan.get("id") != task.get("id"):
                continue
            rounds = plan.get("rounds")
            if not isinstance(rounds, (list, tuple)):
                continue
            for row in rounds:
                if isinstance(row, dict):
                    add(row, plan)
    return owners


def _identity_conflict(records):
    # optimizer._proof 将队列数字作业号转成提交记录中的字符串。
    for field in ("jobId", "baseVersion"):
        values = [r[field] for r in records if r.get(field) is not None]
        if field == "jobId":
            values = list(map(str, values))
        if any(v != values[0] for v in values):
            return field
    return ""


def _competitor(owners, row, key, records):
    for other, plan in owners.get(key, ()):
        if other is row:
            continue
        if plan is not None:
            # real 的评分结果同步到工程轮，同轮镜像不算第二个所有者。
            if (plan.get("mode") == "real" and other.get("version") == row.get("version")
                    and plan.get("cycle", row.get("cycleId", 1)) == row.get("cycleId", 1)
                    and all(other.get(k, row.get(k, 1)) == row.get(k, 1) for k in ("cycleId", "number"))
                    and all(v == key for v in _keys(_records(other)))
                    and not _identity_conflict([*records, *_records(other)])):
                continue
        elif row.get("plotKey") == key:
            # 回退键或自身矛盾且无档案的声明不能抢占明确的工程键。
            if other.get("plotKey") != key or (_submission_conflict(other) and not other.get("plotHash")):
                continue
        return other


def _ownership(state, owners, row, final):
    records = list(_records(row, state["task"]["best"] if row is final else None))
    ids = _keys(records)
    key = ids[0] if ids else None
    conflict = _submission_conflict(row) or _identity_conflict(records)
    if ids and (not isinstance(key, str) or not key.strip() or any(v != key for v in ids)):
        return records, None, None, "本轮或 task.best 的 intentId / submission.intentId / plotKey / key 冲突"
    if conflict:
        return records, None, None, f"{conflict} 与本轮冲突"
    plots = state.get("roundPlots", {})
    entry = plots.get(key) if isinstance(plots, dict) else None
    cache = entry.get("plots", entry) if isinstance(entry, dict) else None
    if key:
        for claimed in owners:
            owner = plots.get(claimed) if isinstance(plots, dict) else None
            if claimed != key and not (cache is not None and isinstance(owner, dict)
                                       and owner.get("plots", owner) is cache):
                continue
            other = _competitor(owners, row, claimed, records)
            if other:
                return records, key, other, ""
    return records, key, None, ""


def _sources(state, ownership, row, final, storage_root, task_dir, queue_root):
    task = state["task"]
    records, key, competitor, conflict = ownership
    if conflict or not key:
        return [], {}, [], conflict
    plots = state.get("roundPlots", {})
    if not isinstance(plots, dict):
        return [], {}, [], "roundPlots 缓存结构无效"
    entry = plots.get(key, {})
    if not isinstance(entry, dict) or not isinstance(entry.get("plots", entry), dict):
        return [], {}, [], "缓存结构无效"
    cache = entry.get("plots", entry)
    # view 按全历史取首份。只有本轮或最佳轮自身的摘要能独立绑定复用键。
    rounds = [r for r in task["rounds"] if isinstance(r, dict)]
    bound = row.get("plotHash") or (row is final and task["best"].get("plotHash"))
    if competitor and not bound:
        return [], {}, [], f"曲线键 {key} 或缓存归属与 {competitor.get('version')} 串轮冲突"
    # 工作台的 s4p/tdr 布尔值仅表示可用性。带归属的来源记录才参与核对。
    sources = state.get("plotSources", {})
    if not isinstance(sources, dict):
        if row is final or key in _keys(_records(sources)) or any(
                c.get("version") == row["version"] for c in _records(sources)):
            return [], {}, [], "plotSources 结构无效"
        sources = {}
    versions = {r["version"] for r in rounds if isinstance(r.get("version"), str)}
    foreign = {k for r in rounds if r is not row for k in _keys(_records(r))
               if isinstance(k, str) and k != key}
    # 直接声明与按键索引的声明分别核对，归属可出现在任意深度。
    direct = list(_records(sources))
    def belongs(claims, outer=None):
        keys = _keys(claims)
        labels = [c["version"] for c in claims if c.get("version") is not None]
        if outer in (key, row["version"]):
            return True
        # 其他轮的错误声明不能撤销独立的 T0 基线。
        if row is not final and (outer in foreign or outer in versions
                                 or any(k in foreign for k in keys if isinstance(k, str))
                                 or final["version"] in labels):
            return False
        return (key in keys or row["version"] in labels
                or outer is None and row is final and not keys and not labels)

    if belongs(direct):
        records.extend(direct)
    for outer, source in sources.items():
        if outer in ("submission", "plots"):
            continue
        claims = list(_records(source))
        if not belongs(claims, outer):
            continue
        if not isinstance(source, dict):
            return [], {}, [], f"plotSources 的 {outer} 结构无效"
        if (outer in foreign or outer in versions and outer != row["version"]
                or any(c.get("version") not in (None, row["version"]) for c in claims)
                or any(k != key for k in _keys(claims))):
            return [], {}, [], f"plotSources 的 {outer} 占用曲线键 {key}，串轮冲突"
        records.extend(claims)
    records.extend(_records(entry))
    if any(field in record and not isinstance(record[field], dict)
           for record in records for field in ("submission", "plots")):
        return [], {}, [], "提交、缓存或 plotSources 的 submission / plots 结构无效"
    expected = dict(key=key, intentId=key, plotKey=key, task=task.get("id"),
                    version=row["version"], number=row["number"], cycleId=row.get("cycleId", 1))
    for record in records:
        for field, value in expected.items():
            if record.get(field) is not None and record[field] != value:
                return [], {}, [], f"task.best、提交、缓存或 plotSources 的 {field} 与本轮冲突"
        if record.get("source") == "mock":
            return [], {}, [], "模拟缓存，未作为工程曲线使用"
    conflict = _identity_conflict(records)
    if conflict:
        return [], {}, [], f"提交、缓存或 plotSources 的 {conflict} 与本轮冲突"
    archive_hashes = [r["plotHash"] for r in records if r.get("plotHash") is not None]
    if archive_hashes:
        # 与 round_plots.save 的字段顺序和 JSON 编码保持一致。内联摘要不属于自身载荷。
        payload = {k: v for k, v in cache.items() if k != "plotHash"}
        try:
            raw = json.dumps(dict(task=task.get("id"), key=key, plots=payload),
                             allow_nan=False, separators=(",", ":")).encode()
        except (TypeError, ValueError, OverflowError):
            return [], {}, [], "plotHash 冲突，缓存无法按存档格式编码"
        actual = sha256(raw).hexdigest()
        if any(value != actual for value in archive_hashes):
            return [], {}, [], "plotHash 与实际曲线存档摘要冲突"
    return list(_folders(task, key, storage_root, task_dir, queue_root)), cache, records, ""


def _valid_points(points, freq):
    width = 3 if freq else 2
    return (isinstance(points, (tuple, list))
            and all(isinstance(p, (tuple, list)) and len(p) == width and _num(p[0])
                    and all(v is None or _num(v) for v in p[1:]) for p in points)
            and all(a[0] < b[0] for a, b in zip(points, points[1:])))


def _read(folders, cache, row, records, kind, label, notes, conflict, best, reused):
    if conflict:
        return [], conflict
    freq = kind == "frequency"
    filename = "channel.s4p" if freq else "Diff1_TDR.csv"
    key = "curveHash" if freq else "tdrHash"
    def reject(reason):
        message = f"{filename} {reason}，已禁用原始曲线与缓存"
        notes.append(f"{label} {message}")
        return [], message
    hashes = [d[key] for d in records if d.get(key) is not None]
    expected = hashes[0] if hashes else None
    if any(h != expected for h in hashes):
        return reject(f"{key} 与本轮记录冲突")
    if hashes and (not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected)):
        return reject(f"{key} 格式无效")
    for folder in folders:
        path = folder / filename
        try:
            if not path.is_file():
                continue
            # 重键时 plotHash 只证明采样存档，不能证明同目录下的原文件。
            if reused and not expected:
                notes.append(f"{label} {filename} 重键缺 {key}，保留已核验采样缓存")
                break
            if path.resolve() != path or path.stat().st_nlink != 1:
                return reject("文件来源冲突")
            if expected and round_plots._digest(path) != expected:
                if reused:
                    notes.append(f"{label} {filename} 重键 {key} 与原始文件摘要冲突，跳过该文件")
                    continue
                return reject(f"{key} 与原始文件摘要冲突")
            if freq:
                points = _frequency(path, cache.get("ports") or row.get("ports"), expected)
            else:
                points = list(round_curves._samples(path))
                if expected and sha256(path.read_bytes()).hexdigest() != expected:
                    return reject("tdrHash 与原始文件摘要冲突")
            if points:
                if not _valid_points(points, freq):
                    return reject("曲线点无效")
                return points, filename + " 原始全量"
        except (OSError, TypeError, ValueError, OverflowError, RuntimeError):
            return reject("无法解析或摘要不符")
    # 原文件摘要不能由采样点复算。仅有 best 摘要的旧式任务键封装仍可按归属展示。
    if expected and not any(d.get("plotHash") for d in records):
        legacy = (len(hashes) == 1 and best is not None and best.get(key) == expected
                  and any(d.get("plots") is cache and d.get("task") and d.get("key")
                          for d in records))
        if not legacy:
            return reject(f"{key} 缺原始文件及可信 plotHash 绑定")
        notes.append(f"{label} {filename} 旧归档仅按任务和曲线键展示采样，未核验 {key}")
    points = cache.get(kind) or []
    if not _valid_points(points, freq):
        notes.append(f"{label} {filename} 绘图缓存格式无效")
        return [], "缺数据"
    return points, "基于绘图采样缓存" if points else "缺数据"


def _frequency_stats(points, label, notes, config):
    start, edge, stop = (config.get(k) for k in ("起始频率", "分界频率", "截止频率"))
    if not (all(_num(x) for x in (start, edge, stop)) and 0 <= start < edge < stop):
        start, edge, stop = 0, EDGE, 40
    bands = [(start, edge), (edge, stop)]
    mask = config.get("主频段门限")
    mask = mask if _num(mask) and mask < 0 else -15
    end = points[-1][0] if points else 0
    if points and end < stop:
        notes.append(f"{label} 数据未达{_fmt(stop)}G，截止 {_fmt(end)} GHz")
    if any(_num(y) and y > 0 for _, *ys in points for y in ys):
        notes.append(f"{label} 存在异常正 dB，图形裁剪至 0 dB，标注保留实值")
    peaks = []
    for lo, hi in bands:
        peaks.append(max(([x, r] for x, r, _ in points if lo <= x <= hi and _num(r)),
                         default=None, key=lambda pt: pt[1]))
    il = None
    interpolated = False
    for i, (x, _, y) in enumerate(points):
        if abs(x-edge) <= 1e-12:
            il = y if _num(y) else None
            break
        if x > edge:
            if i and _num(y) and _num(points[i-1][2]):
                a, _, b = points[i-1]
                il = _finite(b + (y-b)*((edge-a)/(x-a)))
                interpolated = True
            break
    return dict(end=end, peaks=peaks, il=il, interpolated=interpolated, bands=bands, mask=mask)


def build_final_report_data(case_state: dict, *, storage_root=None, task_dir=None, queue_root=None) -> dict:
    task = case_state.get("task") or {}
    try:
        rows, final = _series(task)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return dict(ok=False, status="invalid", error=str(exc), notes=[])
    archive = (task.get("automation") or {}).get("archive") or {}
    notes = []
    for index, record in enumerate(task["rounds"]):
        if not isinstance(record, dict) or not isinstance(record.get("version"), str) or not record["version"].strip():
            notes.append(f"待核：历史记录索引 {index} 版本无效")
    if archive.get("version") and archive["version"] != final["version"]:
        notes.append(f"归档记录版本 {archive['version']}，以当前工程最佳 {final['version']} 为准")
    layers = case_state.get("antipadLayers") or task.get("layers") or []
    owners = _owners(case_state)
    cached = antipad_extract.final_geometry(queue_root, task, final)
    snapshot = cached.get("layers") or []
    if any(not isinstance(l, dict) or not isinstance(l.get("name"), str) or not l["name"].strip()
           for l in snapshot):
        snapshot = []
        notes.append("待核：最佳版原生层表无效")
    changes, final_layers = _resolve_geometry(rows, final, layers, notes, owners, case_state, snapshot)
    same = final is rows[0]
    ownership = _ownership(case_state, owners, final, final)
    folders, cache, records, conflict = _sources(
        case_state, ownership, final, final, storage_root, task_dir, queue_root)
    if conflict:
        notes.append(f"Final {conflict}，已禁用频域与 TDR 曲线")

    def read(kind):
        return _read(folders, cache, final, records, kind, "Final", notes, conflict,
                     task["best"], ownership[2] is not None)

    config = task.get("frozenValues")
    config = config if isinstance(config, dict) else {}
    target = config.get("目标差分阻抗")
    target = target if _num(target) and 0 < target <= 1000 else 90
    points, source = read("frequency")
    rl_il = dict(Final=dict(points=points, source=source, **_frequency_stats(points, "Final", notes, config)))
    points, source = read("tdr")
    valid = [p for p in points if _num(p[1])]
    tdr = dict(Final=dict(points=points, source=source, target=target,
                          low=min(valid, key=lambda p: p[1], default=None),
                          high=max(valid, key=lambda p: p[1], default=None)))

    def meta(row):
        return dict(version=row["version"], number=row["number"], cycleId=row.get("cycleId", 1))
    return dict(ok=True, status="ok", error="", id=task.get("id", ""), name=task.get("name", ""),
                finalLayers=final_layers, native=bool(snapshot), route=task.get("route", ""),
                nets=[task.get("p"), task.get("n")],
                patches=[c for c in changes if c.get("kind") == "groundPatch"],
                archive=archive, t0=meta(rows[0]), final=meta(final), same=same, changes=changes,
                rl_il=rl_il, tdr=tdr, notes=notes, generated=datetime.now().astimezone().isoformat(timespec="seconds"))



def _line(a, b, color, extra=""):
    return (f'<line x1="{a[0]:.3f}" y1="{a[1]:.3f}" x2="{b[0]:.3f}" y2="{b[1]:.3f}" '
            f'stroke="{color}" {extra}/>')


def _text(x, y, value, color="#324960", anchor="middle"):
    return f'<text x="{x}" y="{y}" fill="{color}" text-anchor="{anchor}">{_esc(value)}</text>'


def _circle(center, radius, fill, extra=""):
    return f'<circle cx="{center[0]:.3f}" cy="{center[1]:.3f}" r="{radius:.3f}" fill="{fill}" {extra}/>'


def _placeholder(message):
    return ('<svg viewBox="0 0 460 110"><rect width="460" height="110" rx="8" fill="#f2f6fa"/>'
            + _text(230, 60, message) + '</svg>')


def _dim(value):
    return "—" if value is None else _fmt(round(value, 3))


def _size(row):
    shape, radius, size = row["shape"], row["radiusMil"], row["sizeMil"]
    if shape == "异形" and size:
        return f"{_dim(size[0])} × {_dim(size[1])}  XY"
    if not radius:
        return "—"
    r = f"R{_dim(radius)}"
    if shape == "跑道" and size:
        return f"{r} · {_dim(size[0])} × {_dim(size[1])}"
    if shape == "双圆":
        return f"{r} · 2 × Ø{_dim(radius * 2)}"
    return r


def _symbol(row, cy, height):
    """按孔轴朝向缩放真实轮廓或登记的标准开窗。"""
    p, n, r = row.get("p"), row.get("n"), row.get("radiusMil")
    if not p or not n:
        return ""
    polygons = row["contours"]
    if not polygons and (not r or row["shape"] not in ("双圆", "跑道")):
        return ""
    points = [pt for poly in polygons for pt in poly] or [p, n]
    xs, ys = zip(*points)
    pad = 0 if polygons else r
    factor = min(58 / max(.001, max(xs) - min(xs) + 2 * pad),
                 height / max(.001, max(ys) - min(ys) + 2 * pad))

    def xy(point):
        return (145 + (point[0] - (min(xs)+max(xs))/2) * factor,
                cy - (point[1] - (min(ys)+max(ys))/2) * factor)

    a, b = xy(p), xy(n)
    out = [f'<g fill="#e4f4f2" stroke="{TEAL}" stroke-width="1.4">']
    if polygons:
        for poly in polygons:
            pts = " ".join(f"{x:.2f},{y:.2f}" for x, y in map(xy, poly))
            out.append(f'<polygon points="{pts}"/>')
    elif row["shape"] == "跑道":
        angle = math.degrees(math.atan2(a[1]-b[1], b[0]-a[0]))
        rad = r * factor
        out.append(f'<rect transform="translate({a[0]} {a[1]}) rotate({-angle})" '
                   f'x="{-rad}" y="{-rad}" width="{math.dist(a,b)+2*rad}" height="{2*rad}" rx="{rad}"/>')
    else:
        out.extend(_circle(c, r * factor, "#e4f4f2") for c in (a, b))
    out.append("</g>")
    out.extend(_circle(c, min(2.5, height / 7), "#174664") for c in (a, b))
    return "".join(out)


def _label(x, y, s, width, font=15, color="#203d52", weight=500):
    # 固定单元格边界，长叠层名仍完整保留在矢量文字中。
    estimate = sum(1 if ord(c) > 255 else .6 for c in str(s)) * font
    fit = f' textLength="{width}" lengthAdjust="spacingAndGlyphs"' if estimate > width else ""
    return (f'<text x="{x}" y="{y}" fill="{color}" font-weight="{weight}" '
            f'font-size="{font}"{fit}>{_esc(s)}</text>')


def _position_map(points, top, height):
    xs, ys = zip(*(point for _, point in points))
    scale = min(222 / max(1, max(xs)-min(xs)), (height-48) / max(1, max(ys)-min(ys)))
    out = []
    if any(math.dist(pt, other)*scale < 24
           for i, (_, pt) in enumerate(points) for _, other in points[i+1:]):
        return ""
    for label, (x, y) in points:
        a = 136+(x-(min(xs)+max(xs))/2)*scale
        b = top+height/2-(y-(min(ys)+max(ys))/2)*scale
        color = TEAL if label.startswith("G") else "#174664"
        out.extend([_circle((a, b), 11, color), _text(a, b+4, label, "white")])
    return '<g font-size="12" font-weight="600">' + "".join(out) + "</g>"


def _sheet(data):
    rows, patches = data["finalLayers"], data["patches"]
    groups, points, keys = [], {}, []
    for row in rows:
        if row["pending"]:
            groups.append(([row["layer"]], row, None))
            continue
        pair = tuple(tuple(row[s]) if row[s] else None for s in ("p", "n"))
        key = (pair, tuple(row["grounds"]), row["pitchMil"])
        if key not in keys:
            keys.append(key)
        code = keys.index(key) + 1
        # 仅在层数多时合并连续且完全相同的简写层，避免漏掉中间不同的层。
        if len(rows) > 15 and groups and not row["multiple"]:
            names, last, _ = groups[-1]
            x, y = (re.fullmatch(r"L(\d+)", l) for l in (names[-1], row["layer"]))
            if x and y and int(x[1])+1 == int(y[1]) and dict(row, layer=last["layer"]) == last:
                names.append(row["layer"])
                continue
        groups.append(([row["layer"]], row, code))
    loc = []
    for code, (pair, grounds, pitch) in enumerate(keys, 1):
        labels = []
        for side, xy in zip("PN", pair):
            if xy:
                label = side + (str(code) if len(keys) > 1 else "")
                points[label] = xy
                labels.append(label)
        gnames = []
        for xy in grounds:
            label = next((k for k, pt in points.items() if k.startswith("G") and xy == pt), None)
            if not label:
                label = "G" + str(1+sum(k.startswith("G") for k in points))
                points[label] = xy
            gnames.append(label)
        prefix = f"孔组 {code}　" if len(keys) > 1 else ""
        loc.append(prefix + ("/".join(labels) or "P/N") + " 孔距 " + _dim(pitch) +
                   "　·　GND Via  " + ("  ".join(gnames) or "—"))
    count = len(groups) or 1
    coord_rows = math.ceil(len(points)/3)
    fixed = 42 + len(patches)*26 + len(loc)*24 + 56
    reserve = max(142, 23*len(points)+8) if 1 < len(points) <= 8 and len(keys) == 1 and count <= 12 else 26*coord_rows
    h = max(16, min(64, (720-fixed-reserve)/count))
    font = min(16, round(h*.7, 1))
    out = ['<rect width="600" height="35" rx="3" fill="#eaf0f4"/>']
    cols = [(12, "物理层"), (116, "Route Keepout"), (248, "半径 / 外形尺寸"), (426, "NFP 直径")]
    if len(keys) > 1:
        cols.append((538, "孔组"))
    out.extend(_label(x, 23, s, 154, 14, "#355267", 600) for x, s in cols)
    y = 36
    if not groups:
        out.append(_label(12, y+31, "缺逐层几何记录，尺寸待核", 570, 16, IL))
        y += 56
    for names, row, code in groups:
        label = names[0] if len(names) == 1 else names[0]+"–"+names[-1]
        mid = y+h/2
        axis = row["axis"] if row.get("multiple") else ""
        if axis and h >= 34:
            out.append(_label(12, mid-1, label, 98, font, weight=650))
            out.append(_label(12, mid+14, axis, 98, 12, "#5a7382"))
        else:
            out.append(_label(12, mid+font*.33, label+(" "+axis if axis else ""), 99, font, weight=650))
        if row["pending"]:
            out.append(_label(125, mid+font*.33, "尺寸待核", 235, font, IL))
        else:
            def diameter(d):
                return "无" if d == 0 else "—" if d is None else "Ø"+_dim(d)
            nfp = (" / ".join(map(diameter, row["nfpPairMil"])) if row["nfpPairMil"]
                   else diameter(row["nfpMil"]))
            out.append(_symbol(row, mid, min(38, .74*h)))
            for x, s, w in [(181, row["shape"], 60), (248, _size(row), 170), (426, nfp, 103)]:
                out.append(_label(x, mid+font*.33, s, w, font))
            if len(keys) > 1:
                out.append(_label(547, mid+font*.33, code, 49, font, TEAL, 600))
        y += h
        out.append(_line((0, y), (600, y), "#d5e1e8"))
    for patch in patches:
        text = (f'{patch["layer"]}　{patch["groundNet"]} 补铜　'
                f'{_dim(patch["lengthMil"])} × {_dim(patch["widthMil"])}')
        out.append(_label(12, y+19, text, 575, 15, TEAL, 600))
        y += 26
    y += 35
    out.append(_label(10, y, "孔中心坐标", 160, 18, weight=650))
    out.append(_label(312, y, "主 P 孔为原点  ·  (X, Y)  /  mil", 275, 15, "#546d80"))
    y += 6
    for text in loc:
        out.append(_label(10, y+18, text, 580, 15, TEAL, 600))
        y += 24
    if not points:
        out.append(_label(10, y+27, "未记录孔位", 580, 15, "#546d80"))
        y += 40
    area = 722-y
    diagram = 1 < len(points) <= 8 and len(keys) == 1 and area >= max(130, 23*len(points))
    if diagram:
        diagram = _position_map(list(points.items()), y, area)
        out.append(diagram)
    for i, (label, xy) in enumerate(points.items()):
        if diagram:
            x, top, width = 310, y+(i+.5)*area/len(points)+5, 231
        else:
            x, top, width = 12+(i%3)*200, y+24+(i//3)*26, 150
        out.append(_label(x, top, label, 34, 15, TEAL if label.startswith("G") else "#174664", 650))
        out.append(_label(x+37, top, f"({_dim(xy[0])}, {_dim(xy[1])})", width, 15))
    height = max(730, y+coord_rows*26+9)
    return (f'<svg class="sheet" viewBox="0 0 600 {height}" preserveAspectRatio="xMidYMin meet" '
            'role="img" aria-label="逐层开窗、NFP 和地孔坐标">' + "".join(out) + "</svg>")


def _path(points, index, X, Y):
    commands = []
    op = "M"
    for point in points:
        if not _num(point[index]):
            op = "M"
            continue
        commands.append(f"{op}{X(point[0]):.3f},{Y(point[index]):.3f}")
        op = "L"
    return "".join(commands)


def _callouts(marks, occupied, clip):
    """在绘图区内优先选取不遮挡曲线、标记和已有标签的近邻位置。"""
    boxes = []
    out = []
    for i, (x, y, color, lines, arrow) in enumerate(marks):
        width, height = 244, 52 if len(lines) > 1 else 36

        def score(cx, cy):
            hits = sum((u, v) in occupied for u in range((cx-130)//10, (cx+130)//10+1)
                       for v in range((cy-height//2-6)//10, (cy+height//2+6)//10+1))
            overlap = any(abs(cx-a) < 256 and abs(cy-b) < 62 for a, b in boxes)
            covers = any(abs(cx-a) < 138 and abs(cy-b) < 43 for a, b, *_ in marks)
            # 两段 RL 峰值可能紧邻分界线，从左右分别引出，IL 从上方引出。
            dx, dy = ((-190, 0), (190, 0), (0, -135))[i] if clip == "frequency" else (155, -50 if not i else 50)
            return overlap, covers, hits, math.hypot(cx-x-dx, cy-y-dy)

        cx, cy = min(((a, b) for a in range(215, 746, 25) for b in range(80, 381, 20)),
                     key=lambda pos: score(*pos))
        boxes.append((cx, cy))
        left, top = cx-width//2, cy-height//2
        # 从标签靠近目标的一侧折向数据点，箭头尖端停在标记边缘。
        ax = max(left+12, min(cx+width//2-12, x))
        ay = cy + math.copysign(height//2, y-cy)
        if abs(y-cy) < height//2+16:
            ax, ay = cx + math.copysign(width//2, x-cx), cy
        bx, by = (ax+x)/2, ay
        if abs(ax-x) < 16:
            ax = cx-35 if x >= cx else cx+35
            bx, by = x, ay + math.copysign(18, y-ay)
        length = math.hypot(x-bx, y-by) or 1
        tx, ty = x-5*(x-bx)/length, y-5*(y-by)/length
        out += [f'<g class="callout" font-weight="bold"><defs><marker id="tip-{clip}-{i}" '
                'markerWidth="7" markerHeight="7" refX="6" refY="3" orient="auto">'
                f'<path d="M0,0L6,3L0,6Z" fill="{color}"/></marker></defs>',
                f'<polyline points="{ax},{ay} {bx},{by} {tx},{ty}" stroke="{color}" '
                f'fill="none" stroke-width="1.6" marker-end="url(#tip-{clip}-{i})"/>',
                f'<rect x="{left}" y="{top}" width="{width}" height="{height}" rx="8" '
                f'fill="white" stroke="{color}"/>']
        for j, line in enumerate(lines):
            out.append(_text(cx, cy+5+20*j-10*(len(lines)-1), line, color))
        if arrow:
            out.append(_text(x, y+5, arrow, color))
        else:
            out.append(_circle((x, y), 5, color, 'stroke="white" stroke-width="1.5"'))
        out.append("</g>")
    return out


def _chart(row, freq):
    name = "回损 / 插损" if freq else "Diff1 TDR"
    if freq:
        (start, edge), (_, stop) = row["bands"]
        mask = row["mask"]
        subtitle = "RL = max(SDD11, SDD22)　·　IL = SDD21"
    else:
        target = row["target"]
        subtitle = f"参考阻抗 {_dim(target)} Ω"
    source = _esc(row["source"])
    if freq and row["points"] and row["end"] < stop:
        source = f'<span class="warn">截止 {_dim(row["end"])} GHz</span>'
    head = f'<section><h3>{name}<small>{subtitle}　·　{source}</small></h3>'
    points = row["points"]
    if not points or not any(_num(y) for _, *ys in points for y in ys):
        return head + _placeholder("缺 RL / IL 数据" if freq else "缺 TDR 数据") + "</section>"
    clip = "frequency" if freq else "tdr"
    ink = TEAL if freq else "#144b80"
    red = "#b02744"
    if freq:
        xmin = 0
        xmax = max(edge, math.ceil(max(p[0] for p in points)/5)*5)
        low = -10*math.ceil(max([20, -mask]+[-p[1] for p in points if _num(p[1])])/10)
        right = -math.ceil(max([1]+[-p[2] for p in points if _num(p[2])]))
        high = 0
    else:
        xmin, xmax = min(p[0] for p in points), max(p[0] for p in points)
        if xmin == xmax:
            margin = max(1, math.ulp(float(xmin)))
            xmin, xmax = xmin-margin, xmax+margin
        # 保留常用的 ±10 Ω 视窗，超出时按整刻度扩展，避免削去高阻峰或低阻谷。
        span = max(10, target-row["low"][1], row["high"][1]-target)
        bound = 5 * math.ceil(span / 5)
        low, high = target-bound, target+bound
        right = low

    def X(x):
        return 80+800*(x-xmin)/(xmax-xmin)

    def Y(y, floor=low):
        return 44+370*(high-y)/(high-floor)

    out = [head, f'<svg viewBox="0 0 960 478" data-min="{low}" data-max="{high}" data-right-min="{right}" '
           f'data-right-max="{high}"><defs><clipPath id="{clip}"><rect x="80" y="44" width="800" '
           'height="370"/></clipPath></defs>', _text(80, 23, "RL (dB)" if freq else "TDR (Ω)", ink)]
    ticks = 5 if freq else 10
    for i in range(ticks+1):
        y = 44+370*i/ticks
        if freq or i != 5:
            out.append(_line((80, y), (880, y), "#d4dee8"))
        out.append(_text(70, y+4, _fmt(high+(low-high)*i/ticks), ink, "end"))
        if freq:
            out.append(_text(890, y+4, _fmt(right*i/ticks), IL, "start"))
    for i in range(9):
        x = 80+100*i
        if freq and abs(x-X(edge)) < 43:
            continue
        out += [_line((x, 44), (x, 414), "#e1e8ee"), _text(x, 437, f"{xmin+(xmax-xmin)*i/8:.5g}")]
    out.append(_text(480, 462, "频率 (GHz)" if freq else "时间 (ps)"))
    occupied = set()
    if freq:
        out += [_text(880, 23, "IL (dB)", IL), _text(X(edge), 437, _fmt(edge), red),
                _line((X(edge), 44), (X(edge), 414), "#879aaa", 'stroke-dasharray="5 4"'),
                _line((X(start), Y(mask)), (X(edge), Y(mask)), red, 'stroke-width="2" stroke-dasharray="8 4"'),
                _text(90, Y(mask)-8, f"RL mask {_fmt(mask)} dB ({_fmt(start)}–{_fmt(edge)} GHz)", red, "start")]
        occupied.update((u, v) for u in range(8, 36) for v in range(int(Y(mask)//10)-3, int(Y(mask)//10)+1))
    else:
        out.append(_line((80, Y(target)), (880, Y(target)), "#9aabb8", 'stroke-dasharray="6 4"'))
    out.append(f'<g clip-path="url(#{clip})">')
    for index, color, floor in ([(1, ink, low), (2, IL, right)] if freq else [(1, ink, low)]):
        d = _path(points, index, X, lambda y: Y(y, floor))
        out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2.5"/>')
        # 将稀疏采样之间的线段也计入避让范围，缺失值处断开。
        previous = None
        for point in points:
            if not _num(point[index]):
                previous = None
                continue
            u, v = int(X(point[0])//10), int(Y(point[index], floor)//10)
            a, b = previous or (u, v)
            steps = min(100, max(1, abs(u-a), abs(v-b)))
            occupied.update((a+(u-a)*j//steps, b+(v-b)*j//steps) for j in range(1, steps+1))
            previous = u, v
    out.append("</g>")
    marks, values = [], []
    if freq:
        for (start, stop), peak in zip(row["bands"], row["peaks"]):
            end = min(stop, row["end"])
            band = f"{start}–{_fmt(end)}G" if end >= start else f"≥{start}G 未覆盖"
            if end < stop:
                band += f"（数据未达{stop}G）"
            value = "缺失"
            if peak:
                x, y = peak
                value = f"{_dim(y)} dB @ {_dim(x)} GHz"
                marks.append((X(x), Y(min(0, y)), red, [f"{start}–{_fmt(end)} GHz RL 最大", value], ""))
            values.append(f"RL {band} max　{value}")
        y = row["il"]
        if y is not None:
            marks.append((X(edge), Y(min(0, y), right), IL, [f"IL @ {_dim(edge)} GHz = {_dim(y)} dB"], ""))
        values.append(f"IL {_dim(edge)} GHz　" + ("缺失" if y is None else f"{_fmt(y)} dB")
                      + ("（线性插值）" if row["interpolated"] else ""))
    else:
        for key, label, name, color in (("high", "max", "最大", red), ("low", "min", "最小", TEAL)):
            x, y = row[key]
            arrow = "▲" if y > high else "▼" if y < low else ""
            value = f"{arrow}{_dim(y)} Ω @ {_dim(x)} ps"
            marks.append((X(x), Y(min(high, max(low, y))), color, [f"{name} {value}"], arrow))
            values.append(f"{label}　{value}")
            if row["high"][1] == row["low"][1]:
                values[0] = f"max = min　{value}"
                marks[0] = (*marks[0][:3], [f"最大 = 最小 {value}"], arrow)
                break
    out.extend(_callouts(marks, occupied, clip))
    return "".join(out) + '<desc>' + _esc(" · ".join(values)) + '</desc></svg></section>'


_STYLE = """
@page{size:A4 landscape;margin:0}
*{box-sizing:border-box}
body{margin:0;background:#e7eef2;color:#16364d;font:14px/1.35 "Microsoft YaHei",Arial,sans-serif;
font-variant-numeric:tabular-nums;-webkit-print-color-adjust:exact;print-color-adjust:exact}
article{max-width:1440px;min-width:880px;margin:1.5vw auto;background:white;aspect-ratio:297/210;
container-type:inline-size;display:grid;grid-template-rows:10% 84.5% 5.5%;padding:0 2.5%}
header,footer,h2,h3{display:flex;align-items:center;justify-content:space-between;gap:1cqw}
header{border-bottom:2px solid #16364d}
h1,h2,h3{margin:0;line-height:1.25}
h1{font-size:2.05cqw;overflow-wrap:anywhere;min-width:0}header b{color:#00766b;margin-right:1.3cqw}
header small{font-size:1.22cqw;white-space:nowrap}
main{display:grid;grid-template-columns:47% 51%;gap:2%;min-height:0;padding:1.2cqw 0 .5cqw}
.dimensions{display:grid;grid-template-rows:auto 1fr;gap:.8cqw;border-right:1px solid #cedde5;padding-right:1.6cqw}
h2,h3{font-size:1.55cqw;color:#153950}
h2 small,h3 small{font-size:1.04cqw;font-weight:500;color:#526c7d}
.results{display:grid;grid-template-rows:repeat(2,minmax(0,1fr));gap:1cqw}
section{display:grid;grid-template-rows:auto minmax(0,1fr);gap:.32cqw}
section+section{border-top:1px solid #cedde5;padding-top:.86cqw}
section svg{font-size:17px}section .callout{font-size:15px}
svg{display:block;width:100%;height:100%;min-width:0;min-height:0;font-family:Arial,"Microsoft YaHei",sans-serif}
main>div,section{min-width:0;min-height:0}
footer{border-top:1px solid #acc4d0;color:#526c7d;font-size:1.02cqw}
.warn{color:#9f4514}strong{color:#00766b;font-weight:600}
@media print{body{background:white}article{width:297mm;height:209.8mm;min-width:0;max-width:none;
padding:0 7.4mm;margin:0;break-inside:avoid}}
"""


def render_final_report_html(case_state: dict, *, storage_root=None, task_dir=None, queue_root=None) -> dict:
    data = build_final_report_data(case_state, storage_root=storage_root, task_dir=task_dir, queue_root=queue_root)
    if not data["ok"]:
        raise ValueError(data["error"])
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", str(data["id"])).strip("-")[:80] or "case"
    version = data["final"]["version"]
    route = data["route"]
    count = len({row["layer"] for row in data["finalLayers"]})
    name = data["name"] or data["id"]
    title = f'<b>{_esc(route)}</b>' if route else ""
    nets = " / ".join(str(n) for n in data["nets"] if n)
    version_label = "　·　".join(filter(None, (nets, "Final "+str(version))))
    source = "保留版 AEDB 回读" if data["native"] else "按归档记录还原 · 孔位取自签收几何"
    pending = any(s.startswith("待核") for s in data["notes"]) or any(r["pending"] for r in data["finalLayers"])
    alerts = []
    if pending:
        alerts.append("部分记录待核")
    if any("异常正 dB" in s for s in data["notes"]):
        alerts.append("异常正 dB")
    if any("未核验" in s for s in data["notes"]):
        alerts.append("采样来源待核")
    if any(r.get("nfpPairMil") for r in data["finalLayers"]):
        alerts.append("NFP 分列 P / N")
    if any("补铜回读" in s for s in data["notes"]):
        alerts.append("补铜待核")
    if len(str(name)) > 32:
        title += f'<span style="font-size:1.3cqw">{_esc(name)}</span>'
    else:
        title += _esc(name)
    out = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" '
           'content="width=device-width,initial-scale=1">',
           f'<title>{_esc(name)} · Final {_esc(version)}</title><style>{_STYLE}</style>',
           f'<body><article><header><h1>{title}</h1><small>{_esc(version_label)}</small></header>',
           f'<main><div class="dimensions"><h2>逐层尺寸<small>{count} 层　/　mil</small></h2>',
           _sheet(data), '</div><div class="results">',
           _chart(data["rl_il"]["Final"], True), _chart(data["tdr"]["Final"], False),
           f'</div></main><footer><span>{source}</span><span class="warn">{" · ".join(alerts)}</span>',
           '<span>— 未记录　·　无 已确认无 NFP</span></footer></article></body></html>']
    summary = dict(layerCount=count, changeCount=len(data["changes"]), t0=data["t0"], final=data["final"],
                   archiveVersion=data["archive"].get("version"), notes=data["notes"],
                   sources={k: {s: r["source"] for s, r in data[k].items()} for k in ("rl_il", "tdr")})
    return dict(filename=f"via-final-{safe}.html", html="".join(out), summary=summary, data=data)
