"""在导入的 AEDB 上只读测量差分对。坐标、线宽及长度的对外单位均为 mm。"""

from collections import Counter, defaultdict
from itertools import groupby
import math
from typing import NamedTuple

import board_native


_EPS = 1e-9
_ANGLE = 1e-6  # 弧度。只容许端点取整带来的微小方向差。


def _clip(a, b, box):
    """只截取框内的中心线，不用整条折线的包围盒推断交叠。"""
    if box is None:
        return a, b
    lo, hi = 0.0, 1.0
    for i in (0, 1):
        delta = b[i] - a[i]
        if not delta:
            if not box[i] <= a[i] <= box[i + 2]:
                return None
            continue
        t0, t1 = (box[i] - a[i]) / delta, (box[i + 2] - a[i]) / delta
        lo, hi = max(lo, min(t0, t1)), min(hi, max(t0, t1))
        if lo >= hi:
            return None
    return [tuple(x + t * (y - x) for x, y in zip(a, b)) for t in (lo, hi)]


def _edges(point, other, box):
    if box is None:
        return 0
    # 每一位对应矩形的一侧。贴边走线不视为从该侧出线。
    return sum(1 << i for i, value in enumerate(box)
               if abs(point[i % 2] - value) <= _EPS and abs(other[i % 2] - value) > _EPS)


def extract(db, p, n, layer=None):
    """每次读取一对网的直线段。缓存仅保存普通数值，调整裁剪框无需再打开整板。"""
    lines = []
    for name, level, path in board_native._net_copper(db, {p, n}):
        if (layer is not None and layer != level) or path.GetPrimitiveType().ToString() != "Path":
            continue
        ident = int(path.GetId())
        width = round(board_native._path_width(path), 9)
        previous = None
        for point in path.GetCenterLine().Points:
            if point.IsArc():
                # EDB 用一条弧高记录连接前后两个顶点，不能把弦当直线。
                previous = None
                continue
            current = (board_native._mm(point.X), board_native._mm(point.Y))
            if previous is not None:
                lines.append((level, name, ident, width, previous, current))
            previous = current
    return lines


def _segments(lines, box):
    layers = defaultdict(list)
    for level, name, ident, width, start, end in lines:
        clipped = _clip(start, end, box)
        if not clipped:
            continue
        a, b = clipped
        if math.dist(a, b) <= _EPS:
            continue
        angle = math.atan2(b[1] - a[1], b[0] - a[0]) % math.pi
        if math.pi - angle <= _ANGLE:
            angle -= math.pi
        layers[level].append((angle, a, b, name, ident, width))
    return layers


class _Span(NamedTuple):
    net: str
    path: int
    width: float
    start: float
    end: float
    offset: float
    slope: float
    start_edges: int
    end_edges: int


def _parallel(segments, box):
    """按走线方向分组。在该方向的坐标系内，x 为沿线距离，y 为法向距离。"""
    spans = []
    for angle, a, b, net, path, width in sorted(segments):
        if not spans or angle - axis > _ANGLE:
            if spans:
                yield spans
            spans = []
            axis = angle
            c, s = math.cos(axis), math.sin(axis)
        (x0, y0, a), (x1, y1, b) = sorted((x*c + y*s, y*c - x*s, (x, y)) for x, y in (a, b))
        if x1 - x0 > _EPS:
            spans.append(_Span(net, path, width, x0, x1, y0, (y1 - y0)/(x1 - x0),
                               _edges(a, b, box), _edges(b, a, box)))
    if spans:
        yield spans


def _coupled(spans):
    # 按全部端点分段扫描。相邻的异网线如果两侧各有更近的配对，跳过这处
    # 蛇形回折之间的空隙。如果只有一侧另有配对，则保留分支冲突供核对。
    events = [(x, i) for i, line in enumerate(spans) for x in (line.start, line.end)]
    active = set()
    left = None
    for right, changes in groupby(sorted(events), key=lambda item: item[0]):
        if len(active) >= 2 and right - left > _EPS:
            mid = (left + right) / 2
            order = sorted((line.offset + (mid - line.start) * line.slope, line)
                           for line in active)
            pairs = []
            nearest = {}
            for (y0, a), (y1, b) in zip(order, order[1:]):
                if a.net == b.net:
                    continue
                pitch = y1 - y0
                pairs.append((a, b, pitch))
                for line in (a, b):
                    nearest[line] = min(nearest.get(line, pitch), pitch)
            matches = [(a, b, pitch) for a, b, pitch in pairs
                       if pitch <= max(nearest[a], nearest[b]) + _EPS
                       and pitch > (a.width + b.width) / 2 + _EPS]
            counts = Counter(line for a, b, _ in matches for line in (a, b))
            for a, b, pitch in matches:
                # 斜线落在同一切边时投影终点不等，检查两条线共同覆盖的端点。
                edge = (a.start_edges & b.start_edges and left <= max(a.start, b.start) + _EPS
                        or a.end_edges & b.end_edges and right >= min(a.end, b.end) - _EPS)
                yield a, b, pitch, right - left, counts[a] > 1 or counts[b] > 1, edge
        for _, i in changes:
            line = spans[i]
            if right == line.start:
                active.add(line)
            else:
                active.discard(line)
        left = right


def measure(db, p, n, *, layer=None, bbox=None):
    """返回按框内耦合长度排序的候选。不同几何分别列出，不能只按首项改宽。

    widthMm 仅在两侧等宽时有值。sharedPaths 表示改宽整个 Path 会牵涉其他
    截面或并行分支。branched 标出分叉及与其共用 Path 的候选，reachesEdge
    表示 P/N 在同一切边出线。Path ID 只对应本次加载的源板，裁剪后不可复用。
    """
    if not all(isinstance(x, str) and x.strip() for x in (p, n)) or p == n:
        raise ValueError("请选择不同的 P/N 网络")
    if layer is not None and (not isinstance(layer, str) or not layer.strip()):
        raise ValueError("请指定有效的出线层")
    _validate_box(bbox)
    return sections(extract(db, p, n, layer), p, n, bbox)


def _validate_box(bbox):
    if bbox is not None and not (isinstance(bbox, (tuple, list)) and len(bbox) == 4
                                 and all(type(v) in (float, int) and math.isfinite(v) for v in bbox)
                                 and bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        raise ValueError("请提供有效的毫米裁剪框")


def sections(lines, p, n, bbox):
    _validate_box(bbox)
    groups = {}
    branched = set()
    for level, segments in _segments(lines, bbox).items():
        for spans in _parallel(segments, bbox):
            for a, b, pitch, length, tied, edge in _coupled(spans):
                if a.net != p:
                    a, b = b, a
                # 斜线投影有端点取整误差，按 1 nm 归并，保留加权实测值。
                key = (level, a.width, b.width, round(pitch, 6))
                if key not in groups:
                    groups[key] = dict(layer=level, pWidthMm=a.width, nWidthMm=b.width,
                                       widthMm=a.width if a.width == b.width else None,
                                       pPathIds=set(), nPathIds=set(), sharedPaths=False,
                                       lengthMm=0.0, pitchMm=0.0)
                row = groups[key]
                row["pPathIds"].add(a.path)
                row["nPathIds"].add(b.path)
                row["lengthMm"] += length
                row["pitchMm"] += pitch * length
                row["sharedPaths"] |= tied
                if edge:
                    row["reachesEdge"] = True
                if tied:
                    branched.update(((p, a.path), (n, b.path)))
    for net, field in ((p, "pPathIds"), (n, "nPathIds")):
        uses = Counter(i for row in groups.values() for i in row[field])
        for row in groups.values():
            row[field] = sorted(row[field])
            row["sharedPaths"] |= any(uses[i] > 1 for i in row[field])
            if any((net, i) in branched for i in row[field]):
                row["branched"] = True
    for row in groups.values():
        row["pitchMm"] = round(row["pitchMm"] / row["lengthMm"], 9)
        row["lengthMm"] = round(row["lengthMm"], 9)
        row["gapMm"] = round(row["pitchMm"] - (row["pWidthMm"] + row["nWidthMm"]) / 2, 9)
    return sorted(groups.values(), key=lambda r: (-r["lengthMm"], r["layer"], r["pitchMm"],
                                                  r["pWidthMm"], r["nWidthMm"]))
