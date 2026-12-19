"""逐案授权、单一执行者、可重启的 JobQueue 优化。网络凭据仅供本机调度器。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import time
import uuid

import case_control as cases
import configs
import antipad_plots
from evidence import require, evidence
import scoring
import result_storage
import round_plots
from serve import record_lock
import via_queue
import workflow


PUBLIC = ("id", "runId", "revision", "mode", "state", "stage", "detail", "used", "limit", "best",
          "ownerId", "rootId", "execution", "settled")
RESULT = ("version", "baseVersion", "jobId", "intentId", "projectHash", "curveHash", "main", "mainFreq",
          "high", "highFreq", "mainOK", "highOK", "decision", "samples", "metric")
FINAL = ("completed", "failed")
SESSION = re.compile(r"[\w.:-]{1,128}")


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _brief(p, t):
    row = {key: p[key] for key in PUBLIC}
    row.update({k: p[k] for k in ("cycle", "frozenHash", "bestOnly", "purgeStaging") if k in p})
    row["used"] = t["used"] if p["state"] not in FINAL else p["used"]
    row["rounds"] = [{k: r[k] for k in (*RESULT, "reportHash", "archiveHash", "adjustment",
                                        "antipadKey", "antipadHash") if k in r}
                     for r in p["rounds"]]
    if t["mode"] != "active" and p["state"] not in FINAL:
        row.update(state="paused", stage="等待工程师", detail="任务已暂停或接手，请先核实队列")
    return row


def rows(db, ids=None):
    plans = db.get("optimizations", {})
    result = [_brief(plans[i], db["tasks"][i]) for i in (ids if ids is not None else plans)
              if i in plans and i in db["tasks"]]
    for plan in result:
        for r in plan["rounds"]:
            job = db.get("queueJobs", {}).get(r["intentId"], {})
            if job.get("storage") and job.get("id") == plan["id"]:
                r["storageState"] = job["storage"]["state"]
    return result


def guard(db, ident, op):
    p = db.get("optimizations", {}).get(ident)
    if p and p["state"] not in FINAL:
        require(op in cases.CONTROL, "本案已有授权计划。请先暂停或在本机核对计划，不可重复派发或改写")
        if p["state"] == "ready":
            p.update(state="failed", stage="授权已撤销", detail="人工介入后须按最新版本重新授权", settled=True)


def _save(wb, db):
    db["revision"] += 1
    wb.write(db)


def _check_source(wb, t):
    project, trusted = wb.locations(t)
    workflow.check_source(t, Path(t["model"]))
    cfg = configs.inspect_config(project, trusted)
    require(cfg["ready"] and cfg["snapshot"] == t["frozen"] and cfg["hash"] == t["frozenHash"]
            and cfg["values"] == t["frozenValues"], "配置或签收来源变化，请先核实")
    return project


def _manifest(entry, mode):
    if mode == "mock":
        require(entry.stat().st_size <= 65536, "仅允许隔离的合成算例")
        sample = json.loads(entry.read_bytes())
        edb = entry.with_suffix(".aedb")
        require(isinstance(sample, dict) and sample.get("synthetic") is True
                and list(edb.iterdir()) == [edb / "edb.def"]
                and (edb / "edb.def").stat().st_size <= 65536
                and json.loads((edb / "edb.def").read_bytes()) == sample, "模拟优化只接受配对的合成输入")
    with tempfile.TemporaryDirectory() as tmp:
        return via_queue._pack(entry, Path(tmp) / "inspect.zip")


def _eligible(db, ident, revision):
    t = db["tasks"].get(ident)
    require(t and type(revision) is int and cases.version(db, ident) == revision and not cases.holder(db, ident)
            and t["mode"] == "active" and t["phase"] == 3 and t["signed"] and t["frozen"]
            and not workflow.agent_run.active(t)
            and not (t["intent"] or t["submission"] or t["trial"] or t["used"] or t["best"]),
            "需当前版本、未认领、已审且已冻结的第 0 轮工程")
    return t


def authorize(root, ident, revision, plan, *, allow_real=False, project_root=None, purge_staging=False):
    """本机离线授权。冻结全部允许上传的工程清单，不发起网络请求。"""
    manager = via_queue.Manager(root, project_root=project_root)
    config = via_queue.settings(manager.root)
    with manager.locked() as db:
        t = _eligible(db, ident, revision)
    folder = _check_source(manager.wb, t)
    mode, ports = plan["mode"], plan["ports"]
    require(mode == "mock" or mode == "real" and allow_real is True and config["allowReal"],
            "真实计划需要服务配置和逐案求解授权")
    require(isinstance(ports, list) and all(type(x) is int for x in ports)
            and sorted(ports) == [1, 2, 3, 4], "明确四端口顺序，输入 P、N 及输出 P、N")
    design, setup = plan.get("design", ""), plan.get("setup", "")
    if mode == "real":
        require(design == t.get("design") and all(re.fullmatch(r"[\w][\w.-]*", s) for s in (design, setup))
                and plan.get("reviewed") is True, "请核对设计、设置、几何、端口及逐项授权")
    candidates = plan["candidates"]
    limit = t["frozenValues"]["最大试调轮数"]
    require(isinstance(candidates, list) and 0 < len(candidates) <= 100 and limit > 0, "请提供有限候选及试调预算")
    items = [dict(version=t["signed"], entry=t["model"], baseVersion=t["signed"], detail="授权基线")]
    versions = {t["signed"].casefold()}
    for change in candidates:
        version = change["version"]
        require(re.fullmatch(r"[\w][\w.-]{0,79}", version) and version.casefold() not in versions
                and change["baseVersion"] in [i["version"] for i in items]
                and Path(change["entry"]).parent == folder / "candidates" / version,
                "请使用本案独立的候选版本、工程路径和出发版")
        evidence(change, "detail", "改动依据")
        workflow.adjustment(change, t["frozenValues"], task=t)
        if mode == "real":
            evidence(change, "preview", "几何预览证据")
            evidence(change, "direction", "试调方向")
        items.append(dict(change))
        versions.add(version.casefold())
    for item in items:
        item["projectHash"] = digest(_manifest(Path(item["entry"]), mode))
    require(len({i["projectHash"] for i in items}) == len(items), "工程包重复，请核对候选")
    p = dict(id=ident, revision=revision, runId=uuid.uuid4().hex, mode=mode, ports=ports, items=items,
             bestOnly=True, purgeStaging=purge_staging is True,
             state="ready", stage="已授权", detail="等待 DSH 分派", used=0, limit=limit, best="", rounds=[],
             ownerId="", rootId="", execution="", settled=False, ticket="", index=0, settings=config,
             design=design, setup=setup, frozen=t["frozen"], cycle=t["cycleId"], frozenHash=t["frozenHash"])
    with manager.locked() as db:
        _eligible(db, ident, revision)
        require(via_queue.settings(manager.root) == config, "授权核对期间队列配置变化，请重新核对服务器")
        plans = db.setdefault("optimizations", {})
        if ident in plans:
            require(plans[ident]["state"] in FINAL, "本案已有未结束的授权")
            db.setdefault("optimizationHistory", []).append(plans[ident])
        plans[ident] = p
        _save(manager.wb, db)
    return _brief(p, t)


def action_locked(wb, body):
    db = wb.read()
    if body["action"] == "optimizeStatus":
        ids = body.get("ids")
        require(isinstance(ids, list) and 1 <= len(ids) <= 3 and all(isinstance(i, str) for i in ids)
                and len(set(ids)) == len(ids), "请指定 1–3 个不同的任务编号")
        return dict(cases=rows(db, ids))
    require(set(body) == {"action", "id", "revision", "runId", "ownerId", "rootId", "execution"}
            and body["action"] == "optimizeRun", "仅允许执行已授权计划")
    ident, owner, root, execution = [body[k] for k in ("id", "ownerId", "rootId", "execution")]
    plans = db.get("optimizations", {})
    p = plans.get(ident)
    require(p and p["runId"] == body["runId"] and p["revision"] == body["revision"]
            and p["state"] == "ready" and not p["ownerId"], "授权已失效或已被执行，禁止再次派发")
    require(all(isinstance(x, str) and SESSION.fullmatch(x) for x in (owner, root))
            and execution in ("serial", "parallel") and (owner == root) == (execution == "serial"),
            "请核对执行者、根会话及执行方式")
    t = _eligible(db, ident, body["revision"])
    for other in plans.values():
        if other["ownerId"] and not other["settled"]:
            require(other["ownerId"] != owner and
                    (other["rootId"] != root or execution == other["execution"] == "parallel"),
                    "该会话还有未收尾的优化作业，禁止并行启动下一项")
    p.update(ownerId=owner, rootId=root, execution=execution, state="requested", stage="已分派",
             detail="等待本机授权调度器", startedAt=workflow.now())
    workflow.log(t, "优化计划已绑定", p["runId"] + " · " + execution + " · " + owner)
    _save(wb, db)
    return dict(cases=[_brief(p, t)])


def request(root, body):
    manager = via_queue.Manager(root)
    with record_lock(manager.root):
        return action_locked(manager.wb, body)


def status(root):
    manager = via_queue.Manager(root)
    with manager.locked() as db:
        return dict(cases=rows(db))

def _finish(t, p, detail, state="completed"):
    require(not t["intent"] and not t["submission"], "请先核对未结束的作业")
    p.update(state=state, stage="已收尾", settled=True, detail=detail, ticket="", used=t["used"],
             completedAt=workflow.now())
    if p["mode"] == "mock":
        t.update(phase=3, trial=[], observation=None, resumeVersion=None, adjustment=None)
    workflow.log(t, "优化收尾 · " + p["mode"], detail)


def _prepare(t, p):
    require(t["frozen"] == p["frozen"] and t["cycleId"] == p["cycle"]
            and t["frozenHash"] == p["frozenHash"] and not (t["intent"] or t["submission"] or t["trial"]),
            "审模周期或冻结快照不一致")
    item = p["items"][p["index"]]
    if p["index"]:
        require(t["resumeVersion"] == item["baseVersion"], "候选出发版不同")
        t["trial"] = [item.get("direction", item["detail"]), item.get("preview", item["readback"]), item["detail"]]
        t["adjustment"] = workflow.adjustment(item, t["frozenValues"], task=t)
    workflow.prepare(t, item)
    grant = dict(projectHash=item["projectHash"], runId=p["runId"], mode=p["mode"], settings=p["settings"],
                 bestOnly=p.get("bestOnly", False), purgeStaging=p.get("purgeStaging", False),
                 selector=f"{p['design']}:Nominal:{p['setup']}" if p["mode"] == "real" else "")
    t["intent"]["optimization"] = grant
    p.update(ticket=t["intent"]["intentId"], state="running", stage="准备 " + item["version"], detail="等待本机派发")


def _proof(manager, t, p, row):
    import opt_curves
    item = p["items"][p["index"]]
    ticket, job = p["ticket"], row["jobId"]
    bound = t["submission"] or {}
    require(row["closed"] and row["fetched"] and row["state"] == "SUCCEEDED"
            and row["mode"] == p["mode"] and row["id"] == p["id"] and row["intentId"] == ticket
            and row["version"] == item["version"] and digest(row["manifest"]) == item["projectHash"]
            and bound.get("intentId") == ticket and bound.get("jobId") == str(job)
            and bound.get("queueTerminal") == "SUCCEEDED" and bound["optimization"]["runId"] == p["runId"],
            "本案的输入、结果与回执不匹配")
    folder = via_queue._folder(manager.root, ticket)
    actual = {name: sha for name, (_, sha) in via_queue._outputs(folder / "result").items()}
    require(actual == row.get("outputHashes") and actual["_jobqueue_run_summary.json"] == bound["queueReportHash"]
            and workflow.sha(folder / "input.zip") == row["archiveHash"], "结果或输入包已变化")
    curves = [name for name in actual if name.lower().endswith(".s4p")]
    require(len(curves) == 1, "结果必须包含唯一一份四端口曲线")
    metrics = opt_curves.evaluate(folder / "result" / curves[0], t["frozenValues"], ports=p["ports"])
    require(metrics["curveHash"] == actual[curves[0]], "读取期间曲线变化")
    metrics.update(version=item["version"], baseVersion=item["baseVersion"], jobId=job, intentId=ticket,
                   projectHash=item["projectHash"], archiveHash=row["archiveHash"], curve=curves[0],
                   reportHash=bound["queueReportHash"])
    if p["index"] and p["mode"] == "mock":
        fields = ("kind", "layer", "beforeMil", "afterMil", "limitMil", "gapMil", "bridge")
        adj = bound["adjustment"]
        metrics["adjustment"] = {k: adj[k] for k in fields if k in adj}
        if "perLayer" in adj:
            metrics["adjustment"]["perLayer"] = [{k: part[k] for k in fields} for part in adj["perLayer"]]
    return metrics


def _unique_result(db, result):
    for other in db["optimizations"].values():
        for prior in other["rounds"]:
            require(prior["curveHash"] != result["curveHash"] and
                    (prior["gridHash"], prior["matrixHash"]) != (result["gridHash"], result["matrixHash"]),
                    "已有相同的原始曲线或带内矩阵，请核对归属")


def _collect(t, p, result, review):
    import opt_curves
    prior = next((r for r in p["rounds"] if r["version"] == p["best"]), None)
    verdict = opt_curves.compare(prior, result) if prior else None
    if p["mode"] == "mock":
        # No synthetic score enters t.best, t.rounds or the engineering delivery path.
        keep = not prior or verdict["better"] and not verdict["needsBandReview"]
        if keep:
            p["best"] = result["version"]
        result["decision"] = "模拟保留 " + p["best"]
        workflow.close_attempt(t, "simulation", result["decision"])
        t.update(phase=4, trial=[], resumeVersion=p["best"])
    else:
        require(review and review["verified"] is True and review["jobId"] == result["jobId"]
                and review["curveHash"] == result["curveHash"] and review["runId"] == p["runId"]
                and type(review["dip"]) is bool and review["converged"] is True,
                "需本次作业的工程师核验记录")
        body = {k: review[k] for k in ("verified", "dip", "direction", "evidence", "result", "tdrWindow",
                                       "tdrOffset", "tdrRipple", "flatter", "bandEvidence", "bandBetter") if k in review}
        for key in ("tdrWindow", "result", "evidence", "direction"):
            evidence(body, key, "工程师复核依据")
        require(all(k in body for k in ("tdrOffset", "tdrRipple")), "请记录 TDR 偏移与起伏")
        body.update({k: result[k] for k in ("main", "mainFreq", "high", "highFreq", "version")})
        if prior:
            t["trial"].append("工程师已核验 " + result["curveHash"])
        scoring.record(t, body, {"values": t["frozenValues"]})
        result["decision"] = t["rounds"][-1]["decision"]
        p["best"] = t["best"]["version"]
        workflow.close_attempt(t, "recorded", result["decision"])
    p["rounds"].append(result)
    p.update(ticket="", used=t["used"], stage="已核对 " + result["version"], detail=result["decision"])
    p.pop("awaitReview", None)
    best = next(r for r in p["rounds"] if r["version"] == p["best"])
    seen = {r["version"] for r in p["rounds"]}
    index = next((i for i, x in enumerate(p["items"]) if x["baseVersion"] == t["resumeVersion"]
                  and x["version"] not in seen), None)
    if review and review["dip"]:
        _finish(t, p, "插损异常，保留原版并停止")
    elif best["mainOK"] and best["highOK"]:
        _finish(t, p, "两段回损达标，按计划停止")
    elif p["used"] >= p["limit"]:
        _finish(t, p, "试调预算用尽")
    elif index is None:
        _finish(t, p, "无匹配出发版的剩余授权候选")
    else:
        p["index"] = index


@contextmanager
def _exclusive(manager, run_id):
    require(re.fullmatch(r"[0-9a-f]{32}", run_id), "计划编号无效")
    # Ensure concurrent first polls resolve a missing run under a stable parent.
    # On Windows a parent appearing during resolve() can change the path prefix.
    parent = manager.root / "optimizations"
    parent.mkdir(exist_ok=True)
    require(parent.resolve() == parent, "计划目录不可为链接")
    directory = parent / run_id
    require(directory.resolve() == directory, "计划目录不可为链接")
    with record_lock(directory):
        yield


def _score(manager, db, task, plan, result, review, plots):
    job = db["queueJobs"][result["intentId"]]
    _collect(task, plan, result, review)
    round_plots.save(manager.root, task, result, plots, job)
    if plan["mode"] == "real":
        task["rounds"][-1].update(plotKey=result["plotKey"], plotHash=result["plotHash"])
        snapshot = antipad_plots.record(manager.root, task, task["rounds"][-1])
        if snapshot:
            result.update(antipadKey=task["rounds"][-1]["antipadKey"],
                          antipadHash=task["rounds"][-1]["antipadHash"])
    else:
        snapshot = antipad_plots.record(manager.root, task, result, rounds=plan["rounds"])
        if snapshot:
            result.update(antipadKey=result["antipadKey"], antipadHash=result["antipadHash"])
    result_storage.schedule(db, task, plan)


def _advance(manager, ident, run_id, *, review=None):
    with manager.locked() as db:
        p, t = db["optimizations"][ident], db["tasks"][ident]
        require(p["runId"] == run_id, "优化计划已变化")
        if p["state"] not in ("requested", "running"):
            return
        if t["mode"] != "active":
            return
        if not p["ticket"]:
            _prepare(t, p)
            _save(manager.wb, db)
        ticket = p["ticket"]
        item = p["items"][p["index"]]
        row = db.get("queueJobs", {}).get(ticket)
        revision = cases.version(db, ident)
    if not row:
        require(via_queue.settings(manager.root) == p["settings"], "队列配置变化")
        manager.enqueue(ident, revision, ticket, item["version"], item["entry"], mode=p["mode"],
                        authorize_solve=p["mode"] == "real", design=p["design"], setup=p["setup"],
                        optimization=t["intent"]["optimization"])
    if not row or not row["closed"]:
        manager.advance(ticket, dispatch=True)
    with manager.locked() as db:
        t, p, row = db["tasks"][ident], db["optimizations"][ident], db["queueJobs"][ticket]
        require(p["runId"] == run_id and p["ticket"] == ticket, "计划已变化")
        if not row["closed"]:
            stage = item["version"] + " · " + row["state"]
            if p["stage"] != stage or p["detail"] != row["detail"]:
                p.update(stage=stage, detail=row["detail"], used=t["used"])
                _save(manager.wb, db)
            return
        if not row["fetched"]:
            if t["submission"]:
                require(t["submission"]["intentId"] == ticket, "未找到原始提交")
                workflow.close_attempt(t, "aborted", row["detail"])
                t.update(trial=[], observation=None, resumeVersion=(t["best"] or {}).get("version"))
            _finish(t, p, "队列作业已停止且未取回有效结果", "failed")
            _save(manager.wb, db)
            return
        if t["mode"] != "active":
            return
    result = _proof(manager, t, p, row)
    plots = None if p["mode"] == "real" and review is None else round_plots.queued(manager.root, row, p, result)
    with manager.locked() as db:
        t, p = db["tasks"][ident], db["optimizations"][ident]
        require(p["ticket"] == ticket and p["runId"] == run_id and p["state"] == "running"
                and t["mode"] == "active" and t["submission"]["intentId"] == ticket, "任务暂停或记录已变化")
        _unique_result(db, result)
        if p["mode"] == "real" and review is None:
            p.update(state="blocked", stage="等待工程师复核", detail="请复核端口、设置、收敛、插损和 Diff1 TDR，未回传 CSV 时用 --tdr-csv 补交",
                     awaitReview=result)
        else:
            _score(manager, db, t, p, result, review, plots)
        _save(manager.wb, db)


def tick(root, *, client=None, project_root=None):
    manager = via_queue.Manager(root, client=client, project_root=project_root)
    with manager.locked() as db:
        pending = []
        for i, p in db.get("optimizations", {}).items():
            if p["state"] not in ("requested", "running"):
                continue
            paused = db["tasks"][i]["mode"] != "active"
            job = db.get("queueJobs", {}).get(p["ticket"])
            if not paused or job and not job["closed"] and job["state"] != "WAITING":
                pending.append((i, p["runId"], p["ticket"] if paused else None))

    def advance(pair):
        ident, run_id, sync_only = pair
        with _exclusive(manager, run_id):
            try:
                if sync_only:
                    manager.advance(sync_only, dispatch=False)
                else:
                    _advance(manager, ident, run_id)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, ArithmeticError) as exc:
                # Keep the original ticket. Even if the POST returned no data, never create a new intent.
                with manager.locked() as db:
                    p = db["optimizations"][ident]
                    if p["runId"] == run_id and p["state"] in ("requested", "running"):
                        p.update(state="blocked", stage="待核实", detail="请核对配置、工程包、回执和原始结果，禁止重投",
                                 diagnostic=str(exc)[:300] if isinstance(exc, ValueError) else type(exc).__name__)
                        _save(manager.wb, db)
                return ident

    errors = []
    if pending:
        with ThreadPoolExecutor(max_workers=min(len(pending), 4)) as pool:
            errors = [key for key in pool.map(advance, pending) if key]
    result_storage.drain(manager)
    return errors

def retry(root, ident, run_id):
    """重新核对原意图。未知状态由队列层查询，不允许重投。"""
    manager = via_queue.Manager(root)
    with _exclusive(manager, run_id), manager.locked() as db:
        p = db["optimizations"][ident]
        require(p["runId"] == run_id and p["state"] == "blocked" and not p.get("awaitReview")
                and db["tasks"][ident]["mode"] == "active", "仅可恢复已核实的阻塞项")
        p.update(state="running", stage="核对原计划", detail="继续原意图")
        p.pop("diagnostic", None)
        _save(manager.wb, db)


def review_result(root, ident, run_id, review, *, tdr_csv=None):
    manager = via_queue.Manager(root)
    with _exclusive(manager, run_id):
        with manager.locked() as db:
            p, t = db["optimizations"][ident], db["tasks"][ident]
            require(p["runId"] == run_id and p["state"] == "blocked" and p.get("awaitReview")
                    and p["mode"] == "real" and t["mode"] == "active", "本案当前无待复核的真实结果")
            row = db["queueJobs"][p["ticket"]]
        result = _proof(manager, t, p, row)
        plots = round_plots.queued(manager.root, row, p, result, tdr_csv)
        with manager.locked() as db:
            p, t = db["optimizations"][ident], db["tasks"][ident]
            require(p["runId"] == run_id and p.get("awaitReview") == result and t["mode"] == "active",
                    "复核对象变化")
            p.update(state="running")
            _unique_result(db, result)
            _score(manager, db, t, p, result, review, plots)
            _save(manager.wb, db)
    result_storage.drain(manager)


def stop(root, ident, run_id, reason):
    manager = via_queue.Manager(root)
    with _exclusive(manager, run_id), manager.locked() as db:
        p, t = db["optimizations"][ident], db["tasks"][ident]
        require(p["runId"] == run_id and p["state"] not in FINAL and reason.strip(), "请核实计划和停止原因")
        row = db.get("queueJobs", {}).get(p["ticket"])
        require(not row or row["closed"], "尚有作业，请先核对远端并收尾或撤回未发出的意图")
        if t["intent"] or t["submission"]:
            require((t["intent"] or t["submission"])["intentId"] == p["ticket"], "任务归属已变化")
            workflow.close_attempt(t, "aborted", reason)
            t.update(trial=[], observation=None, resumeVersion=(t["best"] or {}).get("version"))
        workflow.log(t, "人工停止计划", reason)
        _finish(t, p, "工程师已停止本案", "failed")
        _save(manager.wb, db)


def details(root, ident):
    manager = via_queue.Manager(root)
    with manager.locked() as db:
        p = db["optimizations"][ident]
        return {**_brief(p, db["tasks"][ident]), "rounds": p["rounds"],
                "resultStorage": result_storage.view(db, ident),
                **{k: p.get(k) for k in ("ticket", "frozenHash", "ports", "items", "diagnostic", "awaitReview")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--project-root", type=Path)
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("status")
    commands.add_parser("watch")
    commands.add_parser("tick")
    for op in ("authorize", "details", "retry", "review", "stop"):
        sub = commands.add_parser(op)
        sub.add_argument("--id", required=True)
        if op == "authorize":
            sub.add_argument("--revision", type=int, required=True)
            sub.add_argument("--plan", type=Path, required=True)
            sub.add_argument("--authorize-solve", action="store_true")
            sub.add_argument("--purge-nonbest-staging", action="store_true",
                             help="本机已回收非最佳轮后，同时确认交付并清理该作业的 JobQueue 服务端暂存")
        elif op != "details":
            sub.add_argument("--run-id", required=True)
            if op == "review":
                sub.add_argument("--evidence", type=Path, required=True)
                sub.add_argument("--tdr-csv", type=Path, help="原作业未带 TDR 时，补交同一解的 Diff1 阶跃阻抗 CSV")
            elif op == "stop":
                sub.add_argument("--reason", required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.op == "authorize":
        authorize(root, args.id, args.revision, json.loads(args.plan.read_bytes()),
                  allow_real=args.authorize_solve, project_root=args.project_root,
                  purge_staging=args.purge_nonbest_staging)
    elif args.op == "review":
        review_result(root, args.id, args.run_id, json.loads(args.evidence.read_bytes()), tdr_csv=args.tdr_csv)
    elif args.op == "retry":
        retry(root, args.id, args.run_id)
    elif args.op == "stop":
        stop(root, args.id, args.run_id, args.reason)
    elif args.op in ("tick", "watch"):
        while True:
            errors = tick(root, project_root=args.project_root)
            if args.op == "tick":
                if errors:
                    sys.exit("请核对 " + ", ".join(errors))
                break
            if errors:
                print("待核对", errors, flush=True)
            time.sleep(2)
    result = details(root, args.id) if args.op == "details" else status(root)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("已停止本机轮询，未取消远端作业。")
    except (ValueError, OSError, TypeError, KeyError, RuntimeError) as exc:
        sys.exit(str(exc) if isinstance(exc, ValueError) else "请核对本机记录、计划和输入文件")
