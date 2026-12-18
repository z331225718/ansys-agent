"""只回收已评分的 JobQueue 工作副本。决策和清理意图先落盘，旧作业不追溯。"""
import stat
import round_plots
from pathlib import PurePosixPath

from evidence import require
from scoring import current_rounds


def view(db, ident=None):
    return {key: dict(row["storage"], folder="jobqueue/" + key)
            for key, row in db.get("queueJobs", {}).items()
            if row.get("storage") and row["id"] in db["tasks"] and (ident is None or row["id"] == ident)}


def _plain(path):
    info = path.lstat()
    require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT), "队列文件或目录是链接")
    return info


def stamp(path):
    info = _plain(path)
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "队列文件不是独立的普通文件")
    return [info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]


def _selection(db, task, plan):
    """模拟和工程评分相互隔离。以回执定位，不能按可重复使用的版号查目录。"""
    mock = plan and plan["mode"] == "mock"
    if mock:
        rounds = plan["rounds"]
        winner = next((r["intentId"] for r in rounds if r["version"] == plan["best"]), None)
    else:
        rounds = current_rounds(task)
        winner = ((task.get("best") or {}).get("submission") or {}).get("intentId")
    scored = {}
    for r in rounds:
        receipt = r if mock else r.get("submission") or {}
        key = receipt.get("intentId")
        job = db.get("queueJobs", {}).get(key)
        if not job or job.get("bestOnly") is not True:
            continue
        run = plan["runId"] if mock else (receipt.get("optimization") or {}).get("runId")
        if (job["closed"] and job["fetched"] and job["state"] == "SUCCEEDED"
                and job["mode"] == ("mock" if mock else "real") and job["id"] == task["id"]
                and job["cycleId"] == task["cycleId"] and job["roundStart"] == task["roundStart"]
                and job["runId"] == run and job["version"] == r["version"] and job["intentId"] == key
                and str(job["jobId"]) == str(receipt.get("jobId"))
                and job["outputHashes"]["_jobqueue_run_summary.json"]
                == receipt.get("reportHash" if mock else "queueReportHash")):
            scored[key] = job
    return winner, scored


def schedule(db, task, plan=None):
    """在评分的同一事务登记，绝不在事务成功前动文件。"""
    winner, scored = _selection(db, task, plan)
    for key, job in scored.items():
        storage = job.setdefault("storage", dict(state="kept", bytes=0))
        if storage["state"] == "kept" and key != winner:
            storage.update(state="pending")


def _files(root, job, *, allow_missing):
    # 从受管目录枚举，不把回执、工程路径或用户输入拼进删除路径。
    from via_queue import _folder
    folder = _folder(root, job["intentId"])
    for path in (folder.parent, folder):
        require(stat.S_ISDIR(_plain(path).st_mode), "队列目录异常")
    require(job["outputStamps"].keys() == job["outputHashes"].keys(), "清单已变化")
    expected = {"input.zip": job["archiveStamp"]}
    expected.update({"result/" + name: data for name, data in job["outputStamps"].items()})
    parents = {parent.as_posix() for key in expected for parent in PurePosixPath(key).parents}
    found, dirs = {}, []

    def visit(directory):
        require(stat.S_ISDIR(_plain(directory).st_mode) and directory.relative_to(folder).as_posix() in parents,
                "结果目录异常")
        dirs.append(directory)
        for child in directory.iterdir():
            if stat.S_ISDIR(_plain(child).st_mode):
                visit(child)
            else:
                found[child.relative_to(folder).as_posix()] = child

    # iterdir 保留权限和 I/O 异常，避免把暂时无法访问误认为已经回收。
    for child in folder.iterdir():
        if child.name == "input.zip":
            found[child.name] = child
        elif child.name == "result":
            visit(child)
    # 指纹在流式校验 SHA-256 时采集。回收只读文件元数据，避免再读一遍多 GB 的场数据。
    require((allow_missing or found.keys() == expected.keys()) and all(
        name in expected and stamp(path) == expected[name] for name, path in found.items()),
        "工程包或结果与取回时的清单不同")
    return [(path, expected[name]) for name, path in found.items()], dirs


def _release(wb, db, key, job):
    task = db["tasks"][job["id"]]
    plan = db.get("optimizations", {}).get(job["id"]) if job["mode"] == "mock" else None
    winner, scored = _selection(db, task, plan)
    require(key != winner and scored.get(key) is job and winner in scored
            and scored[winner]["storage"]["state"] == "kept", "无法确认保留版")
    # 图线独立于待删除的作业目录。旧版本缺图、归属不符或文件损坏时保留现场。
    round_plots.verify(wb.root, job)
    round_plots.verify(wb.root, scored[winner])
    _files(wb.root, scored[winner], allow_missing=False)
    storage = job["storage"]
    files, dirs = _files(wb.root, job, allow_missing=storage.get("started") is True)
    if not storage.get("started"):
        # 首次必须有完整清单。仅在完整核对落盘之后，重启才允许跳过已删除的文件。
        storage["started"] = True
        wb.write(db)
    for path, original in files:
        require(path.resolve() == path and stamp(path) == original, "待回收文件已变化")
        path.unlink()
        storage["bytes"] += original[0]
    for directory in reversed(dirs):
        directory.rmdir()
    storage.update(state="removed")
    storage.pop("started", None)
    storage.pop("detail", None)
    job.pop("outputStamps")
    if job.get("purgeStaging") is True:
        storage["staging"] = "pending"


def sweep(wb, db):
    """调用方持记录锁。只碰已经落盘的待回收项，锁定文件留给下一次轮询。"""
    changed = False
    for key, job in db.get("queueJobs", {}).items():
        storage = job.get("storage", {})
        if storage.get("state") != "pending":
            continue
        before = storage.copy()
        try:
            _release(wb, db, key, job)
        except OSError:
            storage["detail"] = "文件暂不可用，下一次轮询重试"
        except (ValueError, KeyError, TypeError, RuntimeError):
            storage.update(state="protected", detail="保留版、回执或文件已变化，保留现场待核对")
        changed |= storage != before
    if changed:
        wb.write(db)


def drain(manager):
    """回收与求解状态独立。服务端清理需逐案显式授权，网络调用不持记录锁。"""
    with manager.locked() as db:
        sweep(manager.wb, db)
        pending = [key for key, row in db.get("queueJobs", {}).items()
                   if row.get("storage", {}).get("staging") == "pending"]
    for key in pending:
        with manager.locked() as db:
            row = db["queueJobs"][key]
            if row["storage"].get("staging") != "pending":
                continue
            # 即使进程在 POST 后退出，也绝不自动重复确认交付。
            row["storage"]["staging"] = "unconfirmed"
            manager.save(db)
        import queue_staging
        try:
            queue_staging.purge(manager, row)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            continue
        with manager.locked() as db:
            db["queueJobs"][key]["storage"]["staging"] = "acknowledged"
            manager.save(db)
