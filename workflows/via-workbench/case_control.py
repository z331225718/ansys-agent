"""任务归属与版本只由持有工作台记录锁的调用方更新。"""
from __future__ import annotations

import hashlib
import hmac
import re

from evidence import require, text

CONTROL = frozenset({"pause", "manual", "resume"})
EVENTS = frozenset({"note", "step", "prepare", "submit", "record", "abort", "builtModel"})
READ = frozenset({"caseState", "caseSummary", "caseList", "teamStatus"})


def version(db, ident):
    # 旧记录只读时不落盘，后续首次写入时补齐版本表。
    return db.get("caseVersions", {}).get(ident, 0)


def revision_hint(db, ident):
    digest = db["tasks"][ident].get("modelInputHash") or "未设置"
    return f"。当前 caseRevision={version(db, ident)}，modelInputHash={digest}"


def reconcile(db, previous):
    """仅对内容或归属发生变化的任务加一，不计页面选择和进度轮询。"""
    tasks = db["tasks"]
    claims = db.get("claims", {})
    db["claims"] = {k: v for k, v in claims.items() if k in tasks}
    db["caseVersions"] = {
        ident: version(previous, ident) + int(
            previous["tasks"].get(ident) != task
            or previous.get("claims", {}).get(ident) != claims.get(ident))
        for ident, task in tasks.items()
    }


def holder(db, ident):
    return db.get("claims", {}).get(ident, {}).get("owner", "")


def _digest(key):
    require(isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key), "缺少有效的任务认领凭据")
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def owns(db, ident, key):
    digest = _digest(key)
    claim = db.get("claims", {}).get(ident)
    return bool(claim and hmac.compare_digest(claim["digest"], digest))


def lookup(db, body):
    ident = text(body, "id", "任务编号")
    require(ident == body.get("id") and ident in db["tasks"], "找不到这个任务，请重新查看任务列表")
    return db["tasks"][ident]


def team_tasks(db, body):
    """重启后允许用原分派版本查询，仍然只查指定任务，按请求顺序返回。"""
    refs = body.get("cases")
    require(isinstance(refs, list) and 1 <= len(refs) <= 3, "请选择 1 至 3 个任务")
    selected = {}
    for ref in refs:
        require(isinstance(ref, dict) and set(ref) == {"id", "revision"}
                and type(ref["revision"]) is int and ref["revision"] >= 0, "请核对任务编号和版本")
        task = lookup(db, ref)
        ident = ref["id"]
        require(ident not in selected, "不能重复指定任务")
        selected[ident] = task
    return selected


def authorize(db, body):
    """对同一快照检查归属与版本。返回允许操作的任务，不改变页面当前项。"""
    task = lookup(db, body)
    ident, op = task["id"], body["action"]
    require(ident == body.get("caseId"), "任务编号与认领目标不一致")
    require(type(body.get("revision")) is int and body["revision"] == version(db, ident),
            "该任务版本已变化，请重新读取目标" + revision_hint(db, ident))
    if op in CONTROL:
        require("claimKey" not in body, "请从工作台人工操作暂停、接手或恢复")
    elif op == "caseClaim":
        require(task["mode"] == "active" and task["phase"] != 5, "任务已暂停、接手或归档")
        require(not holder(db, ident), "任务已被认领，请勿重复分派")
        owner = text(body, "owner", "负责人")
        require(len(owner) <= 64 and not re.search(r"[\x00-\x1f\x7f]", owner), "负责人名称无效或超过 64 个字符")
        db.setdefault("claims", {})[ident] = dict(owner=owner, digest=_digest(body.get("claimKey")))
    else:
        require(op == "caseRelease" or op in EVENTS, "此操作不能通过任务认领执行")
        require(owns(db, ident, body.get("claimKey")), "任务归属已变化，请重新核对负责人")
        if op in EVENTS:
            require(task["mode"] == "active" and task["phase"] != 5, "任务已暂停、接手或归档")
    return task
