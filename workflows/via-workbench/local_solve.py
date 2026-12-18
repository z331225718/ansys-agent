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
    Path(f.name).replace(rec)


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
    if row["state"] == "RUNNING":
        pid = row.get("desktopPid")
        elapsed = time.time() - row["updated"]
        if (not capacity.running(row["workerPid"]) or (pid and row["step"] not in ("关闭 AEDT", "结果核验")
                and not capacity.running(pid)) or elapsed > (86400 if row["step"] == "求解" else 600)):
            view.update(state="UNKNOWN", step="进程退出或阶段超时，请核对本机回执与日志，禁止重发")
    return view


def _spawn(wb, ident, ticket, folder):
    args = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), "--root", str(wb.root),
            "--id", ident, "--intent", ticket, "--worker"]
    if wb.project_root:
        args.extend(["--project-root", str(wb.project_root)])
    with (folder / "local-solve.log").open("xb") as log:
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).pid


def run(wb, ident, ticket, *, dispatch=False):
    """同一意图只派发一次。昂贵的源文件核对在工作台锁外完成。"""
    with record_lock(wb.root):
        t, event = _current(wb, wb.read(), ident, ticket)
        if t["submission"]:
            return _view(_read(wb, t, event))
        if not dispatch:
            return dict(state="PREPARED", intentId=ticket)
    import agent_run
    source = Path(event["entry"])
    source_hash = agent_run.digest(source)
    require(event["entryHash"] and event["entryHash"] == source_hash, "授权后工程已变化")
    signed_hash = source_hash if t["phase"] == 3 else agent_run.digest(Path(t["model"]))
    require(signed_hash == t["automation"]["signedHash"], "签收工程已变化")
    workflow.check_source(t, Path(t["model"]))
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
    settings.aedt_log_file = str((runtime or entry.parent) / "desktop.log")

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
        watch.step("核对设计与 Validate", "active")
        app = Hfss3dLayout(project=str(entry), design=row["baselineDesign"], version="2026.1",
                           non_graphical=True, new_desktop=False, aedt_process_id=watch.pid)
        require(app and app.desktop_class.aedt_process_id == watch.pid
                and Path(app.project_file).resolve() == entry and app.design_name == row["baselineDesign"],
                "本机副本、进程或设计不匹配")
        name, sweep = row["baselineSetup"], row["baselineSweep"]
        fast_setup.verify(app, {"modelInputs": {"setup": dict(mode="existing", setupName=name, sweepName=sweep)}})
        require(app.odesign.ValidateCircuit() == 1 and not app.odesktop.GetMessages("", "", 2), "Validate 未通过")
        recheck()
        watch.step("求解", "active")
        require(app.analyze_setup(name=name, cores=row["cores"], blocking=True), "原生求解未完成")
        watch.step("回读指定扫频", "active")
        require(not app.odesktop.GetMessages("", "", 2)
                and any(s.is_solved for setup in app.setups if setup.name == name
                        for s in setup.sweeps if s.name == sweep) and app.save_project(),
                "求解报错、指定扫频未取到解或副本保存失败")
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
        require(row["state"] == "RUNNING" and row["step"] == "启动工作进程", "本机作业已执行，禁止重复启动")
        row.pop("receiptHash")
        _write(rec, row, workerPid=os.getpid(), step="复制工程")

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
        _copy(Path(event["entry"]), entry, event["entryHash"])
        recheck()
        _native(entry, row, mark, recheck)
        mark(step="结果核验")
        files, dirs = result_storage.local_manifest(entry.with_suffix(".aedtresults"))
        require(files and row.get("desktopPid") and not capacity.running(row["desktopPid"])
                and row["state"] == "RUNNING", "本次求解结果或进程状态异常")
        mark(state="SUCCEEDED", step="已完成求解，待核实收敛与取数", solvedHash=agent_run.digest(entry),
             resultStamps=files, resultDirs=dirs)
    except Exception:
        traceback.print_exc()
        mark(state="UNKNOWN" if row.get("desktopPid") and capacity.running(row["desktopPid"]) else "FAILED",
             step="本机求解中断，请核对 local-solve.log 和进程，禁止重发")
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
    mode.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args()
    try:
        require((args.root / "workbench.json").is_file(), "找不到工作台记录")
        wb = workflow.Workbench(args.root, project_root=args.project_root)
        if args.worker:
            return _worker(wb, args.id, args.intent)
        print(json.dumps(run(wb, args.id, args.intent, dispatch=args.dispatch), ensure_ascii=False))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(json.dumps(dict(state="UNKNOWN", error=str(exc)), ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
