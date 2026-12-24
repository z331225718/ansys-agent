"""在工作台记录锁内移除目标。先隔离专属目录，记录提交后再清理。"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import uuid

from board_jobs import _acquire
from evidence import require
from project_paths import storage_root, task_directory, task_folder_name


@dataclass(frozen=True)
class _Ticket:
    original: Path
    staged: Path
    parent_id: str
    entries: dict


def _id(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value)
            and not re.fullmatch("CON|PRN|AUX|NUL|(?:COM|LPT)[0-9]", value, re.I), "任务编号无效")
    return value


def _stat(path):
    info = path.lstat()
    require(not stat.S_ISLNK(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            f"任务目录含链接或重解析点，不能清理 {path.name}")
    require(info.st_ino and (stat.S_ISDIR(info.st_mode) or
            (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)), "不能清理共享文件、硬链接或特殊文件")
    return info


def _identity(path):
    info = _stat(path)
    require(stat.S_ISDIR(info.st_mode) and path.is_absolute() and path.resolve(strict=True) == path
            and not os.path.ismount(path), "任务目录不可用或存在路径重定向")
    return f"{info.st_dev}:{info.st_ino}"


def _signature(info):
    directory = stat.S_ISDIR(info.st_mode)
    return (info.st_dev, info.st_ino, directory, None if directory else (info.st_size, info.st_mtime_ns))


def bind(task, directory):
    """新任务创建时绑定目录本身，避免同名目录被删除重建后误清理。"""
    _id(task["id"])
    require(directory.name == task_folder_name(task) and directory.parent.name == "tasks", "任务目录与记录不匹配")
    try:
        identity = _identity(directory)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"无法核对任务目录，{exc}") from exc
    require(task.get("directoryIdentity", identity) == identity, "任务目录身份已变化")
    task["directoryIdentity"] = identity


def _snapshot(folder):
    """逐层检查，拒绝跟随重解析点。清理时只移除本次确认过的条目。"""
    device = _stat(folder).st_dev
    entries = {}
    pending = [folder]
    while pending:
        path = pending.pop()
        info = _stat(path)
        require(info.st_dev == device, "任务目录内含其他磁盘，不能清理")
        entries[path.relative_to(folder)] = _signature(info)
        if stat.S_ISDIR(info.st_mode):
            require(not os.path.ismount(path), "任务目录包含挂载点，不能清理")
            pending.extend(path.iterdir())
            continue
        name = path.name.casefold()
        require(name != "lock" and not name.endswith((".lock", ".lck")), "任务目录存在工程锁，请先关闭原生工程")
        require(not name.endswith((".brd", ".mcm")), "任务目录含源板文件，请先单独保留源板")
        if name == "lease":
            try:
                with path.open("r+b") as lease:
                    _acquire(lease, False)
            except OSError as exc:
                raise ValueError("本机作业仍持有任务锁，请等待作业结束") from exc
    return entries


def _paths(record):
    """包含返工历史、建模参数、附件及裁剪记录中的结构化路径。"""
    if isinstance(record, dict):
        for key, value in record.items():
            if key in ("projectPath", "source", "model", "aedb", "directory", "path", "xmlPath"):
                if isinstance(value, str) and value:
                    yield Path(value)
            elif isinstance(value, (dict, list)):
                yield from _paths(value)
    elif isinstance(record, list):
        for item in record:
            yield from _paths(item)


def _references(folder, path, base):
    if os.name == "nt" and re.match(r"^\\\\[?.]\\[a-z]:\\", str(path), re.I):
        path = Path(str(path)[4:])
    if not path.is_absolute():
        if ".." not in path.parts and not path.is_relative_to("tasks"):
            return False
        return any((parent / path).resolve().is_relative_to(folder) for parent in (base, base.parent.parent))
    if path.is_relative_to(folder):
        return True
    # 不探测网络共享或设备路径。
    if str(path).startswith(("//", "\\\\")):
        return False
    return path.resolve().is_relative_to(folder)


def _exclusive(root, db, task, folder):
    if task.get("boardId"):
        board = db.get("boards", {}).get(task["boardId"])
        require(board and storage_root(root, board) == folder.parent.parent, "源板与目标的项目目录不匹配")
    for key, board in db.get("boards", {}).items():
        base = Path(board.get("projectPath") or root) / "boards" / _id(key)
        require(not _references(folder, base, base) and not any(_references(folder, p, base) for p in _paths(board)),
                "目录包含源板引用，不能清理")
    for key, other in db["tasks"].items():
        if key == task["id"]:
            continue
        require(_id(key) == other["id"], "关联任务编号不匹配")
        sibling = Path(other.get("projectPath") or root) / "tasks" / task_folder_name(other)
        require(not _references(folder, sibling, sibling)
                and not any(_references(folder, p, sibling) for p in _paths(other)),
                "另一个任务仍引用此目录中的文件，请保留任务文件")


def _legacy_owner(task, entries, folder):
    # 旧版没有磁盘身份。至少要有工作台为这个目标创建的目录或文件。
    modeling = entries.get(Path("modeling"))
    if modeling and modeling[2]:
        return True
    if task.get("modelInputsSha256") and Path("model-inputs.xml") in entries:
        with (folder / "model-inputs.xml").open("rb") as stream:
            return sha256(stream.read(4 * 1024 * 1024 + 1)).hexdigest() == task["modelInputsSha256"]
    if Path("config-source.json") in entries and Path("config.xml") in entries:
        with (folder / "config-source.json").open("rb") as stream:
            marker = json.loads(stream.read(65536))
        return marker == dict(source="uploaded", path=str(folder / "config.xml"))
    for cut in [task.get("cut"), *task.get("cutHistory", [])]:
        if cut and cut.get("jobId") and Path("cuts", _id(cut["jobId"]), "request.json") in entries:
            return True
    return False


def _stage(root, db, task):
    folder = task_directory(root, task)
    require(folder.is_dir(), "专属任务目录不可用，请检查项目磁盘或仅删除记录")
    parent_id = _identity(folder.parent)
    identity = _identity(folder)
    require(not task.get("directory") or Path(task["directory"]) == folder, "记录中的任务目录不匹配")
    require(task.get("directoryIdentity", identity) == identity, "任务目录身份已变化，不能清理")
    _exclusive(root, db, task, folder)
    entries = _snapshot(folder)
    if "directoryIdentity" not in task:
        require(_legacy_owner(task, entries, folder), "无法确认旧版目录归属，请仅删除记录")
    staged = folder.with_name(".remove-" + uuid.uuid4().hex)
    require(not os.path.lexists(staged) and _identity(folder) == identity and _identity(folder.parent) == parent_id,
            "目录在核对期间发生变化，请重新检查")
    ticket = _Ticket(folder, staged, parent_id, entries)
    folder.rename(staged)
    try:
        _verify(ticket)
    except (OSError, RuntimeError, ValueError):
        rollback(ticket)
        raise
    return ticket


def _verify(ticket):
    staged = ticket.staged
    require(staged.parent == ticket.original.parent and staged.parent.name == "tasks"
            and re.fullmatch(r"\.remove-[0-9a-f]{32}", staged.name)
            and _identity(staged.parent) == ticket.parent_id,
            "隔离目录路径发生变化，停止清理")
    info = _stat(staged)
    require((info.st_dev, info.st_ino, True, None) == ticket.entries[Path(".")]
            and stat.S_ISDIR(info.st_mode), "隔离目录身份发生变化，停止清理")


def check_idle(task):
    require(task.get("intent") is None and task.get("submission") is None
            and len(task.get("trial", [])) < 4
            and not any(a.get("status") in ("prepared", "submitted", "collected") for a in task.get("attempts", [])),
            "请先收尾在途作业或已取数的试调，再删除任务")
    require((task.get("cut") or {}).get("status") != "running", "请等待裁剪完成再删除任务")


def check_build_lock(root, task):
    from fast_model import progress

    _id(task["id"])
    try:
        folder = task_directory(root, task)
    except (ValueError, OSError, RuntimeError):
        # 离线旧项目允许删除记录，禁止回退到默认目录探测或清理同名文件。
        return
    require(not progress(folder), "正在建模，请等待建模结束")


def remove(root, db, task, body):
    """这里不保存 db，调用方在同一把记录锁内提交并调用 finish，提交失败则调用 rollback。"""
    require(body.get("confirmDelete") is True, "请先明确确认删除当前任务")
    require(type(body.get("removeFiles", False)) is bool, "请明确是否清理任务文件")
    key = _id(task.get("id"))
    require(key == db.get("current") and db["tasks"].get(key) is task and body.get("id", key) == key,
            "当前任务已变化，请重新选择")
    check_idle(task)
    try:
        ticket = _stage(root, db, task) if body.get("removeFiles") is True else None
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"无法安全隔离任务目录，{exc}") from exc
    del db["tasks"][key]
    db["current"] = None
    return ticket


def rollback(ticket):
    if ticket is None:
        return
    try:
        _verify(ticket)
        require(not os.path.lexists(ticket.original), "原位置已有其他目录，不能覆盖")
        ticket.staged.rename(ticket.original)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"无法恢复任务目录，请保留隔离目录 {ticket.staged}。{exc}") from exc


def finish(ticket):
    if ticket is None:
        return None
    try:
        _verify(ticket)
        require(_snapshot(ticket.staged) == ticket.entries, "隔离后文件发生变化")
        # 子项先于父目录。只处理清单内的文件，后加入的文件会阻止目录清空。
        for relative, signature in reversed(ticket.entries.items()):
            path = ticket.staged / relative
            info = _stat(path)
            require(path.resolve(strict=True) == path and _signature(info) == signature,
                    "文件身份发生变化，已停止清理")
            if signature[2]:
                path.rmdir()
            else:
                path.unlink()
    except (OSError, RuntimeError, ValueError) as exc:
        return f"任务记录已删除，专属文件未完全清理，请检查 {ticket.staged}。{exc}"
    return None
