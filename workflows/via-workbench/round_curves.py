"""每轮报告的轻量曲线。只保留原始采样点，评分仍使用完整 S4P。

CSV 表头无法证明 Step、Hamming、上升时间、工况及观察端映射，须在 AEDT 复核。
没有原生 TDR 时不从频域数据合成。
"""
import csv
from decimal import Decimal
from hashlib import sha256
from io import TextIOWrapper
from itertools import groupby
import math
from pathlib import Path
import re

from evidence import require
from opt_curves import differential, port_indices, sweep


_MAX_POINTS = 1000
_MARKER_GHZ = 26.56


def _compact(rows, width, pinned):
    """以原样点序号分桶。每列分别取峰、谷及零幅值断点，保留整个对应行。"""
    selected = {rows[0][0], rows[-1][0], *pinned}
    for _, group in groupby(rows, lambda pair: pair[0] // width):
        bucket = list(group)
        for column in range(1, len(bucket[0][1])):
            values = [(point[column], index) for index, point in bucket if point[column] is not None]
            if values:
                selected.update((min(values)[1], max(values)[1]))
            if len(values) < len(bucket):
                selected.add(next(index for index, point in bucket if point[column] is None))
    return [pair for pair in rows if pair[0] in selected]


def _points(samples, *, marker=None):
    # 先按原桶宽压缩新样点。只有余量不足时再翻倍合并相邻桶，避免长扫描退化为几个点。
    rows, width = [], 1
    pinned = ()
    for index, point in enumerate(samples):
        # 在压缩前锁定原始点。若频率落在两点之间，保留两侧完整行，包括零幅值断点。
        if marker is not None and not pinned and point[0] >= marker:
            pinned = (index - 1, index) if index and point[0] > marker else (index,)
        rows.append((index, point))
        if len(rows) > _MAX_POINTS:
            width = max(2, width)
            rows = _compact(rows, width, pinned)
            while len(rows) > _MAX_POINTS * 0.9:
                width *= 2
                rows = _compact(rows, width, pinned)
    if width > 1:
        rows = _compact(rows, width, pinned)
    return [point for _, point in rows]


def _db(amplitude):
    return 20 * math.log10(amplitude) if amplitude else None


def frequency(path, ports, expected_hash=None):
    """返回全扫频的 [GHz, SDD11 dB, SDD21 dB]。幅值为零的项以 None 表示。"""
    ip, inn, op, on = port_indices(ports)
    digest = sha256()
    with sweep(path, digest) as (_, matrices):
        samples = ([f, _db(differential(s, ip, inn, ip, inn)),
                    _db(differential(s, op, on, ip, inn))] for f, s in matrices)
        points = _points(samples, marker=_MARKER_GHZ)
    require(points, "S4P 没有频率样点")
    require(expected_hash is None or digest.hexdigest() == expected_hash, "S4P 摘要与本轮结果不一致")
    return points


_PS = {"s": 1e12, "ms": 1e9, "us": 1e6, "μs": 1e6, "ns": 1e3, "ps": 1, "fs": 1e-3}
_TIME = re.compile(r"Time\s*\[\s*([a-zµμ]+)\s*\]", re.I)
_TRACE = re.compile(
    r"(?:TDRZ\s*\(\s*Diff1\s*\)|Diff1_TDR)\s*\[\s*(?:ohms?|Ω)\s*\]"
    r"(?:\s*-\s*(?:[\w .-]+:\s*[\w .-]+|(?:\$?[\w.]+\s*=\s*'[^']*'\s*)+))?", re.I)
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")


def _number(text):
    text = text.strip()
    require(_NUMBER.fullmatch(text), "TDR 时间和阻抗须为有限数值")
    value = float(text)
    require(math.isfinite(value), "TDR 数值超出范围")
    if value == 0:
        require(not text.lower().partition("e")[0].strip("+-0."), "TDR 数值下溢")
    return value


def same_time_ps(a, b):
    return math.isclose(a, b, rel_tol=5e-16)


def _tdr_rows(stream, *, exact=False):
    rows = csv.reader(stream, strict=True, skipinitialspace=True)
    header = next((row for row in rows if row), [])
    require(len(header) == 2, "请仅导出时间和一条 Diff1 阶跃阻抗曲线")
    time = _TIME.fullmatch(header[0].strip())
    require(time and time[1].casefold() in _PS, "请使用带时间单位的 Time 列，例如 Time [ps]")
    scale = Decimal(str(_PS[time[1].casefold()]))
    require(_TRACE.fullmatch(header[1].strip()), "请选择 TDRZ(Diff1) [ohm] 或 Diff1_TDR [ohm]")
    previous = -math.inf
    for row in rows:
        if not row:
            continue
        require(len(row) == 2, f"TDR 第 {rows.line_num} 行列数不符")
        raw = _number(row[0])
        # 先按 CSV 十进制时间换算，避免 31e-12 s 与 31 ps 落在窗边两侧。
        time_ps = Decimal(row[0].strip()) * scale if raw else Decimal(0)
        ps = float(time_ps)
        require(math.isfinite(ps) and (not raw or ps != 0), "TDR 时间换算超出范围")
        require(ps > previous, f"TDR 第 {rows.line_num} 行时间须严格递增")
        previous = ps
        ohm = _number(row[1])
        yield [time_ps, Decimal(row[1].strip())] if exact else [ps, ohm]


def _samples(path, *, exact=False):
    path = Path(path)
    require(path.suffix.lower() == ".csv" and path.is_file(), "请提供已有的 TDR CSV 文件")
    try:
        with path.open("rb") as raw:
            encoding = "utf-16" if raw.peek(2)[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
            with TextIOWrapper(raw, encoding=encoding, newline="") as stream:
                yield from _tdr_rows(stream, exact=exact)
    except (csv.Error, UnicodeError) as exc:
        raise ValueError("请核对 TDR CSV 编码及分隔符") from exc


def tdr(path):
    """读取原生 Diff1 阶跃阻抗 CSV，返回 [时间 ps, 阻抗 Ω]。保留负时间样点。"""
    points = _points(_samples(path))
    require(len(points) >= 2, "TDR 至少需要两个样点")
    return points


def _add(stats, value, weight):
    """增量累积加权均值及离均差平方和，避免保存整条原始曲线。"""
    total, mean, m2 = stats
    total += weight
    delta = value - mean
    mean += delta * (weight / total)
    return total, mean, m2 + weight * delta * (value - mean)


def measure_tdr(path, window, target):
    """原样点计算有符号平均偏移和窗内 RMS 起伏，同一次读取产生轻量绘图点。"""
    require(isinstance(window, list) and len(window) == 2
            and all(type(v) in (int, float) and -math.inf < v < math.inf for v in window)
            and window[0] < window[1], "请提供递增的 TDR 时间窗 [起点 ps, 终点 ps]")
    require(type(target) in (int, float) and 0 < target < math.inf, "请核对冻结配置中的目标差分阻抗")
    start, end = window
    ordinary = weighted = (0, 0., 0.)
    uniform = True

    def before(a, b):
        return a <= b or same_time_ps(a, b)

    def observe():
        nonlocal ordinary, weighted, uniform
        previous = spacing = None
        for row in _samples(path):
            time, z = row
            if before(start, time) and before(time, end):
                ordinary = _add(ordinary, z, 1)
                if previous is not None:
                    step = time - previous[0]
                    if spacing is None:
                        spacing = step
                    uniform &= math.isclose(step, spacing, rel_tol=1e-9)
                    # 非等间距时，每段时长平分给两端。所有权重共同放大两倍不影响结果。
                    weighted = _add(_add(weighted, previous[1], step), z, step)
                previous = row
            yield row

    points = _points(observe())
    require(points and before(points[0][0], start) and before(end, points[-1][0]), "Diff1 曲线未覆盖整个 TDR 时间窗")
    require(ordinary[0] >= 2, "TDR 时间窗内至少需要两个原始样点")
    total, mean, m2 = ordinary if uniform else weighted
    require(math.isfinite(total) and math.isfinite(mean - target) and 0 <= m2 < math.inf,
            "TDR 时间或阻抗统计超出范围")
    labels = [str(float(v or 0)).removesuffix(".0") for v in window]
    return dict(tdrWindow="–".join(labels) + " ps", tdrOffset=mean - target,
                tdrRipple=math.sqrt(m2 / total)), points
