"""同一工作台记录目录的准入预算。仅短事务，不在此处轮询、等待或启动原生作业。"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import time


DEFAULTS = {
    "limits": dict(build=2, solve=2, cores=8, memoryGB=24, licenses=2),
    "build": dict(cores=2, memoryGB=4, licenses=1),
    "solve": dict(cores=4, memoryGB=12, licenses=1),
}
LABELS = dict(build="建模并发", solve="求解并发", cores="CPU 核数", memoryGB="内存 GB", licenses="许可")


def _policy(root):
    path = root / "capacity.local.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError, RecursionError):
        raise ValueError("无法读取 capacity.local.json，请核对格式和访问权限") from None
    return validate_policy(raw)


def validate_policy(raw):
    """面板保存前与调度器读取时使用同一套默认值及上限。"""
    if not isinstance(raw, dict) or raw.keys() - DEFAULTS.keys():
        raise ValueError("capacity.local.json 只接受 limits、build 和 solve")
    policy = {}
    for section, defaults in DEFAULTS.items():
        values = raw.get(section, {})
        if (not isinstance(values, dict) or values.keys() - defaults.keys()
                or any(type(v) is not int or not 0 < v <= 2**31 - 1 for v in values.values())):
            raise ValueError(f"请核对 capacity.local.json 的 {section} 字段，配额必须为正整数")
        policy[section] = {**defaults, **values}
    for kind in ("build", "solve"):
        for field, amount in policy[kind].items():
            if amount > policy["limits"][field]:
                raise ValueError(f"{kind} 的单项{LABELS[field]}超过总容量")
    return policy


@contextmanager
def _transaction(root, *, write=False):
    path = root / "capacity.sqlite3"
    try:
        if not root.is_absolute() or not root.is_dir() or path.resolve() != path:
            raise ValueError("资源记录目录不可用或存在路径重定向")
        if not write and not path.exists():
            yield None
            return
        with closing(sqlite3.connect(path, timeout=3, isolation_level=None)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if write:
                db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                    key TEXT PRIMARY KEY, id TEXT NOT NULL, kind TEXT NOT NULL,
                    active INTEGER NOT NULL, policy TEXT NOT NULL, created INTEGER NOT NULL,
                    worker INTEGER NOT NULL, desktop INTEGER)""")
            yield db
    except (sqlite3.Error, OSError) as exc:
        raise ValueError(f"无法核对本机资源账本，{exc}") from exc


def _rows(db):
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'").fetchone():
        return []
    return db.execute("SELECT * FROM jobs ORDER BY rowid").fetchall()


@contextmanager
def edit_policy(root):
    """与跨进程申请容量串行，确保预算文件切换时没有并发准入判断。"""
    with _transaction(root, write=True) as db:
        yield


def _usage(rows, policy):
    used = dict.fromkeys(LABELS, 0)
    for row in rows:
        if row["active"]:
            kind = row["kind"]
            used[kind] += 1
            for field, amount in policy[kind].items():
                used[field] += amount
    return used


def _reason(kind, used, policy):
    exceeded = [f"{LABELS[k]} {used[k]}/{policy['limits'][k]}"
                for k, v in {kind: 1, **policy[kind]}.items() if used[k] + v > policy["limits"][k]]
    return "等待" + "、".join(exceeded) if exceeded else ""


def _charged(kind, rows, policy):
    """本次申请按实际会被哪种已申报占用阻挡来核算。

    建模是短时交互操作，求解行申报的 CPU、内存峰值不阻挡建模；
    求解仍核算全部在途建模与求解的申报量。并发数与许可证跨类共享。
    """
    used = dict.fromkeys(LABELS, 0)
    for row in rows:
        if not row["active"]:
            continue
        other = row["kind"]
        if other == kind:
            used[kind] += 1
        if other == kind or (kind == "solve" and other == "build"):
            for field in ("cores", "memoryGB"):
                used[field] += policy[other][field]
        used["licenses"] += policy[other]["licenses"]
    return used


def snapshot(root: Path):
    with _transaction(root) as db:
        rows = _rows(db)
        # 预算修改实时生效；在途行保留原编号与申报类别，不因改配额被终止。
        policy = _policy(root)
    used = _usage(rows, policy)
    entries = []
    for row in rows:
        active = bool(row["active"])
        kind = row["kind"]
        reason = "" if active else _reason(kind, _charged(kind, rows, policy), policy) or "容量可用，等待再次检查"
        if kind == "build":
            try:
                present = running(row["worker"])
            except (OSError, ValueError):
                present = False
            if not present:
                reason = f"{row['key']} 建模进程状态未确认，请核对 AEDT、工程锁和回执后人工恢复"
        entries.append(dict(key=row["key"], id=row["id"], kind=kind, created=row["created"],
                            state="active" if active else "waiting", demand=policy[kind],
                            reason=reason,
                            workerPid=row["worker"], desktopPid=row["desktop"]))
    return dict(limits=policy["limits"], used=used, entries=entries,
                demand={kind: policy[kind] for kind in ("build", "solve")})


def demand(root: Path, kind: str):
    if kind not in ("build", "solve"):
        raise ValueError("资源类别无效")
    return snapshot(root)["demand"][kind]


def acquire(root: Path, key: str, ident: str, kind: str) -> bool:
    """仅显式申请时晋升。等待中的远程意图可能无人轮询，不能替它占住空余容量。"""
    if kind not in ("build", "solve") or not all(isinstance(v, str) and v.strip() for v in (key, ident)):
        raise ValueError("请核对资源类别、任务和作业编号")
    with _transaction(root, write=True) as db:
        rows = _rows(db)
        old = next((r for r in rows if r["key"] == key), None)
        if old:
            if (old["kind"], old["id"]) != (kind, ident):
                raise ValueError("资源编号已绑定其他任务或类别")
            if old["active"]:
                return True
        elif kind == "build" and any(r["kind"] == kind and r["id"] == ident for r in rows):
            raise ValueError("该任务已有建模占位，请先核对原批次")
        policy = _policy(root)
        active = not _reason(kind, _charged(kind, rows, policy), policy)
        if not old:
            db.execute("""INSERT INTO jobs(key,id,kind,active,policy,created,worker)
                          VALUES(?,?,?,?,?,?,?)""",
                       (key, ident, kind, active, json.dumps(policy), int(time.time()), os.getpid()))
        elif active:
            db.execute("UPDATE jobs SET active=1, worker=? WHERE key=?", (os.getpid(), key))
        return active


def release(root: Path, key: str):
    with _transaction(root, write=True) as db:
        db.execute("DELETE FROM jobs WHERE key=?", (key,))


@contextmanager
def release_local_solve(root: Path, key: str, ident: str):
    """工作台已确认原单进程退出。只清除该任务的本机求解名额，正常退出时可能已释放。"""
    if not re.fullmatch(r"local-[0-9a-f]{32}", key):
        raise ValueError("请核对本机求解编号")
    with _transaction(root, write=True) as db:
        row = db.execute("SELECT id,kind FROM jobs WHERE key=?", (key,)).fetchone()
        if row and (row["id"] != ident or row["kind"] != "solve"):
            raise ValueError("资源占位与当前求解任务不符，请刷新核对")
        db.execute("DELETE FROM jobs WHERE key=? AND id=? AND kind='solve'", (key, ident))
        yield  # 工作台写入失败时回滚本次名额释放。


def adopt_build(root: Path, key: str, ident: str, supervisor: int):
    """在加载 Ansys 前把占位交给真实的原生进程，避免记录到 Windows venv 启动器。"""
    with _transaction(root, write=True) as db:
        if not db.execute("""UPDATE jobs SET worker=? WHERE key=? AND id=? AND kind='build'
                             AND worker=? AND active=1 AND desktop IS NULL""",
                          (os.getpid(), key, ident, supervisor)).rowcount:
            raise ValueError("建模占位与本批次不符，未启动 AEDT")


def note_desktop(root: Path, key: str, pid: int):
    with _transaction(root, write=True) as db:
        if not db.execute("""UPDATE jobs SET desktop=? WHERE key=? AND kind='build'
                             AND worker=? AND active=1""", (pid, key, os.getpid())).rowcount:
            raise ValueError("建模占位已变化，请核对工程和进程")


def running(pid):
    """只检查进程，绝不结束它。PID 复用或权限不足时保守阻止回收。"""
    if not pid or pid < 1:
        raise ValueError("进程编号无效")
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.restype = wintypes.HANDLE
    handle = api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER
            return False
        raise ValueError(f"无法确认进程 {pid} 已退出")
    try:
        return api.WaitForSingleObject(wintypes.HANDLE(handle), 0) != 0
    finally:
        api.CloseHandle(wintypes.HANDLE(handle))


def recover_build(root: Path, key: str, ident: str, *, confirmed_stopped=False):
    """供工程师核实现场后调用。既不取消远端任务，也不改动任何任务文件。"""
    if confirmed_stopped is not True or not re.fullmatch(r"build-[a-f0-9]{12}", key):
        raise ValueError("请核对建模批次，并确认该批次的 Python、AEDT 和工程均已关闭")
    with _transaction(root, write=True) as db:
        row = db.execute("SELECT * FROM jobs WHERE key=? AND id=? AND kind='build'", (key, ident)).fetchone()
        if not row:
            raise ValueError("未找到对应的建模占位")
        for pid in (row["worker"], row["desktop"]):
            if pid is not None and running(pid):
                raise ValueError(f"进程 {pid} 仍在运行或状态未知，禁止释放")
        db.execute("DELETE FROM jobs WHERE key=?", (key,))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="人工核对失联的建模进程后仅释放对应资源名额")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--recover-build", required=True)
    parser.add_argument("--id", required=True)
    parser.add_argument("--confirmed-stopped", action="store_true", required=True)
    args = parser.parse_args()
    try:
        recover_build(args.root.resolve(), args.recover_build, args.id, confirmed_stopped=args.confirmed_stopped)
    except ValueError as exc:
        parser.error(str(exc))
    print("已释放该批次名额。未改动任务文件，请人工核对原批次 build.lock 及回执。")
