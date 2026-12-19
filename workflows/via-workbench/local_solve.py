"""单个自动优化意图的本机派发与查询。只有独立工作进程加载 PyAEDT。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback

import capacity
import case_control
import configs
from evidence import require
import result_storage
import solve_probe
from serve import record_lock
import workflow


def _current(wb, db, ident, ticket, *, launch=False):
    t = db["tasks"].get(ident)
    require(t and re.fullmatch(r"[0-9a-f]{32}", ticket) and t["phase"] in (3, 4)
            and bool(t["intent"]) != bool(t["submission"]), "请核对当前自动优化意图")
    run, event = t.get("automation") or {}, t["intent"] or t["submission"]
    require(event.get("autoBaseline") is True and event.get("intentId") == ticket
            and run.get("mode") == "local" and event.get("autoRunId")
            and event["autoRunId"] == run.get("runId") and not event.get("queueManaged")
            and ticket not in db.get("queueJobs", {}) and not event.get("optimization")
            and t["attempts"] and t["attempts"][-1].get("intentId") == ticket,
            "请核对本机授权、任务和作业记录，禁止重复派发")
    if launch:
        import agent_run
        plan = db.get("optimizations", {}).get(ident)
        require((not plan or plan["state"] in ("completed", "failed"))
                and all(run.get(k) == t[k] for k in agent_run.BINDING)
                and run["design"] == event["baselineDesign"] and run["setup"] == event["baselineSetup"]
                and run["sweep"] == event["baselineSweep"], "授权或求解目标已变化")
        folder, model = wb.locations(t)
        c = configs.inspect_config(folder, model)
        require(t["mode"] == "active" and run.get("state") == "running"
                and not case_control.holder(db, ident) and t.get("signed")
                and event["cycleId"] == t["cycleId"] and event["roundStart"] == t["roundStart"]
                and c["ready"] and c["snapshot"] == event["snapshot"] == t["frozen"]
                and c["hash"] == event["frozenHash"] == t["frozenHash"]
                and c["values"] == t["frozenValues"], "已暂停、接手或配置有变化，禁止启动求解")
        if t["phase"] == 3:
            require(event["number"] == 0 and event["version"] == event["baseVersion"] == t["signed"]
                    and Path(event["entry"]) == Path(t["model"]), "第 0 轮必须使用签收版")
        else:
            entry = Path(event["entry"])
            expected = folder / "candidates" / event["version"]
            require(expected.parent == folder / "candidates" and entry.parent == expected
                    and event["baseVersion"] == t["resumeVersion"] and t["resumeVersion"]
                    and event["number"] == t["used"] + int(bool(t["intent"]))
                    and 0 < event["number"] <= t["frozenValues"]["最大试调轮数"]
                    and t["adjustment"] and t["adjustment"] == event["adjustment"] and len(t["trial"]) == 3,
                    "请核对候选版、出发版、回读和剩余预算")
    return t, event


def _paths(wb, task, event):
    ticket = event["intentId"]
    require(re.fullmatch(r"[0-9a-f]{32}", ticket), "本机意图编号无效")
    path = wb.locations(task)[0] / "measurements" / ticket
    entry = path / "solve" / Path(event["entry"]).name
    rec = path / "local-solve.json"
    require(entry.suffix.lower() == ".aedt" and entry.resolve() == entry and rec.resolve() == rec,
            "本机求解副本或回执路径无效")
    return rec, entry


def _write(rec, row, **fields):
    row.update(fields, updated=time.time())
    with tempfile.NamedTemporaryFile(dir=rec.parent, delete=False) as f:
        f.write(json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    workflow.replace_record(Path(f.name), rec)


def _read(wb, task, event):
    rec, entry = _paths(wb, task, event)
    data = rec.read_bytes()
    row = json.loads(data)
    row["receiptHash"] = hashlib.sha256(data).hexdigest()
    require("localReceiptHash" not in event or event["localReceiptHash"] == row["receiptHash"],
            "本机回执已改变，禁止使用")
    require(row["id"] == task["id"] and row["entry"] == str(entry)
            and event.get("autoBaseline") is True and row["jobId"] == "local-" + event["intentId"]
            and all(row[key] == event[key] for key in ("intentId", "autoRunId", "jobId", "entryHash",
                    "version", "baselineDesign", "baselineSetup", "baselineSweep")),
            "本机回执与授权的作业不符")
    return row


def receipt(wb, task, submission):
    """只认同一单、原生求解成功、桌面已退出且保存后未修改的副本。"""
    import agent_run
    row = _read(wb, task, submission)
    entry = Path(row["entry"])
    require(row["state"] == "SUCCEEDED" and row.get("desktopPid") and not capacity.running(row["desktopPid"])
            and not entry.with_suffix(".aedt.lock").exists() and row.get("resultStamps")
            and row["solvedHash"] == agent_run.digest(entry), "请核对本机求解终态、工程锁及副本摘要")
    return row


def completed(wb, task):
    row = receipt(wb, task, task["submission"])
    entry = Path(row["entry"])
    files, _ = result_storage.local_manifest(entry.with_suffix(".aedtresults"))
    require(all(files.get(name) == stamp for name, stamp in row["resultStamps"].items()),
            "原生求解结果缺失或变化，请核对读出的解")
    task["submission"]["localReceiptHash"] = row["receiptHash"]
    return entry


def _view(row):
    view = {k: row[k] for k in ("state", "intentId", "jobId", "entry", "step")}
    view["resultDir"] = str(Path(row["entry"]).parent)
    if row.get("recoveryOf"):
        view["recovery"] = True
    if row.get("reprobeOf"):
        view["reprobe"] = True
    if row["state"] == "SUCCEEDED" and row.get("sweepEvidence"):
        view["sweepEvidence"] = row["sweepEvidence"]
    if row["state"] == "RUNNING":
        pid = row.get("desktopPid")
        elapsed = time.time() - row["updated"]
        if (not capacity.running(row["workerPid"]) or (pid and row["step"] not in ("关闭 AEDT", "结果核验")
                and not capacity.running(pid)) or elapsed > (86400 if row["step"] == "求解" else 600)):
            view.update(state="UNKNOWN", step="进程退出或阶段超时，请核对本机回执与日志，禁止重发")
    return view


def interruption(wb, db, task):
    """仅供工作台展示及点击时重新检查。UNKNOWN 可能只是超时，必须查实际进程。"""
    event = task.get("submission")
    run = task.get("automation") or {}
    if not event or run.get("mode") != "local" or task["phase"] not in (3, 4):
        return None
    ident = task["id"]
    plan = db.get("optimizations", {}).get(ident) or {}
    if (case_control.holder(db, ident) or plan.get("state") not in (None, "completed", "failed")
            or not plan.get("settled", True) or run.get("state") not in ("running", "paused", "interrupted")
            or event.get("localReceiptHash") or event.get("baselineQueue")):
        return None
    try:
        _current(wb, db, ident, event["intentId"])
        last = task["attempts"][-1]
        if (last["status"] != "submitted" or last["jobId"] != event["jobId"]
                or event["cycleId"] != task["cycleId"] or event["roundStart"] != task["roundStart"]
                or event["number"] != (0 if task["phase"] == 3 else task["used"])
                or event["snapshot"] != task["frozen"] or event["frozenHash"] != task["frozenHash"]):
            return None
        row = _read(wb, task, event)
        if row["state"] not in ("RUNNING", "UNKNOWN", "FAILED"):
            return None
        # solve 名额登记的 PID 是短命令。实际 worker 和 AEDT 的 PID 在本机回执中。
        worker, desktop = row["workerPid"], row.get("desktopPid")
        if type(worker) is not int or capacity.running(worker):
            return None
        if desktop is not None and (type(desktop) is not int or capacity.running(desktop)):
            return None
        if desktop is None and row["step"] not in ("启动工作进程", "复制工程", "启动核验进程", "核对原单"):
            return None  # 进入原生阶段后缺少桌面 PID，无法确认桌面已退出。
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, OverflowError):
        return None
    reason = "求解进程已退出" if desktop is None else "求解进程和 AEDT 均已退出"
    reason += "，回执仍为 RUNNING" if row["state"] == "RUNNING" else "，回执为 " + row["state"]
    return dict(intentId=row["intentId"], jobId=row["jobId"], receiptHash=row["receiptHash"], reason=reason)


def release_interrupted(wb, db, task, body):
    """调用方持工作台记录锁。解除只结束本次记账，不取消作业、不清锁、不改旧回执。"""
    info = interruption(wb, db, task)
    require(info and all(body.get(k) == info[k] for k in ("intentId", "jobId", "receiptHash")),
            "当前作业或回执已变化，或进程未确认退出。请刷新后核对原单")
    detail = f"一键解除中断 · {info['jobId']} · {info['reason']}。保留原单文件和已用预算。"
    task["automation"]["state"] = "interrupted"
    task["mode"] = "active"
    wb.change(task, {"detail": detail}, "abort")
    task["attempts"][-1]["interruptedReceiptHash"] = info["receiptHash"]
    with capacity.release_local_solve(wb.root, info["jobId"], task["id"]):
        db["revision"] += 1
        wb.write(db)


def _log_tail(log):
    try:
        size = result_storage.stamp(log)[0]
        with log.open("rb") as stream:
            stream.seek(max(0, size - 65536))
            return stream.read()
    except (ValueError, OSError):
        return b""


def _recoverable(row, folder):
    """只恢复明确发生在分析成功后的读数错误，通用 FAILED 不具备资格。"""
    if row.get("state") != "FAILED" or "recoveryOf" in row or "reprobeOf" in row:
        return False
    if row.get("probeFailed") and row.get("savedHash"):
        return True
    # 2.1.0 在保存之前触发 PyAEDT 属性异常，旧回执未持久化异常类型。
    tail = _log_tail(folder / "local-solve.log")
    return (b"s.is_solved" in tail
            and b"AttributeError: 'Setup3DLayout' object has no attribute 'post'" in tail)


def _reprobeable(row, folder):
    """仅处理 2.1.1 原单核验未返回 Freq 的旧回执。新探针运行后不再开放。"""
    if (row.get("state") != "FAILED" or row.get("probeFailed") is not True
            or row.get("step") != "原单核验失败，保留原回执，检查 local-recovery.log，禁止重发"
            or not row.get("recoveryOf") or not row.get("recoveryInput")
            or "reprobeOf" in row or "probeVersion" in row
            or (folder / "local-reprobe.log").exists()):
        return False
    backup = folder / "local-solve.failed.json"
    try:
        result_storage.stamp(backup)
        raw = backup.read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["recoveryOf"]:
            return False
        original = json.loads(raw)
        if not isinstance(original, dict) or not _recoverable(original, folder):
            return False
        expected = original["savedHash"] if original.get("probeFailed") else original["entryHash"]
        if expected != row["recoveryInput"] or any(original[k] != row[k] for k in (
                "id", "entry", "intentId", "autoRunId", "jobId", "entryHash", "version",
                "baselineDesign", "baselineSetup", "baselineSweep")):
            return False
    except (KeyError, ValueError, OSError):
        return False
    error = (f"ValueError: {row['baselineSetup']} : {row['baselineSweep']} 原生取数核验失败，"
             "保留已有解并核对原单，勿重投。未返回可核对的 Freq 频率轴")
    return error.encode("utf-8") in _log_tail(folder / "local-recovery.log").splitlines()


def _spawn(wb, ident, ticket, folder, *, recovery=False, reprobe=False):
    args = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), "--root", str(wb.root),
            "--id", ident, "--intent", ticket, "--worker"]
    if wb.project_root:
        args.extend(["--project-root", str(wb.project_root)])
    log_path = folder / ("local-reprobe.log" if reprobe else "local-recovery.log" if recovery else "local-solve.log")
    append = recovery and not reprobe
    if append and log_path.exists():
        result_storage.stamp(log_path)
    with log_path.open("ab" if append else "xb") as log:
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).pid


def run(wb, ident, ticket, *, dispatch=False, recover=False, reprobe=False):
    """同一意图只派发一次。昂贵的源文件核对在工作台锁外完成。"""
    require(sum((dispatch, recover, reprobe)) <= 1, "派发、原单核验与复核互斥")
    with record_lock(wb.root):
        t, event = _current(wb, wb.read(), ident, ticket)
        require(not (recover or reprobe) or t["submission"], "未提交的意图没有原单可核验")
        if t["submission"]:
            row = _read(wb, t, event)
            rec, entry = _paths(wb, t, event)
            eligible = _recoverable(row, rec.parent)
            retry = _reprobeable(row, rec.parent)
            if not ((recover and eligible) or (reprobe and retry)):
                view = _view(row)
                if eligible:
                    view.update(canRecover=True, step="求解后回读异常，可用 --recover 核验原解，禁止重投")
                elif retry:
                    view.update(canReprobe=True, step="旧版未读到 Freq，可用 --reprobe 复核原解一次，禁止重投")
                return view
        elif not dispatch:
            return dict(state="PREPARED", intentId=ticket)
    import agent_run
    source = Path(event["entry"])
    source_hash = agent_run.digest(source)
    require(event["entryHash"] and event["entryHash"] == source_hash, "授权后工程已变化")
    signed_hash = source_hash if t["phase"] == 3 else agent_run.digest(Path(t["model"]))
    require(signed_hash == t["automation"]["signedHash"], "签收工程已变化")
    workflow.check_source(t, Path(t["model"]))
    if recover or reprobe:
        return _recover(wb, ident, ticket, event, row, rec, entry, reprobe=reprobe)
    with record_lock(wb.root):
        db = wb.read()
        t, current = _current(wb, db, ident, ticket, launch=True)
        if t["submission"]:
            return _view(_read(wb, t, current))
        require(event == current, "意图已变化，请重新核对")
        rec, entry = _paths(wb, t, current)
        require(not rec.parent.exists(), "本机意图目录已存在，请核对原单，不要重发")
        key = "local-" + ticket
        if not capacity.acquire(wb.root, key, ident, "solve"):
            capacity.release(wb.root, key)
            return dict(state="WAITING", intentId=ticket, step="容量不足，稍后对同一意图再次 --dispatch")
        try:
            rec.parent.mkdir(parents=True)
            workflow.submit(t, dict(intentId=ticket, version=current["version"], jobId=key,
                                    detail="本机独立副本 · Validate 后求解"))
            row = {k: current[k] for k in ("intentId", "autoRunId", "version", "entryHash",
                                           "baselineDesign", "baselineSetup", "baselineSweep")}
            # 子进程先取得同一把记录锁。回执和工作台没有双双落盘时绝不进入 PyAEDT。
            pid = _spawn(wb, ident, ticket, rec.parent)
            _write(rec, row, id=ident, jobId=key, entry=str(entry), state="RUNNING", step="启动工作进程",
                   workerPid=pid, cores=capacity.demand(wb.root, "solve")["cores"])
            db["revision"] += 1
            wb.write(db)
        except Exception:
            capacity.release(wb.root, key)
            raise
        return _view(row)


def _recover(wb, ident, ticket, event, row, rec, entry, *, reprobe=False):
    """独立核验已有解。保留原回执和日志，绝不复制工程、提交新作业或调用分析。"""
    import agent_run
    if reprobe:
        expected = row["recoveryInput"]
    else:
        expected = row["savedHash"] if row.get("probeFailed") else event["entryHash"]
    require(agent_run.digest(entry) == expected, "原求解副本与记录不符，保留现场，不自动恢复")
    files, _ = result_storage.local_manifest(entry.with_suffix(".aedtresults"))
    require(files, "缺少原单的求解结果，禁止重新派发")
    with record_lock(wb.root):
        task, current = _current(wb, wb.read(), ident, ticket, launch=True)
        require(task["submission"] and current == event and _paths(wb, task, current) == (rec, entry),
                "原单或授权已变化")
        latest = _read(wb, task, current)
        if latest["receiptHash"] != row["receiptHash"]:
            return _view(latest)
        check = _reprobeable if reprobe else _recoverable
        require(check(latest, rec.parent), "不符合本次原单核验条件")
        require(not capacity.running(row["workerPid"]) and not capacity.running(row["desktopPid"]),
                "原工作进程或 AEDT 仍在运行，禁止恢复")
        key = row["jobId"]
        require(not any(x["key"] == key for x in capacity.snapshot(wb.root)["entries"]),
                "原单仍有资源占位，请先核对进程")
        if not capacity.acquire(wb.root, key, ident, "solve"):
            capacity.release(wb.root, key)
            view = _view(row)
            view["canReprobe" if reprobe else "canRecover"] = True
            mode = "--reprobe" if reprobe else "--recover"
            view["step"] = f"核验容量不足，稍后只用 {mode}，不要派发"
            return view
        try:
            raw = rec.read_bytes()
            old_hash = row.pop("receiptHash")
            require(hashlib.sha256(raw).hexdigest() == old_hash, "原回执已变化")
            backup = rec.with_name("local-solve.recovery-failed.json" if reprobe else "local-solve.failed.json")
            if backup.exists():
                result_storage.stamp(backup)
                require(backup.read_bytes() == raw, "先前备份不同，请核对原回执")
            else:
                with backup.open("xb") as stream:
                    stream.write(raw)
            pid = _spawn(wb, ident, ticket, rec.parent, recovery=True, reprobe=reprobe)
            row["reprobeOf" if reprobe else "recoveryOf"] = old_hash
            _write(rec, row, state="RUNNING", step="启动核验进程", probeVersion="2.1.2", probeFailed=False,
                   recoveryInput=expected, workerPid=pid, desktopPid=None)
        except Exception:
            capacity.release(wb.root, key)
            raise
        return _view(row)


def _copy(source, entry, hashes):
    import agent_run
    require(source.is_absolute() and source.resolve() == source and not source.with_suffix(".aedt.lock").exists(),
            "请关闭待求解工程并核对路径")
    entry.parent.mkdir()
    edb = source.with_suffix(".aedb")
    require(edb.resolve() == edb, "工程数据库不可使用链接")
    entry.with_suffix(".aedb").mkdir()
    for src in [source, *edb.rglob("*")]:
        dest = entry.parent / src.relative_to(source.parent)
        require(src.resolve() == src and not dest.exists() and dest.resolve() == dest, "工程包含链接或重复文件")
        if src.is_dir():
            dest.mkdir()
        else:
            require(src.is_file() and src.stat().st_nlink == 1 and src.suffix.lower() not in (".lock", ".lck"),
                    "工程含锁、硬链接或非普通文件")
            shutil.copyfile(src, dest)
    require(agent_run.digest(entry) == hashes == agent_run.digest(source), "复制前后工程摘要不一致")


def _native(entry, row, mark, recheck):
    from board_jobs import prepare_native_runtime
    from build_watch import NativeWatch
    import fast_setup
    runtime = prepare_native_runtime(entry.parents[5], desktop=True)
    from ansys.aedt.core import Hfss3dLayout, desktop as api, settings
    recovery = bool(row.get("recoveryOf") or row.get("reprobeOf"))
    desktop_log = "reprobe-desktop.log" if row.get("reprobeOf") else "recovery-desktop.log" if recovery else "desktop.log"
    settings.aedt_log_file = str((runtime or entry.parent) / desktop_log)

    class Watch(NativeWatch):
        # 与建模共用进程监视。求解的进程号写本单回执，不能登记到建模占位。
        def _track(self, pid):
            require(self.pid in (None, pid), "PyAEDT 连接与启动进程不一致")
            self.pid = pid
            mark(desktopPid=pid)

    def observe(name, value):
        if name == "step":
            mark(step=value[0])
        elif name == "crash":
            mark(state="FAILED", step=f"AEDT 意外退出 {value}")

    watch = Watch(None, row["jobId"], observe)
    watch.step("启动 AEDT", "startup")
    desktop = watch.launch(api, "2026.1")
    try:
        watch.step("打开原单并核对设计" if recovery else "核对设计与 Validate", "active")
        app = Hfss3dLayout(project=str(entry), design=row["baselineDesign"], version="2026.1",
                           non_graphical=True, new_desktop=False, aedt_process_id=watch.pid)
        require(app and app.desktop_class.aedt_process_id == watch.pid
                and Path(app.project_file).resolve() == entry and app.design_name == row["baselineDesign"],
                "本机副本、进程或设计不匹配")
        name, sweep = row["baselineSetup"], row["baselineSweep"]
        fast_setup.verify(app, {"modelInputs": {"setup": dict(mode="existing", setupName=name, sweepName=sweep)}})
        if not recovery:
            require(app.odesign.ValidateCircuit() == 1 and not app.odesktop.GetMessages("", "", 2), "Validate 未通过")
            recheck()
            watch.step("求解", "active")
            require(app.analyze_setup(name=name, cores=row["cores"], blocking=True), "原生求解未完成")
            watch.step("保存已求解副本", "active")
            require(app.save_project(), "求解完成但未能保存副本")
        messages = app.odesktop.GetMessages("", "", 2)
        require(not messages, f"AEDT 报错，请核对原单。{messages}")
        watch.step("回读指定扫频", "active")
        try:
            probe = solve_probe.verify(app, name, sweep)
            messages = app.odesktop.GetMessages("", "", 2)
            require(not messages, f"回读指定扫频时 AEDT 报错。{messages}")
        except Exception as exc:
            mark(probeFailed=True)
            # 探针与桌面消息互相补充，保留接口的原始异常。
            try:
                errors = app.odesktop.GetMessages("", "", 2)
                if errors and str(errors) not in str(exc):
                    print("AEDT 取数消息", errors, file=sys.stderr)
            except Exception:
                traceback.print_exc()
            raise
        mark(sweepEvidence=probe)
    finally:
        watch.step("关闭 AEDT", "closing")
        closed = desktop.release_desktop(close_projects=True, close_on_exit=True)
        deadline = time.monotonic() + 15
        while capacity.running(watch.pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        require(closed and not capacity.running(watch.pid), "无法确认本次 AEDT 已退出")


def _worker(wb, ident, ticket):
    import agent_run
    with record_lock(wb.root):
        t, event = _current(wb, wb.read(), ident, ticket)
        require(t["submission"], "没有已登记的本机作业")
        rec, entry = _paths(wb, t, event)
        row = _read(wb, t, event)
        recovery = bool(row.get("recoveryOf") or row.get("reprobeOf"))
        initial = "启动核验进程" if recovery else "启动工作进程"
        require(row["state"] == "RUNNING" and row["step"] == initial, "本机作业已执行，禁止重复启动")
        row.pop("receiptHash")
        _write(rec, row, workerPid=os.getpid(), step="核对原单" if recovery else "复制工程")

    guard = threading.Lock()

    def mark(**fields):
        with guard:
            if row["state"] == "FAILED":
                return
            _write(rec, row, **fields)
            if fields.get("state") == "FAILED":
                # NativeWatch 已确认本次原生进程退出，即使 RPC 不再返回也可交还容量。
                capacity.release(wb.root, row["jobId"])

    def recheck():
        with record_lock(wb.root):
            current, job = _current(wb, wb.read(), ident, ticket, launch=True)
            require(job == event and current["automation"] == t["automation"], "本机授权或作业已变化")

    try:
        recheck()
        if recovery:
            require(agent_run.digest(entry) == row["recoveryInput"]
                    and workflow.sha(rec.with_name("local-solve.failed.json")) == row["recoveryOf"],
                    "原单副本或失败回执已变化，停止核验")
            if row.get("reprobeOf"):
                require(workflow.sha(rec.with_name("local-solve.recovery-failed.json")) == row["reprobeOf"],
                        "上次核验回执已变化，停止复核")
        else:
            _copy(Path(event["entry"]), entry, event["entryHash"])
        recheck()
        _native(entry, row, mark, recheck)
        mark(step="结果核验")
        files, dirs = result_storage.local_manifest(entry.with_suffix(".aedtresults"))
        require(files and row.get("desktopPid") and not capacity.running(row["desktopPid"])
                and row["state"] == "RUNNING", "本次求解结果或进程状态异常")
        solved = agent_run.digest(entry)
        if recovery:
            recheck()
            probe = row.get("sweepEvidence") or {}
            require(probe.get("solution") == f"{row['baselineSetup']} : {row['baselineSweep']}"
                    and probe.get("points", 0) >= 2 and row["recoveryInput"] == solved,
                    "没有可核验的原单扫频，或只读核验后工程已变化")
        mark(state="SUCCEEDED", step="原单已有解核验通过，待核实收敛与取数" if recovery else
             "已完成求解，待核实收敛与取数", solvedHash=solved, probeFailed=False,
             resultStamps=files, resultDirs=dirs)
    except Exception:
        traceback.print_exc()
        active = row.get("desktopPid") and capacity.running(row["desktopPid"])
        if not recovery and not active and row.get("probeFailed"):
            try:
                mark(savedHash=agent_run.digest(entry))
            except (OSError, ValueError, RuntimeError):
                traceback.print_exc()
        log_name = "local-reprobe.log" if row.get("reprobeOf") else "local-recovery.log"
        mark(state="UNKNOWN" if active else "FAILED",
             step=f"原单核验失败，保留原回执，检查 {log_name}，禁止重发" if recovery else
             "本机求解中断，请核对 local-solve.log 和进程，禁止重发")
        if not active:
            capacity.release(wb.root, row["jobId"])
        return 1
    capacity.release(wb.root, row["jobId"])
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--project-root", type=Path)
    p.add_argument("--id", required=True)
    p.add_argument("--intent", required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dispatch", action="store_true")
    mode.add_argument("--recover", action="store_true", help="仅核验已提交本机作业的现有解，不重新求解")
    mode.add_argument("--reprobe", action="store_true", help="仅复核 2.1.1 核验未读到 Freq 的原单一次，不重新求解")
    mode.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args()
    try:
        require((args.root / "workbench.json").is_file(), "找不到工作台记录")
        wb = workflow.Workbench(args.root, project_root=args.project_root)
        if args.worker:
            return _worker(wb, args.id, args.intent)
        print(json.dumps(run(wb, args.id, args.intent, dispatch=args.dispatch, recover=args.recover,
                             reprobe=args.reprobe),
                         ensure_ascii=False))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(json.dumps(dict(state="UNKNOWN", error=str(exc)), ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
