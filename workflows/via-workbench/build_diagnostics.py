"""只读汇总一项建模任务的进程与崩溃线索，不打开 AEDT，不回收资源。"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from xml.etree import ElementTree as ET

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from capacity import running
from project_paths import storage_root


STEPS = frozenset((
    "初始化 PyAEDT", "连接 AEDT", "载入器件与走线端口",
    "等待本机建模资源，请在任务总控查看容量", "准备建模副本", "启动 AEDT 2026.1", "打开局部副本",
    "只读核对裁剪板与 XML 导体层数", "导入叠层", "核对叠层材料", "保存并关闭叠层工程",
    "写入并复核深孔、背钻和焊球", "重开工程设置端口",
    "设置器件端、双 Edge 走线端和差分对", "应用求解设置", "保存端口与求解设置",
    "重开复核端口、求解设置并执行 Validate", "关闭 AEDT", "独立回读最终 AEDB", "完成重开检查",
))
PHASES = frozenset(("prepare", "preflight", "startup", "active", "stackup", "edb", "closing", "closed",
                    "done", "failed", "unknown"))
BATCH = re.compile("[a-f0-9]{12}")


def _pid(pid):
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        return None
    try:
        alive = running(pid)
    except (OSError, ValueError, OverflowError):
        alive = None
    return dict(pid=pid, running=alive)


def _capacity(root, ident):
    path = root / "capacity.sqlite3"
    if not path.exists():
        return []
    if path.resolve() != path:
        raise ValueError
    # 默认回滚日志模式。WAL 模式可能在只读打开时创建共享内存文件，跳过该库。
    with path.open("rb") as fp:
        if fp.read(20)[18:20] == b"\2\2":
            raise ValueError
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        rows = db.execute("SELECT key, active, worker, desktop FROM jobs WHERE kind='build' AND id=?",
                          (ident,)).fetchall()
    return [dict(key=key, active=bool(active), worker=_pid(worker), desktop=_pid(desktop))
            for key, active, worker, desktop in rows if re.fullmatch("build-[a-f0-9]{12}", str(key))]


def _events():
    """本机最近 24 小时的应用错误，仅作关联线索，不能据此断言是当前批次。"""
    if os.name != "nt":
        return None
    exe = Path(os.environ["SystemRoot"]) / "System32" / "wevtutil.exe"
    query = "/q:*[System[(EventID=1000) and TimeCreated[timediff(@SystemTime)<=86400000]]]"
    raw = subprocess.check_output([str(exe), "qe", "Application", query, "/rd:true", "/c:100",
                                   "/f:xml", "/e:Events", "/uni:true"], timeout=5, stderr=subprocess.DEVNULL,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
    return _parse_events(raw)


def _parse_events(raw):
    results = []
    for event in ET.fromstring(raw):
        fields = event.findall("{*}EventData/{*}Data")
        values = {f.get("Name"): f.text for f in fields}
        def field(name, index, pattern):
            value = values.get(name, fields[index].text if len(fields) > index else None)
            return value if re.fullmatch(pattern, value or "", re.I) else None
        app = field("AppName", 0, r"ansysedt(?:sv)?\.exe")
        stamp = event.find("{*}System/{*}TimeCreated")
        if app and stamp is not None and re.fullmatch(r"[0-9T:.Z-]{19,30}", stamp.get("SystemTime", "")):
            results.append(dict(utc=stamp.get("SystemTime"), app=app,
                                module=field("ModuleName", 3, r"[a-z0-9_.+-]{1,96}\.(dll|exe|pyd)"),
                                exception=field("ExceptionCode", 6, r"(0x)?[a-f0-9]{8}"),
                                pid=field("ProcessId", 8, r"(0x)?[a-f0-9]{1,10}")))
    return results[:3]


def _batch(folder):
    if folder.resolve() != folder or not folder.is_dir():
        raise ValueError
    lock = folder / "build.lock"
    lines = []
    if lock.is_file() and lock.resolve() == lock and lock.stat().st_size <= 8192:
        lines = lock.read_text(encoding="utf-8", errors="replace").splitlines()
    locked = lines[0] if lines and BATCH.fullmatch(lines[0]) else None
    out = folder / locked if locked else max(
        (d for d in folder.iterdir() if BATCH.fullmatch(d.name) and d.resolve() == d and d.is_dir()),
        key=lambda d: d.stat().st_mtime_ns, default=None)
    info = dict(buildLock=lock.exists(), lockedBatch=locked)
    if out is None or out.resolve() != out or not out.is_dir():
        return info
    info.update(batch=out.name, files=[name for name in ("Initial.aedt.lock", "Initial.aedt", "desktop.log",
                "native.log", "failure.txt", "readback.json") if (out / name).is_file()])
    if locked and lines[-1] in STEPS:
        info["step"] = lines[-1]
    path = out / "build-state.json"
    if path.is_file() and path.resolve() == path and path.stat().st_size <= 65536:
        try:
            state = json.loads(path.read_bytes())
            if state.get("step") in STEPS:
                info["step"] = state["step"]
            if state.get("phase") in PHASES:
                info["phase"] = state["phase"]
            info.update(worker=_pid(state.get("workerPid")), desktop=_pid(state.get("desktopPid")))
            if state.get("lastOperation") in STEPS:
                info["lastOperation"] = state["lastOperation"]
            for key in ("exitCode", "workerExitCode", "desktopExitCode"):
                if type(state.get(key)) is int:
                    info[key] = state[key]
        except (ValueError, TypeError, AttributeError, RecursionError):
            info["stateUnreadable"] = True
    return info


def diagnose(root, ident):
    if not re.fullmatch("[a-f0-9]{14}", ident):
        return dict(error="任务编号应为 14 位十六进制字符")
    try:
        if root is None:
            home = Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")
            service = home / "profiles/desktop/hfss-via-workbench-bundle/service.json"
            root = Path(json.loads(service.read_bytes())["dataDir"])
        root = root.resolve(strict=True)
        task = json.loads((root / "workbench.json").read_bytes())["tasks"].get(ident)
        if not task or task.get("id") != ident:
            return dict(error="记录目录内未找到该任务，请核对编号与 --root")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
        return dict(error="无法读取本机工作台，请用 --root 指定记录目录")
    result = dict(id=ident)
    try:
        result["build"] = _batch(storage_root(root, task) / "tasks" / ident / "modeling")
    except (ValueError, OSError, RuntimeError):
        result["build"] = None
    try:
        result["capacity"] = _capacity(root, ident)
    except (sqlite3.Error, ValueError, OSError, RuntimeError):
        result["capacity"] = None
    try:
        result["hostCrashes24h"] = _events()
    except (OSError, KeyError, subprocess.SubprocessError, ET.ParseError, ValueError):
        result["hostCrashes24h"] = None
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", required=True)
    parser.add_argument("--root", type=Path, help="含 workbench.json 的记录目录，默认读取桌面版 DSH 配置")
    args = parser.parse_args()
    report = diagnose(args.root, args.id)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(int("error" in report))
