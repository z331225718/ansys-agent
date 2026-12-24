"""从本机工程配套 AEDB 只读提取反焊盘逐层预览几何并按摘要缓存。

提取过程在独立 Python 子进程中打开 edb.def 的临时只读副本，不触碰或锁定原工程，
也不在 /api/state 或记录锁内等待原生 PyEDB。缓存落盘后离线查看与导出报告均无需许可。
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from time import monotonic

from board_native import is_ground_net
import layer_names

MM_PER_MIL = 0.0254
SCHEMA_VERSION = "v2"
_READER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="antipad-preview")
_CACHE: OrderedDict = OrderedDict()


def _num(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _sha_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_length_mil(value) -> float:
    if _num(value):
        return float(value)
    if not isinstance(value, str):
        return 0.0
    text = value.strip().lower()
    if not text:
        return 0.0
    m = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zµμ]*)", text)
    if not m:
        return 0.0
    amount = float(m.group(1))
    unit = m.group(2)
    if unit in ("", "m"):
        return amount / 0.0000254 if unit == "m" else amount
    if unit == "mm":
        return amount / MM_PER_MIL
    if unit in ("um", "µm", "μm"):
        return amount / (MM_PER_MIL * 1000.0)
    if unit == "mil":
        return amount
    if unit == "in":
        return amount * 1000.0
    return 0.0


def _pad_radius_mil(info) -> float:
    """从 padstack 单层定义提取有效外半径（mil）。支持圆、方、椭圆与多边形。"""
    if not info or not isinstance(info, (list, tuple)) or len(info) < 2:
        return 0.0
    geom = info[0]
    params = info[1] if isinstance(info[1], (list, tuple)) else []
    vals = [float(v) for v in params if _num(v) and float(v) > 0]
    if not vals:
        return 0.0
    # 0=NoGeometry; 1=Circle (diameter_mm); 2=Square (side_mm); 3=Rectangle/4=Oval/5=Bullet (x, y)
    if geom == 0 or str(geom).lower() in ("nogeometry", "none"):
        return 0.0
    return max(vals) / (2.0 * MM_PER_MIL)


def _layer_idx(name: str, signal_layers: list[str]) -> int | None:
    if not isinstance(name, str) or not name.strip():
        return None
    if name in signal_layers:
        return signal_layers.index(name)
    matches = layer_names.candidates(name, signal_layers)
    if len(matches) == 1:
        return signal_layers.index(matches[0])
    # 兜底：若焊盘定义使用 L02_GND 而叠层名为 L2_GND（或反之），按纯层号匹配唯一层。
    for i, candidate in enumerate(signal_layers):
        if layer_names.candidates(candidate, [name]):
            return i
    return None


def _lookup_pad_layer(layer_map: dict, layer_name: str, signal_layers: list[str]):
    if not isinstance(layer_map, dict):
        return None
    if layer_name in layer_map:
        return layer_map[layer_name]
    keys = list(layer_map.keys())
    matches = layer_names.candidates(layer_name, keys)
    if len(matches) == 1:
        return layer_map[matches[0]]
    idx = _layer_idx(layer_name, signal_layers)
    if idx is not None:
        for k in keys:
            if _layer_idx(k, signal_layers) == idx:
                return layer_map[k]
    return None


def _tessellate_arcs(arcs) -> list[list[float]]:
    """EDB 有向弓高转显示用闭合多边形（mil）。"""
    points: list[list[float]] = []
    for arc in arcs:
        if not isinstance(arc, (list, tuple)) or len(arc) < 3:
            continue
        (x, y), (u, v), height = arc[0], arc[1], float(arc[2])
        points.append([round(x, 6), round(y, 6)])
        if abs(height) < 1e-8:
            continue
        dx, dy = u - x, v - y
        length = math.hypot(dx, dy)
        if length < 1e-9:
            continue
        q = (height * height + length * length / 4.0) / (2.0 * height)
        cx = (x + u) / 2.0 - (height - q) * dy / length
        cy = (y + v) / 2.0 + (height - q) * dx / length
        start = math.atan2(y - cy, x - cx)
        sweep = -4.0 * math.atan(2.0 * height / length)
        steps = max(2, 2 * math.ceil(abs(sweep) / math.radians(8.0) - 1e-9))
        radius = abs(q)
        for i in range(1, steps):
            ang = start + sweep * i / steps
            points.append([round(cx + radius * math.cos(ang), 6),
                           round(cy + radius * math.sin(ang), 6)])
    if points and points[-1] != points[0]:
        points.append(points[0])
    return points


def _circle_points(cx: float, cy: float, radius: float, steps: int = 36) -> list[list[float]]:
    pts = [[round(cx + radius * math.cos(math.tau * i / steps), 6),
            round(cy + radius * math.sin(math.tau * i / steps), 6)] for i in range(steps)]
    pts.append(pts[0])
    return pts


def _point_in_poly(px: float, py: float, points: list[list[float]]) -> bool:
    if len(points) < 3:
        return False
    inside = False
    n = len(points)
    x1, y1 = points[0]
    for i in range(1, n):
        x2, y2 = points[i]
        if ((y1 > py) != (y2 > py)) and (px < (x2 - x1) * (py - y1) / (y2 - y1) + x1):
            inside = not inside
        x1, y1 = x2, y2
    return inside


def _dist_point_to_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float):
    """点 P 到有限线段 AB 的最短距离与线段上最近点。"""
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 < 1e-18:
        return math.hypot(px - ax, py - ay), ax, ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    qx, qy = ax + t * dx, ay + t * dy
    return math.hypot(px - qx, py - qy), qx, qy


def _dist_point_to_arc(px: float, py: float, s, e, h: float):
    """点 P 到单条线段或圆弧的最短距离与弧上最近点。"""
    x, y = s
    u, v = e
    dx, dy = u - x, v - y
    length = math.hypot(dx, dy)
    if length < 1e-9 or abs(h) < 1e-7:
        return _dist_point_to_segment(px, py, x, y, u, v)
    q = (h * h + length * length / 4.0) / (2.0 * h)
    r = abs(q)
    cx = (x + u) / 2.0 - (h - q) * dy / length
    cy = (y + v) / 2.0 + (h - q) * dx / length
    start = math.atan2(y - cy, x - cx)
    sweep = -4.0 * math.atan(2.0 * h / length)
    cands = [s, e]
    ang = math.atan2(py - cy, px - cx)
    for test in (ang, ang + math.pi):
        delta = ((test - start) * (1.0 if sweep > 0 else -1.0)) % math.tau
        if delta <= abs(sweep) + 1e-9:
            cands.append((cx + r * math.cos(test), cy + r * math.sin(test)))
    best = min(cands, key=lambda pt: math.hypot(pt[0] - px, pt[1] - py))
    return math.hypot(best[0] - px, best[1] - py), best[0], best[1]


def _dist_seg_to_arc(ax: float, ay: float, bx: float, by: float, s, e, h: float):
    """任意方向有限线段 AB 到单条线段或圆弧的最短距离与弧上最近点。"""
    # 将线段 AB 旋至局部水平轴 [0, W] x {0}，复用解析垂足/圆弧极值算法。
    dx, dy = bx - ax, by - ay
    width = math.hypot(dx, dy)
    if width < 1e-9:
        return _dist_point_to_arc(ax, ay, s, e, h)
    ux, uy = dx / width, dy / width

    def to_local(pt):
        rx, ry = pt[0] - ax, pt[1] - ay
        return rx * ux + ry * uy, -rx * uy + ry * ux

    def to_world(lx, ly):
        return ax + lx * ux - ly * uy, ay + lx * uy + ly * ux

    def d_local(lx, ly):
        return math.hypot(max(0.0, -lx, lx - width), ly)

    ls, le = to_local(s), to_local(e)
    x, z = ls
    u, w = le
    edx, edz = u - x, w - z
    el = math.hypot(edx, edz)
    pts = [ls, le]
    if el > 1e-9 and abs(h) < 1e-7:
        if abs(edz) > 1e-12:
            t = -z / edz
            if 0.0 <= t <= 1.0:
                pts.append((x + t * edx, 0.0))
        for X in (0.0, width):
            f = max(0.0, min(1.0, ((X - x) * edx + (0.0 - z) * edz) / (el * el)))
            pts.append((x + edx * f, z + edz * f))
    elif el > 1e-9:
        q = (h * h + el * el / 4.0) / (2.0 * h)
        r = abs(q)
        cx = (x + u) / 2.0 - (h - q) * edz / el
        cz = (z + w) / 2.0 + (h - q) * edx / el
        start = math.atan2(z - cz, x - cx)
        sweep = -4.0 * math.atan(2.0 * h / el)
        cand_ang = [math.pi / 2.0, -math.pi / 2.0, math.atan2(-cz, -cx), math.atan2(-cz, width - cx)]
        if abs(cz) <= r:
            alpha = math.asin(max(-1.0, min(1.0, -cz / r)))
            cand_ang.extend([alpha, math.pi - alpha])
        for an in cand_ang:
            delta = ((an - start) * (1.0 if sweep > 0 else -1.0)) % math.tau
            if delta < abs(sweep) + 1e-9:
                pts.append((cx + r * math.cos(an), cz + r * math.sin(an)))
    dist, lx, ly = min((d_local(px, pz), px, pz) for px, pz in pts)
    wx, wy = to_world(lx, ly)
    return dist, wx, wy


def _dist_seg_to_arcs(ax: float, ay: float, bx: float, by: float, arcs):
    best = None
    for s, e, h in arcs:
        cand = _dist_seg_to_arc(ax, ay, bx, by, s, e, h)
        if best is None or cand[0] < best[0]:
            best = cand
    return best


def _dist_point_to_arcs(px: float, py: float, arcs):
    best = None
    for s, e, h in arcs:
        cand = _dist_point_to_arc(px, py, s, e, h)
        if best is None or cand[0] < best[0]:
            best = cand
    return best


def _bbox_intersects(a, b) -> bool:
    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]


def _nfp_diameter(via, layer, k, route_idx, raw, vias):
    """只认孤立内层圆盘。端点、出线、同网铜及叠孔连接都不能据 pad 外径推断为 NFP。"""
    if (not via["lo"] < k < via["hi"] or k == route_idx
            or "signalCopper" not in raw or layer in raw["signalCopper"].get(via["net"], [])
            or any(v is not via and v["net"] == via["net"] and v["lo"] <= k <= v["hi"]
                   and math.dist(v["xy"], via["xy"]) < 1e-6 for v in vias)):
        return None
    pads = raw["pads"].get(via["pad"], {}).get("pads", {})
    info = _lookup_pad_layer(pads, layer, raw["layers"])
    if not info:
        return None
    if info[0] == 0 or str(info[0]).lower() == "nogeometry":
        return 0
    if info[0] == 1 or str(info[0]).lower() == "circle":
        diameter = 2 * _pad_radius_mil(info)
        if diameter > 2 * via["drillR"]:
            return round(diameter, 6)
    return None


def build_layers(raw: dict, p_net: str, n_net: str, *, route: str = "", final=False) -> list[dict]:
    """将从 AEDB 提取的原始几何字典转为工作台反焊盘预览图层列表（mil）。"""
    signal_layers = [s for s in (raw.get("layers") or []) if isinstance(s, str) and s.strip()]
    if not signal_layers or not p_net or not n_net or p_net == n_net:
        return []
    targets = {p_net, n_net}
    pad_defs = raw.get("pads") or {}

    vias = []
    for item in raw.get("via") or []:
        xy = item.get("xy")
        if not isinstance(xy, (list, tuple)) or len(xy) < 2:
            continue
        i0 = _layer_idx(item.get("start", ""), signal_layers)
        i1 = _layer_idx(item.get("stop", ""), signal_layers)
        if i0 is None or i1 is None:
            continue
        lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
        pdef = pad_defs.get(item.get("pad", "")) or {}
        drill_mil = (_parse_length_mil(pdef.get("drill_mm") * 1.0 if _num(pdef.get("drill_mm")) else None)
                     if False else (float(pdef["drill_mm"]) / MM_PER_MIL if _num(pdef.get("drill_mm"))
                                    else _parse_length_mil(pdef.get("drill", ""))))
        bd_bot = _layer_idx(item.get("bd_bottom", ""), signal_layers)
        bd_top = _layer_idx(item.get("bd_top", ""), signal_layers)
        active_lo = max(lo, bd_top - 1) if bd_top is not None else lo
        active_hi = min(hi, bd_bot + 1) if bd_bot is not None else hi
        vias.append(dict(
            id=item.get("id"),
            xy=[float(xy[0]), float(xy[1])],
            net=str(item.get("net", "")),
            lo=lo, hi=hi, active_lo=active_lo, active_hi=active_hi,
            start=signal_layers[lo], stop=signal_layers[hi],
            pad=item.get("pad", ""), pin=bool(item.get("pin")),
            drillR=round(drill_mil / 2.0, 6),
        ))

    def is_signal_via(v):
        return v["net"] in targets and (v["hi"] > v["lo"] or (not v["pin"] and v["drillR"] > 0))

    sig_vias = [v for v in vias if is_signal_via(v)]
    p_vias = [v for v in sig_vias if v["net"] == p_net]
    n_vias = [v for v in sig_vias if v["net"] == n_net]
    if not p_vias or not n_vias:
        return []

    # 以主 P 孔（跨层最长、按坐标稳定排序）为坐标原点（0, 0），单位 mil。
    origin_via = min(p_vias, key=lambda v: (-(v["hi"] - v["lo"]), v["lo"], v["xy"][0], v["xy"][1]))
    ox, oy = origin_via["xy"]

    def to_mil(pt):
        return [round((float(pt[0]) - ox) / MM_PER_MIL, 6), round((float(pt[1]) - oy) / MM_PER_MIL, 6)]

    def arcs_to_mil(arcs):
        return [(to_mil(s), to_mil(e), float(h) / MM_PER_MIL) for s, e, h in arcs]

    route_idx = _layer_idx(route, signal_layers) if route else None

    # 预处理每层几何图元。
    geom_by_layer: dict[int, list[dict]] = {}
    for prim in raw.get("geometry") or []:
        li = _layer_idx(prim.get("layer", ""), signal_layers)
        if li is not None:
            geom_by_layer.setdefault(li, []).append(prim)

    result = []
    for k, lname in enumerate(signal_layers):
        # 收集穿过本层且处于有效孔段（含背钻相邻参考层）的 P/N 孔。
        p_here = [v for v in p_vias if v["active_lo"] <= k <= v["active_hi"]]
        n_here = [v for v in n_vias if v["active_lo"] <= k <= v["active_hi"]]
        if not p_here or not n_here:
            continue
        # 若目标出线层明确且该层既无背钻信息又远超出出线层下方 1 层，先检查本层是否存在参考面避空。
        span_groups: dict[tuple[int, int], tuple[list, list]] = {}
        for v in p_here:
            span_groups.setdefault((v["lo"], v["hi"]), ([], []))[0].append(v)
        for v in n_here:
            span_groups.setdefault((v["lo"], v["hi"]), ([], []))[1].append(v)
        raw_pairs = []
        seen_axes: dict[tuple, int] = {}
        for span in sorted(span_groups, key=lambda s: (s[1] - s[0], s[0])):
            ps, ns = span_groups[span]
            if not ps or not ns:
                continue
            unused_n = list(ns)
            for pv in sorted(ps, key=lambda v: (v["xy"][0], v["xy"][1])):
                if not unused_n:
                    break
                nv = min(unused_n, key=lambda v: math.dist(pv["xy"], v["xy"]))
                unused_n.remove(nv)
                pm, nm = to_mil(pv["xy"]), to_mil(nv["xy"])
                if math.dist(pm, nm) < 1e-3:
                    continue
                axis_key = (round(pm[0], 3), round(pm[1], 3), round(nm[0], 3), round(nm[1], 3))
                prev_idx = seen_axes.get(axis_key)
                if prev_idx is not None:
                    # 叠孔（如 L1–L2 与 L2–L3 微孔同心）在交界层合并为一条轴，保留跨层更长者。
                    if (span[1] - span[0]) > (raw_pairs[prev_idx][4][1] - raw_pairs[prev_idx][4][0]):
                        raw_pairs[prev_idx] = (pv, nv, pm, nm, span)
                    continue
                seen_axes[axis_key] = len(raw_pairs)
                raw_pairs.append((pv, nv, pm, nm, span))
        if not raw_pairs:
            continue

        max_pitch = max(math.dist(pm, nm) for _, _, pm, nm, _ in raw_pairs)
        ax_xs = [c[0] for _, _, pm, nm, _ in raw_pairs for c in (pm, nm)]
        ax_ys = [c[1] for _, _, pm, nm, _ in raw_pairs for c in (pm, nm)]
        win = max(max_pitch, 35.0) + 32.0
        local_box = [min(ax_xs) - win, min(ax_ys) - win, max(ax_xs) + win, max(ax_ys) + win]

        # 收集本层局部窗口内的焊盘。
        pads_map: dict[tuple[float, float], dict] = {}
        for v in vias:
            if not (v["lo"] <= k <= v["hi"]):
                continue
            vm = to_mil(v["xy"])
            if not (local_box[0] <= vm[0] <= local_box[2] and local_box[1] <= vm[1] <= local_box[3]):
                continue
            pdef = pad_defs.get(v["pad"]) or {}
            pinfo = _lookup_pad_layer(pdef.get("pads") or {}, lname, signal_layers)
            r_mil = round(_pad_radius_mil(pinfo), 6)
            if r_mil <= 0:
                r_mil = v["drillR"]
            if r_mil <= 0:
                continue
            key = (round(vm[0], 4), round(vm[1], 4))
            entry = dict(x=vm[0], y=vm[1], r=r_mil, drillR=v["drillR"], id=v["id"],
                         net=v["net"], sig=v["net"] in targets,
                         span=v["hi"] - v["lo"], pin=v["pin"])
            if key not in pads_map or pads_map[key]["r"] < r_mil:
                pads_map[key] = entry

        # 收集本层路径、铜面与避空。
        prims = geom_by_layer.get(k, [])
        paths_raw = []
        voids_raw = []
        has_plane_cover = False
        for prim in prims:
            kind = str(prim.get("kind", "")).lower()
            b = prim.get("b")
            if isinstance(b, (list, tuple)) and len(b) >= 4:
                bm = [*to_mil(b[:2]), *to_mil(b[2:4])]
                bm = [min(bm[0], bm[2]), min(bm[1], bm[3]), max(bm[0], bm[2]), max(bm[1], bm[3])]
                if not _bbox_intersects(bm, local_box):
                    continue
            else:
                bm = None
            pnet = str(prim.get("net", ""))
            if kind == "path":
                marcs = arcs_to_mil(prim.get("arcs") or [])
                if marcs:
                    pts = _tessellate_arcs(marcs)
                    if len(pts) >= 3:
                        paths_raw.append(dict(id=prim.get("id"), net=pnet, arcs=marcs, points=pts))
            else:
                if pnet not in targets and bm is not None:
                    # 平面铜覆在 P/N 附近
                    if bm[0] <= max(ax_xs) and bm[2] >= min(ax_xs) and bm[1] <= max(ax_ys) and bm[3] >= min(ax_ys):
                        if (bm[2] - bm[0]) > 15.0 or (bm[3] - bm[1]) > 15.0 or prim.get("voids"):
                            has_plane_cover = True
                for void in prim.get("voids") or []:
                    vb = void.get("b")
                    if isinstance(vb, (list, tuple)) and len(vb) >= 4:
                        vbm = [*to_mil(vb[:2]), *to_mil(vb[2:4])]
                        vbm = [min(vbm[0], vbm[2]), min(vbm[1], vbm[3]), max(vbm[0], vbm[2]), max(vbm[1], vbm[3])]
                        if not _bbox_intersects(vbm, local_box):
                            continue
                    else:
                        vbm = None
                    varcs = arcs_to_mil(void.get("arcs") or [])
                    if not varcs:
                        continue
                    vpts = _tessellate_arcs(varcs)
                    if len(vpts) < 3:
                        continue
                    if vbm is None:
                        xs = [pt[0] for pt in vpts]
                        ys = [pt[1] for pt in vpts]
                        vbm = [min(xs), min(ys), max(xs), max(ys)]
                    voids_raw.append(dict(id=void.get("id"), net=pnet, arcs=varcs, points=vpts, b=vbm))

        # 筛选包住信号孔的显式避空；无显式避空时回退到焊盘定义隐式反焊盘。
        enclosing_ids = set()
        for v in voids_raw:
            for _, _, pm, nm, _ in raw_pairs:
                if _point_in_poly(pm[0], pm[1], v["points"]) or _point_in_poly(nm[0], nm[1], v["points"]):
                    enclosing_ids.add(id(v))
                    break

        if not final and not enclosing_ids and not has_plane_cover:
            continue
        # 若没有背钻信息且明确有出线层，且超过出线层下方 1 层且没有显式避空，跳过。
        if (not final and route_idx is not None and k > route_idx + 1 and not enclosing_ids
                and all(v["active_hi"] == v["hi"] for v in p_here + n_here)):
            continue

        # 逐轴计算原半径、可达上限与相切限制物。
        axes_out = []
        synth_voids = []
        multi = len(raw_pairs) > 1
        spans = [span[1] - span[0] for _, _, _, _, span in raw_pairs]
        min_span, max_span = min(spans), max(spans)

        for pv, nv, pm, nm, span in raw_pairs:
            # 1. 原半径
            p_voids = [v for v in voids_raw if _point_in_poly(pm[0], pm[1], v["points"])]
            n_voids = [v for v in voids_raw if _point_in_poly(nm[0], nm[1], v["points"])]
            r_cur = None
            if p_voids and n_voids:
                dp = min(_dist_point_to_arcs(pm[0], pm[1], v["arcs"])[0] for v in p_voids)
                dn = min(_dist_point_to_arcs(nm[0], nm[1], v["arcs"])[0] for v in n_voids)
                if dp > 0 and dn > 0:
                    r_cur = round(min(dp, dn), 4)
            elif p_voids or n_voids:
                found = p_voids or n_voids
                pt = pm if p_voids else nm
                d0 = min(_dist_point_to_arcs(pt[0], pt[1], v["arcs"])[0] for v in found)
                if d0 > 0:
                    r_cur = round(d0, 4)
            else:
                # 尝试隐式 padstack antipad
                ap_vals = []
                for sv, center in ((pv, pm), (nv, nm)):
                    pdef = pad_defs.get(sv["pad"]) or {}
                    ap = _lookup_pad_layer(pdef.get("antipads") or {}, lname, signal_layers)
                    rv = _pad_radius_mil(ap)
                    if rv > 0:
                        ap_vals.append(rv)
                        if final and (ap[0] == 1 or str(ap[0]).lower() == "circle"):
                            synth_voids.append(dict(id=f"ap-{sv['id']}", net="GND",
                                                    points=_circle_points(*center, rv)))
                if ap_vals:
                    r_cur = round(min(ap_vals), 4)
                if ap_vals and not final:
                    synth_voids.append(dict(id=f"ap-{pv['id']}", net="GND",
                                            points=_circle_points(pm[0], pm[1], r_cur)))
                    synth_voids.append(dict(id=f"ap-{nv['id']}", net="GND",
                                            points=_circle_points(nm[0], nm[1], r_cur)))
            if not final and (not r_cur or r_cur <= 0):
                continue

            # 2. 相切上限与限制物
            obs = []
            for pad in pads_map.values():
                if pad["sig"]:
                    continue
                d_center, sx, sy = _dist_point_to_segment(pad["x"], pad["y"], pm[0], pm[1], nm[0], nm[1])
                lim = max(0.0, round(d_center - pad["r"], 6))
                if d_center > 1e-9:
                    hx = pad["x"] - pad["r"] * (pad["x"] - sx) / d_center
                    hy = pad["y"] - pad["r"] * (pad["y"] - sy) / d_center
                else:
                    hx, hy = pad["x"], pad["y"]
                if is_ground_net(pad["net"]):
                    if pad["pin"]:
                        olabel = "地引脚焊盘"
                    elif pad["span"] <= 3:
                        olabel = "地微孔焊盘"
                    else:
                        olabel = "地深孔焊盘"
                else:
                    olabel = "异网焊盘"
                obs.append((lim, pad["id"], [round(hx, 6), round(hy, 6)], olabel))

            for path in paths_raw:
                if path["net"] in targets:
                    continue
                res = _dist_seg_to_arcs(pm[0], pm[1], nm[0], nm[1], path["arcs"])
                if res is not None:
                    d_path, hx, hy = res
                    olabel = "地线外缘" if is_ground_net(path["net"]) else "异网走线"
                    obs.append((max(0.0, round(d_path, 6)), path["id"], [round(hx, 6), round(hy, 6)], olabel))

            for void in voids_raw:
                if id(void) in enclosing_ids:
                    continue
                res = _dist_seg_to_arcs(pm[0], pm[1], nm[0], nm[1], void["arcs"])
                if res is not None:
                    d_void, hx, hy = res
                    obs.append((max(0.0, round(d_void, 6)), void["id"], [round(hx, 6), round(hy, 6)], "邻近避空"))

            if obs:
                obs.sort(key=lambda item: item[0])
                cap = round(obs[0][0], 4)
                ties = [o for o in obs if abs(o[0] - obs[0][0]) <= 1e-4]
                hits = [dict(id=o[1], hit=o[2], obstacle=o[3]) for o in ties]
                hits.sort(key=lambda item: abs(item["hit"][1] - (pm[1] + nm[1]) / 2.0), reverse=True)
                hit0, obs0 = hits[0]["hit"], hits[0]["obstacle"]
            else:
                cap = round(max(r_cur or 0, 20.0), 4)
                hits, hit0, obs0 = [], None, "裁剪边界内无邻近障碍"

            span_len = span[1] - span[0]
            if multi and min_span != max_span:
                alabel = "微孔" if span_len == min_span and span_len <= 4 else "深孔"
            elif pv["pin"] or nv["pin"]:
                alabel = "引脚孔"
            elif span_len <= 3:
                alabel = "微孔"
            else:
                alabel = "深孔"

            axis = dict(label=alabel, p=pm, n=nm, r=r_cur, cap=cap,
                        hits=hits, hit=hit0, obstacle=obs0)
            if final:
                ds = [_nfp_diameter(v, lname, k, route_idx, raw, vias) for v in (pv, nv)]
                if ds[0] == ds[1]:
                    axis["nfpMil"] = ds[0]
                else:
                    axis["nfpPairMil"] = ds
            axes_out.append(axis)

        if not axes_out:
            continue

        # 仅保留本层包住孔组的避空（及合成隐式避空）用于反焊盘轮廓渲染。
        display_voids = [dict(id=v["id"], net=v["net"], points=v["points"])
                         for v in voids_raw if id(v) in enclosing_ids]
        if not display_voids or final:
            display_voids.extend(synth_voids)

        result.append(dict(
            name=lname, originMm=[ox, oy],
            axes=axes_out,
            pads=list(pads_map.values()),
            paths=[dict(id=p["id"], net=p["net"], points=p["points"]) for p in paths_raw],
            voids=display_voids,
        ))
    return result


def _extract_raw_from_aedb(aedb_dir: Path, p_net: str, n_net: str) -> dict:
    """在独立子进程内以只读模式读取 AEDB 副本，返回原始几何 JSON 字典。"""
    import board_native
    from pyedb.dotnet.database.edb_data.padstacks_data import EDBPadstackInstance

    def pt_mm(pt):
        return [round(pt.X.ToDouble() * 1000.0, 9), round(pt.Y.ToDouble() * 1000.0, 9)]

    def bbox_mm(pd):
        b = pd.GetBBox()
        return pt_mm(b.Item1) + pt_mm(b.Item2)

    with board_native._open(aedb_dir, readonly=True) as db:
        signal_layers = list(db.stackup.signal_layers)
        sig_set = set(signal_layers)
        targets = {p_net, n_net}

        def padinfo(p):
            try:
                vals = [round(float(q) * 1000.0, 9) for q in p.parameters_values]
            except Exception:
                vals = []
            return [p.geometry_type, vals]

        def describe(defn):
            drill_mm = 0.0
            try:
                hp = defn.hole_params
                if hp and len(hp) >= 3 and len(hp[2]) > 0:
                    drill_mm = round(float(list(hp[2])[0].ToDouble()) * 1000.0, 9)
            except Exception:
                drill_mm = 0.0
            return dict(
                drill_mm=drill_mm,
                pads={k: padinfo(p) for k, p in (defn.pad_by_layer or {}).items()},
                antipads={k: padinfo(p) for k, p in (defn.antipad_by_layer or {}).items()},
            )

        out = dict(layers=signal_layers, pads={}, via=[], geometry=[], signalCopper={})
        target_pts = []
        for raw in db.active_layout.PadstackInstances:
            ok, xy, _rot = raw.GetPositionAndRotationValue()
            if not ok:
                continue
            co = raw.GetComponent()
            if co and not co.IsNull():
                xy = co.GetTransform().TransformPoint(xy)
            pos = pt_mm(xy)
            v = EDBPadstackInstance(raw, db)
            k = v.padstack_definition
            if k not in out["pads"]:
                out["pads"][k] = describe(db.padstacks.definitions[k])
            bd_bot = None
            bd_top = None
            try:
                if v.backdrill_bottom:
                    bd_bot = v.backdrill_bottom[0]
            except Exception:
                pass
            try:
                if v.backdrill_top:
                    bd_top = v.backdrill_top[0]
            except Exception:
                pass
            net = v.net_name
            out["via"].append(dict(
                id=v.id, xy=pos, net=net, start=v.start_layer, stop=v.stop_layer,
                pad=k, pin=bool(v.is_pin), bd_bottom=bd_bot, bd_top=bd_top,
            ))
            if net in targets:
                target_pts.append(pos)

        if not target_pts:
            return out

        xs = [p[0] for p in target_pts]
        ys = [p[1] for p in target_pts]
        pad_mm = max(max(xs) - min(xs), max(ys) - min(ys), 1.0) + 3.0
        box = [min(xs) - pad_mm, min(ys) - pad_mm, max(xs) + pad_mm, max(ys) + pad_mm]

        def near(b):
            return b[0] <= box[2] and b[2] >= box[0] and b[1] <= box[3] and b[3] >= box[1]

        for prim in db.active_layout.Primitives:
            if prim.IsVoid():
                continue
            lname = prim.GetLayer().GetName()
            if lname not in sig_set:
                continue
            pd = prim.GetPolygonData()
            b = bbox_mm(pd)
            if not near(b):
                continue
            kind = str(prim.GetPrimitiveType())
            is_path = kind.lower() == "path"
            net = prim.GetNet().GetName()
            if net in targets:
                copper = out["signalCopper"].setdefault(net, [])
                if lname not in copper:
                    copper.append(lname)
            arcs = ([[pt_mm(a.Start), pt_mm(a.End), float(a.Height) * 1000.0] for a in pd.GetArcData()]
                    if is_path else [])
            voids = []
            if not is_path:
                for void in prim.Voids:
                    vd = void.GetPolygonData()
                    vb = bbox_mm(vd)
                    if not near(vb):
                        continue
                    voids.append(dict(
                        id=void.GetId(), b=vb,
                        arcs=[[pt_mm(a.Start), pt_mm(a.End), float(a.Height) * 1000.0] for a in vd.GetArcData()],
                    ))
            if is_path or voids or (max(b[2] - b[0], b[3] - b[1]) > 0.35):
                out["geometry"].append(dict(
                    id=prim.GetId(), net=net, kind=kind, layer=lname, b=b, arcs=arcs, voids=voids,
                ))
        return out


def _model_aedb(task: dict) -> Path | None:
    model = task.get("model")
    if not isinstance(model, str) or not model.strip():
        return None
    path = Path(model)
    aedb = path if path.suffix.lower() == ".aedb" else path.with_suffix(".aedb")
    definition = aedb / "edb.def"
    try:
        if definition.is_file() and definition.stat().st_size > 0:
            return aedb
    except OSError:
        return None
    return None


def _cache_key(aedb: Path, task: dict) -> tuple[str, str] | None:
    definition = aedb / "edb.def"
    try:
        edb_sha = _sha_file(definition)
    except OSError:
        return None
    payload = json.dumps([SCHEMA_VERSION, edb_sha, task.get("p", ""), task.get("n", ""), task.get("route", "")],
                         ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return edb_sha, sha256(payload).hexdigest()


def _cache_dir(root: Path) -> Path:
    folder = Path(root) / "antipad-layers"
    folder.mkdir(exist_ok=True)
    return folder


def _read_disk(root: Path, key: str, *, expected=None) -> list[dict] | None:
    path = Path(root) / "antipad-layers" / f"{key}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_bytes())
        if (isinstance(data, dict) and isinstance(data.get("layers"), list)
                and (expected is None or data.get("edbSha256") == expected)):
            return data["layers"]
    except (OSError, ValueError, TypeError):
        return None
    return None


def _write_disk(root: Path, key: str, layers: list[dict], edb_sha: str) -> None:
    folder = _cache_dir(root)
    path = folder / f"{key}.json"
    raw = json.dumps(dict(schema=SCHEMA_VERSION, edbSha256=edb_sha, layers=layers),
                     ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=folder, delete=False, suffix=".part") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
        tmp = Path(stream.name)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def cached_layers(root: Path, task: dict | None) -> list[dict] | None:
    """快速只读查询任务已有或已缓存的反焊盘图层，绝不启动外部进程。"""
    if not isinstance(task, dict):
        return None
    existing = task.get("layers")
    if isinstance(existing, list) and existing:
        return existing
    if task.get("phase", 0) < 1:
        return None
    aedb = _model_aedb(task)
    if aedb is None:
        return None
    ck = _cache_key(aedb, task)
    if ck is None:
        return None
    return _read_disk(root, ck[1])


def _run_subprocess(root: Path, aedb: Path, edb_sha: str, cache_key: str,
                    p_net: str, n_net: str, route: str, project_path: str, final=False) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="via-antipad-") as scratch:
        args = dict(aedb=str(aedb), edbSha256=edb_sha, p=p_net, n=n_net, route=route,
                    project=project_path, final=final)
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve())],
            input=json.dumps(args, ensure_ascii=False).encode("utf-8"),
            cwd=scratch, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=180, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out_file = Path(scratch) / "layers.json"
        if not out_file.is_file():
            err = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
            msg = err.splitlines()[-1] if err else f"子进程退出码 {proc.returncode}"
            raise RuntimeError(msg)
        payload = json.loads(out_file.read_bytes())
        if payload.get("error"):
            raise RuntimeError(str(payload["error"]))
        layers = payload.get("layers")
        if not isinstance(layers, list):
            raise RuntimeError("未能解析反焊盘预览图层")
        _write_disk(root, cache_key, layers, edb_sha)
        return layers


def status(root: Path, task: dict | None) -> dict:
    """供 /api/state 返回非阻塞预览状态；不会启动新子进程。"""
    if not isinstance(task, dict) or task.get("phase", 0) < 1:
        return dict(state="none", available=False, message="")
    existing = task.get("layers")
    if isinstance(existing, list) and existing:
        return dict(state="ready", available=True, count=len(existing), message="")
    aedb = _model_aedb(task)
    if aedb is None or not task.get("p") or not task.get("n"):
        return dict(state="unavailable", available=False, message="未找到签收工程配套的 AEDB，无法提取反焊盘预览。")
    ck = _cache_key(aedb, task)
    if ck is None:
        return dict(state="unavailable", available=False, message="无法读取工程配套 AEDB。")
    edb_sha, key = ck
    disk = _read_disk(root, key)
    if disk is not None:
        if disk:
            return dict(state="ready", available=True, count=len(disk), message="")
        return dict(state="empty", available=False, message="当前模型未识别到含参考面避空的信号过孔层。")
    entry = _CACHE.get((str(Path(root).resolve()), key))
    if entry is not None:
        future, retry = entry
        if not future.done():
            return dict(state="loading", available=True, message="正在从签收模型提取反焊盘逐层几何…")
        exc = future.exception()
        if exc is not None:
            return dict(state="error", available=True, message=f"提取反焊盘几何失败：{exc}")
        layers = future.result() or []
        if layers:
            return dict(state="ready", available=True, count=len(layers), message="")
        return dict(state="empty", available=False, message="当前模型未识别到含参考面避空的信号过孔层。")
    return dict(state="pending", available=True, message="等待从签收模型提取反焊盘逐层几何…")


def preview(root: Path, task: dict | None, *, force: bool = False) -> dict:
    """按需触发或轮询反焊盘提取；非阻塞返回 ready / loading / empty / error。"""
    if not isinstance(task, dict) or task.get("phase", 0) < 1:
        return dict(state="none", available=False, message="")
    existing = task.get("layers")
    if isinstance(existing, list) and existing:
        return dict(state="ready", available=True, layers=existing, count=len(existing), message="")
    aedb = _model_aedb(task)
    if aedb is None or not task.get("p") or not task.get("n"):
        return dict(state="unavailable", available=False, message="未找到签收工程配套的 AEDB，无法提取反焊盘预览。")
    ck = _cache_key(aedb, task)
    if ck is None:
        return dict(state="unavailable", available=False, message="无法读取工程配套 AEDB。")
    edb_sha, key = ck
    if not force:
        disk = _read_disk(root, key)
        if disk is not None:
            if disk:
                return dict(state="ready", available=True, layers=disk, count=len(disk), message="")
            return dict(state="empty", available=False, layers=[], message="当前模型未识别到含参考面避空的信号过孔层。")
    return _schedule(root, task, aedb, edb_sha, key, force)


def final_geometry(root, task, row, *, prepare=False):
    """以最佳轮登记的 edb.def 摘要定位独立缓存。只有显式准备时才异步读取副本。"""
    missing = dict(state="unavailable")
    sub = row.get("submission") or {}
    best = task.get("best") or {}
    entry, hashes = row.get("entry"), row.get("entryHash")
    if (not root or not isinstance(entry, str) or not isinstance(hashes, dict)
            or not task.get("p") or not task.get("n") or not isinstance(sub, dict)
            or best.get("version") != row.get("version")
            or any(x.get("entry", entry) != entry or x.get("entryHash", hashes) != hashes
                   for x in (sub, best))):
        return missing
    path = Path(entry)
    if not path.is_absolute() or path.suffix.lower() != ".aedt":
        return missing
    aedb = path.with_suffix(".aedb")
    digest = hashes.get(aedb.name + "/edb.def")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        return missing
    payload = ["final-v1", digest, task["p"], task["n"], task.get("route", "")]
    key = sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()
    disk = _read_disk(root, key, expected=digest)
    if disk is not None:
        return dict(state="ready" if disk else "empty", layers=disk)
    if not prepare:
        return missing
    definition = aedb / "edb.def"
    try:
        if not definition.is_file() or definition.resolve() != definition or definition.stat().st_nlink != 1:
            return missing
    except (OSError, ValueError, RuntimeError):
        return missing
    return _schedule(root, task, aedb, digest, key, False, final=True)


def _schedule(root, task, aedb, edb_sha, key, force, *, final=False):
    mem_key = (str(Path(root).resolve()), key)
    entry = _CACHE.get(mem_key)
    future, retry = entry if entry is not None else (None, 0.0)
    should_start = (
        future is None
        or (force and future.done())
        or (retry and monotonic() >= retry)
    )
    if should_start:
        if any(not f.done() for f, _ in _CACHE.values()):
            return dict(state="loading", available=True, message="正在提取另一项任务的反焊盘几何，请稍候…")
        fut = _READER.submit(
            _run_subprocess, Path(root), aedb, edb_sha, key,
            str(task.get("p", "")), str(task.get("n", "")), str(task.get("route", "")),
            str(task.get("projectPath", "")), **({"final": True} if final else {}),
        )
        _CACHE[mem_key] = (fut, 0.0)
        _CACHE.move_to_end(mem_key)
        while len(_CACHE) > 8:
            _CACHE.popitem(last=False)
        return dict(state="loading", available=True, message="正在从签收模型提取反焊盘逐层几何…")
    _CACHE.move_to_end(mem_key)
    if not future.done():
        return dict(state="loading", available=True, message="正在从签收模型提取反焊盘逐层几何…")
    exc = future.exception()
    if exc is not None:
        if not retry:
            _CACHE[mem_key] = (future, monotonic() + 30.0)
        return dict(state="error", available=True, message=f"提取反焊盘几何失败：{exc}")
    layers = future.result() or []
    if layers:
        return dict(state="ready", available=True, layers=layers, count=len(layers), message="")
    return dict(state="empty", available=False, layers=[], message="当前模型未识别到含参考面避空的信号过孔层。")


def _worker_main():
    output = Path("layers.json")
    try:
        req = json.loads(sys.stdin.read())
        aedb = Path(req["aedb"]).resolve()
        expected = req["edbSha256"]
        project = req.get("project") or ""
        if project:
            try:
                import board_jobs
                board_jobs.prepare_native_runtime(Path(project))
            except Exception:
                pass
        definition = aedb / "edb.def"
        if not definition.is_file() or _sha_file(definition) != expected:
            raise RuntimeError("工程 AEDB 摘要已变化，请刷新后重试")
        # 复制 edb.def 至独立临时目录，只读打开副本，绝不占用或修改原工程目录。
        copy_aedb = Path.cwd() / "copy.aedb"
        copy_aedb.mkdir(exist_ok=True)
        shutil.copyfile(definition, copy_aedb / "edb.def")
        if _sha_file(copy_aedb / "edb.def") != expected:
            raise RuntimeError("复制 AEDB 副本时文件发生变化")
        raw = _extract_raw_from_aedb(copy_aedb, req["p"], req["n"])
        layers = build_layers(raw, req["p"], req["n"], route=req.get("route", ""), final=req.get("final", False))
        answer = dict(layers=layers)
    except Exception as exc:
        msg = str(exc).strip() or exc.__class__.__name__
        if "Can't acquire license" in msg or "license" in msg.lower():
            msg = "未获取到本机 Ansys EDB 许可（离线查看时无法从模型提取几何）"
        answer = dict(error=msg)
    output.write_text(json.dumps(answer, ensure_ascii=False, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    _worker_main()
