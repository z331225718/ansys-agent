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


def _esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def _num(value):
    return type(value) in (int, float) and math.isfinite(value)


def _fmt(value):
    if not _num(value):
        return "—"
    return f"{float(value):.4f}".rstrip("0").rstrip(".")


def _norm(name):
    return re.sub(r"^l0+(?=\d)", "l", str(name).casefold())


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
    if not isinstance(adjustment, dict) or adjustment.get("kind") != "antiPad":
        return
    parts = adjustment.get("perLayer") if isinstance(adjustment.get("perLayer"), list) else [adjustment]
    for part in parts:
        if not isinstance(part, dict):
            continue
        name = _norm(part.get("layer", ""))
        entry = next((row for row in state if _norm(row["name"]) == name), None)
        if not entry or not entry["axes"]:
            continue
        before, after = part.get("beforeMil"), part.get("afterMil")
        axes = entry["axes"]
        matched = [i for i, axis in enumerate(axes)
                   if _num(before) and abs(axis["r"] - float(before)) <= max(1e-6, abs(float(before)) * 1e-9)]
        if not matched and len(axes) == 1:
            matched = [0]
        if not matched:
            matched = list(range(len(axes)))
        for i in matched:
            axis = axes[i]
            axis["beforeMil"] = float(before) if _num(before) else axis["r"]
            if _num(after):
                axis["r"] = float(after)
            axis["bridge"] = bool(part.get("bridge"))
            axis["changed"] = True
            if _num(part.get("gapMil")):
                axis["gapMil"] = float(part["gapMil"])
            if _num(part.get("limitMil")):
                axis["limitMil"] = float(part["limitMil"])
        entry["changed"] = True


def effective_state(task, target, rounds=None, *, fallback=None):
    """沿 baseVersion 还原目标轮各物理层的有效反焊盘半径。"""
    layers = task.get("layers") or []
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


def _svg(layer, axes, *, version, number, seq):
    """与任务页反焊盘预览同源的静态 SVG，增加半径尺寸线与数值标记。"""
    geometry = layer["geom"]
    if not axes:
        return ""
    middle = sum(a["p"][1] + a["n"][1] for a in axes) / (len(axes) * 2)
    height = 78 if len(axes) > 1 else 96
    top = -middle - height / 2
    width = 190
    gid = "vg-grid-" + re.sub(r"[^a-zA-Z0-9_-]", "-", f"{seq}-{layer['name']}-{number}-{version}")[:60]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-46 {_fmt(top)} {width} {height}" '
           f'role="img" aria-label="{_esc(layer["name"])} 第 {_esc(number)} 轮反焊盘逐层尺寸图，'
           f'{_esc(version)}，Y 轴向上">']
    out.append(f'<defs><pattern id="{gid}" width="10" height="10" patternUnits="userSpaceOnUse">'
               '<path d="M10 0H0V10 M5 0V10 M0 5H10" stroke="#83b8cf" stroke-opacity=".14" '
               'stroke-width=".16" fill="none"/><circle cx=".2" cy=".2" r=".24" fill="#5a7484"/>'
               '</pattern></defs>')
    out.append(f'<rect x="-46" y="{_fmt(top)}" width="{width}" height="{height}" fill="#102538"/>')
    out.append('<g transform="scale(1 -1)">')
    out.append(f'<rect x="-200" y="-100" width="400" height="200" fill="url(#{gid})"/>')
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
    for pad in geometry.get("pads", []):
        if not isinstance(pad, dict) or not all(_num(pad.get(k)) for k in ("x", "y", "r", "drillR")):
            continue
        sig = bool(pad.get("sig"))
        out.append(f'<g transform="translate({_fmt(pad["x"])} {_fmt(pad["y"])})">'
                   f'<title>{_esc(pad.get("net"))} #{_esc(pad.get("id"))} ({_fmt(pad["x"])}, {_fmt(pad["y"])}) mil</title>'
                   f'<circle r="{_fmt(pad["r"])}" fill="{"#f7bb55" if sig else "#a57238"}" '
                   f'stroke="{"#ffe6a2" if sig else "#d4a963"}" stroke-width=".28"/>'
                   f'<circle r="{_fmt(pad["drillR"])}" fill="#071728" stroke="{"#ffe7aa" if sig else "#efbf6a"}" stroke-width=".32"/></g>')
    for axis in axes:
        n = axis["n"]
        r = axis["r"]
        # 半径尺寸线：从 N 孔心至反焊盘外缘，两端刻线，文字在右侧标注。
        x1, x2, y = n[0], n[0] + r, n[1]
        out.append(f'<g stroke="#ffe09a" stroke-width=".32" fill="none">'
                   f'<line x1="{_fmt(x1)}" y1="{_fmt(y)}" x2="{_fmt(x2)}" y2="{_fmt(y)}"/>'
                   f'<line x1="{_fmt(x1)}" y1="{_fmt(y - .9)}" x2="{_fmt(x1)}" y2="{_fmt(y + .9)}"/>'
                   f'<line x1="{_fmt(x2)}" y1="{_fmt(y - .9)}" x2="{_fmt(x2)}" y2="{_fmt(y + .9)}"/>'
                   f'</g>')
        out.append(f'<circle cx="{_fmt(x2)}" cy="{_fmt(y)}" r=".55" fill="#ffe09a"/>')
        for hit in axis.get("hits", []):
            if isinstance(hit, dict) and isinstance(hit.get("hit"), list) and len(hit["hit"]) >= 2:
                out.append(f'<circle cx="{_fmt(hit["hit"][0])}" cy="{_fmt(hit["hit"][1])}" r="1.05" '
                           f'fill="#ff764f" stroke="#ffe3bf" stroke-width=".32">'
                           f'<title>{_esc(hit.get("obstacle"))} #{_esc(hit.get("id"))} · R {_fmt(axis["limitMil"])} mil</title></circle>')
    out.append('</g>')
    for axis in axes:
        for text, point in (("P", axis["p"]), ("N", axis["n"])):
            out.append(f'<text x="{_fmt(point[0])}" y="{_fmt(-point[1])}" text-anchor="middle" '
                       f'dy=".35em" font-size="{3.2 if axis.get("label") == "微孔" else 4.2}" '
                       f'font-weight="700" fill="white">{text}</text>')
    for axis in axes:
        n, r = axis["n"], axis["r"]
        x, y = n[0] + r, -n[1]
        out.append(f'<path d="M{_fmt(x)} {_fmt(y)} H55" stroke="#70c6be" stroke-width=".28"/>')
        out.append(f'<circle cx="{_fmt(x)}" cy="{_fmt(y)}" r=".75" fill="#7ff2dc"/>')
        out.append(f'<text x="57" y="{_fmt(y)}" dy=".35em" font-size="3.35" fill="#d9fff7" '
                   f'font-weight="700">{_esc(axis.get("label", ""))} · R {_fmt(r)} mil</text>')
        detail = f"原 {_fmt(axis['baseR'])} · 上限 {_fmt(axis['limitMil'])}"
        if axis.get("gapMil") is not None:
            detail += f" · 净距 {_fmt(axis['gapMil'])}"
        detail += " · 拟加桥" if axis.get("bridge") else " · 原避空"
        out.append(f'<text x="57" y="{_fmt(y + 4.2)}" dy=".35em" font-size="2.45" fill="#9fc7d6">'
                   f'{_esc(detail)}</text>')
    scale_x, scale_y = 55, 18 - middle
    out.append(f'<path d="M{scale_x} {_fmt(scale_y)} v2 h10 v-2" stroke="#a8bdcc" fill="none" stroke-width=".4"/>')
    out.append(f'<text x="60" y="{_fmt(scale_y + 7)}" fill="#bcd0df" text-anchor="middle" font-size="3.35">10 mil</text>')
    out.append('</svg>')
    return "".join(out)


def _render(task, row, rounds=None, fallback=None):
    layers = task.get("layers") or []
    if not isinstance(layers, list) or not layers:
        return None
    state = effective_state(task, row, rounds, fallback=fallback)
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
            axes.append(dict(label=axis.get("label", ""), beforeMil=axis["beforeMil"],
                             afterMil=axis["r"], baseMil=axis["baseR"], limitMil=axis["limitMil"],
                             gapMil=axis.get("gapMil"), bridge=bool(axis.get("bridge")),
                             changed=bool(axis.get("changed"))))
        out_layers.append(dict(layer=layer["name"], changed=bool(layer.get("changed")),
                               axes=axes, svg=svg))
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
    try:
        snapshot = _render(task, row, rounds=rounds, fallback=fallback)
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


def view(root, task, plan=None):
    result = {}
    rows = []
    if task:
        rows.extend(task.get("rounds", []))
    if plan:
        rows.extend(plan.get("rounds", []))
    for row in rows:
        key, digest = row.get("antipadKey"), row.get("antipadHash")
        if not key or not digest or key in result:
            continue
        try:
            result[key] = read(root, digest)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            continue
    return result
