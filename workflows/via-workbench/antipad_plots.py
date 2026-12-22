"""逐轮反焊盘逐层尺寸图：按任务预览几何与轮次调整链生成带标记的 SVG 快照。

只读任务记录中的几何预估数据，不读取或修改原生工程，也不替代 DRC / Validate。
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import html
import json
import math
import os
from pathlib import Path
import re
import tempfile
import uuid

import antipad_extract
import ground_patch
import layer_names

MM_PER_MIL = 0.0254


def _esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def _num(value):
    return type(value) in (int, float) and math.isfinite(value)


def _to_mil(value, unit="mil"):
    if not _num(value):
        return None
    v = float(value)
    return v / MM_PER_MIL if unit == "mm" else v


def _fmt(value):
    if not _num(value):
        return "—"
    return f"{float(value):.4f}".rstrip("0").rstrip(".")


def _norm(name):
    return re.sub(r"^l0+(?=\d)", "l", str(name).casefold())


def _match_layer(state, raw_name):
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None
    target = _norm(raw_name)
    for row in state:
        if _norm(row["name"]) == target:
            return row
    names = [row["name"] for row in state]
    hits = layer_names.candidates(raw_name, names)
    if len(hits) == 1:
        return next(row for row in state if row["name"] == hits[0])
    rev = [row for row in state if layer_names.candidates(row["name"], [raw_name])]
    if len(rev) == 1:
        return rev[0]
    return None


def row_key(row):
    if not isinstance(row, dict):
        return ""
    key = row.get("antipadKey")
    if isinstance(key, str) and key:
        return key
    return f"auto:{row.get('cycleId', 1)}:{row.get('number', '')}:{row.get('version', '')}"


def _base_state(layers):
    state = []
    for layer in layers:
        if not isinstance(layer, dict) or not isinstance(layer.get("name"), str):
            continue
        axes = []
        for axis in layer.get("axes") or []:
            if not isinstance(axis, dict) or not _num(axis.get("r")) or not _num(axis.get("cap")):
                continue
            item = deepcopy(axis)
            item.update(r=float(axis["r"]), baseR=float(axis["r"]), cap=float(axis["cap"]),
                        limitMil=float(axis["cap"]), beforeMil=float(axis["r"]),
                        bridge=False, changed=False, gapMil=None, label=str(axis.get("label", "")))
            axes.append(item)
        state.append(dict(name=layer["name"], geom=layer, axes=axes, changed=False))
    return state


def _adjustment(round_row, fallback=None):
    value = round_row.get("adjustment") or (round_row.get("submission") or {}).get("adjustment")
    return value if isinstance(value, dict) else (fallback if isinstance(fallback, dict) else None)


def _apply(state, adjustment):
    if not isinstance(adjustment, dict):
        return
    if adjustment.get("kind") == "groundPatch":
        for part in adjustment["perLayer"]:
            entry = _match_layer(state, part["layer"])
            if not entry:
                continue
            origin = entry["geom"].get("originMm")
            points = []
            if origin:  # 老的手工预览没有全局原点，不猜补铜位置。
                ox, oy = origin
                points = [[(x * 1000 - ox) / antipad_extract.MM_PER_MIL, (y * 1000 - oy) / antipad_extract.MM_PER_MIL]
                          for x, y in ground_patch.rectangle(part)]
            entry.setdefault("patches", []).append(dict(net=adjustment["groundNet"], points=points,
                                                         lengthMil=part["lengthMil"], widthMil=part["widthMil"]))
            entry["changed"] = True
        return
    if adjustment.get("kind") != "antiPad":
        return
    parts = adjustment.get("perLayer") if isinstance(adjustment.get("perLayer"), list) else [adjustment]
    for part in parts:
        if not isinstance(part, dict):
            continue
        entry = _match_layer(state, part.get("layer", ""))
        if not entry or not entry["axes"]:
            continue
        before, after = part.get("beforeMil"), part.get("afterMil")
        unit = part.get("unit") or adjustment.get("unit")
        unit = unit if isinstance(unit, str) and unit in ("mil", "mm") else None
        geom_unit = unit or "mil"
        before_mil = _to_mil(before, geom_unit)
        after_mil = _to_mil(after, geom_unit)
        axes = entry["axes"]
        matched = [i for i, axis in enumerate(axes)
                   if before_mil is not None and abs(axis["r"] - before_mil) <= max(1e-6, abs(before_mil) * 1e-9)]
        if not matched and len(axes) == 1:
            matched = [0]
        if not matched:
            matched = list(range(len(axes)))
        for i in matched:
            axis = axes[i]
            orig_base_r = axis["baseR"]
            axis["beforeMil"] = before_mil if before_mil is not None else axis["r"]
            if after_mil is not None:
                axis["r"] = after_mil
            axis["bridge"] = bool(part.get("bridge"))
            axis["changed"] = True
            gap_raw = part.get("gapMil")
            gap_mil = _to_mil(gap_raw, geom_unit)
            if gap_mil is not None:
                axis["gapMil"] = gap_mil
            limit_raw = part.get("limitMil")
            limit_mil = _to_mil(limit_raw, geom_unit)
            if limit_mil is not None:
                axis["limitMil"] = limit_mil
            proposed_raw = part.get("proposedMil")
            axis["proposedMil"] = _to_mil(proposed_raw, geom_unit) if _num(proposed_raw) else None
            axis["quantized"] = bool(part.get("quantized"))
            limit_grid_raw = part.get("limitGridMil")
            axis["limitGridMil"] = _to_mil(limit_grid_raw, geom_unit) if _num(limit_grid_raw) else None
            if unit == "mm":
                axis["unit"] = "mm"
                axis["dispBefore"] = float(before) if _num(before) else axis["beforeMil"] * MM_PER_MIL
                axis["dispAfter"] = float(after) if _num(after) else axis["r"] * MM_PER_MIL
                axis["dispBase"] = orig_base_r * MM_PER_MIL
                axis["dispLimit"] = float(limit_raw) if _num(limit_raw) else axis["limitMil"] * MM_PER_MIL
                axis["dispGap"] = float(gap_raw) if _num(gap_raw) else None
                axis["dispProposed"] = float(proposed_raw) if _num(proposed_raw) else None
                axis["dispLimitGrid"] = float(limit_grid_raw) if _num(limit_grid_raw) else None
            elif unit == "mil":
                axis["unit"] = "mil"
                for k in ("dispBefore", "dispAfter", "dispBase", "dispLimit", "dispGap", "dispProposed", "dispLimitGrid"):
                    axis.pop(k, None)
        entry["changed"] = True


def effective_state(task, target, rounds=None, *, fallback=None, layers=None):
    """沿 baseVersion 还原目标轮各物理层的有效反焊盘半径。"""
    layers = layers if layers is not None else (task.get("layers") or [])
    rounds = list(rounds if rounds is not None else task.get("rounds") or [])
    if target not in rounds:
        # 轮次可能来自优化计划副本；保留同版本工作台轮次作为调整来源。
        if not any(r is target for r in rounds):
            rounds = [*rounds, target]
    cycle = target.get("cycleId", 1)
    by_version = {}
    for row in rounds:
        if isinstance(row, dict) and row.get("cycleId", 1) == cycle and isinstance(row.get("version"), str):
            by_version[row["version"]] = row
    cache, visiting = {}, set()

    def resolve(row):
        ident = id(row)
        if ident in cache:
            return cache[ident]
        if ident in visiting:
            return _base_state(layers)
        visiting.add(ident)
        parent = by_version.get(row.get("baseVersion")) if row.get("number") != 0 else None
        state = _base_state(layers) if parent is None or parent is row else resolve(parent)
        state = deepcopy(state)
        if row is target:
            adj = _adjustment(row, fallback)
        else:
            adj = _adjustment(row)
        _apply(state, adj)
        visiting.discard(ident)
        cache[ident] = state
        return state

    return resolve(target)


def _polygon(points):
    return " ".join(f"{_fmt(point[0])},{_fmt(point[1])}" for point in points
                    if isinstance(point, (list, tuple)) and len(point) >= 2)


def _axis_dim(axis):
    """计算半径尺寸线的起点、外缘端点及垂直刻度单位向量，兼容水平、垂直与斜向孔对。"""
    p, n, r = axis["p"], axis["n"], axis["r"]
    dx, dy = n[0] - p[0], n[1] - p[1]
    length = math.hypot(dx, dy)
    if length > 1e-6 and abs(dx) >= abs(dy):
        anchor = n if n[0] >= p[0] else p
        sign = 1.0 if anchor is n else -1.0
        ux, uy = sign * dx / length, sign * dy / length
    else:
        anchor = n
        ux, uy = 1.0, 0.0
    tip = (anchor[0] + r * ux, anchor[1] + r * uy)
    return anchor, tip, (ux, uy)


def _has_diff_proposed(axis):
    if axis.get("unit") == "mm":
        proposed = axis.get("dispProposed")
        after = axis.get("dispAfter", axis["r"] * MM_PER_MIL)
    else:
        proposed = axis.get("proposedMil")
        after = axis["r"]
    if not _num(proposed):
        return False
    return abs(float(proposed) - float(after)) > 1e-9 or bool(axis.get("quantized"))


def _svg(layer, axes, *, version, number, seq):
    """与任务页反焊盘预览同源的静态 SVG，增加半径尺寸线与数值标记。"""
    geometry = layer["geom"]
    if not axes:
        return ""
    dims = [_axis_dim(a) for a in axes]
    # 按轴线、反焊盘外缘与局部障碍自适应取景，兼容水平、垂直与大节距连接器。
    xs = []
    ys = []
    for patch in layer.get("patches", []):
        for x, y in patch["points"]:
            xs.append(x)
            ys.append(y)
    for axis, (anchor, tip, _) in zip(axes, dims):
        r_ext = max(float(axis["r"]), 8.0)
        for pt in (axis["p"], axis["n"]):
            xs.extend([pt[0] - r_ext, pt[0] + r_ext])
            ys.extend([pt[1] - r_ext, pt[1] + r_ext])
        xs.append(tip[0])
        ys.append(tip[1])
        for hit in axis.get("hits") or []:
            if isinstance(hit, dict) and isinstance(hit.get("hit"), list) and len(hit["hit"]) >= 2:
                hx, hy = hit["hit"][0], hit["hit"][1]
                if abs(hx - anchor[0]) <= 60 and abs(hy - anchor[1]) <= 60:
                    xs.append(hx)
                    ys.append(hy)
    cx_ref = sum(a["p"][0] + a["n"][0] for a in axes) / (len(axes) * 2)
    cy_ref = sum(a["p"][1] + a["n"][1] for a in axes) / (len(axes) * 2)
    for void in geometry.get("voids", []):
        for pt in (void.get("points") or []) if isinstance(void, dict) else []:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                if abs(pt[0] - cx_ref) <= 75 and abs(pt[1] - cy_ref) <= 75:
                    xs.append(pt[0])
                    ys.append(pt[1])
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    vb_left = min_x - 16.0
    leader_x = max(max_x + 6.5, max(tip[0] for _, tip, _ in dims) + 6.5)
    label_x = leader_x + 2.0
    label_pad = 104.0 if any(_has_diff_proposed(a) for a in axes) else 88.0
    vb_width = max(165.0, (label_x + label_pad) - vb_left)
    mid_y = (min_y + max_y) / 2.0
    vb_height = max(max_y - min_y + 28.0, 78.0 if len(axes) > 1 else 96.0)
    vb_top = -mid_y - vb_height / 2.0

    # 避免多轴标签纵向重叠。
    order = sorted(range(len(axes)), key=lambda i: -dims[i][1][1])
    label_ys = [0.0] * len(axes)
    prev_y = None
    for idx in order:
        y = -dims[idx][1][1]
        if prev_y is not None and y - prev_y < 11.5:
            y = prev_y + 11.5
        label_ys[idx] = y
        prev_y = y
    if label_ys:
        need_bot = max(label_ys) + 18.0
        if need_bot > vb_top + vb_height:
            vb_height = need_bot - vb_top

    gid = "vg-grid-" + re.sub(r"[^a-zA-Z0-9_-]", "-", f"{seq}-{layer['name']}-{number}-{version}")[:60]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{_fmt(vb_left)} {_fmt(vb_top)} {_fmt(vb_width)} {_fmt(vb_height)}" '
           f'role="img" aria-label="{_esc(layer["name"])} 第 {_esc(number)} 轮反焊盘逐层尺寸图，'
           f'{_esc(version)}，Y 轴向上">']
    out.append(f'<defs><pattern id="{gid}" width="10" height="10" patternUnits="userSpaceOnUse">'
               '<path d="M10 0H0V10 M5 0V10 M0 5H10" stroke="#83b8cf" stroke-opacity=".14" '
               'stroke-width=".16" fill="none"/><circle cx=".2" cy=".2" r=".24" fill="#5a7484"/>'
               '</pattern></defs>')
    out.append(f'<rect x="{_fmt(vb_left)}" y="{_fmt(vb_top)}" width="{_fmt(vb_width)}" height="{_fmt(vb_height)}" fill="#102538"/>')
    out.append('<g transform="scale(1 -1)">')
    out.append(f'<rect x="{_fmt(vb_left - 40)}" y="{_fmt(-(vb_top + vb_height) - 40)}" '
               f'width="{_fmt(vb_width + 80)}" height="{_fmt(vb_height + 80)}" fill="url(#{gid})"/>')
    voids = [v for v in geometry.get("voids", []) if isinstance(v, dict) and isinstance(v.get("points"), list)]
    bridging = [a for a in axes if a.get("bridge")]
    # 轮廓与填色分开绘制，仅暴露并集外轮廓（与原交互预览一致）。
    for outline in (True, False):
        attr = ('stroke="#56ebcd" stroke-width="1.05" stroke-linejoin="round"' if outline
                else 'fill="#10525a"')
        out.append(f'<g {attr}>')
        for void in voids:
            out.append(f'<polygon points="{_polygon(void["points"])}"/>')
        for axis in bridging:
            p, n, r = axis["p"], axis["n"], axis["r"]
            dx, dy = n[0] - p[0], n[1] - p[1]
            length = math.hypot(dx, dy)
            angle = math.degrees(math.atan2(dy, dx))
            out.append(f'<rect x="{_fmt(-r)}" y="{_fmt(-r)}" width="{_fmt(length + 2 * r)}" '
                       f'height="{_fmt(2 * r)}" rx="{_fmt(r)}" '
                       f'transform="translate({_fmt(p[0])} {_fmt(p[1])}) rotate({_fmt(angle)})"/>')
        out.append('</g>')
    if bridging:
        for void in voids:
            out.append(f'<polygon points="{_polygon(void["points"])}" fill="none" stroke="#87d9cd" '
                       'stroke-width=".3" stroke-dasharray="1.2 1.1"/>')
    for axis in axes:
        p, n = axis["p"], axis["n"]
        out.append(f'<line x1="{_fmt(p[0])}" y1="{_fmt(p[1])}" x2="{_fmt(n[0])}" y2="{_fmt(n[1])}" '
                   'stroke="#82e6d7" stroke-width=".24" stroke-dasharray="2 1"/>')
    for path in geometry.get("paths", []):
        if not isinstance(path, dict) or not isinstance(path.get("points"), list):
            continue
        color = "#805b32" if path.get("net") == "GND" else "#df993b"
        out.append(f'<polygon points="{_polygon(path["points"])}" fill="{color}">'
                   f'<title>{_esc(path.get("net"))} #{_esc(path.get("id"))}</title></polygon>')
    for patch in layer.get("patches", []):
        if patch["points"]:
            out.append(f'<polygon points="{_polygon(patch["points"])}" fill="#c38aff" fill-opacity=".7" '
                       f'stroke="#ead2ff" stroke-width=".4"><title>{_esc(patch["net"])} 补铜 '
                       f'{_fmt(patch["lengthMil"])} × {_fmt(patch["widthMil"])} mil</title></polygon>')
    for pad in geometry.get("pads", []):
        if not isinstance(pad, dict) or not all(_num(pad.get(k)) for k in ("x", "y", "r", "drillR")):
            continue
        sig = bool(pad.get("sig"))
        out.append(f'<g transform="translate({_fmt(pad["x"])} {_fmt(pad["y"])})">'
                   f'<title>{_esc(pad.get("net"))} #{_esc(pad.get("id"))} ({_fmt(pad["x"])}, {_fmt(pad["y"])}) mil</title>'
                   f'<circle r="{_fmt(pad["r"])}" fill="{"#f7bb55" if sig else "#a57238"}" '
                   f'stroke="{"#ffe6a2" if sig else "#d4a963"}" stroke-width=".28"/>'
                   f'<circle r="{_fmt(pad["drillR"])}" fill="#071728" stroke="{"#ffe7aa" if sig else "#efbf6a"}" stroke-width=".32"/></g>')
    for axis, (anchor, tip, (ux, uy)) in zip(axes, dims):
        # 半径尺寸线：从孔心至反焊盘外缘，两端垂直刻线，文字在右侧标注。
        tx, ty = -uy * 0.9, ux * 0.9
        out.append(f'<g stroke="#ffe09a" stroke-width=".32" fill="none">'
                   f'<line x1="{_fmt(anchor[0])}" y1="{_fmt(anchor[1])}" x2="{_fmt(tip[0])}" y2="{_fmt(tip[1])}"/>'
                   f'<line x1="{_fmt(anchor[0] - tx)}" y1="{_fmt(anchor[1] - ty)}" '
                   f'x2="{_fmt(anchor[0] + tx)}" y2="{_fmt(anchor[1] + ty)}"/>'
                   f'<line x1="{_fmt(tip[0] - tx)}" y1="{_fmt(tip[1] - ty)}" '
                   f'x2="{_fmt(tip[0] + tx)}" y2="{_fmt(tip[1] + ty)}"/>'
                   f'</g>')
        out.append(f'<circle cx="{_fmt(tip[0])}" cy="{_fmt(tip[1])}" r=".55" fill="#ffe09a"/>')
        for hit in axis.get("hits", []):
            if isinstance(hit, dict) and isinstance(hit.get("hit"), list) and len(hit["hit"]) >= 2:
                hit_limit = axis.get("dispLimit", axis["limitMil"] * MM_PER_MIL) if axis.get("unit") == "mm" else axis["limitMil"]
                hit_unit = "mm" if axis.get("unit") == "mm" else "mil"
                out.append(f'<circle cx="{_fmt(hit["hit"][0])}" cy="{_fmt(hit["hit"][1])}" r="1.05" '
                           f'fill="#ff764f" stroke="#ffe3bf" stroke-width=".32">'
                           f'<title>{_esc(hit.get("obstacle"))} #{_esc(hit.get("id"))} · R {_fmt(hit_limit)} {hit_unit}</title></circle>')
    out.append('</g>')
    for axis in axes:
        for text, point in (("P", axis["p"]), ("N", axis["n"])):
            out.append(f'<text x="{_fmt(point[0])}" y="{_fmt(-point[1])}" text-anchor="middle" '
                       f'dy=".35em" font-size="{3.2 if axis.get("label") == "微孔" else 4.2}" '
                       f'font-weight="700" fill="white">{text}</text>')
    for idx, (axis, (_, tip, _)) in enumerate(zip(axes, dims)):
        x, y, ly = tip[0], -tip[1], label_ys[idx]
        if abs(ly - y) > 0.2:
            out.append(f'<path d="M{_fmt(x)} {_fmt(y)} L{_fmt(leader_x - 2.5)} {_fmt(ly)} H{_fmt(leader_x)}" '
                       'stroke="#70c6be" stroke-width=".28" fill="none"/>')
        else:
            out.append(f'<path d="M{_fmt(x)} {_fmt(y)} H{_fmt(leader_x)}" stroke="#70c6be" stroke-width=".28"/>')
        out.append(f'<circle cx="{_fmt(x)}" cy="{_fmt(y)}" r=".75" fill="#7ff2dc"/>')
        unit = axis.get("unit") or "mil"
        if unit == "mm":
            r_disp = axis.get("dispAfter", axis["r"] * MM_PER_MIL)
            base_disp = axis.get("dispBase", axis["baseR"] * MM_PER_MIL)
            limit_disp = axis.get("dispLimit", axis["limitMil"] * MM_PER_MIL)
            gap_disp = axis.get("dispGap")
            prop_disp = axis.get("dispProposed")
        else:
            r_disp = axis["r"]
            base_disp = axis["baseR"]
            limit_disp = axis["limitMil"]
            gap_disp = axis.get("gapMil")
            prop_disp = axis.get("proposedMil")
        out.append(f'<text x="{_fmt(label_x)}" y="{_fmt(ly)}" dy=".35em" font-size="3.35" fill="#d9fff7" '
                   f'font-weight="700">{_esc(axis.get("label", ""))} · R {_fmt(r_disp)} {unit}</text>')
        if _has_diff_proposed(axis):
            detail = f"原 {_fmt(base_disp)} · 提议 {_fmt(prop_disp)} → 下发 {_fmt(r_disp)} · 上限 {_fmt(limit_disp)}"
        else:
            detail = f"原 {_fmt(base_disp)} · 上限 {_fmt(limit_disp)}"
        if gap_disp is not None:
            detail += f" · 净距 {_fmt(gap_disp)}"
        detail += " · 拟加桥" if axis.get("bridge") else " · 原避空"
        out.append(f'<text x="{_fmt(label_x)}" y="{_fmt(ly + 4.2)}" dy=".35em" font-size="2.45" fill="#9fc7d6">'
                   f'{_esc(detail)}</text>')
    scale_x, scale_y = leader_x, vb_top + vb_height - 13.0
    scale_label = "0.254 mm (10 mil)" if any(a.get("unit") == "mm" for a in axes) else "10 mil"
    out.append(f'<path d="M{_fmt(scale_x)} {_fmt(scale_y)} v2 h10 v-2" stroke="#a8bdcc" fill="none" stroke-width=".4"/>')
    out.append(f'<text x="{_fmt(scale_x + 5)}" y="{_fmt(scale_y + 7)}" fill="#bcd0df" text-anchor="middle" font-size="3.35">{scale_label}</text>')
    out.append('</svg>')
    return "".join(out)


def _render(task, row, rounds=None, fallback=None, *, layers=None):
    layers = layers if layers is not None else (task.get("layers") or [])
    if not isinstance(layers, list) or not layers:
        return None
    state = effective_state(task, row, rounds, fallback=fallback, layers=layers)
    out_layers = []
    for seq, layer in enumerate(state):
        if not layer["axes"]:
            continue
        version = str(row.get("version", ""))
        number = row.get("number", "")
        svg = _svg(layer, layer["axes"], version=version, number=number, seq=seq)
        if not svg:
            continue
        axes = []
        for axis in layer["axes"]:
            if axis.get("unit") == "mm":
                entry = dict(label=axis.get("label", ""),
                             beforeMil=axis.get("dispBefore", axis["beforeMil"] * MM_PER_MIL),
                             afterMil=axis.get("dispAfter", axis["r"] * MM_PER_MIL),
                             baseMil=axis.get("dispBase", axis["baseR"] * MM_PER_MIL),
                             limitMil=axis.get("dispLimit", axis["limitMil"] * MM_PER_MIL),
                             gapMil=axis.get("dispGap"),
                             bridge=bool(axis.get("bridge")),
                             changed=bool(axis.get("changed")))
                if _num(axis.get("dispProposed")):
                    entry["proposedMil"] = axis["dispProposed"]
                if axis.get("quantized"):
                    entry["quantized"] = True
                if _num(axis.get("dispLimitGrid")):
                    entry["limitGridMil"] = axis["dispLimitGrid"]
                entry["unit"] = "mm"
            else:
                entry = dict(label=axis.get("label", ""), beforeMil=axis["beforeMil"],
                             afterMil=axis["r"], baseMil=axis["baseR"], limitMil=axis["limitMil"],
                             gapMil=axis.get("gapMil"), bridge=bool(axis.get("bridge")),
                             changed=bool(axis.get("changed")))
                if _num(axis.get("proposedMil")):
                    entry["proposedMil"] = axis["proposedMil"]
                if axis.get("quantized"):
                    entry["quantized"] = True
                if _num(axis.get("limitGridMil")):
                    entry["limitGridMil"] = axis["limitGridMil"]
                if axis.get("unit"):
                    entry["unit"] = axis["unit"]
            axes.append(entry)
        out_layers.append(dict(layer=layer["name"], changed=bool(layer.get("changed")),
                               axes=axes, svg=svg, patches=layer.get("patches", [])))
    if not out_layers:
        return None
    adjustment = _adjustment(row, fallback)
    return dict(version=str(row.get("version", "")), number=row.get("number", ""),
                cycleId=row.get("cycleId", 1), baseVersion=row.get("baseVersion", ""),
                kind=(adjustment or {}).get("kind", "baseline"), layers=out_layers)


def _digest(raw):
    return sha256(raw).hexdigest()


def _folder(root):
    path = Path(root) / "antipad-plots"
    path.mkdir(exist_ok=True)
    return path


def record(root, task, row, *, rounds=None, fallback=None):
    """在登记轮次时冻结逐层尺寸图；各层 SVG 独立保存，无预览几何时返回 None。"""
    layers = (task.get("layers") or []) if isinstance(task, dict) else []
    if not layers:
        layers = antipad_extract.cached_layers(root, task) or []
    try:
        snapshot = _render(task, row, rounds=rounds, fallback=fallback, layers=layers)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, OSError):
        return None
    if not snapshot:
        return None
    raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    digest = _digest(raw)
    folder = _folder(root)
    path = folder / f"{digest}.json"
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=folder, delete=False, suffix=".part") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            tmp = Path(stream.name)
        try:
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    if digest != _digest(path.read_bytes()):
        raise ValueError("反焊盘图档案写入后校验失败")
    row.update(antipadKey=uuid.uuid4().hex, antipadHash=digest)
    return snapshot


def read(root, digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("反焊盘图摘要无效")
    path = Path(root) / "antipad-plots" / f"{digest}.json"
    raw = path.read_bytes()
    if _digest(raw) != digest:
        raise ValueError("反焊盘图档案已变化")
    return json.loads(raw)


def view(root, task, plan=None, *, layers=None):
    result = {}
    groups = []
    if task:
        groups.append((task.get("rounds", []), task.get("rounds", [])))
    if plan:
        groups.append((plan.get("rounds", []), plan.get("rounds", [])))
    resolved = layers if layers is not None else (
        (task.get("layers") or []) if isinstance(task, dict) else []
    )
    if not resolved and task:
        resolved = antipad_extract.cached_layers(root, task) or []
    for rows, all_rounds in groups:
        for row in rows:
            if not isinstance(row, dict):
                continue
            key, digest = row.get("antipadKey"), row.get("antipadHash")
            if key or digest:
                if not key or not digest or key in result:
                    continue
                try:
                    result[key] = read(root, digest)
                except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                    continue
                continue
            # 历史轮次升级前尚未冻结 antipadKey：若有预览几何，按调整链即时还原供查看与出报告。
            if not resolved or not task:
                continue
            auto_key = row_key(row)
            if not auto_key or auto_key in result:
                continue
            try:
                snap = _render(task, row, rounds=all_rounds, layers=resolved)
            except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError):
                continue
            if snap:
                result[auto_key] = snap
    return result
