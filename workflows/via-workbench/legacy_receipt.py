"""仅供本机工程师核实旧 Master 未保留的 AEDT 版本。只读远端，默认仅预览。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile

import capacity
import result_storage
import via_queue
import workflow
from evidence import evidence, require
from serve import record_lock


def _binding(row, remote):
    return dict(id=row["id"], intentId=row["intentId"], version=row["version"], server=row["server"],
                jobId=row["jobId"], createdAt=row["createdAt"], owner=remote["submit_user"],
                worker=remote["assigned_worker_host"], finishedAt=remote["finished_at"],
                solverVersion=row["solverVersion"])


def _version_note(note, version):
    """只检查工程师签收的版本与引文是否一致，不把配置或推测当作运行日志。"""
    if not isinstance(note, str) or not isinstance(version, str) or not re.fullmatch(r"20\d{2}\.[12]", version):
        return False
    pattern = r"(?<![0-9])(?:20(\d{2})(?:\.|\s*r\s*)([12])|v(\d{2})([12]))(?![0-9])"
    versions = {f"20{yy or yy2}.{part or part2}" for yy, part, yy2, part2 in re.findall(pattern, note, re.I)}
    return versions == {version} and bool(re.sub(pattern, "", note, flags=re.I).strip())


def verified_version(job, remote):
    """仅供严格对账复查已签收原单，不能为另一个作业、版本或服务器通用。"""
    proof = job.get("legacyVersionEvidence")
    if not isinstance(proof, dict):
        return False
    try:
        return (job["mode"] == "real" and job["name"] == "via-" + job["intentId"]
                and job["jobId"] == remote["job_id"] and job["createdAt"] == str(remote["created_at"])
                and remote.get("solver_version", "") == "" and remote["status"] == "SUCCEEDED"
                and proof["source"] == "engineer" and proof["checkedAt"]
                and _version_note(proof["evidence"], job["solverVersion"])
                and proof["binding"] == _binding(job, remote))
    except (KeyError, TypeError):
        return False


def _local(db, ident, ticket):
    row = db.get("queueJobs", {}).get(ticket)
    task = db["tasks"].get(ident)
    require(task and row and task["id"] == row["id"] == ident and row["intentId"] == ticket
            and row["name"] == "via-" + ticket and row["mode"] == "real"
            and row["state"] in ("DISPATCHING", "UNKNOWN") and row["jobId"] is None
            and not row["closed"] and not row["fetched"] and not row.get("legacyVersionEvidence"),
            "仅能核实本案已发出但尚未绑定的真实旧作业，请勿重投或重复签收")
    event = task.get("intent") or {}
    require(event.get("intentId") == ticket and event.get("queueManaged") is True
            and event["queueInstance"] == row["server"] and event["queueTarget"] == row["selector"]
            and event["queueMode"] == "real" and event["version"] == row["version"]
            and event["snapshot"] == task["frozen"] and event["frozenHash"] == task["frozenHash"]
            and not task["submission"] and not via_queue.cases.holder(db, ident)
            and task["attempts"][-1]["intentId"] == ticket and task["attempts"][-1]["status"] == "prepared",
            "任务、授权、冻结配置或当前派发意图不一致，请先核实并交还本案")
    if task["phase"] == 4:
        require(event["number"] == task["used"] + 1 <= task["frozenValues"]["最大试调轮数"]
                and event["baseVersion"] == task["resumeVersion"] and event["adjustment"] == task["adjustment"],
                "候选出发版、改动或试调预算不一致")
    if event.get("autoBaseline") or row.get("autoRunId"):
        via_queue._automatic(db, ident, ticket)
    grant = event.get("optimization")
    if grant:
        import optimizer
        plan = db["optimizations"][ident]
        require(plan["ticket"] == ticket and plan["runId"] == grant["runId"]
                and grant["mode"] == "real" and grant["selector"] == row["selector"]
                and grant["projectHash"] == optimizer.digest(row["manifest"])
                and all(grant["settings"][k] == row[k] for k in ("server", "queue", "solverVersion", "timeoutSec")),
                "当前优化计划与原单不一致")
    return row, task


def _remote(client, row, job_id):
    owner = client.username()
    remote = client.get(job_id)
    require(isinstance(owner, str) and owner.strip() and owner == remote.get("submit_user")
            and client.server == row["server"] and remote.get("job_id") == job_id
            and remote.get("submit_mode") == "upload" and remote.get("return_mode") == "outputs_only"
            and remote.get("operator_dir") == "" and remote.get("cancel_requested") is False,
            "请核对远端实例、作业编号、提交账号和交付方式")
    require(remote.get("solver_version", "") == "", "已有版本信息的回执请按正常流程核对，不能人工覆盖")
    # 预览只比较其余字段。两端都显式留空，绝不把申请版本写入原始回执。
    via_queue._check_remote(dict(row, solverVersion=""), {"solver_version": "", **remote})
    times = [remote.get(k) for k in ("created_at", "started_at", "finished_at")]
    require(all(type(x) in (int, float) and 0 < x < float("inf") for x in times)
            and times == sorted(times) and isinstance(remote.get("assigned_worker_host"), str)
            and remote["assigned_worker_host"].strip(), "原单创建、开跑、完成时间或计算节点异常")
    items = remote.get("returned_files")
    require(remote["status"] == "SUCCEEDED" and type(remote.get("exit_code")) is int and remote["exit_code"] == 0
            and remote.get("return_status") == "READY_FOR_DOWNLOAD" and isinstance(items, list)
            and all(isinstance(f, dict) and isinstance(f.get("path"), str)
                    and type(f.get("size")) is int and f["size"] >= 0 for f in items)
            and len({f["path"] for f in items}) == len(items)
            and any(f["path"] == "_jobqueue_run_summary.json" and f["size"] for f in items)
            and any(f["size"] and not f["path"].startswith("_jobqueue_") for f in items),
            "只能核实已成功、有退出码 0、运行摘要和待下载结果的旧作业")
    return remote


def reconcile(manager, ident, ticket, job_id, *, confirm=False, created_at=None, solver_version=None, note=None):
    require(type(job_id) is int and job_id > 0, "请明确指定远端原作业号")
    folder = via_queue._folder(manager.root, ticket)
    require(folder.is_dir(), "找不到原队列工作目录")
    with record_lock(folder):
        with manager.locked() as db:
            row, task = _local(db, ident, ticket)
            revision = via_queue.cases.version(db, ident)
        client, config = manager._connect(row)
        remote = _remote(client, row, job_id)
        created = str(remote["created_at"])
        # 只在未保存的快照中试绑，沿用现有的跨任务作业号索引、审模周期和预算检查。
        binding = dict(instance=row["server"], job_id=job_id, intent_id=ticket,
                       version=row["version"], created_at=created)
        require(workflow.queue_bind(db, task, **binding), "该作业号已有登记")
        info = dict(id=ident, intentId=ticket, jobId=job_id, createdAt=created,
                    worker=remote["assigned_worker_host"], expectedVersion=row["solverVersion"],
                    server=row["server"], submittedBy=remote["submit_user"], version=row["version"],
                    number=task["submission"]["number"], finishedAt=remote["finished_at"])
        if not confirm:
            require(created_at is None and solver_version is None and note is None, "仅确认时提供人工核实参数")
            return dict(info, preview=True, detail="仅预览，未下载或登记。请查原作业的 AEDT 日志，申请版本不能代替实测。")
        require(confirm is True and created_at == created and solver_version == row["solverVersion"]
                and re.fullmatch(r"20\d{2}\.[12]", solver_version), "原单创建时间或人工核实的版本与本机要求不符")
        reason = evidence({"note": note}, "note", "原单实际 AEDT 版本的核实依据")
        require(_version_note(reason, solver_version), "请提供原单运行日志的出处和与签收版本一致的实测版号")
        archive = folder / "input.zip"
        stamp = result_storage.stamp(archive)
        require(archive.resolve() == archive and workflow.sha(archive) == row["archiveHash"], "原始输入包已变化")
        proof_row = dict(row, jobId=job_id, createdAt=created)
        proof = dict(source="engineer", binding=_binding(proof_row, remote), evidence=reason,
                     checkedAt=workflow.now(), originalField="empty" if "solver_version" in remote else "missing")
        proof_row["legacyVersionEvidence"] = proof
        via_queue._check_remote(proof_row, remote)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            stage = Path(tmp)
            report, hashes, stamps = via_queue._fetch_verified(client, proof_row, remote, stage)
            result = stage / "result"
            summary = json.loads((result / "_jobqueue_run_summary.json").read_bytes())
            require(summary.get("compute_host") == remote["assigned_worker_host"], "摘要的实际计算节点与原单不符")
            for key in ("detected_solver_version", "solver_version"):
                if summary.get(key):
                    require(_version_note("AEDT " + str(summary[key]), solver_version), "运行摘要的版本与人工签收不一致")
            require(_remote(client, row, job_id) == remote, "下载期间原单已变化，请重新核实")
            with manager.locked() as current:
                target, task = _local(current, ident, ticket)
                require(target == row and via_queue.cases.version(current, ident) == revision
                        and via_queue.settings(manager.root) == config, "下载期间任务或队列配置已变化，请重新核实")
                require(workflow.queue_bind(current, task, **binding), "该作业号已有登记")
                target.setdefault("archiveStamp", stamp)
                target.update(jobId=job_id, createdAt=created, legacyVersionEvidence=proof,
                              state="SUCCEEDED", fetched=True, closed=True, updated=workflow.now(),
                              outputHashes=hashes, outputStamps=stamps, outputSizes={k: v[0] for k, v in stamps.items()},
                              detail="工程师已核实旧单版本，原单结果已取回，仍须核对收敛和曲线")
                for event in (task["submission"], task["attempts"][-1]):
                    event.update(queueTerminal="SUCCEEDED", queueReportHash=report,
                                 legacyVersionCheckedAt=proof["checkedAt"])
                workflow.log(task, "JobQueue 旧单人工核实",
                             f"作业 {job_id} · {row['version']} · AEDT {solver_version} · {target['detail']}")
                destination = folder / "result"
                require(not os.path.lexists(destination), "结果目录已存在，保留现场，请核对原单")
                # 工作台写入失败时回滚名额释放，并撤回本次尚未登记的暂存目录。
                with capacity._transaction(manager.root, write=True) as ledger:
                    deleted = ledger.execute("DELETE FROM jobs WHERE key=? AND id=? AND kind='solve' AND active=1",
                                             ("solve-" + ticket, ident))
                    require(deleted.rowcount == 1, "原单求解名额不存在或归属不一致")
                    result.rename(destination)
                    try:
                        result_storage._files(manager.root, target, allow_missing=False)
                        manager.save(current, task_changed=True)
                    except Exception:
                        destination.rename(result)
                        raise
        return dict(info, preview=False, state="SUCCEEDED", fetched=True, detail=target["detail"])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--root", required=True, type=Path)
    p.add_argument("--id", required=True, help="本地任务编号")
    p.add_argument("--intent", required=True, help="尚未绑定的派发意图编号")
    p.add_argument("--job-id", type=int, required=True, help="远端原作业编号")
    p.add_argument("--confirm", action="store_true", help="工程师确认已核实原单实际版本，取回并登记")
    p.add_argument("--created-at", help="预览原样显示的 createdAt")
    p.add_argument("--solver-version", help="原作业实际 AEDT 版本，如 2026.1")
    p.add_argument("--evidence", help="记录原作业日志来源和实际版本号，如 AEDT 批处理日志显示 2026.1。勿包含凭据")
    args = p.parse_args(argv)
    manager = via_queue.Manager(args.root)
    print(json.dumps(reconcile(manager, args.id, args.intent, args.job_id, confirm=args.confirm,
                               created_at=args.created_at, solver_version=args.solver_version,
                               note=args.evidence), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError, RuntimeError, TypeError) as exc:
        sys.exit(str(exc) if isinstance(exc, ValueError) else "旧单核实失败，请检查原始记录，禁止重投")
