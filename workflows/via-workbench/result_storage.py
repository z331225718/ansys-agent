"""只回收已评分的工作副本。决策和清理意图先落盘，旧作业不追溯。"""
import json
import re
import stat
import round_plots
from pathlib import Path, PurePosixPath

from evidence import require
from scoring import current_rounds


def view(db, ident=None):
    result = {}
    for table, folder in (("queueJobs", "jobqueue/{}"), ("localStorage", "measurements/{}/solve")):
        for key, row in db.get(table, {}).items():
            if row.get("storage") and row["id"] in db["tasks"] and (ident is None or row["id"] == ident):
                result[key] = dict(row["storage"], folder=folder.format(key))
    return result


def _plain(path):
    info = path.lstat()
    require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT), "队列文件或目录是链接")
    return info


def stamp(path):
    info = _plain(path)
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "队列文件不是独立的普通文件")
    return [info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]


def local_manifest(folder):
    """只枚举专用求解副本的结果树，包含空目录，拒绝链接及非普通文件。"""
    require(folder.is_absolute() and folder.suffix.lower() == ".aedtresults" and folder.resolve() == folder,
            "本机求解结果目录无效")
    files, dirs = {}, []

    def visit(directory):
        require(stat.S_ISDIR(_plain(directory).st_mode), "本机求解结果目录异常")
        dirs.append(directory.relative_to(folder).as_posix())
        for child in sorted(directory.iterdir()):
            if stat.S_ISDIR(_plain(child).st_mode):
                visit(child)
            else:
                files[child.relative_to(folder).as_posix()] = stamp(child)

    visit(folder)
    return files, dirs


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


def _local_selection(db, task):
    """只认当前审模周期已评分、带本机回执摘要的自动轮次。"""
    scored = {}
    for row in current_rounds(task):
        sub = row.get("submission") or {}
        key = sub.get("intentId")
        if (row.get("execution") == "local" and row.get("verified") is True and row.get("autoRunId")
                and sub.get("autoBaseline") is True and not sub.get("queueManaged")
                and re.fullmatch("[a-f0-9]{32}", key or "") and key not in db.get("queueJobs", {})
                and re.fullmatch("[a-f0-9]{64}", sub.get("localReceiptHash") or "")
                and row.get("plotKey") == key and row.get("plotHash") and row.get("solveEntry")
                and sub.get("roundStart") == task["roundStart"] and sub.get("cycleId") == task["cycleId"]
                and all(sub.get(k) == row.get(k) for k in ("version", "number", "autoRunId", "entry", "entryHash"))):
            require(key not in scored, "本机作业编号重复")
            scored[key] = row
    best = task.get("best") or {}
    winner = (best.get("submission") or {}).get("intentId")
    if winner not in scored or any(best.get(k) != scored[winner].get(k) for k in
                                   ("version", "solveEntry", "autoRunId", "plotHash")):
        winner = None
    return winner, scored


def schedule(db, task, plan=None, *, wb=None):
    """Real V1 rounds are scheduled only from a committed snapshot."""
    mock = plan and plan["mode"] == "mock"
    if not mock and "memoryV1" in task and not wb:
        return

    def queue(storage, key, winner):
        if storage["state"] != "kept" or key == winner:
            return
        if not mock and wb:
            import memory_v1
            try:
                if not winner or not memory_v1.releasable(wb, task, key):
                    return
            except (ValueError, KeyError, TypeError, OSError, RuntimeError, AttributeError):
                storage.update(state="protected", detail="反校记录或原件不可用，请核对")
                return
        storage.update(state="pending")

    winner, scored = _selection(db, task, plan)
    for key, job in scored.items():
        storage = job.setdefault("storage", dict(state="kept", bytes=0))
        queue(storage, key, winner if winner in scored else None)
    if not plan:
        winner, local = _local_selection(db, task)
        for key, row in local.items():
            record = db.setdefault("localStorage", {}).setdefault(key, dict(
                id=task["id"], receiptHash=row["submission"]["localReceiptHash"],
                storage=dict(state="kept", bytes=0)))
            storage = record["storage"]
            if winner:
                queue(storage, key, winner)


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
        _save_storage(wb, db)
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


def _local_files(wb, task, key, row, record):
    """从任务目录推导唯一的结果目录，删除路径一律来自现场枚举，不拼接回执文件名。"""
    import agent_run
    import local_solve

    sub = row["submission"]
    require(record["id"] == task["id"] and record["receiptHash"] == sub["localReceiptHash"],
            "本机求解回执已变化")
    round_plots.verify(wb.root, dict(id=task["id"], intentId=key, plotHash=row["plotHash"]))
    entry = Path(row["solveEntry"])
    directory = wb.locations(task)[0] / "measurements" / key / "solve"
    require(entry.parent == directory and entry.suffix.lower() == ".aedt" and directory.resolve() == directory
            and all(stat.S_ISDIR(_plain(p).st_mode) for p in (directory.parent.parent, directory.parent, directory)),
            "本机求解副本位置异常")
    stamp(directory.parent / "local-solve.json")
    receipt = local_solve.receipt(wb, task, sub)
    require(receipt["entry"] == str(entry) and receipt["receiptHash"] == record["receiptHash"]
            and not Path(row["entry"]).is_relative_to(directory)
            and agent_run.digest(Path(row["entry"])) == sub["entryHash"], "本机求解副本或原版已变化")
    folder = entry.with_suffix(".aedtresults")
    started = record["storage"].get("started") is True
    files, dirs = ({}, []) if started and not folder.exists() else local_manifest(folder)
    if started:
        require(all(receipt["resultStamps"].get(k) == v for k, v in files.items())
                and set(dirs) <= set(receipt["resultDirs"]), "回收清单已变化")
    else:
        require(files and files == receipt["resultStamps"] and dirs == receipt["resultDirs"],
                "本机求解结果与完成时的清单不同")
    return folder, files, dirs


def _release_local(wb, db, key, record):
    task = db["tasks"][record["id"]]
    winner, scored = _local_selection(db, task)
    records = db["localStorage"]
    require(key != winner and key in scored and winner in scored
            and records[winner]["storage"]["state"] == "kept", "无法确认本机保留版")
    _local_files(wb, task, winner, scored[winner], records[winner])
    folder, files, dirs = _local_files(wb, task, key, scored[key], record)
    storage = record["storage"]
    if not storage.get("started"):
        storage["started"] = True
        _save_storage(wb, db)
    for name, original in files.items():
        path = folder / name
        require(path.resolve() == path and stamp(path) == original, "待回收文件已变化")
        path.unlink()
        storage["bytes"] += original[0]
    for name in reversed(dirs):
        path = folder / name
        require(path.resolve() == path and stat.S_ISDIR(_plain(path).st_mode), "待回收目录已变化")
        path.rmdir()
    storage.update(state="removed")
    storage.pop("started", None)
    storage.pop("detail", None)


def _save_storage(wb, db):
    """Only replace storage ledgers, never persist incidental task migrations."""
    disk = json.loads(wb.file.read_bytes())
    for name in ("queueJobs", "localStorage"):
        if name in db:
            disk[name] = db[name]
    wb._save_records(disk)


def recover(wb, db):
    """Transaction B, under the same records lock. Never reconcile a task here."""
    if not any("memoryV1" in t for t in db["tasks"].values()):
        return
    committed = wb.read()
    for ident, task in committed["tasks"].items():
        if "memoryV1" in task:
            schedule(committed, task, wb=wb)
    tables = ("queueJobs", "localStorage")
    if any(db.get(k) != committed.get(k) for k in tables):
        _save_storage(wb, committed)
        for k in tables:
            if k in committed:
                db[k] = committed[k]


def allowed(wb, db, key, job):
    if job.get("mode") == "mock":
        return True
    import memory_v1
    task = db["tasks"][job["id"]]
    return memory_v1.releasable(wb, task, key)


def sweep(wb, db):
    """调用方持记录锁。只碰已经落盘的待回收项，锁定文件留给下一次轮询。"""
    recover(wb, db)
    changed = False
    pending = ((key, job, release) for table, release in (("queueJobs", _release), ("localStorage", _release_local))
               for key, job in db.get(table, {}).items())
    for key, job, release in pending:
        storage = job.get("storage", {})
        if storage.get("state") != "pending":
            continue
        before = storage.copy()
        try:
            if allowed(wb, db, key, job):
                release(wb, db, key, job)
            else:
                storage.update(state="kept")
        except OSError:
            storage["detail"] = "文件暂不可用，下一次轮询重试"
        except (ValueError, KeyError, TypeError, RuntimeError, AttributeError):
            storage.update(state="protected", detail="保留版、回执或文件已变化，保留现场待核对")
        changed |= storage != before
    if changed:
        _save_storage(wb, db)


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
            try:
                if not allowed(manager.wb, db, key, row):
                    continue
                if row.get("mode") != "mock":
                    winner, scored = _selection(db, db["tasks"][row["id"]], None)
                    require(key in scored and winner in scored and key != winner, "回执已变化")
            except (ValueError, KeyError, TypeError, RuntimeError, AttributeError, OSError):
                row["storage"]["staging"] = "protected"
                _save_storage(manager.wb, db)
                continue
            # 即使进程在 POST 后退出，也绝不自动重复确认交付。
            row["storage"]["staging"] = "unconfirmed"
            _save_storage(manager.wb, db)
        import queue_staging
        try:
            queue_staging.purge(manager, row)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            continue
        with manager.locked() as db:
            db["queueJobs"][key]["storage"]["staging"] = "acknowledged"
            _save_storage(manager.wb, db)
