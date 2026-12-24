"""同一工况的原生 Diff1 样点。平坦度负责选方向，绝不修改回损判定、预算和出发版。"""
from __future__ import annotations

from hashlib import sha256
import math
import re

from evidence import require
from round_curves import same_time_ps
import scoring


def window_for(body, row):
    """优先使用实际登记的 ps 窗。手工轮只接受可明确解析的时间范围。"""
    w = body.get("tdrWindowPs") or row.get("tdrWindowPs")
    if w is None:
        num = r"(-?(?:\d+(?:\.\d*)?|\.\d+))"
        span = re.fullmatch(fr"\s*{num}\s*(?:ps)?\s*(?:–|~|～|至|-)\s*{num}\s*ps\s*",
                            str(row.get("tdrWindow") or ""), re.I)
        if span:
            w = list(map(float, span.groups()))
    if (isinstance(w, list) and len(w) == 2 and all(type(x) in (int, float) and math.isfinite(x)
                                                  for x in w) and w[0] < w[1]):
        return list(map(float, w))


def _inside(points, window):
    lo, hi = window
    return [(float(x), float(y)) for x, y in points
            if lo <= float(x) <= hi or same_time_ps(float(x), lo) or same_time_ps(float(x), hi)]


def analyze(points, window, target, tolerance, version, noise=None, resolution=None):
    """峰谷从整窗原始样点取，平台只计一次。相邻反转点的中点定义局部复核窗。"""
    if not window or not target or not points:
        return None
    first, last = float(points[0][0]), float(points[-1][0])
    if ((first > window[0] and not same_time_ps(first, window[0]))
            or (last < window[1] and not same_time_ps(last, window[1]))):
        return None
    p = _inside(points, window)
    if len(p) < 3 or not all(math.isfinite(x) and math.isfinite(z) for x, z in p):
        return None
    times, values = zip(*p)
    steps = [b-a for a, b in zip(times, times[1:])]
    if min(steps) <= 0:
        return None
    # 与 round_curves.measure_tdr 一致，非等距时按时间加权。
    weights = ([1] * len(p) if all(math.isclose(s, steps[0], rel_tol=1e-9) for s in steps)
               else [l+r for l, r in zip([0]+steps, steps+[0])])
    total = math.fsum(weights)
    mean = math.fsum(w*z for w, z in zip(weights, values)) / total
    sigma = math.sqrt(math.fsum(w*(z-mean)**2 for w, z in zip(weights, values)) / total)
    bias = mean-target
    metrics = dict(meanOhm=mean, biasOhm=bias, rippleOhm=sigma, rmsErrorOhm=math.hypot(bias, sigma),
                   lowOhm=min(values), highOhm=max(values), spanOhm=max(values)-min(values))
    noise = noise if type(noise) in (int, float) and math.isfinite(noise) and noise > 0 else None
    resolution = resolution if type(resolution) in (int, float) and math.isfinite(resolution) and resolution > 0 else None
    floor = noise or 0.
    # 合并平台，忽略窗边。以相反方向超过噪声的回摆确认极值，微小锯齿不切断大峰谷。
    knots = [(0, 0)]
    direction = 0
    left = right = 0
    for i, z in enumerate(values[1:], 1):
        if not direction:
            if abs(z-values[0]) <= floor:
                continue
            direction = 1 if z > values[0] else -1
            left = right = i
        elif (z-values[left])*direction > 0:
            left = right = i
        elif z == values[left] and right == i-1:
            right = i
        elif (values[left]-z)*direction > floor:
            knots.append((left, right))
            direction *= -1
            left = right = i
    knots.append((len(p)-1, len(p)-1))
    features = []
    for j, (a, b) in enumerate(knots[1:-1], 1):
        l, r = knots[j-1][1], knots[j+1][0]
        z = values[a]
        sign = 1 if z > target else -1
        relief = min((z-values[l])*sign, (z-values[r])*sign)
        error = abs(z-target)
        if min(relief, error) <= floor:
            continue
        center = (times[a]+times[b])/2
        start, end = (times[l]+times[a])/2, (times[b]+times[r])/2
        if resolution and end-start < resolution:
            continue
        peak = sign == 1
        token = sha256(f"{version}|{window}|{target}|{a}|{b}|{z}".encode()).hexdigest()[:16]
        features.append(dict(key=token, feature="peak" if peak else "valley", timePs=center, ohm=z,
                             errorOhm=z-target, reliefOhm=relief, windowPs=[start, end],
                             outside=error > target*tolerance + 1e-10, aim="压峰" if peak else "抬谷",
                             action=("核查参考地退让或孔身感性，考虑局部补地、收窗或 NFP"
                                     if peak else "核查容性负载，考虑适度扩窗或缩减多余 NFP")))
    # 先看偏离目标且有真实起伏的部位。用持续时间打破并列，不直接奖励超限。
    features.sort(key=lambda f: (-min(abs(f["errorOhm"]), f["reliefOhm"]), -abs(f["errorOhm"]),
                                 f["windowPs"][0]-f["windowPs"][1], f["timePs"]))
    return dict(version=version, windowPs=window, targetOhm=target, metrics=metrics, samples=len(p),
                noiseOhm=noise, resolutionPs=resolution, targets=features[:8])


def source(task):
    version = task.get("resumeVersion")
    return next((r for r in reversed(scoring.current_rounds(task)) if r["version"] == version), {})


def profile(task):
    base = source(task)
    data = base.get("tdrFlatness")
    if (data and base.get("verified") and data["version"] == base["version"]
            and data["targetOhm"] == task["frozenValues"]["目标差分阻抗"]):
        return data


def _effect(adj):
    if adj["kind"] == "groundPatch":
        return "peak"
    directions = set()
    for part in adj.get("perLayer", [adj]):
        diff = part["afterMil"]-part["beforeMil"]
        if part.get("bridge") and diff == 0:
            directions.add("valley")  # 同半径新增跑道桥仍然去铜。
            continue
        if not diff or diff < 0 and part.get("bridge"):
            return None
        raises = (diff > 0) == (adj["kind"] == "antiPad")
        directions.add("valley" if raises else "peak")
    return directions.pop() if len(directions) == 1 else None


def bind(task, body, adj, *, locked=None, automatic=False):
    """提交前仅接收出发版特征编号。没有事前目标时不从结果反推归因。"""
    key = body.get("tdrFocus")
    data = profile(task)
    if not data:
        require(not key, "出发版缺少同窗原生峰谷，请重新核对")
        return
    options = data["targets"]
    if adj["kind"] == "groundPatch":
        lo, hi = adj["routeWindowPs"]
        options = [f for f in options if f["feature"] == "peak" and lo <= f["timePs"] <= hi
                   and abs(f["ohm"]-adj["routePeakOhm"]) <= .005]
    if key:
        f = next((f for f in options if f["key"] == key), None)
        require(f, "目标不属于本轮出发版或与补铜走线窗不符，请重新读取 tdrPlan")
        require(_effect(adj) == f["feature"],
                "动作与压峰或抬谷方向不符。扩窗用于抬谷，压峰请复核收窗、局部补地或 NFP")
        if locked:
            require(locked["feature"] == f["feature"] and locked["windowPs"][0] <= f["timePs"] <= locked["windowPs"][1] and
                    abs(locked["targetPs"]-f["timePs"]) <= locked["tolerancePs"], "峰谷与试调锁目标不符")
    elif adj["kind"] == "groundPatch" and len(options) == 1:
        f = options[0]
    elif locked:
        # 兼容已在改模前锁定过同一峰谷的任务，不把另一处同方向峰谷归入试调锁。
        require(_effect(adj) == locked["feature"], "动作与已锁定的峰谷方向不符，请先核实目标和实铜")
        matches = [x for x in options if x["feature"] == locked["feature"]
                   and abs(x["timePs"]-locked["targetPs"]) <= locked["tolerancePs"]
                   and locked["windowPs"][0] <= x["timePs"] <= locked["windowPs"][1]]
        if len(matches) != 1:
            return
        f = matches[0]
    elif automatic and options:
        # 兼容旧客户端。不能按已选动作倒推另一个次要目标。
        f = options[0]
        require(f["feature"] == _effect(adj),
                f"首要目标是{f['aim']}。如已定位另一处峰谷，请明确提交该处的 tdrFocus，不能为压峰扩窗")
        adj["tdrFocus"] = dict(f, baseVersion=data["version"], inferred=True)
        return
    else:
        return
    adj["tdrFocus"] = dict(f, baseVersion=data["version"])


def compare(before, after, focus, a, b, *, dip=False):
    """实际试调版对实际出发版。局部极值在固定时间窗内重新取，不能把移峰当作改善。"""
    def answer(code, text, **detail):
        return dict(code=code, detail=text, **detail)

    if not focus or focus.get("inferred"):
        if dip:
            return answer("dip", "插损出现凹陷，先复核谐振和地孔回流，暂停同向加量。")
        return answer("unbound", "本轮没有预先绑定峰谷，只记录整窗变化，不据此加量。")
    if (not before or not after or before["windowPs"] != after["windowPs"]
            or before["targetOhm"] != after["targetOhm"] or focus["baseVersion"] != before["version"]
            or focus["key"] not in {f["key"] for f in before["targets"]}):
        return answer("unknown", "出发版、目标或观察窗不可比，请重新定位。")
    old, new = _inside(a, before["windowPs"]), _inside(b, after["windowPs"])
    if len(old) != len(new) or any(abs(x[0]-y[0]) > 1e-6 for x, y in zip(old, new)):
        return answer("unknown", "两版时间网格不一致，不能确认动作响应。")
    z0 = before["targetOhm"]
    lo, hi = focus["windowPs"]
    sign = 1 if focus["feature"] == "peak" else -1
    window = [z for x, z in new if lo <= x <= hi]
    if not window:
        return answer("unknown", "局部窗内缺少原生样点。")
    end = max(window) if sign == 1 else min(window)
    gain = abs(focus["errorOhm"])-abs(end-z0)
    eps = max(before.get("noiseOhm") or 0, after.get("noiseOhm") or 0)
    delta = [(x, abs(z-y)) for (x, y), (_, z) in zip(old, new)]
    movement = max(d for _, d in delta)
    anchors = [x for x, d in delta if math.isclose(d, movement, abs_tol=1e-10)]
    first, last = anchors[0], anchors[-1]
    change = {k: after["metrics"][k]-before["metrics"][k]
              for k in ("rippleOhm", "spanOhm", "biasOhm", "rmsErrorOhm")}
    detail = dict(baseVersion=before["version"], aim=focus["aim"], timePs=focus["timePs"],
                  beforeOhm=focus["ohm"], afterOhm=end, gainOhm=gain, delta=change,
                  maxChangePs=first if len(anchors)==1 and movement else None)
    if dip:
        return answer("dip", "插损出现凹陷，先复核谐振和地孔回流，暂停同向加量。", **detail)
    if gain < -eps or max(abs(z-z0) for z in window) > max(abs(y-z0) for x, y in old if lo <= x <= hi)+eps:
        return answer("worse", "目标偏差增大或局部过补，改查相反方向和邻近结构。", **detail)
    if movement > eps and (last < lo or first > hi):
        return answer("miss", "最大变化落在目标窗外，先重新定位，勿按本轮外推。", **detail)
    if movement <= eps or abs(gain) <= eps:
        return answer("unchanged", "目标峰谷未见可分辨的改善，停止沿该方向加量。", **detail)
    if first < lo or last > hi:
        return answer("unknown", "最大变化跨越多个部位，暂不能归因。", **detail)
    # 最深的谷或最高的峰不变时，仍可能把邻近的一处小起伏越调越大。
    for other in before["targets"]:
        if other["key"] == focus["key"]:
            continue
        l, h = other["windowPs"]
        get = max if other["feature"] == "peak" else min
        side = [z for x, z in new if l <= x <= h]
        if side and abs(get(side)-z0) > abs(other["errorOhm"])+eps:
            return answer("tradeoff", f"目标偏差缩小，但 {other['timePs']:g} ps 附近的偏差增大，先查相邻结构。",
                          affectedPs=other["timePs"], **detail)
    m, n = before["metrics"], after["metrics"]
    if (change["rippleOhm"] > eps or change["spanOhm"] > eps or change["rmsErrorOhm"] > eps
            or n["highOhm"] > max(z0, m["highOhm"])+eps or n["lowOhm"] < min(z0, m["lowOhm"])-eps):
        return answer("tradeoff", "局部偏差缩小，但整窗起伏、偏移或另一端变差，先查副作用。", **detail)
    if not eps or not (before["resolutionPs"] or after["resolutionPs"]) or len(window) < 3:
        return answer("review", "目标偏差缩小，缺少噪声、时间分辨率或足够样点，仅作趋势参考。", **detail)
    margin = max(before["resolutionPs"] or 0, after["resolutionPs"] or 0,
                 max(v[0]-u[0] for u, v in zip(old, old[1:]) if u[0] <= last and v[0] >= first))
    if first-margin < lo or last+margin > hi or min(change["rippleOhm"], change["spanOhm"]) >= -eps:
        return answer("review", "局部有变化，命中位置或整窗改善仍需复核。", **detail)
    return answer("improved", "目标靠近标称值且整窗更平，复核回损和几何余量后再决定是否继续。", **detail)


def record(row, body, values, trial, *, base=None, original=None, lock=None, paired=False):
    """在真实曲线归档时生成摘要。缺少时间窗的历史记录不猜测。"""
    window = window_for(body, row)
    evidence = (lock or {}).get("target") or {}
    prior = (base or {}).get("tdrFlatness")
    data = analyze(trial, window, values.get("目标差分阻抗"), values.get("TDR 允许偏差", 0),
                   row["version"], evidence.get("noiseOhm", body.get("tdrNoiseOhm")),
                   evidence.get("resolutionPs", body.get("tdrResolutionPs")))
    if not data:
        return
    row["tdrFlatness"] = data
    if not row["number"]:
        return
    adj = (row.get("submission") or {}).get("adjustment") or {}
    focus = adj.get("tdrFocus")
    if row.get("dip") and (not paired or not original):
        result = dict(code="dip", detail="插损出现凹陷，先复核谐振和地孔回流，暂停同向加量。")
    elif not paired or not original:
        result = dict(code="unknown", detail="缺少同工况全采样曲线，不能确认动作方向。")
    else:
        result = compare(prior, data, focus, original, trial, dip=row.get("dip"))
    result.update(version=row["version"], kind=adj.get("kind"), baseVersion=row["baseVersion"],
                  layers=[p.get("layer") for p in adj.get("perLayer", [adj]) if p.get("layer")])
    data["response"] = result


def plan(t):
    data = profile(t)
    if not data:
        return dict(available=False, reason="缺少出发版原生 Diff1 全采样或有效观察窗，先核对曲线和定位。")
    rows = scoring.current_rounds(t)
    recent = (rows[-1].get("tdrFlatness") or {}).get("response")
    return dict({k: v for k, v in data.items() if k != "response"}, available=True, lastTrial=recent,
                rule="按优先顺序核对可定位峰谷，带内也看。锁定一个目标后压峰或抬谷，保护另一侧，回损仍独立选版。"
                     "以 version 对应的实物重新定位，不把前一试调的收益直接搬到当前出发版。")
