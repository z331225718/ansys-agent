"""按分段传播时间筛选 TDR 候选，使用两条原始曲线反校试调位置。"""
import argparse
import bisect
import csv
import json
import math
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

HELP = """
python -B tdr_locate.py case.json
python -B tdr_locate.py case.json --base base/Diff1_TDR.csv --trial L3/Diff1_TDR.csv --same-condition

模拟 case.json（UTF-8，时间均为曲线轴绝对读数，单位 ps）
{"unit":"mm","source":"A","zero_ps":0,"target_ps":15,"tolerance_ps":2,
 "path":[["A","TOP","line",0.2,3,3.5],["TOP","L2","via",0.12,3.4,4],
         ["L2","B","line",2.24,2.6,3.5]],
 "stubs":[["L2","tip","stub",0.3,3.4,4]]}

每行依次给起点、终点、类型、长度、有效 Dk 下限和上限。节点名唯一，主路按
A 到 B 依次连接，source 选任一端节点，自动定向。line 给参考面内实际全段
中心线长，不能只取端口直段。via 按实板逐层给孔深。stub 从主路节点向外
列出，分段时父段在前，无残桩明确写 []。unit 支持 mm、um、mil、in。
Dk 用有效传播范围，勿直接当作材料静态值。zero_ps 为激励侧参考面所在读数。
axis 默认 roundtrip（往返），单程填 oneway，CSV 和目标必须已在同一轴。
tolerance_ps 是目标峰谷允许时间偏差，可另给 resolution_ps 表示有效时间分辨率。
CSV 例 Time [ps],TDRZ(Diff1) [ohm]，须同窗全采样，禁用抽点图。
输出 JSON，0 表示生成报告（检查反校结论），2 表示输入或证据校验失败。
"""
MM = {"mm": 1, "um": .001, "mil": .0254, "in": 25.4}
PS = {"s": 1e12, "ms": 1e9, "us": 1e6, "μs": 1e6, "ns": 1e3, "ps": 1, "fs": .001}
TIME_EPS_PS = Decimal("1e-6")  # 采样时间换算及对齐的绝对容差
TRACE = re.compile(r"(?:TDRZ\s*\(\s*Diff1\s*\)|Diff1_TDR)\s*\[\s*(?:ohms?|Ω)\s*\]"
                   r"(?:\s*-\s*(?:[\w .-]+:\s*[\w .-]+|(?:\$?[\w.]+\s*=\s*'[^']*'\s*)+))?", re.I)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def finite(x):
    require(type(x) in (int, float) and math.isfinite(x), f"需要有限数值，收到 {x!r}")
    return x


def locate(case):
    unit, source = case["unit"], case["source"]
    axis = case.get("axis", "roundtrip")
    require(unit in MM and axis in ("roundtrip", "oneway"), "核对 unit 和 axis")
    factor = (2 if axis == "roundtrip" else 1) * MM[unit] / .299792458
    zero, target, tol = (finite(case[k]) for k in ("zero_ps", "target_ps", "tolerance_ps"))
    require(target >= zero and tol >= 0, "目标早于参考面或容差为负")
    path, stubs = case["path"], case["stubs"]
    require(isinstance(path, list) and path and isinstance(stubs, list), "需要主路和明确的残桩清单")
    for segment in path + stubs:
        require(isinstance(segment, list) and len(segment) == 6, f"核对分段字段 {segment}")
        a, b, kind, length, lo, hi = segment
        require(all(isinstance(n, str) and n.strip() for n in (a, b)), "缺节点名")
        require(finite(length) > 0 and 1 <= finite(lo) <= finite(hi), f"核对 {a} 到 {b} 长度及有效 Dk")
    require(all(s[2] in ("line", "via") for s in path) and any(s[2] == "via" for s in path),
            "主路需 line 或 via，至少给一个实际孔段")
    require(all(s[2] == "stub" for s in stubs), "分支类型须为 stub")
    require(source in (path[0][0], path[-1][1]), "source 必须是主路端点")
    if source == path[-1][1]:
        path = [[b, a, *rest] for a, b, *rest in reversed(path)]
    vias = [i for i, s in enumerate(path) if s[2] == "via"]
    times = {source: [zero, zero]}
    rows, candidates = [], []

    def record(label, start, delay, dk=None, length=0):
        end = [x + y for x, y in zip(start, delay)]
        rows.append(dict(region=label, length=length, effective_dk=dk,
                         start_ps=start, delay_ps=delay, end_ps=end))
        if start[0] <= target + tol + 1e-9 and end[1] >= target - tol - 1e-9:
            candidates.append(label)
        return end

    cursor = source
    for i, (a, b, kind, length, lo, hi) in enumerate(path + stubs):
        require(a in times and b not in times and (kind == "stub" or a == cursor),
                f"检查连接顺序或重复节点 {a} → {b}")
        if kind == "stub":
            name = "残桩分支"
        else:
            cursor = b
            if kind == "via":
                name = "过孔"
                if i == 0 or path[i-1][2] == "line":
                    record("换层入口 " + a, times[a], [0, 0])
            else:
                name = "入线" if i < vias[0] else "出线" if i > vias[-1] else "层间连线"
        delay = [factor * length * math.sqrt(dk) for dk in (lo, hi)]
        times[b] = record(f"{name} {a} → {b}", times[a], delay, [lo, hi], length)
        if kind == "via" and (i == len(path)-1 or path[i+1][2] == "line"):
            record("换层出口 " + b, times[b], [0, 0])
    note = "按有效 Dk 两端累计首达时间，区间重叠不可唯一定位。"
    if not candidates:
        note += "无匹配，核对参考面、全长、叠层、有效 Dk 和多次反射。"
    if any(c.startswith(("出线", "换层")) for c in candidates):
        note += "结合实铜核查对应走线及回流区，时间不能证明回流铜状态。"
    return dict(source=source, destination=cursor, unit=unit, zero_ps=zero, target_ps=target,
                tolerance_ps=tol, axis=axis, propagation="往返 ×2" if axis == "roundtrip" else "单程 ×1",
                main_end_ps=times[cursor], rows=rows, candidates=candidates, note=note)


def read_curve(file):
    raw = file.read_bytes()
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    rows = (r for r in csv.reader(raw.decode(encoding).splitlines(), strict=True, skipinitialspace=True) if r)
    header = next(rows, [])
    require(len(header) == 2 and TRACE.fullmatch(header[1].strip()), f"{file} 需要单条 Diff1 阻抗列 [ohm]")
    match = re.fullmatch(r"Time\s*\[\s*([a-zµμ]+)\s*\]", header[0].strip(), re.I)
    require(match and match[1].casefold() in PS, f"{file} 缺有效时间单位")
    scale = Decimal(str(PS[match[1].casefold()]))
    t, z = [], []
    for row in rows:
        require(len(row) == 2, f"{file} 数据列数不符")
        x = Decimal(row[0]) * scale
        finite(float(x))
        require(not t or x > t[-1], f"{file} 时间须严格递增")
        t.append(x)
        z.append(finite(float(row[1])))
    require(len(t) >= 3, f"{file} 采样不足")
    return t, z


def compare(case, base, trial, confirmed):
    t, z = read_curve(base)
    u, y = read_curve(trial)
    require(len(t) == len(u) and all(abs(a-b) <= TIME_EPS_PS for a, b in zip(t, u)),
            "两条曲线时间未逐点对齐（允许 1e-6 ps），请导出相同网格")
    delta = [finite(b-a) for a, b in zip(z, y)]
    peak = max(map(abs, delta))
    indices = [i for i, d in enumerate(delta) if math.isclose(abs(d), peak, abs_tol=1e-12, rel_tol=1e-12)]
    target, tol = Decimal(str(case["target_ps"])), case["tolerance_ps"]
    resolution = finite(case.get("resolution_ps", 0))
    require(resolution >= 0, "时间分辨率不能为负")
    gaps = [float(b-a) for a, b in zip(t, t[1:])]
    result = dict(base=str(base), trial=str(trial), samples=len(t), window_ps=[float(t[0]), float(t[-1])],
                  step_range_ps=[min(gaps), max(gaps)], max_abs_ohm=peak,
                  anchors_ps=[float(t[i]) for i in indices] if peak else [],
                  tolerance_ps=tol, resolution_ps=resolution or None, same_condition=confirmed,
                  verdict="证据不足", rule="试调减基版。两处各取局部采样间隔与有效分辨率较大者的一半作为误差，再相加。未给分辨率时仅判采样点。")
    if not confirmed:
        result["reason"] = "未确认同工况原始曲线"
    elif target - t[0] <= TIME_EPS_PS or t[-1] - target <= TIME_EPS_PS:
        result["reason"] = "目标在原始时间窗外或窗边"
    elif not peak or len(indices) != 1:
        result["reason"] = "无变化或最大绝对变化并列，缺唯一锚点"
    else:
        i = indices[0]
        j = bisect.bisect_left(t, target)
        step = gaps[j-1]
        for k in (j-1, j):
            if abs(t[k] - target) <= TIME_EPS_PS:
                step = max(step, *gaps[max(0, k-1):k+1])
        anchor_step = max(gaps[max(0, i-1):i+1])
        error = (max(step, resolution) + max(anchor_step, resolution)) / 2
        offset = float(t[i] - target)
        distance = abs(offset)
        result.update(delta_ohm=delta[i], offset_ps=offset, uncertainty_ps=error,
                      target_step_ps=step, anchor_step_ps=anchor_step)
        if i in (0, len(t)-1) or Decimal(str(case["zero_ps"])) - t[i] > TIME_EPS_PS:
            result["reason"] = "锚点在窗边或早于参考面，请核对时间窗"
        elif distance + error <= tol + 1e-9:
            result["verdict"] = "命中"
        elif distance - error > tol + 1e-9:
            result["verdict"] = "打偏"
        else:
            result["reason"] = "采样或分辨率误差跨越容差边界"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("case", type=Path, help="分段 JSON")
    parser.add_argument("--base", type=Path, help="基版 CSV")
    parser.add_argument("--trial", type=Path, help="试调 CSV")
    parser.add_argument("--same-condition", action="store_true",
                        help="已核实原始全采样、激励映射、参考面、时间轴、扫频、阶跃、窗函数及时间窗一致")
    args = parser.parse_args()
    report = {}
    try:
        case = json.loads(args.case.read_text(encoding="utf-8-sig"))
        report = locate(case)
        if args.base or args.trial or args.same_condition:
            require(args.base and args.trial, "需要基版与试调两份原始 CSV")
            report["delta"] = compare(case, args.base, args.trial, args.same_condition)
        else:
            report["delta"] = dict(verdict="证据不足", reason="仅定位，未提供两条原始曲线")
        code = 0
    except (OSError, ValueError, KeyError, TypeError, OverflowError, InvalidOperation, csv.Error) as exc:
        report["error"] = f"证据不足，请核对输入或缺项 {exc}"
        code = 2
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
