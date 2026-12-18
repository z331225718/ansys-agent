"""按已授权的工作台意图派发 JobQueue。只有本机 CLI 可以授权，DSH 接口只读。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from zipfile import ZipFile, ZIP_DEFLATED

import capacity
import result_storage
import case_control as cases
import configs
from evidence import require
from jq_client import Client
from queue_config import CONFIG, dispatch_token, settings
from serve import record_lock
import workflow


TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
REMOTE = TERMINAL | {"QUEUED", "DISPATCHED", "RUNNING", "STAGE_OUT", "RECONCILING"}
PUBLIC = ("id", "intentId", "version", "mode", "state", "jobId", "detail", "fetched", "updated", "closed")


def dashboard(root, db):
    """无网络、无令牌、无工程路径，不把输入清单或其他会话凭据返回给模型。"""
    errors = []
    try:
        view = capacity.snapshot(root)
    except (OSError, ValueError, RuntimeError):
        view = dict(entries=[], limits={}, used={})
        errors.append("无法核对资源配置或账本，暂停新派发")
    view["configured"] = False
    if (root / CONFIG).is_file():
        try:
            settings(root)
            view["configured"] = True
        except ValueError:
            errors.append("JobQueue 配置不可用")
    jobs = list(db.get("queueJobs", {}).values())
    live = [j for j in jobs if not j.get("closed")]
    closed = [j for j in jobs if j.get("closed")]
    view["jobs"] = [{k: row.get(k) for k in PUBLIC} for row in [*live, *reversed(closed[-20:])]]
    if errors:
        view["error"] = "。".join(errors)
    return view


def _folder(root, ticket):
    require(isinstance(ticket, str) and re.fullmatch("[0-9a-f]{32}", ticket), "派发意图 ID 无效")
    folder = root / "jobqueue" / ticket
    require(folder.resolve() == folder, "队列目录不可为链接")
    return folder


def _pack(entry, target):
    """只打包所选工程与同名 AEDB，不递归工程的上级目录。"""
    edb = entry.with_suffix(".aedb")
    require(entry.is_absolute() and entry.suffix.lower() == ".aedt" and entry.resolve() == entry
            and entry.is_file() and entry.stat().st_size > 0 and edb.resolve() == edb
            and (edb / "edb.def").is_file(), "请指定已保存的 .aedt 和同名 .aedb/edb.def")
    require(not Path(str(entry) + ".lock").exists(), "请先关闭正在编辑的 AEDT 工程")
    manifest = {}
    with ZipFile(target, "w", ZIP_DEFLATED, allowZip64=True) as archive:
        for path in [entry, *sorted(edb.rglob("*"))]:
            require(path.resolve() == path, "工程包不可包含链接")
            if path.is_dir():
                continue
            name = path.relative_to(entry.parent).as_posix()
            require(path.is_file() and not name.lower().endswith((".lck", ".lock", ".aedt.q"))
                    and not path.name.lower().startswith("_jobqueue_") and path.name.lower() != "_aedt_batch.log"
                    and path.name == path.name.strip() and path.stat().st_nlink == 1,
                    "工程包含队列保留名称、锁、硬链接或非普通文件")
            digest = hashlib.sha256()
            size = 0
            with path.open("rb") as src, archive.open(name, "w", force_zip64=True) as dst:
                before = os.fstat(src.fileno())
                for chunk in iter(lambda: src.read(1024 * 1024), b""):
                    size += len(chunk)
                    digest.update(chunk)
                    dst.write(chunk)
                require(size == before.st_size and before.st_mtime_ns == os.fstat(src.fileno()).st_mtime_ns,
                        "打包时工程发生变化")
            manifest[name] = dict(sha256=digest.hexdigest(), size=size)
    require(manifest.get(edb.name + "/edb.def", {}).get("size"), "缺少非空 edb.def")
    return manifest


def _check_intent(db, ident, revision, ticket, version):
    task = db["tasks"].get(ident)
    require(task and type(revision) is int and cases.version(db, ident) == revision,
            "请先核对该任务最新版本")
    intent = task.get("intent") or {}
    require(task["mode"] == "active" and task["phase"] in (3, 4) and task["signed"]
            and not cases.holder(db, ident) and not task["submission"], "请先完成签收、确认配置并交还目标")
    require(intent.get("intentId") == ticket and intent.get("version") == version and not intent.get("queueManaged")
            and ticket not in db.get("queueJobs", {}) and intent["cycleId"] == task["cycleId"]
            and intent["snapshot"] == task["frozen"] and task["frozen"]
            and intent["frozenHash"] == task["frozenHash"] and task["frozenHash"],
            "请核对已登记的派发意图、冻结配置与工程版号")
    if task["phase"] == 3:
        require(version == task["signed"] and intent["number"] == 0, "基线必须使用原签收版")
    else:
        require(len(task["trial"]) == 3 and task["adjustment"] and intent["number"] == task["used"] + 1
                and task["used"] < task["frozenValues"]["最大试调轮数"], "请核对候选回读及剩余预算")
    return task


def _check_remote(job, remote):
    require(isinstance(remote, dict) and type(remote.get("job_id")) is int and remote["job_id"] > 0
            and type(remote.get("created_at")) in (int, float) and math.isfinite(remote["created_at"])
            and remote["created_at"] > 0 and remote.get("status") in REMOTE, "队列回执字段不完整")
    demand = job["demand"]
    fields = dict(job_name=job["name"], entry_file=job["entry"], solver="ansys", solver_mode=job["mode"],
                  req_cores=demand["cores"], req_ram_gb=demand["memoryGB"], queue=job["queue"],
                  solver_version=job["solverVersion"], input_manifest=job["manifest"],
                  extra_args=job["selector"], timeout_sec=job["timeoutSec"])
    require(all(remote.get(k) == v for k, v in fields.items()), "队列回执与工程清单或调度参数不匹配")
    if job.get("jobId") is not None:
        require(remote["job_id"] == job["jobId"] and str(remote["created_at"]) == job["createdAt"],
                "已登记作业的编号或创建时间变化")


def _outputs(folder, stamps=None):
    files = {}
    require(folder.resolve() == folder and folder.is_dir(), "结果目录无效")
    for path in folder.rglob("*"):
        require(path.resolve() == path, "结果目录含链接")
        if not path.is_dir():
            require(path.is_file() and path.stat().st_nlink == 1, "结果需要独立文件")
            name = path.relative_to(folder).as_posix()
            before = result_storage.stamp(path)
            files[name] = (before[0], workflow.sha(path))
            require(before == result_storage.stamp(path), "校验期间结果文件已变化")
            if stamps is not None:
                stamps[name] = before
    return files


def _fetch_verified(client, row, remote, folder):
    returned = remote.get("returned_files")
    require(type(remote.get("exit_code")) is int and remote["exit_code"] == 0
            and isinstance(returned, list) and returned, "缺少成功退出依据或结果清单")
    expected = {f["path"]: f["size"] for f in returned if isinstance(f, dict) and type(f.get("size")) is int}
    require(len(expected) == len(returned) and "_jobqueue_run_summary.json" in expected, "结果清单无效")
    result = folder / "result"
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        fresh = Path(temp) / "verified"
        # fetch always checks the archive and the summary, including on crash recovery.
        client.fetch(row["jobId"], fresh, mode=row["mode"])
        stamps = {}
        actual = _outputs(fresh, stamps)
        require({k: val[0] for k, val in actual.items()} == expected, "结果文件与远端清单不匹配")
        if os.path.lexists(result):
            require(_outputs(result, stamps) == actual, "原结果目录与新回读不一致，保留现场待核对")
        else:
            fresh.rename(result)
        return actual["_jobqueue_run_summary.json"][1], {path: digest for path, (_, digest) in actual.items()}, stamps


class Manager:
    def __init__(self, root, *, client=None, project_root=None):
        self.root = Path(root).resolve()
        require((self.root / "workbench.json").is_file(), "工作台记录不存在")
        self.wb = workflow.Workbench(self.root, project_root=project_root)
        self.client = client

    @contextmanager
    def locked(self):
        with record_lock(self.root):
            yield self.wb.read()

    def save(self, db, *, task_changed=False):
        if task_changed:
            db["revision"] += 1
        self.wb.write(db)

    def status(self):
        with self.locked() as db:
            view = dashboard(self.root, db)
            # Local CLI operators need the revision after the agent released its claim.
            view["prepared"] = [
                dict(id=ident, revision=cases.version(db, ident), intentId=intent["intentId"],
                     version=intent["version"], active=t["mode"] == "active", owned=bool(cases.holder(db, ident)))
                for ident, t in db["tasks"].items()
                if (intent := t.get("intent")) and not intent.get("queueManaged")
            ]
            return view

    def enqueue(self, ident, revision, ticket, version, entry, *, mode, authorize_solve=False, design="", setup="",
                optimization=None):
        """只准备输入和授权记录。未运行调度器前不访问队列。"""
        config = settings(self.root)
        require(mode == "mock" or (mode == "real" and config["allowReal"] and authorize_solve is True),
                "真实求解需本机启用 allowReal 并逐项明确授权")
        demand = capacity.demand(self.root, "solve")
        folder = _folder(self.root, ticket)
        with self.locked() as db:
            task = _check_intent(db, ident, revision, ticket, version)
        selector = ""
        if mode == "real":
            known_setup = task.get("modelInputs", {}).get("setup", {}).get("setupName")
            require(all(re.fullmatch(r"[\w][\w.-]*", s) for s in (design, setup))
                    and (not task.get("design") or task["design"] == design)
                    and (not known_setup or known_setup == setup), "请明确核实本案唯一的设计名和 Setup")
            selector = f"{design}:Nominal:{setup}"
        project, trusted_model = self.wb.locations(task)
        model = Path(task["model"])
        entry = Path(entry)
        require(model.is_absolute() and model.resolve() == model, "签收版需要可核实的本机绝对路径")
        workflow.check_source(task, model)
        if task["phase"] == 3:
            require(entry == model, "基线工程路径与签收版不同")
        else:
            require(re.fullmatch(r"[\w.-]{1,80}", version) and version not in (".", "..") and entry != model
                    and entry.parent == project / "candidates" / version, "请使用本案 candidates/版号 内的独立候选副本")
        cfg = configs.inspect_config(project, trusted_model)
        require(cfg["ready"] and cfg["snapshot"] == task["frozen"] and cfg["hash"] == task["frozenHash"],
                "配置已变化，请重新确认")
        folder.mkdir(parents=True, exist_ok=True)
        with record_lock(folder), tempfile.TemporaryDirectory(dir=folder) as tmp:
            archive = Path(tmp) / "input.zip"
            manifest = _pack(entry, archive)
            grant = (task["intent"] or {}).get("optimization")
            require(grant == optimization, "请由原优化计划封包")
            if grant:
                import optimizer
                require(grant["projectHash"] == optimizer.digest(manifest) and grant["settings"] == config
                        and grant["mode"] == mode and grant["selector"] == selector,
                        "授权的工程、队列或指定设计已变化")
            if task["phase"] == 3:
                for name, value in (task.get("sha256") or {}).items():
                    require(manifest.get(name, {}).get("sha256") == value, "打包结果与签收摘要不同")
            digest = workflow.sha(archive)
            with self.locked() as db:
                t = _check_intent(db, ident, revision, ticket, version)
                require(settings(self.root) == config and capacity.demand(self.root, "solve") == demand,
                        "封包期间队列配置或配额已变更，请重新核对")
                archive.replace(folder / "input.zip")
                for item in (t["intent"], t["attempts"][-1]):
                    item.update(queueManaged=True, queueMode=mode, queueTarget=selector, queueInstance=config["server"])
                workflow.log(t, "JobQueue 已授权排队", f"{version} · {mode}")
                job = dict(id=ident, intentId=ticket, version=version, mode=mode, state="WAITING",
                           name="via-" + ticket, server=config["server"], queue=config["queue"],
                           timeoutSec=config["timeoutSec"], selector=selector,
                           solverVersion=config["solverVersion"] if mode == "real" else "", demand=demand,
                           entry=entry.name, manifest=manifest, archiveHash=digest, jobId=None, fetched=False,
                           detail="已登记，等待调度器及可用资源", updated=workflow.now(), closed=False)
                if (grant and grant.get("bestOnly")) or (not grant and mode == "real"):
                    job.update(bestOnly=True, runId=(grant or {}).get("runId"), cycleId=t["cycleId"],
                               roundStart=t["roundStart"], archiveStamp=result_storage.stamp(folder / "input.zip"),
                               purgeStaging=(grant or {}).get("purgeStaging") is True)
                db.setdefault("queueJobs", {})[ticket] = job
                self.save(db, task_changed=True)
        return ticket

    def _connect(self, job):
        config = settings(self.root)
        require(config["server"] == job["server"], "队列实例已变化，请恢复原服务地址后核对")
        client = self.client or Client(config["server"], dispatch_token(self.root, config["server"]))
        require(client.server == job["server"], "队列客户端地址不匹配")
        return client, config

    def _reserve(self, ticket, job, config, archive):
        # A durable marker precedes the only network POST. Even a host crash in
        # this short window must go through reconciliation instead of retrying.
        require(archive.resolve() == archive and workflow.sha(archive) == job["archiveHash"], "输入包变化，停止派发")
        require(job["mode"] == "mock" or config["allowReal"], "本机未开启真实求解")
        with self.locked() as db:
            previous = db["tasks"][job["id"]]
            revision = cases.version(db, job["id"])
        project, trusted_model = self.wb.locations(previous)
        model = Path(previous["model"])
        workflow.check_source(previous, model)
        cfg = configs.inspect_config(project, trusted_model)
        require(cfg["ready"] and cfg["snapshot"] == previous["frozen"] and cfg["hash"] == previous["frozenHash"],
                "等待期间配置变化，暂停派发")
        with self.locked() as db:
            task = db["tasks"][job["id"]]
            require(settings(self.root) == config, "核对期间队列配置变化")
            grant = (task.get("intent") or {}).get("optimization")
            if grant:
                plan = db.get("optimizations", {}).get(task["id"], {})
                require(plan.get("runId") == grant["runId"] and plan.get("state") == "running"
                        and plan.get("ticket") == ticket and grant["settings"] == config, "优化派发已暂停或授权变化")
            require(revision == cases.version(db, job["id"]), "派发前任务版本已变化")
            intent = task.get("intent") or {}
            require(intent.get("intentId") == ticket and intent.get("queueManaged") and
                    intent.get("queueMode") == job["mode"] and intent.get("version") == job["version"] and
                    intent.get("queueTarget") == job["selector"] and intent.get("queueInstance") == job["server"] and
                    intent.get("frozenHash") == task["frozenHash"] and not task.get("submission"), "当前派发意图不匹配")
            require(task["mode"] == "active" and not cases.holder(db, task["id"]),
                    "任务暂停、已被接手或已认领，暂不派发")
            require(capacity.demand(self.root, "solve") == job["demand"], "求解资源配置已变化，需重新授权")
            row = db["queueJobs"][ticket]
            row.update(state="DISPATCHING", detail="发送中，禁止重投", updated=workflow.now())
            self.save(db)

    def _dispatch(self, ticket, job, client, config, folder):
        key = "solve-" + ticket
        if not capacity.acquire(self.root, key, job["id"], "solve"):
            return
        archive = folder / "input.zip"
        try:
            self._reserve(ticket, job, config, archive)
        except Exception:
            # No POST was attempted. Don't hold a slot for an invalid local input.
            capacity.release(self.root, key)
            raise
        remote = client.submit(archive, name=job["name"], entry=job["entry"], mode=job["mode"],
                               cores=job["demand"]["cores"], memory_gb=job["demand"]["memoryGB"],
                               solver_version=job["solverVersion"], queue=job["queue"],
                               selector=job["selector"], timeout_sec=job["timeoutSec"])
        self._accept(ticket, remote, client, folder)

    def _accept(self, ticket, remote, client, folder):
        with self.locked() as db:
            row = db["queueJobs"][ticket]
            _check_remote(row, remote)
            t = db["tasks"][row["id"]]
            changed = workflow.queue_bind(db, t, instance=row["server"], job_id=remote["job_id"],
                                          intent_id=ticket, version=row["version"], created_at=str(remote["created_at"]))
            state = remote["status"]
            row.update(jobId=remote["job_id"], state=state, createdAt=str(remote["created_at"]),
                       updated=workflow.now(), detail="远端失联，保留配额" if state == "RECONCILING" else "已核对队列回执")
            self.save(db, task_changed=changed)

        if state not in TERMINAL:
            return
        # Persist the terminal state before releasing. A restart repeats only
        # this idempotent release and the read-only reconciliation.
        capacity.release(self.root, "solve-" + ticket)
        if state == "SUCCEEDED":
            report_hash, output_hashes, stamps = _fetch_verified(client, row, remote, folder)
        with self.locked() as db:
            row = db["queueJobs"][ticket]
            task = db["tasks"][row["id"]]
            bound = task.get("submission") or {}
            require(bound.get("intentId") == ticket and bound.get("jobId") == str(row["jobId"]),
                    "任务当前提交与远端编号不一致")
            fetched = state == "SUCCEEDED"
            if fetched:
                row["outputHashes"] = output_hashes
                if row.get("bestOnly"):
                    row.update(outputStamps=stamps, outputSizes={k: s[0] for k, s in stamps.items()})
            for event in (bound, task["attempts"][-1]):
                event.update(queueTerminal=state)
                if fetched:
                    event.update(queueReportHash=report_hash)
            detail = ("模拟结果已取回，不可用于评分" if row["mode"] == "mock" else "结果已核验，等待人工取数") if fetched else "远端结束，请人工收尾"
            row.update(fetched=fetched, closed=True, detail=detail, updated=workflow.now())
            workflow.log(task, "JobQueue " + state, detail)
            self.save(db, task_changed=True)

    def advance(self, ticket, *, dispatch=False, job_id=None):
        folder = _folder(self.root, ticket)
        require(folder.is_dir(), "找不到队列工作目录")
        # Separate per-intent lock. A slow upload must never stall other cases.
        with record_lock(folder):
            with self.locked() as db:
                job = db["queueJobs"][ticket]
            if job["closed"] or (job["state"] == "WAITING" and not dispatch):
                return
            try:
                client, config = self._connect(job)
                if job["state"] == "WAITING":
                    self._dispatch(ticket, job, client, config, folder)
                    return
                if job["jobId"] is not None or job_id is not None:
                    remote = client.get(job["jobId"] or job_id)
                else:
                    matches = client.find(job["name"])
                    require(len(matches) == 1, "未找到唯一回执，须核对远端，禁止重发")
                    remote = matches[0]
                self._accept(ticket, remote, client, folder)
            except (ValueError, OSError, RuntimeError, KeyError, TypeError):
                # Do not put raw exceptions, paths, server responses or credentials on the dashboard.
                with self.locked() as db:
                    row = db["queueJobs"][ticket]
                    if row["state"] in ("DISPATCHING", "UNKNOWN"):
                        row.update(state="UNKNOWN", detail="未能确认唯一回执，保留占位，只允许对账")
                    elif row["state"] == "WAITING":
                        row["detail"] = "未发送，请核对授权、任务归属、输入包、令牌和资源配置"
                    else:
                        row["detail"] = "待核对队列或结果包，禁止重复派发"
                    row["updated"] = workflow.now()
                    self.save(db)
                raise

    def tick(self, *, dispatch=False):
        with self.locked() as db:
            result_storage.sweep(self.wb, db)
            tickets = [k for k, row in db.get("queueJobs", {}).items() if not row["closed"]]
        def attempt(ticket):
            try:
                self.advance(ticket, dispatch=dispatch)
            except (ValueError, OSError, RuntimeError, KeyError, TypeError):
                return ticket
        with ThreadPoolExecutor(max_workers=4) as pool:
            return [x for x in pool.map(attempt, tickets) if x]

    def abandon(self, ticket, *, job_id, reason):
        """远端成功但结果无法核验。核实终态后放弃取数，绝不退回已用预算。"""
        folder = _folder(self.root, ticket)
        require(folder.is_dir() and reason.strip(), "请提供本次人工核查依据")
        with record_lock(folder):
            with self.locked() as db:
                row = db["queueJobs"][ticket]
            require(not row["closed"] and row["state"] == "SUCCEEDED" and row["jobId"] == job_id,
                    "只允许处置已登记成功但未能验收结果的作业")
            client, _ = self._connect(row)
            remote = client.get(job_id)
            _check_remote(row, remote)
            require(remote["status"] == "SUCCEEDED", "未能核实原作业终态")
            capacity.release(self.root, "solve-" + ticket)
            with self.locked() as db:
                row = db["queueJobs"][ticket]
                task = db["tasks"][row["id"]]
                bound = task.get("submission") or {}
                require(bound.get("intentId") == ticket and bound.get("jobId") == str(job_id)
                        and not cases.holder(db, row["id"]), "请先核对任务归属和回执")
                workflow.close_attempt(task, "aborted", reason)
                if task["phase"] == 4:
                    task.update(trial=[], observation=None, resumeVersion=(task["best"] or {}).get("version"))
                workflow.log(task, "JobQueue 人工放弃结果", reason)
                row.update(closed=True, detail="结果未核验，人工放弃取数", updated=workflow.now())
                self.save(db, task_changed=True)

    def withdraw(self, ticket, *, confirmed_unsent=False):
        """撤销未提交意图。未知状态需工程师另行核实，不能通过工作台事件绕过。"""
        folder = _folder(self.root, ticket)
        require(folder.is_dir(), "找不到队列工作目录")
        with record_lock(folder), self.locked() as db:
            row = db["queueJobs"][ticket]
            require(row["jobId"] is None and (row["state"] == "WAITING" or
                    (row["state"] in ("DISPATCHING", "UNKNOWN") and confirmed_unsent is True)),
                    "只能撤回尚未发出的请求，未知状态必须先人工核实远端")
            task = db["tasks"][row["id"]]
            require((task["intent"] or {}).get("intentId") == ticket and not cases.holder(db, row["id"]),
                    "当前任务已变化或仍被认领")
            capacity.release(self.root, "solve-" + ticket)
            row.update(state="WITHDRAWN", closed=True, detail="人工确认未提交并撤回", updated=workflow.now())
            workflow.close_attempt(task, "cancelled", row["detail"])
            if task["phase"] == 4:
                task.update(trial=[], observation=None, resumeVersion=(task["best"] or {}).get("version"))
            workflow.log(task, "JobQueue 撤回", row["detail"])
            self.save(db, task_changed=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="与工作台相同的记录目录")
    parser.add_argument("--project-root", type=Path, help="使用工程同目录配置时，与工作台一致的可信目录")
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("status", help="只读本机状态")
    add = commands.add_parser("enqueue", help="将已准备的本案工程封包排队，暂不发出")
    add.add_argument("--id", required=True)
    add.add_argument("--revision", required=True, type=int)
    add.add_argument("--intent", required=True)
    add.add_argument("--version", required=True)
    add.add_argument("--entry", required=True, type=Path, help="完整 .aedt 绝对路径")
    add.add_argument("--mode", required=True, choices=("mock", "real"))
    add.add_argument("--authorize-solve", action="store_true", help="本次明确授权真实求解")
    add.add_argument("--design", default="", help="真实作业明确授权的设计")
    add.add_argument("--setup", default="", help="真实作业明确授权的 Setup")
    run = commands.add_parser("run", help="发送本机已授权作业，并对账")
    run.add_argument("--watch", action="store_true", help="每 3 秒继续派发和对账，直至收尾或按 Ctrl+C")
    sync = commands.add_parser("sync", help="只查已有远端作业，不提交")
    sync.add_argument("--intent")
    sync.add_argument("--job-id", type=int, help="找回超出最近 500 条查询范围的作业")
    remove = commands.add_parser("withdraw", help="人工撤回未发送的意图")
    remove.add_argument("--intent", required=True)
    remove.add_argument("--confirmed-unsent", action="store_true")
    abandon = commands.add_parser("abandon", help="远端成功但结果无法取回，人工放弃取数，不退回预算")
    abandon.add_argument("--intent", required=True)
    abandon.add_argument("--job-id", required=True, type=int)
    abandon.add_argument("--reason", required=True)
    a = parser.parse_args()
    m = Manager(a.root, project_root=a.project_root)
    code = 0
    if a.op == "enqueue":
        m.enqueue(a.id, a.revision, a.intent, a.version, a.entry, mode=a.mode, authorize_solve=a.authorize_solve,
                  design=a.design, setup=a.setup)
    elif a.op == "abandon":
        m.abandon(a.intent, job_id=a.job_id, reason=a.reason)
    elif a.op == "withdraw":
        m.withdraw(a.intent, confirmed_unsent=a.confirmed_unsent)
    elif a.op == "sync":
        if a.intent:
            m.advance(a.intent, job_id=a.job_id)
        else:
            require(a.job_id is None, "指定作业号时需要 --intent")
            code = int(bool(m.tick()))
    elif a.op == "run":
        while True:
            code = int(bool(m.tick(dispatch=True)))
            with m.locked() as db:
                if not a.watch or all(j["closed"] for j in db.get("queueJobs", {}).values()):
                    break
            print(json.dumps(m.status(), ensure_ascii=False), flush=True)
            time.sleep(3)
    print(json.dumps(m.status(), ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("已停止本机轮询。请核对在途作业，未向远端发送取消请求。")
    except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
        sys.exit(str(exc) if isinstance(exc, ValueError) else "队列记录或工程不可用，请核对任务和原始回执")
