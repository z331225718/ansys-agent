"""项目目录只在人工创建项目时指定，以后的操作均从已保存的记录取值。"""
from __future__ import annotations

import os
from pathlib import Path
import re

from evidence import require


def task_name(raw):
    """任务名原样用作一个目录分量。拒绝非法名称，避免替换字符导致重名。"""
    require(isinstance(raw, str) and raw.strip(), "请填写任务名称，创建后不能修改")
    require(not re.search(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]', raw),
            '任务名称不能含路径分隔符、控制字符或 < > : " | ? *')
    name = raw.strip()
    require(not name.endswith(".") and name.casefold() not in (".git", ".dsh")
            and not name.casefold().startswith(".remove-") and not name.casefold().endswith(".aedb"),
            "任务名称不能以句点结尾或使用保留目录名")
    require(not re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]",
                             name.split(".")[0].rstrip(), re.I), "任务名称不能使用系统设备名")
    require(len(name.encode("utf-16-le")) <= 510, "任务名称过长，请缩短至 255 个 UTF-16 代码单元以内")
    return name


def task_folder_name(record):
    """只使用创建时绑定的目录名。旧记录中的显示名称可能被改过，仍按原 ID 读取。"""
    key = record.get("id")
    require(isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", key), "任务编号无效")
    if record.get("taskFolder") is None:
        return key
    name = task_name(record["taskFolder"])
    require(name == record["taskFolder"] == record.get("name"), "任务名称与创建时的目录不一致")
    return name


def _overlap(a: Path, b: Path) -> bool:
    return a.is_relative_to(b) or b.is_relative_to(a)


def _directory(path: Path):
    try:
        require(path.resolve() == path, "项目目录不能包含链接或路径别名")
        require(not path.exists() or path.is_dir(), "项目目录已被文件占用")
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"无法核对项目目录，{exc}") from exc


def _checked(root: Path, raw: str) -> Path:
    require(isinstance(raw, str) and raw.strip(), "请填写项目目录的本机绝对路径")
    path = Path(raw)
    require(path.is_absolute() and path.parent != path and ".." not in path.parts
            and not raw.startswith(("//", "\\\\")), "项目目录须为本机绝对路径，不能使用盘根、共享路径或上级引用")
    for part in path.parts[1:]:
        require(not re.search(r'[:*?"<>|\x00-\x1f]', part) and not part.endswith((" ", "."))
                and part.casefold() not in {".dsh", ".git"}
                and not part.casefold().endswith(".aedb"), "请选择独立的项目目录，请勿使用 DSH 或 AEDB 内部目录")
    if os.name == "nt":
        import ctypes

        require(re.fullmatch("[a-zA-Z]:", path.drive)
                and ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6),
                "项目目录须位于可用的本机磁盘")
        for part in path.parts[1:]:
            require(not re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]",
                                     part.split(".")[0].rstrip(), re.I), "项目目录不能使用设备名")
        for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            if os.environ.get(name):
                require(not path.is_relative_to(os.environ[name]), "请勿将项目目录设在系统目录中")
    require(not _overlap(root, path), "项目目录须与工作台记录目录相互独立")
    _directory(path)
    for name in ("boards", "tasks"):
        _directory(path / name)
    return path


def storage_root(root: Path, record: dict) -> Path:
    """没有项目目录的旧记录继续在原处读取，已设置的目录不可回退。"""
    raw = record.get("projectPath")
    if raw in (None, ""):
        return root
    path = _checked(root, raw)
    require(path.is_dir(), f"项目目录不可用，请检查磁盘或恢复原目录 {path}")
    if "id" in record and "filename" not in record:
        # 配置预检和快照会直接使用任务目录，防止磁盘上的目录被替换成联接。
        folder = path / "tasks" / task_folder_name(record)
        _directory(folder)
        _directory(folder / "config-history")
    return path


def task_directory(root, record):
    base = storage_root(root, record)
    folder = base / "tasks" / task_folder_name(record)
    require(folder.is_relative_to(base) and folder.resolve() == folder, "任务目录不可用，请检查路径和链接")
    return folder


def storage_available(root: Path, record: dict) -> bool:
    """后台刷新遇到离线或重定向的项目时保持断点，主动操作仍由 storage_root 报错。"""
    try:
        storage_root(root, record)
    except (ValueError, OSError, RuntimeError):
        return False
    return True


def resolve_project(root: Path, db: dict, project: str, raw_path: str | None) -> str:
    """在记录锁内检查名称与目录的对应关系。只为新记录建目录，不搬迁旧板。"""
    require(raw_path is None or isinstance(raw_path, str), "请核对项目目录")
    requested = (raw_path or "").strip()
    records = [r for group in ("boards", "tasks") for r in db.get(group, {}).values()
               if r.get("projectPath")]
    existing = {Path(r["projectPath"]) for r in records if r.get("project", r.get("name")) == project}
    require(len(existing) <= 1, "同一项目已关联多个目录，请核对记录")
    if existing:
        saved = next(iter(existing))
        require(not requested or Path(requested) == saved, f"同名项目已绑定目录 {saved}，请沿用该目录")
        requested = str(saved)
    path = _checked(root, requested)
    require(not existing or path.is_dir(), f"项目目录不可用，请检查磁盘或恢复原目录 {path}")
    for record in records:
        if record.get("project", record.get("name")) != project:
            require(not _overlap(path, Path(record["projectPath"])), "项目目录与其他项目重叠，请选择独立目录")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"无法创建项目目录，{exc}") from exc
    return str(_checked(root, str(path)))
