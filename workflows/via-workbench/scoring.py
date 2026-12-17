"""按已核实的分段最差值登记结果，保留原始证据和每次门限重评。"""
from __future__ import annotations

from datetime import datetime
import math

from evidence import evidence, require, text


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def metrics(body, v):
    split = v["分界频率"]
    data = {}
    for key, label, lo, hi in (("main", "主", v["起始频率"], split),
                               ("high", "高", split, v["截止频率"])):
        level, freq = body.get(key), body.get(key + "Freq")
        require(_finite(level) and _finite(freq), "请填写两段的最差值与频点")
        require(lo <= freq <= hi, label + "段频点超出配置范围")
        target = v[label + "频段门限"]
        passed = level <= target if v[label + "频段比较符"] == "≤" else level < target
        data.update({key: level, key + "Freq": freq, key + "OK": passed})
    # 两个闭区间都含分界点，该点的 dB 值不能大于任一段的最大值。
    for key, other in (("main", "high"), ("high", "main")):
        if data[key + "Freq"] == split:
            require(data[key] <= data[other], f"分界点 {split} GHz 同属两段，最差值相互矛盾")
    data["worst"] = max(data["main"], data["high"])
    return data


def rank(r):
    if not r["mainOK"]:
        return (2, r["main"], r["high"])
    if not r["highOK"]:
        return (1, r["high"], r["main"])
    return (0, max(r["main"], r["high"]))


def _prefer(r, best):
    """全带比较依据只对登记时的对照版有效，重评时不能转用于其他对照。"""
    if r.get("dip"):
        return False, "插损有凹陷，先核实谐振和地孔回流"
    if not best:
        return True, "已审模型作为第 0 轮比较基线"
    new, old = rank(r), rank(best)
    if new[0] != old[0]:
        band = "主" if r["mainOK"] != best["mainOK"] else "高"
        return new < old, band + "段" + ("转为达标" if new < old else "失守")
    if new[0] and new != old:
        band = "主" if new[0] == 2 else "高"
        if new[1] == old[1]:
            band = "高" if band == "主" else "主"
        return new < old, band + "段最差值" + ("降低" if new < old else "升高")
    if new > old:
        return False, "全带最差值升高"
    confirmed = r.get("bandBetter") and r.get("comparedVersion") == best["version"]
    if any(r[key] > best[key] for key in ("main", "high")):
        if confirmed and r.get("bandEvidence"):
            return True, "两段达标，已复核分段取舍和全带改善"
        return False, "两段达标但有一段退化，需对照保留版补充全带改善依据"
    if new < old:
        return True, "两段达标，全带最差值降低且另一段未退化"
    if confirmed:
        return True, "最差值持平，已确认全带改善"
    return False, "最差值持平，未确认全带改善"


def current_rounds(t):
    """旧任务没有 roundStart，取最近一次基线，避免把返工前的数据带入重评。"""
    rounds = t["rounds"]
    for i in range(len(rounds) - 1, t.get("roundStart", 0) - 1, -1):
        if rounds[i]["number"] == 0:
            return rounds[i:]
    return []


def _evidence(body):
    data = {}
    for key in ("flatter", "dip", "bandBetter"):
        if key in body:
            require(type(body[key]) is bool, f"请核对 {key}，应为布尔值")
            data[key] = body[key]
    for key, label in (("bandEvidence", "全带改善依据"), ("tdrWindow", "TDR 观察窗")):
        value = evidence(body, key, label, optional=True)
        if value:
            data[key] = value
    for key in ("tdrOffset", "tdrRipple"):
        if key in body:
            require(_finite(body[key]), "TDR 偏移和起伏须为有限数值，单位 Ω")
            data[key] = body[key]
    require(data.get("tdrRipple", 0) >= 0, "TDR 起伏不能为负")
    return data


def _tdr_issue(r, base, v):
    if "tdrOffset" in r and "目标差分阻抗" in v and "TDR 允许偏差" in v:
        if abs(r["tdrOffset"]) > v["目标差分阻抗"] * v["TDR 允许偏差"]:
            return "TDR 整体偏移超出参考带"
    if r.get("tdrWindow") and base.get("tdrWindow") and r["tdrWindow"] != base["tdrWindow"]:
        return "TDR 观察窗不一致"
    if "tdrRipple" in r and "tdrRipple" in base and r["tdrRipple"] >= base["tdrRipple"]:
        return "TDR 起伏未减小"
    return ""


def record(t, body, c):
    v = c["values"]
    require(body.get("verified") is True, "需核实端口、收敛、频率覆盖及 TDR 工况")
    baseline = t["phase"] == 3
    previous = None if baseline else t["best"]
    submission = t.get("submission") or {}
    version = text(body, "version", "可恢复版本")
    if submission:
        require(version == submission["version"], "请核对结果版本与提交版本")
    if baseline:
        require(body.get("dip") is not True, "请先排查基线插损凹陷，再登记可比基线")
        base = t.get("signed") or version
    else:
        require(len(t["trial"]) == 4, "请先记录试调的前四步")
        require(version not in (t.get("signed"), previous["version"]), "请勿复用签收版或保留版的版本号")
        require(all(x["version"] != version for x in current_rounds(t)), "试调版号与已有版本重复")
        base = submission.get("baseVersion") or t.get("resumeVersion") or previous["version"]
    r = dict(number=0 if baseline else t["used"], snapshot=t["frozen"], verified=True,
             change="已审基线" if baseline else t["trial"][2], evidence=evidence(body, "evidence", "结果依据"),
             result=evidence(body, "result", "结果与时域判断"), direction=evidence(body, "direction", "下一步"),
             version=version, baseVersion=base, comparedVersion=previous["version"] if previous else "",
             steps=t["trial"].copy(), time=datetime.now().astimezone().isoformat(timespec="seconds"),
             **metrics(body, v), **_evidence(body))
    if submission:
        r["submission"] = submission.copy()
    accept, r["reason"] = _prefer(r, previous)
    wait = None
    if r.get("dip"):
        r["decision"] = "暂缓采纳，检查插损凹陷、谐振与回流"
    elif accept:
        r["decision"] = "保留基线" if baseline else "更新保留版"
        t["best"] = r
    else:
        r["decision"] = "回到 " + previous["version"]
        if r.get("flatter"):
            source = next((x for x in reversed(current_rounds(t)) if x["version"] == base), {})
            issue = _tdr_issue(r, source, v)
            left = v["回退等待轮数"] if t["observation"] is None else t["observation"] - 1
            left = min(left, v["最大试调轮数"] - t["used"])
            if issue:
                r["reason"] += "，" + issue
            elif left > 0:
                wait = left
                r["decision"] = f"保留 {previous['version']}，试调版最多再试 {wait} 轮"
                r["reason"] += "，TDR 更平且偏移受控"
            else:
                r["reason"] += "，观察期或预算已用尽"
    r["resumeVersion"] = version if wait else t["best"]["version"]
    t["rounds"].append(r)
    t.update(phase=4, trial=[], direction=r["direction"], observation=wait, resumeVersion=r["resumeVersion"])
    t["history"].append(dict(time=r["time"], title=f"第 {r['number']} 轮 · " + r["decision"],
                             detail=r["result"] + " · " + r["reason"], phase=4))


def regrade(t, c):
    """仅在原工况、几何及覆盖不变时调用。原轮次和提交预算保持不变。"""
    v = c["values"]
    results, gaps = [], []
    best = None
    for original in current_rounds(t):
        try:
            # 旧版登记时强制核实，但没有持久化 verified 和 dip。
            require(original.get("verified", True) is True, "请复核收敛、端口、覆盖与 TDR 工况")
            evidence(original, "evidence", "结果依据")
            if original.get("dip", original.get("decision", "").startswith("暂缓采纳")):
                raise ValueError("请先排查插损凹陷、谐振与回流")
            scores = metrics(original, v)
        except ValueError as error:
            gaps.append(original["version"] + " · " + str(error))
            if original["number"] == 0:
                break
            continue
        candidate = dict(original, **scores, gradedSnapshot=c["snapshot"])
        accept, reason = _prefer(candidate, best)
        against = best["version"] if best else ""
        decision = "更新保留版" if accept else "保留 " + against
        if not best:
            decision = "保留基线"
        results.append(dict(version=candidate["version"], number=candidate["number"], **scores,
                            decision=decision, reason=reason, comparedVersion=against))
        if accept:
            candidate.update(reason=reason, decision=decision, gradedAgainst=against)
            best = candidate
    version = best["version"] if best else ""
    if not best and not gaps:
        gaps.append("请补充当前审模周期的第 0 轮基线数据")
    if not best or version != (t.get("best") or {}).get("version"):
        t["observation"] = None
    if t["observation"] is not None:
        left = min(t["observation"], v["回退等待轮数"], v["最大试调轮数"] - t["used"])
        latest = t["rounds"][-1]["version"]
        t["observation"] = left if left > 0 and results[-1]["version"] == latest else None
        if t["observation"]:
            t["resumeVersion"] = latest
    if not t["observation"]:
        t["resumeVersion"] = version
    t.update(best=best, phase=4 if best else 3)
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    t.setdefault("regrades", []).append(dict(snapshot=c["snapshot"], previousSnapshot=t["frozen"],
                                             time=timestamp, bestVersion=version, results=results, gaps=gaps))
    detail = ("保留 " + version if best else "重新核对基线") + "".join(" · " + gap for gap in gaps)
    t["history"].append(dict(time=timestamp, title="按新门限重评", detail=detail, phase=t["phase"]))
