"""Task-local evidence. All mutations run under the caller's record lock.
Snapshots are internal native-reader outputs, never request bodies.
"""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from evidence import require
import scoring
import opt_curves
import round_curves
import tdr_flatness


def digest(value):
    return sha256(json.dumps(["v1", value], sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode()).hexdigest()


def now():
    return datetime.now().astimezone().isoformat()


def scope(t):
    return {k: t[k] for k in ("id", "cycleId", "roundStart")}


def slot(t, row):
    return dict(**scope(t), number=row["number"], version=row["version"])


def memory(t, earlier=None):
    if "memoryV1" not in t:
        gaps = []
        for r in scoring.current_rounds(t) if earlier is None else earlier:
            if (r.get("plotHash") and not any(k in r for k in
                    ("memorySample", "memoryDigest", "raw", "rawHash"))):
                gaps.append(dict(**slot(t, r), plotHash=r["plotHash"], missing=["tdr", "s4p"]))
        t["memoryV1"] = dict(schema=1, samples={}, locks={}, receipts={}, legacyGaps=gaps)
    m = t["memoryV1"]
    require(m.get("schema") == 1, "记忆版本不可用")
    return m


def raw_path(folder, key):
    require(isinstance(key, str) and re.fullmatch("[a-f0-9]{64}", key), "原件摘要无效")
    path = folder / "memory-v1" / "raw" / key
    require(path.resolve() == path and not any(p.is_symlink() for p in
            (folder, path.parent.parent, path.parent, path)), "原件路径不可用")
    return path


def read_raw(folder, key):
    path = raw_path(folder, key)
    require(path.is_file() and path.stat().st_nlink == 1, "原件缺失或链接")
    data = path.read_bytes()
    require(sha256(data).hexdigest() == key, "原件已变化")
    return data


def store(folder, key, data):
    path = raw_path(folder, key)
    require(sha256(data).hexdigest() == key, "曲线已变化")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            require(sha256(temp.read_bytes()).hexdigest() == key, "原件写入失败")
            temp.replace(raw_path(folder, key))
        finally:
            temp.unlink(missing_ok=True)
    read_raw(folder, key)


def native(folder, raw, side, values, ports):
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        csv, s4p = Path(tmp) / "native.csv", Path(tmp) / "native.s4p"
        csv.write_bytes(read_raw(folder, raw[side + "Tdr"]))
        s4p.write_bytes(read_raw(folder, raw[side + "S4p"]))
        points = list(round_curves._samples(csv, exact=True))
        try:
            metrics = opt_curves.evaluate(s4p, values, ports=ports)
        except (KeyError, ValueError, TypeError):
            metrics = {}
        return points, metrics


def unknown():
    return dict(verdict="unknown", anchorsPs=[], offsetPs=None, uncertaintyPs=None, deltaOhm=None)


def feature(points, target):
    lo, hi = (Decimal(str(x)) for x in target["windowPs"])
    sign = 1 if target["feature"] == "peak" else -1
    indices = [i for i, (x, _) in enumerate(points)
               if lo <= x <= hi or round_curves.same_time_ps(x, lo) or round_curves.same_time_ps(x, hi)]
    if len(indices) < 3:
        return None
    i = max(indices, key=lambda k: sign * points[k][1])
    if i in (indices[0], indices[-1]) or sum(points[k][1] == points[i][1] for k in indices) != 1:
        return None
    def neighbor(step):
        for k in range(i+step, len(points)-1 if step > 0 else 0, step):
            y = sign * points[k][1]
            if y < min(sign * points[j][1] for j in (k-1, k+1)):
                return points[k]
    return points[i], neighbor(-1), neighbor(1)


def compare(a, b, target, response):
    def decimals(points):
        if all(isinstance(x, Decimal) and isinstance(y, Decimal) for x, y in points):
            return points
        return [(Decimal(str(x)), Decimal(str(y))) for x, y in points]

    loc = unknown()
    a, b = decimals(a), decimals(b)
    if len(a) != len(b) or any(abs(x[0]-y[0]) > Decimal("1e-6") for x, y in zip(a, b)):
        return loc, "grid"
    left, right = feature(a, target), feature(b, target)
    if not left or not right:
        return loc, "ambiguousFeature"
    center = Decimal(str(target["targetPs"]))
    response["stable"] = left[0][0] == right[0][0] == center
    for label, point in zip(("Before", "After"), (left[0], right[0])):
        error = point[1] - Decimal(str(target["targetOhm"]))
        response["feature"+label+"Ohm"] = float(point[1])
        response["error"+label+"Ohm"] = float(error)
        # Preserve the native decimal through JSON for the strict noise threshold.
        response["error"+label+"OhmText"] = str(error)
    for side, x, y in zip(("left", "right"), left[1:], right[1:]):
        stable = bool(x and y and x[0] == y[0])
        response["stable"] &= stable
        response["neighbors"].append(dict(side=side, before=x and list(map(float, x)),
            after=y and list(map(float, y)),
            feature="valley" if target["feature"] == "peak" else "peak",
            deltaOhm=float(y[1]-x[1]) if stable else None))
    delta = [y[1]-x[1] for x, y in zip(a, b)]
    peak = max(map(abs, delta))
    hits = [i for i, v in enumerate(delta) if peak and math.isclose(abs(v), peak, abs_tol=1e-12)]
    loc["anchorsPs"] = [float(a[i][0]) for i in hits]
    if len(hits) != 1:
        return loc, "ambiguousAnchor"
    i = hits[0]
    if (i in (0, len(a)-1) or not target.get("resolutionPs")
            or any(points[i][0] <= Decimal(str(target["zeroPs"]))
                   or any(round_curves.same_time_ps(points[i][0], edge) for edge in target["windowPs"])
                   for points in (a, b))):
        return loc, "boundary"
    resolution = Decimal(str(target["resolutionPs"]))
    tolerance = Decimal(str(target["tolerancePs"]))

    def step(points, k):
        return max(resolution, points[k+1][0]-points[k][0], points[k][0]-points[k-1][0])

    # Both aligned grids must support the verdict before a repeat can be blocked.
    verdicts = set()
    for points in (a, b):
        j = min(range(len(points)), key=lambda k: abs(points[k][0]-center))
        if j in (0, len(points)-1):
            return loc, "boundary"
        u = (step(points, i)+step(points, j))/2
        d = points[i][0]-center
        if points is a:
            loc.update(offsetPs=float(d), uncertaintyPs=float(u), deltaOhm=float(delta[i]))
        verdicts.add("hit" if abs(d)+u <= tolerance else
                     "miss" if abs(d)-u > tolerance else "unknown")
    if len(verdicts) == 1:
        loc["verdict"] = verdicts.pop()
    return loc, loc["verdict"] if loc["verdict"] != "unknown" else "resolution"


def active(t):
    m = t.get("memoryV1", {})
    if m.get("schema") != 1:
        return None
    locks = [v for v in m["locks"].values() if v["status"] in ("open", "bound")]
    require(len(locks) <= 1, "试调锁冲突")
    return locks[0] if locks else None


def reconcile(t, abort=False):
    lock = active(t)
    if lock and (abort or t["phase"] != 4 or lock["scope"] != scope(t)
                 or lock["baseVersion"] != t["resumeVersion"] or lock["frozenHash"] != t["frozenHash"]
                 or lock["snapshot"] != t["frozen"]):
        lock["status"] = "void"


def check_lock(t, body):
    lock = active(t)
    if "lockId" in body:
        require(lock and body["lockId"] == lock["lockId"], "试调锁不匹配")
    if lock:
        reconcile(t)
        require(lock["status"] != "void", "试调锁已失效")
        if lock["status"] == "open" and lock.get("plannedHash"):
            require(body.get("kind") != "groundPatch", "补铜不能沿用开窗或 NFP 的试调锁")
    return lock


def plan_action(t, items):
    """Freeze planned changes from the native reader before editing."""
    from memory_candidates import action, eligible, parts
    lock = active(t)
    require(lock and lock["status"] == "open" and not t["trial"]
            and "plannedHash" not in lock, "不可事后指定动作")
    normalized = parts({"perLayer": items})
    eligible(t, lock["evidence"], normalized)
    lock["plannedHash"] = action(normalized, lock["evidence"]["layers"])


def attach_readback(t, proof):
    """Internal adapter for trusted native and receipt checks, never HTTP payloads."""
    lock = active(t)
    require(lock and lock["status"] == "bound" and lock.get("plannedHash")
            and lock["intentId"] == proof["intentId"] == t["submission"]["intentId"]
            and "readback" not in lock, "试调回读不匹配")
    lock["readback"] = deepcopy(proof)


def bind(t, body):
    lock = check_lock(t, body)
    if lock:
        require(lock["status"] == "open", "试调锁已绑定")
        lock.update(status="bound", intentId=t["intent"]["intentId"])
        t["intent"]["lockId"] = lock["lockId"]


def locked(t, revision, ctx, target, snapshot, request):
    from memory_candidates import context
    m = memory(t)
    payload = digest([ctx, target, snapshot, scope(t)])
    require(isinstance(request, str) and request.strip(), "缺少锁定请求号")
    if request in m["receipts"]:
        r = m["receipts"][request]
        require(r["payloadHash"] == payload, "请求冲突")
        return r["resultId"]
    require(request and not active(t) and ctx == context(t, revision, target, snapshot)
            and ctx["baseHash"] and ctx["conditionHash"], "出发版或工况证据不完整")
    key = uuid4().hex
    m["locks"][key] = dict(**ctx, scope=scope(t), lockId=key, target=deepcopy(target),
        evidence=deepcopy(snapshot), createdAt=now(), status="open", intentId=None,
        snapshot=t["frozen"], rule="v1")
    m["receipts"][request] = dict(op="memoryLock", payloadHash=payload, resultId=key, committedAt=now())
    return key


def sample(t, row):
    m = t.get("memoryV1", {})
    if not isinstance(m, dict) or m.get("schema") != 1 or not isinstance(m.get("samples"), dict):
        return None
    s = m["samples"].get(row.get("memorySample"))
    sub = row.get("submission") or {}
    if (isinstance(s, dict) and s.get("slot") == slot(t, row) and digest(s) == row.get("memoryDigest")
            and s["sampleId"] == row["memorySample"]
            and s["receiptHash"] == (sub.get("localReceiptHash") or sub.get("queueReportHash"))
            and s["baseVersion"] == (row.get("baseVersion") if row["number"] else None)
            and s["intentId"] == (row.get("submission") or {}).get("intentId")):
        return s


def gap(t, row):
    return bool(row.get("plotHash") and "memorySample" not in row and "memoryDigest" not in row and
                dict(**slot(t, row), plotHash=row["plotHash"], missing=["tdr", "s4p"])
                in t["memoryV1"]["legacyGaps"])


def releasable(wb, t, key):
    rows = [r for r in scoring.current_rounds(t) if (r.get("submission") or {}).get("intentId") == key]
    require(len(rows) == 1, "回收轮不唯一")
    r = rows[0]
    lock = active(t)
    if r["version"] in (t.get("resumeVersion"), (t.get("best") or {}).get("version"),
                        (lock or {}).get("baseVersion"), (t.get("intent") or {}).get("baseVersion"),
                        (t.get("submission") or {}).get("baseVersion")):
        return False
    if "memoryV1" not in t:
        require("memorySample" not in r and "memoryDigest" not in r, "反校记录丢失")
        return True
    require(t["memoryV1"]["schema"] == 1, "未知版本")
    if gap(t, r):
        return True
    s = sample(t, r)
    require(s and s["grade"] and s["location"] and s["response"] and s["reason"], "缺少反校")
    sides = ["trial"]
    if r["number"]:
        base, = [x for x in scoring.current_rounds(t) if x["version"] == r["baseVersion"]]
        if s["coverage"] == "paired":
            prev = sample(t, base)
            require(prev and all(s["raw"]["base"+k] == prev["raw"]["trial"+k]
                                 for k in ("Tdr", "S4p")), "出发版证据变化")
            sides.append("base")
        else:
            require(s["coverage"] == "legacyGap" and gap(t, base), "出发版证据缺失")
    for side in sides:
        for kind in ("Tdr", "S4p"):
            read_raw(wb.locations(t)[0], s["raw"][side+kind])
    return True


def register(wb, t, plots, body, origin):
    from memory_candidates import parts, verified_action
    r = t["rounds"][-1]
    earlier = scoring.current_rounds(t)[:-1]
    m = memory(t, earlier)
    sub = r.get("submission") or {}
    intent = sub.get("intentId")
    n = r["number"]
    identity = ["intent", intent] if intent else (["round", [n, r["version"]]] if n else ["baseline", 0])
    sid = digest([*scope(t).values(), *identity])
    raw = dict(trialTdr=plots["tdrHash"], trialS4p=plots["curveHash"], baseTdr=None, baseS4p=None)
    ports = plots["ports"]
    business = {k: v for k, v in body.items() if k not in
                ("plotInputs", "requestId", "revision", "caseRevision", "time", "claimKey")}
    payload = digest([slot(t, r), business, sub.get("lockId"), sub.get("adjustment"), ports, raw])
    if sid in m["samples"]:
        require(sample(t, r) and m["samples"][sid]["payloadHash"] == payload, "登记载荷冲突")
        return sid
    require(not any(s["slot"] == slot(t, r) or
                    (s["scope"] == scope(t) and s["slot"]["number"] == n)
                    for s in m["samples"].values()), "轮次已登记")
    folder = wb.locations(t)[0]
    for name, data in zip(("trialS4p", "trialTdr"), plots.originals):
        store(folder, raw[name], data)
    trial, metrics = native(folder, raw, "trial", t["frozenValues"], ports)
    db = [metrics.get(k) for k in ("main", "high")]
    submitted = [r["main"], r["high"]]
    dip = r.get("dip")
    response = dict(mainDb=None, highDb=None, featureBeforeOhm=None, featureAfterOhm=None,
                    errorBeforeOhm=None, errorAfterOhm=None, neighbors=[], dip=dip,
                    dipSource="submitted" if type(dip) is bool else "unknown")
    receipt = sub.get("localReceiptHash") or sub.get("queueReportHash")
    window = body.get("tdrWindowPs")
    if not (isinstance(window, list) and len(window) == 2 and
            all(type(x) in (int, float) and math.isfinite(x) for x in window) and window[0] < window[1]):
        window = None
    grid = dict(ports=ports, referenceOhm=metrics.get("referenceOhm"), gridHash=metrics.get("gridHash"),
                edges=[t["frozenValues"].get(k) for k in opt_curves._EDGES],
                tdrGrid=digest([float(x) for x, _ in trial]), windowPs=window,
                targetOhm=t["frozenValues"].get("目标差分阻抗"))
    lock = active(t)
    require((lock or {}).get("lockId") == sub.get("lockId") and
            (not lock or lock["status"] == "bound" and lock["intentId"] == intent
             and lock["baseVersion"] == r["baseVersion"] and lock["scope"] == scope(t)
             and lock["frozenHash"] == t["frozenHash"]), "回执与试调锁不一致")
    adjustment = sub.get("adjustment") or {}
    try:
        items = parts(adjustment) if adjustment else []
    except ValueError:
        # Old in-flight ambiguous units cannot become action evidence.
        items = []
    grade = {k: r[k] for k in ("comparedVersion", "decision", "resumeVersion")}
    grade.update(bestVersion=t["best"]["version"], observation=t.get("observation"))
    trusted = bool(intent and re.fullmatch("[0-9a-f]{64}", receipt or "") and sub.get("jobId") and body.get("converged") is True
                   and all(sub.get(k) == v for k, v in slot(t, r).items() if k != "id")
                   and (sub.get("localReceiptHash") or sub.get("queueTerminal") == "SUCCEEDED"))
    s = dict(sampleId=sid, slot=slot(t, r), scope=scope(t), baseVersion=r["baseVersion"] if n else None,
             baseHash=(lock or {}).get("baseHash"), frozenHash=t.get("frozenHash"),
             conditionHash=(lock or {}).get("conditionHash"), locationHash=(lock or {}).get("locationHash"),
             lockId=sub.get("lockId"), intentId=intent, receiptHash=receipt, payloadHash=payload,
             recordedAt=now(), origin=origin, raw=raw, coverage="baseline" if not n else "missing",
             location=unknown(), response=response, grade=grade, reason="baseline" if not n else "missing",
             submittedDb=submitted, recomputedDb=db, metricMismatch=db != submitted, grid=grid,
             verified=False, trusted=trusted, actionHash=None, parts=items, joint=len(items)>1)
    s["metricDeltaDb"] = [None if x is None else x-y for x,y in zip(db, submitted)]
    base = a = None
    if n:
        bases = [x for x in earlier if x["version"] == r["baseVersion"]]
        base = bases[0] if len(bases) == 1 else None
        prev = sample(t, base) if base else None
        if base and gap(t, base):
            s.update(coverage="legacyGap", reason="legacyGap", missingBase=slot(t, base))
        if prev:
            raw.update(baseTdr=prev["raw"]["trialTdr"], baseS4p=prev["raw"]["trialS4p"])
            try:
                a, old = native(folder, raw, "base", t["frozenValues"], prev["grid"]["ports"])
            except (OSError, ValueError):
                s["reason"] = "missingOriginal"
            else:
                s.update(coverage="paired", reason="unknown")
                if old and metrics and all(grid[k] == prev["grid"][k] for k in
                                           ("ports", "referenceOhm", "gridHash", "edges")):
                    response.update(mainDb=db[0]-old["main"], highDb=db[1]-old["high"])
                if s["metricMismatch"] or prev["metricMismatch"]:
                    s["reason"] = "metricMismatch"
                elif (lock and trusted and prev["trusted"] and window
                      and prev["grid"] == lock["evidence"]["grid"]
                      and all(grid[k] == prev["grid"][k] for k in grid if k != "tdrGrid")
                      and response["mainDb"] is not None
                      and verified_action(lock, s, base, sub, prev)):
                    s["location"], s["reason"] = compare(a, trial, lock["target"], response)
                    s["verified"] = s["location"]["verdict"] != "unknown"
    # 评分已经完成。只读同版原始点，避免从展示用抽稀曲线推断局部变化。
    if plots.get("source") == "native":
        tdr_flatness.record(r, body, t["frozenValues"], trial, base=base, original=a, lock=lock,
                            paired=response["mainDb"] is not None and s["reason"] != "metricMismatch")
        judgement = (r.get("tdrFlatness") or {}).get("response")
        if judgement:
            judgement["canExtrapolate"] = bool(
                judgement["code"] == "improved" and trusted and dip is False
                and max(response["mainDb"], response["highDb"]) <= 0 and r["version"] == t["resumeVersion"])
            response["flatness"] = judgement["code"]
    if lock:
        lock["status"] = "closed"
    request = body.get("requestId")
    if request:
        require(isinstance(request, str) and request not in m["receipts"], "登记请求冲突")
        m["receipts"][request] = dict(op="record", payloadHash=payload, resultId=sid, committedAt=now())
    m["samples"][sid] = s
    r.update(memorySample=sid, memoryDigest=digest(s))
    return sid


CHECKS = {"verifyExitCopper": "核查出线参考铜", "verifyReturn": "核查回流", "relocate": "重新定位峰谷"}


def effective(t, at):
    history = t.get("correctionsV1", {})
    if history.get("schema") != 1:
        return []
    latest = {e["correctionId"]: e for e in history["events"]}
    return [e for e in latest.values() if e["op"] == "create" and e["confirmed"] is True
            and e["source"] == "trustedPanel" and e["scope"] == scope(t)
            and (at is None or not e["expiresAt"] or datetime.fromisoformat(e["expiresAt"]) > at)]


def _apply_confirmed(t, *, actor, request, op, correction=None, trigger=None, kind=None,
                     check=None, expires=None, reason=""):
    """Internal reducer only. Caller must consume a verified challenge in this transaction.
    No public route or header authorizes this function. V1 supports only current scope.
    """
    at = datetime.now().astimezone()
    history = t.setdefault("correctionsV1", dict(schema=1, events=[]))
    require(actor and request and history["schema"] == 1 and
            all(e["requestId"] != request for e in history["events"]), "纠偏请求无效")
    if op == "create":
        require(kind in ("hypothesis", "constraint") and check in CHECKS and
                set(trigger) == {"feature", "role"} and trigger["feature"] in ("peak", "valley")
                and trigger["role"] in ("entry", "exit", "barrel")
                and (not expires or datetime.fromisoformat(expires) > at), "纠偏条件无效")
        correction = uuid4().hex
    else:
        require(op in ("disable", "revoke"), "纠偏操作无效")
        old, = [e for e in effective(t, at) if e["correctionId"] == correction]
        trigger, kind, check, expires = (old[k] for k in ("trigger","kind","check","expiresAt"))
    history["events"].append(dict(eventId=uuid4().hex, requestId=request, correctionId=correction,
        at=at.isoformat(), actor=actor, source="trustedPanel", scope=scope(t), trigger=dict(trigger),
        kind=kind, check=check, expiresAt=expires, confirmed=True, op=op, reason=reason))
    return correction


def expire(t):
    history = t.get("correctionsV1", {})
    if history.get("schema") == 1:
        for e in effective(t, None):
            if e["expiresAt"] and datetime.fromisoformat(e["expiresAt"]) <= datetime.now().astimezone():
                history["events"].append(dict(e, eventId=uuid4().hex, requestId=None, op="expire",
                                              actor="system", at=now(), reason="期限已到"))


def hints(t):
    try:
        return _hints(t)
    except (KeyError, TypeError, AttributeError, ValueError):
        return []


def _hints(t):
    rows = scoring.current_rounds(t)
    s = sample(t, rows[-1]) if rows else None
    out = []
    if s and s["response"]["dip"] is True:
        out.append(dict(check=CHECKS["verifyReturn"], basis="本轮提交标记凹陷"))
    if s and s["verified"] and s["location"]["verdict"] == "miss":
        out.append(dict(check=CHECKS["relocate"], basis="实测变化中心偏离目标"))
    if s and s["verified"]:
        for e in effective(t, datetime.now().astimezone()):
            if (e["trigger"]["feature"] == s["target"]["feature"]
                    and any(p["role"] == e["trigger"]["role"] for p in s["parts"])):
                out.append(dict(check=CHECKS[e["check"]], basis="核对本案约束" if
                                e["kind"] == "constraint" else "本案假设待验证"))
    return out[:2]
