"""本机源板上传与独立原生作业。调用方持有记录锁并负责保存 db。"""
from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid

from evidence import require, text
from boards import check_width, cut_target
from project_paths import resolve_project, storage_available, storage_root, task_folder_name


CHUNK = 3 * 1024 * 1024
MAX_BOARD = 8 * 1024**3
START_GRACE = 60


def _id(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value), "记录编号无效")
    return value


def _local(root, *parts):
    path = root.joinpath(*parts)
    require(path.is_relative_to(root) and ".." not in path.parts and path.resolve() == path,
            "工作台路径包含链接或超出记录目录")
    return path


def _board(root, key):
    return _local(root, "boards", _id(key))


def _route(root, key):
    return _local(root, "upload-routes", _id(key) + ".json")


def _cut(root, task, job):
    return _local(root, "tasks", task_folder_name(task), "cuts", _id(job))


def _write(path, value):
    # Single publisher per file. A poll can see either no result or a complete result.
    tmp = path.with_suffix(".tmp")
    with tmp.open("xb") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
    tmp.replace(path)


def _sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _source(folder, filename):
    return _local(folder, "source" + Path(filename).suffix.lower())


def _begin(root, db, body):
    fields = {}
    for key, label in (("project", "项目名称"), ("name", "板次名称")):
        value = text(body, key, label)
        require(len(value) <= 120, f"{label}最长 120 字")
        fields[key] = value
    filename = body.get("filename")
    require(isinstance(filename, str) and len(filename) <= 255
            and re.fullmatch(r'[^/\\:*?"<>|\x00-\x1f]+\.(brd|mcm)', filename, re.I),
            "请选择单个本机 .brd 或 .mcm 文件，只需文件名")
    size = body.get("size")
    require(type(size) is int and 0 < size <= MAX_BOARD, "请选择非空且不超过 8 GiB 的源文件")
    fields["projectPath"] = resolve_project(root, db, fields["project"], body.get("projectPath"))
    key = uuid.uuid4().hex[:16]
    require(key not in db.get("retiredBoardIds", {}), "板次编号冲突，请重新上传")
    folder = _board(Path(fields["projectPath"]), key)
    folder.mkdir(parents=True)
    _source(folder, filename).touch(exist_ok=False)
    _write(folder / "upload.json", dict(fields, filename=filename, size=size,
                                        projectGeneration=db.get("projectGenerations", {}).get(fields["project"], 0),
                                        origin=dict(boardId=db.get("boardId"), current=db.get("current"))))
    # 分块请求只需上传编号。只在记录目录保存小型路由，服务重启仍可续传。
    route = _route(root, key)
    route.parent.mkdir(exist_ok=True)
    _write(route, fields)
    return key


def _receive(root, db, body):
    key = _id(body.get("uploadId"))
    # On Windows two differently cased IDs would otherwise name the same upload.
    require(re.fullmatch(r"[0-9a-f]{16}", key), "上传编号无效")
    require(key not in db.get("retiredBoardIds", {}), "板次记录已删除，请重新导入源板")
    route = _route(root, key)
    # 兼容旧版已开始但还未提交的上传。
    fields = {}
    if route.is_file():
        fields = json.loads(route.read_bytes())
        require(isinstance(fields, dict) and all(isinstance(fields.get(k), str) and fields[k]
                for k in ("project", "projectPath", "name")), "上传目录记录不完整，请重新上传")
    folder = _board(storage_root(root, fields), key)
    info = _local(folder, "upload.json")
    require(key not in db["boards"] and info.is_file(), "上传编号无效或已经接收")
    meta = json.loads(info.read_bytes())
    require(isinstance(meta, dict) and meta.get("projectPath") == fields.get("projectPath")
            and all(meta.get(k) == v for k, v in fields.items()), "上传项目目录或板次已变化，请重新上传")
    origin = meta.pop("origin", None)
    # 删除项目时使其尚未结束的分块上传失效。旧版上传默认为第 0 代。
    require(meta.pop("projectGeneration", 0) == db.get("projectGenerations", {}).get(meta["project"], 0),
            "项目记录已删除，请重新导入源板")
    source = _source(folder, meta["filename"])
    stat = source.stat()
    require(source.is_file() and stat.st_nlink == 1, "源文件异常，请重新上传")
    if body["action"] == "boardOffset":
        return {"revision": db["revision"], "offset": stat.st_size}
    if body["action"] == "boardChunk":
        offset, encoded = body.get("offset"), body.get("data")
        require(type(offset) is int and offset == stat.st_size, "文件分块偏移不匹配，请按顺序上传")
        require(isinstance(encoded, str) and 0 < len(encoded) <= 4 * CHUNK // 3, "每块须为非空且不超过 3 MiB")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError as exc:
            raise ValueError("文件分块 base64 格式错误") from exc
        end = offset + len(raw)
        require(raw and end <= meta["size"], "文件分块超出声明的大小")
        with source.open("ab") as stream:
            stream.write(raw)
        return {"revision": db["revision"], "offset": end}
    require(stat.st_size == meta["size"], "文件尚未完整接收")
    if fields:
        # 上传过程中另一窗口可能已注册同名项目或占用同一目录。
        resolve_project(root, db, fields["project"], fields["projectPath"])
    board = dict(meta, id=key, source=str(source), sha256="", aedb="", netCount=0, pinCount=0,
                 design="", layers=[], bounds=[])
    db["boards"][key] = board
    _import(root, board)
    # 上传过程中可能在另一个窗口选了任务或源板。后台完成只登记，不切走。
    if db.get("current") is None and origin == dict(boardId=db.get("boardId"), current=None):
        db["boardId"] = key


def _start(job, request, record):
    job.mkdir(parents=True)
    _write(job / "request.json", request)
    record.update(jobId=job.name, error="")
    try:
        with (job / "worker.log").open("xb") as log:
            script = Path(__file__).resolve()
            proc = subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-u", str(script), str(job)],
                                    cwd=script.parent, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=proc.wait, daemon=True).start()
    except OSError as exc:
        record.update(status="failed", error=f"无法启动本机 Python 进程，{exc}")
        _write(job / "result.json", {"error": record["error"]})


def _request(board):
    return {k: board[k] for k in ("id", "filename", "size", "sha256")}


def _import(root, board):
    folder = _board(storage_root(root, board), board["id"])
    board.update(status="importing")
    _start(folder / uuid.uuid4().hex[:16], dict(_request(board), kind="import"), board)


def _start_cut(root, db, board, body):
    tid = _id(body.get("id"))
    task = db["tasks"].get(tid)
    require(task and tid == db.get("current") and task.get("boardId") == board["id"]
            and board["status"] == "ready" and task.get("sourceSha256") == board["sha256"],
            "请核对当前目标与源板版本")
    require(task["mode"] == "active" and task["phase"] == 0 and not task["steps"], "请返回局部裁剪阶段")
    old = task.get("cut")
    require(not old or old["status"] == "failed", "已发起裁剪，请勿重复操作")
    project_root = storage_root(root, board)
    require(storage_root(root, task) == project_root, "目标和源板的项目目录不一致")
    target = cut_target(task)
    request = dict(_request(board), kind="cut", target=target, aedb=board["aedb"],
                   importId=board["jobId"], aedbSha256=board["aedbSha256"])
    cut = dict(status="running", verified=False, evidence="", aedb="", bbox=target["bbox"], boardId=board["id"],
               traceWidthMm=target.get("traceWidthMm", ""))
    _start(_cut(project_root, task, uuid.uuid4().hex[:16]), request, cut)
    if old:
        task.setdefault("cutHistory", []).append(old)
    task["cut"] = cut


def action(root: Path, db: dict, body: dict):
    """Begin/Chunk 只持久化暂存文件，其他变更由 Workbench 写入新修订。"""
    try:
        op = body["action"]
        if op == "boardBegin":
            return {"revision": db["revision"], "uploadId": _begin(root, db, body)}
        boards = db.setdefault("boards", {})
        if op in ("boardChunk", "boardOffset", "boardFinish"):
            return _receive(root, db, body)
        board = boards.get(_id(body.get("boardId")))
        require(board, "找不到这一版源板")
        if op == "boardRetry":
            require(board["status"] == "failed", "仅失败的导入可重试")
            _import(root, board)
        elif op == "boardCut":
            _start_cut(root, db, board, body)
        else:
            raise ValueError("未知源板操作")
    except OSError as exc:
        raise ValueError(f"本机文件操作失败，{exc}") from exc


@lru_cache(maxsize=1)
def _parse_index(data):
    # Index consumers are read-only. Cache by content so replacing a file cannot
    # bypass the digest check, even with preserved timestamps.
    return json.loads(data)


def load_index(root: Path, board: dict) -> dict:
    try:
        folder = _board(storage_root(root, board), board["id"])
        data = _local(folder, _id(board.get("jobId")), "index.json").read_bytes()
        require(hashlib.sha256(data).hexdigest() == board.get("indexSha256"), "源板索引已变化，请重新导入")
        return _parse_index(data)
    except OSError as exc:
        raise ValueError(f"读取源板索引失败，{exc}") from exc


def cut_request(root: Path, task: dict) -> dict:
    """从该任务的当前裁剪作业中回读发起时的目标，不接受客户端指定的文件名。"""
    try:
        job = _cut(storage_root(root, task), task, task["cut"]["jobId"])
        request = json.loads(_local(job, "request.json").read_bytes())
        require(isinstance(request, dict) and request.get("kind") == "cut", "裁剪作业请求无效")
        return request
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        raise ValueError(f"无法回读裁剪作业请求，{exc}") from exc


def _aedb(job, value):
    path = Path(value)
    parent = _local(job, "output")
    definition = _local(parent, path, "edb.def")
    require(path.is_absolute() and path.is_relative_to(parent) and path.suffix.lower() == ".aedb"
            and definition.is_file() and definition.stat().st_size > 0 and definition.stat().st_nlink == 1,
            "未找到本次作业目录内独立的 AEDB/edb.def")
    return path


def prepare_native_runtime(project: Path, *, desktop=False) -> Path | None:
    """仅由独立的 Windows 原生子进程在导入 Ansys 前调用。"""
    config = Path(__file__).with_name("native-runtime.local.json")
    if sys.platform != "win32" or not config.is_file():
        return None
    settings = json.loads(config.read_bytes())
    projects = settings.get("projects") if isinstance(settings, dict) else None
    require(isinstance(projects, list) and all(isinstance(p, str) and Path(p).is_absolute()
                                             for p in projects),
            "native-runtime.local.json 的 projects 应为项目绝对路径列表")
    if project not in map(Path, projects):
        return None

    value = settings.get("runtime")
    require(isinstance(value, str) and not re.search(r"['\x00-\x1f]", value),
            "请指定不含单引号或控制字符的 runtime 目录")
    root = Path(value)
    require(root.is_absolute() and root.parent != root and not value.startswith(("//", "\\\\"))
            and root.resolve() == root and not root.is_relative_to(project)
            and not project.is_relative_to(root), "runtime 须为独立于项目的本机绝对目录，不能使用盘根、共享路径或链接")
    if desktop:
        host = os.environ.get("COMPUTERNAME", "").lower()
        require(re.fullmatch(r"[a-z0-9_.-]+", host), "无法确定本机 AEDT 配置文件名")

    root.mkdir(parents=True, exist_ok=True)
    runtime = Path(tempfile.mkdtemp(prefix="job-", dir=root))
    roaming = runtime / "Roaming"
    (roaming / "Ansys").mkdir(parents=True)
    env = dict(APPDATA=str(roaming), TEMP=str(runtime), TMP=str(runtime), TMPDIR=str(runtime))
    if desktop:
        # AEDT 2026.1 在启动 gRPC 前读取自己的临时目录，单独设置 TEMP 不够。
        profile = runtime / "private"
        config_dir = profile / "Documents/Ansoft/ElectronicsDesktop2026.1/config"
        config_dir.mkdir(parents=True)
        (config_dir / (host + ".cfg")).write_text(
            "$begin 'Config'\n\ttempdirectory='" + runtime.as_posix() + "'\n$end 'Config'\n",
            encoding="utf-8")
        env.update(USERPROFILE=str(profile), HOME=str(profile))
    os.environ.update(env)
    tempfile.tempdir = None
    return runtime


def _run(job, request, result):
    """仅在子进程中加载 PyEDB、读写整板和处理大索引。"""
    importing = request["kind"] == "import"
    root = job.parents[2 if importing else 3]
    prepare_native_runtime(root)
    folder = _board(root, request["id"])
    source = _source(folder, request["filename"])
    digest = _sha(source)
    require(source.stat().st_size == request["size"] and request["sha256"] in ("", digest),
            "原始文件已变化，请重新导入为新板次")
    output = job / "output"
    output.mkdir()
    if importing:
        result["sha256"] = digest
        from board_native import import_board
        native = import_board(source, output)
        aedb = _aedb(job, native["aedb"])
        index = native["index"]
        nets, bounds = index["nets"], index["bounds"]
        count = sum(map(len, nets.values()))
        require(nets and count and index["layers"] and index["design"] and len(bounds) == 4
                and all(math.isfinite(x) for x in bounds)
                and bounds[0] < bounds[2] and bounds[1] < bounds[3], "整板回读的网络、引脚、层或范围不完整")
        _write(job / "index.json", index)
        require(_sha(source) == digest, "转换过程中原始文件已变化，请重新导入")
        result.update(aedb=str(aedb), aedbSha256=_sha(aedb / "edb.def"), netCount=len(nets), pinCount=count,
                      indexSha256=_sha(job / "index.json"), bounds=bounds, design=index["design"], layers=index["layers"])
    else:
        require(request["kind"] == "cut", "未知原生操作")
        whole = _aedb(_local(folder, _id(request["importId"])), request["aedb"])
        require(_sha(whole / "edb.def") == request["aedbSha256"], "整板 AEDB 已变化，请重新导入")
        from board_native import cut_board
        native = cut_board(whole, output, request["target"])
        aedb = _aedb(job, native["aedb"])
        require(native.get("verified") is True and isinstance(native.get("evidence"), str)
                and native["evidence"].strip(), "局部 AEDB 回读证据不完整")
        require(_sha(source) == digest and _sha(whole / "edb.def") == request["aedbSha256"],
                "裁剪过程中原始文件或整板 AEDB 已变化，请重新导入")
        result.update(aedb=str(aedb), aedbSha256=_sha(aedb / "edb.def"), verified=True,
                      evidence=native["evidence"])
        check_width(request["target"], native)
        for key in ("bounds", "copperCounts", "traceWidth"):
            if key in native:
                result[key] = native[key]


def _acquire(lease, wait):
    # A kernel-held lock survives host restarts and is released even on native crashes.
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(lease.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lease, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))


def _worker(job):
    with (job / "lease").open("a+b") as lease:
        _acquire(lease, True)
        if (job / "result.json").exists() or (job / "started").exists():
            return
        (job / "started").touch(exist_ok=False)
        result = {}
        try:
            _run(job, json.loads((job / "request.json").read_bytes()), result)
        except Exception as exc:
            traceback.print_exc()
            result["error"] = f"{type(exc).__name__} · {exc}"[:2000]
        _write(job / "result.json", result)


def _poll(root, record, task=None):
    try:
        root = storage_root(root, task if task is not None else record)
        job = (_cut(root, task, record["jobId"]) if task is not None
               else _local(_board(root, record["id"]), _id(record["jobId"])))
        with _local(job, "lease").open("a+b") as lease:
            try:
                _acquire(lease, False)
            except (BlockingIOError, PermissionError):
                return False
            path = _local(job, "result.json")
            if not path.exists():
                age = time.time() - (job / "request.json").stat().st_mtime
                if not (job / "started").exists() and age < START_GRACE:
                    return False
                _write(path, {"error": f"本机进程中断或未启动，请查看 {job / 'worker.log'} 并重试"})
            result = json.loads(path.read_bytes())
            if result.get("error"):
                record.update(status="failed", error=result["error"])
                if result.get("sha256"):
                    record["sha256"] = result["sha256"]
            else:
                _aedb(job, result["aedb"])
                if record["status"] == "running":
                    require(result["verified"] is True and result["evidence"].strip(), "缺少裁剪回读证据")
                    keys = ("aedb", "aedbSha256", "verified", "evidence")
                    if "traceWidth" in result:
                        keys += ("traceWidth",)
                else:
                    require(_local(job, "index.json").is_file(), "缺少整板索引")
                    keys = ("sha256", "aedb", "aedbSha256", "indexSha256", "netCount", "pinCount",
                            "bounds", "design", "layers")
                record.update({key: result[key] for key in keys}, status="ready")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        record.update(status="failed", error=f"无法回读本机作业，{exc}")
    return True


@lru_cache(maxsize=256)
def _preview_digest(path, fingerprint):
    # 仅用于轮询。复核入账前总是重新读取文件，不信任缓存或时间戳。
    return _sha(path)


def check_copy(root, task, *, reviewing=False):
    cut = task["cut"]
    try:
        model = _aedb(_cut(storage_root(root, task), task, cut["jobId"]), cut["aedb"])
        path = model / "edb.def"
        if reviewing:
            digest = _sha(path)
        else:
            stat = path.stat()
            digest = _preview_digest(path, (stat.st_dev, stat.st_ino, stat.st_size,
                                            stat.st_mtime_ns, stat.st_ctime_ns))
        require(digest == cut.get("aedbSha256"), "edb.def 摘要已变化")
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        cut.update(status="failed", verified=False,
                   error=f"局部副本不可用，{exc}。请按原框重新裁剪或调整范围，旧记录将保留。")
        return False
    return True


def refresh(root: Path, db: dict) -> bool:
    changed = False
    for board in db.get("boards", {}).values():
        if board.get("status") == "importing" and storage_available(root, board):
            changed |= _poll(root, board)
    for task in db.get("tasks", {}).values():
        cut = task.get("cut")
        if not cut or cut["status"] not in ("running", "ready"):
            continue
        if cut["status"] == "ready" and (task["phase"] != 0 or task["steps"]):
            continue
        if not storage_available(root, task):
            continue
        if cut["status"] == "running":
            changed |= _poll(root, cut, task)
        if cut["status"] == "ready" and task["phase"] == 0 and not task["steps"]:
            changed |= not check_copy(root, task)
    return changed


if __name__ == "__main__":
    job = Path(sys.argv[1])
    require(job.resolve(strict=True) == job, "作业目录包含链接或已改变")
    _worker(job)
