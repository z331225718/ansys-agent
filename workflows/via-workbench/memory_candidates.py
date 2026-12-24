"""Read-only engineering screen and offline-only bounded secant."""
from decimal import Decimal, localcontext
from fractions import Fraction
import math
import re

from evidence import require
from memory_v1 import digest, scope, sample, read_raw
from scoring import current_rounds


def mm(value, unit):
    from workflow import _quantize as q
    d = q.to_decimal(value)
    require(abs(d.adjusted()) <= 1000, "长度超出范围")
    with localcontext() as c:
        c.prec = len(d.as_tuple().digits)+8
        if q.normalize_unit(unit) == "mil":
            d *= Decimal(".0254")
        return format(d.normalize(), "f") if d else "0"


def parts(adj):
    from workflow import _quantize as q
    out = []
    for p in adj.get("perLayer", [adj]):
        unit = q.normalize_unit(p.get("unit", adj.get("unit", "mil")))
        require("unit" not in adj or q.normalize_unit(adj["unit"]) == unit, "单位冲突")
        item = dict(p, unit=unit, kind=p.get("kind", adj.get("kind")), bridge=p.get("bridge", False))
        for name in ("before", "after", "limit", "gap", "proposed", "padDiameter"):
            if name+"Mil" in p:
                item[name+"Mm"] = mm(p[name+"Mil"], unit)
        out.append(item)
    return out


def valid_hash(h):
    return isinstance(h, str) and bool(re.fullmatch("[0-9a-f]{64}", h))


def physical(entry, deps, topology):
    if (isinstance(entry, dict) and len(entry) >= 2 and isinstance(deps, dict)
            and all(valid_hash(h) for h in [*entry.values(), *deps.values(), topology])):
        return digest([entry, deps, topology])


def context(t, revision, target, snap):
    require(t["phase"] == 4 and t["mode"] == "active" and not any(t.get(k) for k in
            ("trial", "intent", "submission", "stale", "storageError")), "当前不可试调")
    row, = [r for r in current_rounds(t) if r["version"] == t["resumeVersion"]]
    grid = snap["grid"]
    obs, w = grid["windowPs"], target["windowPs"]
    require(len(obs) == len(w) == 2 and all(type(v) in (int, float) and math.isfinite(v)
            for v in [*obs, *w, *(target[k] for k in ("zeroPs", "targetPs", "resolutionPs",
                                                       "tolerancePs", "targetOhm"))])
            and obs[0] <= w[0] < target["targetPs"] < w[1] <= obs[1]
            and target["zeroPs"] < target["targetPs"] and target["feature"] in ("peak", "valley")
            and min(target["resolutionPs"], target["tolerancePs"]) > 0
            and target["targetOhm"] == grid["targetOhm"] == t["frozenValues"]["目标差分阻抗"],
            "定位目标或分辨率无效")
    require(snap["scope"] == scope(t) and snap["version"] == row["version"]
            and snap["frozenHash"] == t["frozenHash"] and valid_hash(t["frozenHash"])
            and snap["location"]["target"] == target and snap["location"]["layers"]
            and snap["location"]["evidence"] and snap["location"]["inputs"], "证据已过期")
    base_sample = sample(t, row)
    require(base_sample and base_sample["grid"] == grid, "工况与出发版不一致")
    entry = row.get("entryHash") or (row.get("submission") or {}).get("entryHash")
    base = physical(entry, snap["dependencies"], snap["topology"]) if entry == snap["entryHash"] else None
    if base and row.get("entry"):
        from agent_run import digest as entry_digest
        from pathlib import Path
        if entry_digest(Path(row["entry"])) != entry:
            base = None
    conditions = snap["conditions"]
    require(all(conditions.get(k) for k in ("setup", "excitation", "riseTime", "referencePlane"))
            and all(grid.get(k) for k in ("ports", "edges", "referenceOhm", "gridHash", "tdrGrid"))
            and grid["edges"] == [t["frozenValues"][k] for k in ("起始频率", "分界频率", "截止频率")],
            "缺少工况")
    return dict(**scope(t), caseRevision=revision, baseVersion=row["version"], baseHash=base,
                frozenHash=t["frozenHash"], conditionHash=digest([conditions, grid]),
                locationHash=digest(snap["location"]))


# All planned changes must be represented; no post-solve attributes in this key.
FIELDS = ("kind", "layer", "objectId", "role", "beforeMm", "afterMm", "shape",
          "bridge", "holesMm", "operation", "linked")


def hole_positions(values):
    require(isinstance(values, list), "孔位证据无效")
    return [mm(x, "mm") for x in values]


def action(items, layers):
    require(1 <= len(items) <= 2 and len(set(layers)) == len(layers)
            and len({p["layer"] for p in items}) == len(items), "动作层冲突")
    rows = []
    for p in sorted(items, key=lambda x: layers.index(x["layer"])):
        # Unknown geometry parameters must not collapse into a known action.
        allowed = set(FIELDS) | {"unit", "beforeMil", "afterMil", "proposedMil", "limitMil",
            "gapMil", "padDiameterMil", "proposedMm", "limitMm", "gapMm", "padDiameterMm",
            "topologyBefore", "topologyAfter", "geometrySignature", "readback", "validated",
            "netChanged", "quantizationStep", "quantized", "limitGridMil", "padDiameterGridMil"}
        require(set(p) <= allowed, "存在未核实的联动参数")
        row = {k: p[k] for k in FIELDS}
        require(all(row[k] for k in ("objectId", "role", "shape", "holesMm", "operation"))
                and isinstance(p["linked"], list) and type(p["bridge"]) is bool, "动作不完整")
        row["holesMm"] = hole_positions(row["holesMm"])
        rows.append(row)
    return digest(rows)


def verified_action(lock, s, base, sub, prev):
    """Proof is attached by a trusted independent readback, never from record body."""
    e, proof = lock["evidence"], lock.get("readback")
    if not proof:
        return False
    try:
        entry = base.get("entryHash") or (base.get("submission") or {}).get("entryHash")
        after = physical(sub.get("entryHash"), proof["dependencies"], proof["topology"])
        if (not after or entry != e["entryHash"] or proof["entryHash"] != sub["entryHash"]
                or proof["intentId"] != s["intentId"] or proof["receiptHash"] != s["receiptHash"]
                or proof["baseReceiptHash"] != prev["receiptHash"] or proof["raw"] != s["raw"]
                or proof["conditions"] != e["conditions"] or proof["baseConditions"] != e["conditions"]
                or proof["extraChanges"] != [] or proof["baseHash"] != s["baseHash"]):
            return False
        actual = parts({"perLayer": proof["parts"]})
        def dims(items):
            return sorted(tuple(p[k] for k in ("layer","kind","beforeMm","afterMm","bridge")) for p in items)
        if dims(actual) != dims(s["parts"]):
            return False
        key = action(actual, e["layers"])
        if key != lock["plannedHash"]:
            return False
        s.update(actionHash=key, afterHash=after, topologyBefore=e["topology"],
                 topologyAfter=proof["topology"], parts=actual, target=lock["target"])
        return True
    except (KeyError, ValueError, TypeError):
        return False


def eligible(t, snap, items):
    """Validate the plan and return per-layer geometry capped by frozen limits."""
    import workflow
    decimal = workflow._quantize.to_decimal
    effective = {}
    require(all(p["kind"] in ("antiPad", "nfp") for p in items), "记忆 V1 尺寸排序仅适用于开窗和 NFP")
    if len(items) == 2:
        require(all(p["kind"] == "antiPad" for p in items), "仅支持联合开窗")
    for p in items:
        g = snap["geometry"][p["layer"]]
        require(all(g[k] is True for k in ("copper", "returnContinuous", "adjustable"))
                and all(g[k] == p[k] for k in ("objectId", "role", "shape", "kind"))
                and decimal(g["beforeMm"]) == decimal(p["beforeMm"])
                and hole_positions(g["holesMm"]) == hole_positions(p["holesMm"])
                and p["operation"] in g["operations"] and p["linked"] == g["linked"]
                and p["bridge"] in g["bridges"], "缺少几何证据")
        if p["kind"] == "antiPad":
            name, size = "Anti-pad", "半径"
            require(p["shape"] == t["frozenValues"]["开窗形状"] and
                    (not p["bridge"] or p["shape"] == "跑道形"), "开窗形状不符")
        else:
            name, size = "NFP", "直径"
            require(not p["bridge"], "NFP 不可加桥")
        unit = p["unit"]
        limit = workflow._raw_size_limit(t["frozenValues"], name, size, decimal(p["limitMm"]), "mm")
        # The evidence reader computes projected clearances for this exact candidate.
        clearance = decimal(g["clearances"][action(items, snap["layers"])])
        before = decimal(p["beforeMm"])
        require(clearance >= decimal(mm(t["frozenValues"]["最小铜间距"], "mil"))
                and decimal(p["limitMm"]) <= decimal(g["limitMm"])
                and (before > 0 or (p["kind"] == "nfp" and before == 0))
                and ("gapMm" not in p or decimal(p["gapMm"]) == clearance)
                and before <= limit
                and (p["kind"] != "nfp" or decimal(p["padDiameterMm"]) == decimal(g["padDiameterMm"])),
                "几何余量不足")
        quant = workflow.quantize_proposal(p.get("proposedMil", p["afterMil"]), t["frozenValues"],
                    kind=p["kind"], limit_mil=p["limitMil"], unit=unit, pad_diameter_mil=p.get("padDiameterMil"))
        after = decimal(p["afterMm"])
        require(decimal(mm(quant["afterMil"], unit)) == after
                and (before != after or p["bridge"]), "无有效网格变化")
        require(decimal(g.get("minMm", 0)) <= after <= limit, "量化后尺寸超出几何范围")
        effective[p["layer"]] = dict(g, limitMm=limit)
    return effective


def length_fraction(value):
    # Parse JSON numbers as decimal lengths before rounding inward to a grid.
    from workflow import _quantize
    return Fraction(_quantize.to_decimal(value))


def continuous(p):
    before = length_fraction(p["beforeMm"])
    return (p["operation"] == "resize" and not p["bridge"] and not p["linked"]
            and before > 0 and length_fraction(p["afterMm"]) != before)


def secant(s, candidate, geometry, noise):
    if not all(k in geometry for k in ("stepMm", "minMm", "limitMm")):
        return
    if (not s["verified"] or s["joint"] or s["location"]["verdict"] != "hit"
            or s["topologyBefore"] != s["topologyAfter"] or not s["response"].get("stable")
            or s["response"]["dip"] is not False or not continuous(candidate)
            or not continuous(s["parts"][0]) or type(noise) not in (int, float)
            or not math.isfinite(noise) or noise <= 0):
        return
    p = s["parts"][0]
    x, y = map(length_fraction, (p["beforeMm"], p["afterMm"]))
    if y != length_fraction(candidate["beforeMm"]):
        return
    response = s["response"]
    a, b = [Fraction(str(response.get(k+"Text", response[k])))
            for k in ("errorBeforeOhm", "errorAfterOhm")]
    if abs(b-a) <= 3*Fraction(str(noise)) or a*b <= 0 or abs(b) >= abs(a):
        return
    step = min(abs(y-x), length_fraction(geometry["stepMm"]))
    lo = max(y-step, length_fraction(geometry["minMm"]), length_fraction(candidate.get("padDiameterMm", 0)))
    hi = min(y+step, length_fraction(candidate["limitMm"]), length_fraction(geometry["limitMm"]))
    grid = Fraction(".01" if candidate["unit"] == "mm" else ".0127")
    low, high = math.ceil(lo/grid), math.floor(hi/grid)
    if low > high or step <= 0:
        return
    z = min(hi, max(lo, y-b*(y-x)/(b-a)))
    z = grid * min(high, max(low, math.floor(z/grid+Fraction(1,2))))
    if z == length_fraction(candidate["afterMm"]) and z != y and (z-y)*(y-x) > 0:
        return candidate["afterMm"]


def same_direction(items, old):
    def key(p):
        return (p["layer"], p["objectId"], p["kind"], p["role"], p["shape"],
                hole_positions(p["holesMm"]), p["operation"], p["linked"], p["bridge"],
                length_fraction(p["afterMm"]) > length_fraction(p["beforeMm"]))
    return sorted(map(key, items)) == sorted(map(key, old))


def evidence(t, folder, ctx, target):
    seen = set()
    for row in current_rounds(t):
        s = sample(t, row)
        if not s or not s["verified"] or any(s[k] != ctx[k] for k in
                ("conditionHash", "frozenHash")) or not s["actionHash"]:
            continue
        lock = t["memoryV1"]["locks"][s["lockId"]]
        sub = row.get("submission") or {}
        if (not s["trusted"] or sub.get("lockId") != s["lockId"] or
                sub.get("intentId") != s["intentId"] or not sub.get("entryHash") or
                lock.get("plannedHash") != s["actionHash"] or
                lock["status"] != "closed" or lock["scope"] != scope(t)
                or s["intentId"] != lock["intentId"] or s["target"] != lock["target"]):
            continue
        source = digest([s["baseHash"], s["actionHash"], s["conditionHash"], s["raw"]])
        if source in seen:
            continue
        for h in s["raw"].values():
            read_raw(folder, h)
        seen.add(source)
        yield s


def query(t, revision, ctx, target, snap, candidates, folder, *, offline=False):
    """Caller supplies a fresh trusted snapshot and controlled task directory."""
    out = dict(caseRevision=revision, ranked=[], duplicates=[], checks=[], matches=[], estimateMm=None)
    try:
        current = context(t, revision, target, snap)
        base, = [r for r in current_rounds(t) if r["version"] == current["baseVersion"]]
        raw = sample(t, base)["raw"]
        for k in ("trialTdr", "trialS4p"):
            read_raw(folder, raw[k])
    except (ValueError, KeyError, TypeError, IndexError, OSError, AttributeError, RuntimeError):
        return dict(out, checks=["补证据"])
    require(ctx == current, "查询上下文已变化")
    if not ctx["baseHash"] or t.get("memoryV1", {}).get("schema", 1) != 1:
        return dict(out, checks=["补证据"])
    try:
        history = list(evidence(t, folder, ctx, target))
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return dict(out, checks=["补证据"])
    ranked, keys = [], set()
    for c in candidates:
        key = c["key"]
        require(isinstance(key, str) and key and key not in keys, "候选编号重复")
        keys.add(key)
        try:
            require(set(c) <= {"key", "unit", "parts", "kind"}, "缺少完整动作")
            items = parts(dict(c, perLayer=c["parts"]))
            signature = action(items, snap["layers"])
            effective = eligible(t, snap, items)
        except (ValueError, TypeError, KeyError, ArithmeticError):
            out["checks"].append("核查出线参考铜")
            continue
        votes, estimates = set(), set()
        for s in history:
            same = s["baseHash"] == ctx["baseHash"]
            follows = s["afterHash"] == ctx["baseHash"]
            if not (same or follows):
                continue
            def match(reason):
                out["matches"].append(dict(key=key, sampleId=s["sampleId"], reason=reason))
            if same and signature == s["actionHash"]:
                out["duplicates"].append(key)
                match("duplicate")
                break
            if (s["target"] != target or s["locationHash"] != ctx["locationHash"] or s["topologyBefore"] != snap["topology"]
                    or s["topologyAfter"] != snap["topology"] or not same_direction(items, s["parts"])):
                continue
            r = s["response"]
            if r["dip"] is True:
                out["checks"].insert(0, "核查回流")
                votes.add(-1)
                match("dip")
            elif s["location"]["verdict"] == "miss":
                out["checks"].append("重新定位峰谷")
                votes.add(-1)
                match("relocate")
            elif s["location"]["verdict"] == "hit":
                delta = abs(r["errorAfterOhm"])-abs(r["errorBeforeOhm"])
                if delta > 0 or max(r["mainDb"], r["highDb"]) > 0:
                    votes.add(-1)
                    match("worse")
                elif r.get("flatness") not in (None, "improved"):
                    out["checks"].append("复核目标峰谷和整窗起伏，勿直接加量")
                    match("flatness")
                elif delta < 0 and r["dip"] is False and r["stable"]:
                    votes.add(1)
                    match("improved")
                    if (offline and follows and len(items) == 1
                            and snap.get("noiseOhm") == target.get("noiseOhm")):
                        p = items[0]
                        estimate = secant(s, p, effective[p["layer"]], target.get("noiseOhm"))
                        if estimate:
                            estimates.add(estimate)
        else:
            weight = next(iter(votes)) if len(votes) == 1 else 0
            if len(votes) > 1:
                out["checks"].append("核查相反响应")
                for item in out["matches"]:
                    if item["key"] == key and item["reason"] == "improved":
                        item["reason"] = "conflict"
            if weight > 0 and len(estimates) == 1:
                out["estimateMm"] = next(iter(estimates))
            ranked.append((weight, key))
    out["ranked"] = [k for _, k in sorted(ranked, key=lambda item: -item[0])]
    out["checks"] = list(dict.fromkeys(out["checks"]))
    return out
