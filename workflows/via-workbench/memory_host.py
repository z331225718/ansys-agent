"""Host-only trust boundary. No keys, channels or native evidence from HTTP."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import secrets
import time

import case_control as cases
from evidence import require
import memory_candidates as candidates
import memory_v1 as mem

# Embedding host installs separate (pinned Ed25519 public key, secure IPC callback)
# pairs at process startup. Never discover a provider from a task or environment.
NATIVE = None
PANEL = None
SESSION = secrets.token_hex(32)
OPS = {"correctionCreate": "create", "correctionDisable": "disable", "correctionRevoke": "revoke"}
READ = {"memoryQuery", "correctionList"}


class Conflict(ValueError):
    pass


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def attest(channel, op, payload):
    if channel is None:
        raise PermissionError
    key, exchange = channel
    challenge = dict(session=SESSION, nonce=secrets.token_hex(32), expires=time.time()+60,
                     op=op, id=payload["id"], caseRevision=payload.get("caseRevision"),
                     requestId=payload.get("requestId"), payloadHash=mem.digest(payload))
    try:
        # The isolated program displays the complete correction and returns directly.
        result, signature = exchange(deepcopy(challenge), deepcopy(payload))
        key.verify(signature, canonical([challenge, result]))
        if time.time() >= challenge["expires"] or not isinstance(result, dict):
            raise PermissionError
        return result, challenge
    except Exception:
        raise PermissionError from None


def native(t, op, entry, **fields):
    from agent_run import digest
    if NATIVE is None or not entry:
        raise PermissionError
    path = Path(entry)
    hashes = digest(path)
    payload = dict(**mem.scope(t), frozenHash=t["frozenHash"], entry=str(path),
                   entryHash=hashes, **fields)
    result, _ = attest(NATIVE, op, payload)
    require(result["entryHash"] == hashes == digest(path), "工程已变化")
    return result


MISSING = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, ArithmeticError, RuntimeError)


def snapshot(t, target, ids, rows):
    from agent_run import _source
    version, path, row = _source(t)
    sample = mem.sample(t, row)
    require(sample and sample["trusted"] and sample["receiptHash"], "缺少出发回执")
    snap = native(t, "inspect", path, version=version, target=target, evidenceIds=ids,
                  candidates=rows, raw=sample["raw"], receiptHash=sample["receiptHash"])
    require(snap["raw"] == sample["raw"] and snap["receiptHash"] == sample["receiptHash"],
            "原件归属不符")
    return snap


def prepare(t, version, entry=None):
    lock = mem.active(t)
    if not lock or not lock.get("plannedHash"):
        return
    try:
        proof = native(t, "prepare", entry, version=version, lockId=lock["lockId"],
                       baseHash=lock["baseHash"], plannedHash=lock["plannedHash"])
        require(proof["extraChanges"] == [] and proof["baseHash"] == lock["baseHash"]
                and proof["conditions"] == lock["evidence"]["conditions"]
                and candidates.physical(proof["entryHash"], proof["dependencies"], proof["topology"])
                and candidates.action(candidates.parts(dict(perLayer=proof["parts"])),
                                      lock["evidence"]["layers"]) == lock["plannedHash"], "动作不符")
        lock["preparedProof"] = proof
    except MISSING:
        lock.pop("preparedProof", None)


def before_record(t, plots):
    lock = mem.active(t)
    if not lock or not lock.get("preparedProof") or "readback" in lock:
        return
    try:
        sub = t["rounds"][-1]["submission"]
        proof = native(t, "record", sub["entry"], intentId=sub["intentId"], lockId=lock["lockId"],
                       jobId=sub["jobId"], receiptHash=sub.get("localReceiptHash") or sub.get("queueReportHash"),
                       trialTdr=plots["tdrHash"], trialS4p=plots["curveHash"], baseHash=lock["baseHash"])
        require(all(proof[k] == lock["preparedProof"][k] for k in
                    ("entryHash", "baseHash", "conditions", "extraChanges", "dependencies", "topology", "parts")),
                "实物回读不一致")
        mem.attach_readback(dict(t, submission=sub), proof)
    except MISSING:
        return


def authorize(db, b, target, selection):
    ident, rev, op = b["id"], b["caseRevision"], b["action"]
    require(type(rev) is int and rev >= 0, "任务版本无效")
    t = cases.lookup(db, b)
    if ((target and target != ident) or (selection and selection != "task/"+ident)
            or not (target or selection) and db["current"] != ident):
        raise PermissionError
    if cases.holder(db, ident) or "claimKey" in b:
        try:
            if not target or not cases.owns(db, ident, b.get("claimKey")):
                raise PermissionError
        except ValueError:
            raise PermissionError from None
    if op not in READ and (t["mode"] != "active" or t["phase"] == 5):
        raise PermissionError
    if op in OPS and (not PANEL or target or "claimKey" in b or not selection):
        raise PermissionError
    return t


def corrections(t, rev, writable):
    active = {e["correctionId"] for e in mem.effective(t, datetime.now().astimezone())}
    events = []
    for e in t.get("correctionsV1", {}).get("events", []):
        item = {k:e[k] for k in ("correctionId","requestId","op","scope","trigger","kind","check","at","expiresAt")}
        events.append(dict(item, active=e["op"] == "create" and e["correctionId"] in active))
    return dict(caseRevision=rev, scope=mem.scope(t), events=events, canConfirm=writable)


def inspect(wb, t, b):
    rev, target = b["caseRevision"], b.get("target")
    rows, ids = b.get("candidates", []), b.get("evidenceIds", [])
    require(isinstance(rows,list) and len(rows)<=100 and isinstance(ids,list)
            and all(isinstance(x,str) for x in ids), "候选或证据格式无效")
    if target is not None:
        require(isinstance(target,dict) and set(target) <= {"windowPs","feature","targetPs","zeroPs",
                "resolutionPs","tolerancePs","targetOhm","noiseOhm"}, "目标无效")
    for row in rows:
        require(set(row) <= {"parts","key","unit","kind"}, "候选格式无效")
        require(isinstance(row["parts"], list) and 1 <= len(row["parts"]) <= 2, "动作无效")
        for part in row["parts"]:
            require(not any(k.endswith("Mm") and k != "holesMm" for k in part), "请仅提供原单位长度")
        candidates.parts(dict(row, perLayer=row["parts"]))
    try:
        snap = snapshot(t, target, ids, rows)
        ctx = candidates.context(t, rev, target, snap)
    except MISSING:
        return None, dict(caseRevision=rev, ctx=None, ranked=[], duplicates=[], checks=["补证据"],
                          matches=[], estimateMm=None)
    if b.get("ctx", ctx) != ctx:
        raise Conflict
    out = candidates.query(t, rev, ctx, target, snap, rows, wb.locations(t)[0])
    out["ctx"] = ctx
    for event in mem.effective(t, datetime.now().astimezone()):
        if any(row["key"] in out["ranked"] and any(event["trigger"] == dict(
                feature=target["feature"], role=p["role"]) for p in row["parts"]) for row in rows):
            check = mem.CHECKS[event["check"]]
            if check not in out["checks"]:
                out["checks"].append(check)
    return snap, out


def execute(wb, b, target, selection, guard):
    op = b["action"]
    require(op in READ | OPS.keys() | {"memoryLock"}, "未知记忆操作")
    common = {"action","id","caseRevision","claimKey"}
    extra = {"memoryQuery":{"ctx","target","candidates","evidenceIds"},
             "memoryLock":{"ctx","target","candidates","evidenceIds","requestId","key"},
             "correctionList":set(), "correctionCreate":{"requestId","scope","trigger","check","kind","expiresAt"}}
    if set(b) - common - extra.get(op, {"requestId","scope","correctionId","reason"}):
        if op in OPS:
            raise PermissionError
        raise ValueError("不支持的参数")
    with guard():
        db = wb.read()
        t = authorize(db,b,target,selection)
        rev = cases.version(db,t["id"])
        request = b.get("requestId")
        if op not in READ:
            require(isinstance(request,str) and 0 < len(request.strip()) <= 128, "请求号无效")
            old = t.get("memoryV1",{}).get("receipts",{}).get(request)
            fingerprint = mem.digest({k:v for k,v in b.items() if k!="claimKey"})
            if old:
                if op in OPS:
                    raise PermissionError
                saved = t["memoryV1"]["locks"].get(old["resultId"],{})
                if old.get("hostHash") != fingerprint or saved.get("scope") != mem.scope(t):
                    raise Conflict
                return dict(lockId=old["resultId"], caseRevision=rev)
        if rev != b["caseRevision"]:
            raise Conflict
        if op == "correctionList":
            return corrections(t,rev,bool(PANEL and selection and not target and t["mode"]=="active" and t["phase"]!=5))
        if op not in OPS:
            snap, out = inspect(wb,t,b)
            if op == "memoryQuery":
                return out
            if mem.active(t):
                raise Conflict
            require(snap and b.get("ctx") == out["ctx"] and b["key"] in out["ranked"], "请先核对合格候选")
            row, = [r for r in b["candidates"] if r["key"] == b["key"]]
            key = mem.locked(t,rev,b["ctx"],b["target"],snap,request)
            mem.plan_action(t, candidates.parts(dict(row,perLayer=row["parts"])))
            t["memoryV1"]["receipts"][request]["hostHash"] = fingerprint
            db["revision"] += 1
            wb.write(db)
            return dict(lockId=key,caseRevision=cases.version(db,t["id"]))
        if b.get("scope") != mem.scope(t):
            raise PermissionError
    # No record lock during secure-desktop interaction. No reusable bearer token.
    answer, challenge = attest(PANEL, op, b)
    if answer.get("approved") is not True or not answer.get("actor"):
        raise PermissionError
    with guard():
        db = wb.read()
        t = authorize(db,b,target,selection)
        m = mem.memory(t)
        if (time.time() >= challenge["expires"] or request in m["receipts"]
                or b["scope"] != mem.scope(t) or mem.digest(b) != challenge["payloadHash"]):
            raise PermissionError
        if cases.version(db,t["id"]) != rev:
            raise Conflict
        key = mem._apply_confirmed(t,actor=answer["actor"],request=request,op=OPS[op],
                    correction=b.get("correctionId"),trigger=b.get("trigger"),kind=b.get("kind"),
                    check=b.get("check"),expires=b.get("expiresAt"),reason=b.get("reason",""))
        m["receipts"][request] = dict(op=op,payloadHash=fingerprint,resultId=key,
                                      nonceHash=mem.digest(challenge["nonce"]),committedAt=mem.now())
        db["revision"] += 1
        wb.write(db)
        return dict(correctionId=key,caseRevision=cases.version(db,t["id"]))
