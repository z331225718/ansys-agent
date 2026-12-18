"""离线核对单端四端口 Touchstone 1.x 数据，比较两端差分回损。

端口配对、极性、设计归属、收敛与去嵌需要在导出端核实。文件能证明采样点
上的数值，不能保证网格足以捕获窄峰，也不提供插损审查、TDR 或签收结论。
"""
from __future__ import annotations

import cmath
from contextlib import contextmanager
from hashlib import sha256
import math
from pathlib import Path
from struct import pack

from evidence import require
from scoring import metrics, rank


METRIC = "max(SDD11,SDD22)"
_UNITS = {b"HZ": 1e9, b"KHZ": 1e6, b"MHZ": 1e3, b"GHZ": 1}
_EDGES = ("起始频率", "分界频率", "截止频率")
_LIMITS = ("主频段门限", "高频段门限")
_OPS = ("主频段比较符", "高频段比较符")


def port_indices(ports):
    """将已核对的输入 P/N、输出 P/N 映射到矩阵的零基索引。"""
    require(isinstance(ports, list) and len(ports) == 4
            and all(type(i) is int for i in ports) and sorted(ports) == [1, 2, 3, 4],
            "端口须按输入 P、输入 N、输出 P、输出 N 填写 1 到 4 的不重复编号")
    return tuple(i - 1 for i in ports)


def _criteria(values):
    require(isinstance(values, dict), "缺少冻结配置")
    for key in ("metric", "指标", "回损指标"):
        require(values.get(key, METRIC) == METRIC, "仅支持两端最差差分回损指标 " + METRIC)
    for key in _EDGES + _LIMITS:
        x = values.get(key)
        require(type(x) in (int, float) and -math.inf < x < math.inf, key + "须为有限数值")
    lo, mid, hi = (values[key] for key in _EDGES)
    require(0 <= lo < mid < hi, "冻结配置的起始、分界、截止频率须非负且严格递增")
    require(all(values[key] < 0 for key in _LIMITS), "两段门限须为负数，单位 dB")
    require(all(values.get(key) in ("<", "≤") for key in _OPS), "两段比较符仅支持 < 或 ≤")
    return {key: values[key] for key in _EDGES + _LIMITS + _OPS}


def _number(token):
    try:
        x = float(token)
    except ValueError:
        raise ValueError("S4P 中存在非法数值") from None
    require(math.isfinite(x) and b"_" not in token, "S4P 中须使用有限数值")
    if x == 0:
        require(not token.lower().partition(b"e")[0].strip(b"+-0."), "S4P 数值下溢")
    return x


def _lines(stream, digest):
    for line, raw in enumerate(stream, 1):
        digest.update(raw)
        if line == 1:
            raw = raw.removeprefix(b"\xef\xbb\xbf")
        data = raw.partition(b"!")[0].strip()
        if data:
            yield line, data


def _header(lines):
    _, header = next(lines, (0, b""))
    fields = header[1:].upper().split()
    require(header.startswith(b"#") and len(fields) == 5
            and fields[1] == b"S" and fields[3] == b"R",
            "请提供单端四端口 S 参数，显式声明格式，如 # GHz S DB R 50")
    unit, _, form, _, resistance = fields
    require(unit in _UNITS, "S4P 频率单位仅支持 Hz、kHz、MHz、GHz")
    require(form in (b"RI", b"MA", b"DB"), "S4P 仅支持 RI、MA 或 DB")
    reference = _number(resistance)
    require(reference > 0, "S4P 参考阻抗须为正数")
    return _UNITS[unit], form, reference


def _complex(form, a, b):
    if form == b"RI":
        return complex(a, b)
    if form == b"DB":
        try:
            a = 10 ** (a / 20)
        except OverflowError:
            raise ValueError("S4P dB 转换溢出") from None
        require(a > 0, "S4P dB 转换下溢")
    require(a >= 0, "S4P MA 幅值不能为负")
    return cmath.rect(a, math.radians(b))


def _matrices(lines, divisor, form):
    previous = -1
    matrix = []
    for line, data in lines:
        parts = data.split()
        if not matrix:
            original = _number(parts.pop(0))
            freq = original / divisor
            require(original == 0 or freq != 0, f"S4P 第 {line} 行频率换算下溢")
            require(freq > previous and freq >= 0, f"S4P 第 {line} 行频率须非负、严格递增")
            previous = freq
        # 每个新频点独占一条起始行。续行仅允许完整数对，禁止跨频点补齐残缺矩阵。
        require(parts and len(parts) % 2 == 0 and len(matrix) + len(parts) // 2 <= 16,
                f"S4P 第 {line} 行四端口矩阵格式错误")
        for i in range(0, len(parts), 2):
            matrix.append(_complex(form, _number(parts[i]), _number(parts[i + 1])))
        if len(matrix) == 16:
            yield freq, matrix
            matrix = []
    require(not matrix, "S4P 末尾四端口矩阵不完整")


@contextmanager
def sweep(path, digest):
    """单遍读取 Touchstone 全扫频。完整迭代后 digest 覆盖包括注释在内的原始字节。"""
    path = Path(path)
    require(path.suffix.lower() == ".s4p" and path.is_file(), "请提供已有的 .s4p 四端口文件")
    with path.open("rb") as stream:
        lines = _lines(stream, digest)
        divisor, form, reference = _header(lines)
        yield reference, _matrices(lines, divisor, form)


def differential(s, rp, rn, ip, inn):
    """四端口按行存储。接收端为行，激励端为列，先做复数差模变换再取模。"""
    difference = s[rp*4+ip] - s[rp*4+inn] - s[rn*4+ip] + s[rn*4+inn]
    try:
        value = abs(difference / 2)
    except OverflowError:
        raise ValueError("S4P 差模幅值计算溢出") from None
    require(math.isfinite(value), "S4P 差模幅值须为有限值")
    require(value or not difference, "S4P 差模幅值计算下溢")
    return value


def evaluate(path: Path, values: dict, *, ports: list[int]) -> dict:
    """按冻结配置的两段闭区间计分，频率为 GHz。并列峰取首次出现的频点。

    samples 只计考核范围，分界点计一次。仅要求三处边界有文件原始样点且各段
    至少一个内点，不插值、不外推。TDR 扫频上限不参与回损判定。
    """
    ip, inn, op, on = port_indices(ports)
    criteria = _criteria(values)
    lo, mid, hi = (criteria[k] for k in _EDGES)
    source, grid, matrices = sha256(), sha256(), sha256()
    missing = {lo, mid, hi}
    counts = [0, 0]
    peaks = [(-1, None), (-1, None)]
    samples, gap, last = 0, 0, lo
    with sweep(path, source) as (reference, samples_ghz):
        for f, s in samples_ghz:
            if not lo <= f <= hi:
                continue
            missing.discard(f)
            samples += 1
            gap = max(gap, f - last)
            last = f
            grid.update(pack(">d", f or 0.0))
            # 归一化正负零，防止仅更换注释、行尾或零值符号被当成新解。
            matrices.update(pack(">32d", *(x or 0.0 for z in s for x in (z.real, z.imag))))
            peak = max(differential(s, ip, inn, ip, inn), differential(s, op, on, op, on))
            for i, include in enumerate((f <= mid, f >= mid)):
                if include:
                    counts[i] += 1
                    if peak > peaks[i][0]:
                        peaks[i] = peak, f
    require(not missing, f"S4P 缺少考核边界频点 {sorted(missing)} GHz，请检查频率单位与覆盖")
    require(min(counts) >= 3, "S4P 采样不足，主段和高段各需至少一个内部频点")
    scores = {}
    for key, (peak, f) in zip(("main", "high"), peaks):
        require(peak > 0, "整段差分反射为零，无法给出有限的 dB 最差值")
        scores[key] = 20 * math.log10(peak)
        scores[key + "Freq"] = f
    return dict(**metrics(scores, criteria), samples=samples, maxGapGHz=gap, metric=METRIC,
                ports=ports.copy(), referenceOhm=reference, criteria=criteria,
                curveHash=source.hexdigest(), gridHash=grid.hexdigest(), matrixHash=matrices.hexdigest())


def compare(reference: dict, candidate: dict) -> dict:
    """只比较两份 evaluate 结果。先主段达标，再高段达标，均达标后按全带峰值排序。

    同档均未达标时优先降低尚未通过的首段峰值，再比较另一段。better 只表示
    数值排序靠前，两版都达标时仍需复核整带、高段表现与求解波动。持平不换版。
    """
    for key in ("criteria", "ports", "metric", "referenceOhm", "gridHash"):
        require(key in reference and reference[key] == candidate.get(key),
                "两份曲线的频段门限、端口、指标、参考阻抗或采样网格不同，请先统一条件")
    for key in ("curveHash", "matrixHash"):
        require(reference.get(key) and candidate.get(key) and reference[key] != candidate[key],
                "缺少曲线证据、原文件相同或带内复数矩阵相同，请核对导出与求解版本")
    old, new = rank(reference), rank(candidate)
    return dict(better=new < old, tied=new == old, needsBandReview=old[0] == new[0] == 0)
