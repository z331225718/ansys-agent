"""工作台本地 JobQueue 面板。配置和密文不进入任务记录，验证连接只走只读接口。"""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

import capacity
from evidence import require
from jq_client import Client, normalize_server
import queue_vault


CONFIG = "jobqueue.local.json"
POLICY = "capacity.local.json"
VAULT = "jobqueue.token.local.dpapi"
# 保留无密钥标记以区别旧手写配置。换服后旧 CLI 进程中的令牌不能自动发送给新服务器。
NO_TOKEN = b"no-saved-token\n"
DEFAULTS = dict(server="", queue="normal", solverVersion="2026.1", allowReal=False, timeoutSec=3600)
STALE = "队列配置已变化，请重新打开配置面板核对"


def _file(path):
    try:
        require(path.is_absolute() and path.parent.resolve() == path.parent, "配置目录不可为链接")
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "配置必须是独立的普通文件")
        require(info.st_size <= 65536, "队列配置或凭据文件过大，请检查记录目录")
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except (OSError, RuntimeError):
        raise ValueError("无法读取队列配置，请检查记录目录和文件权限") from None


def _files(root):
    return {name: _file(root / name) for name in (CONFIG, POLICY, VAULT)}


def _stamp(files):
    digest = hashlib.sha256()
    for value in files.values():
        digest.update(b"-" if value is None else hashlib.sha256(value).hexdigest().encode("ascii"))
    return digest.hexdigest()


def stamp(root):
    return _stamp(_files(root))


def _config(raw):
    require(isinstance(raw, dict) and raw.keys() <= DEFAULTS.keys(),
            "队列配置字段不正确，请单独设置令牌")
    config = {**DEFAULTS, **raw}
    config["server"] = normalize_server(config["server"])
    version = config["solverVersion"]
    require(config["queue"] in ("high", "normal", "batch") and isinstance(version, str)
            and re.fullmatch(r"20[0-9]{2}\.[12]", version) and type(config["allowReal"]) is bool,
            "请核对队列、求解器版本和授权配置")
    timeout = config["timeoutSec"]
    require(type(timeout) is int and 60 <= timeout <= 86400, "求解执行时限应为 60 至 86400 秒")
    return config


def _json(data):
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise ValueError("配置文件格式无效，请核对 JSON") from None


def settings(root):
    raw = _file(root / CONFIG)
    require(raw is not None, "请先配置 JobQueue 或在记录目录创建 jobqueue.local.json")
    return _config(_json(raw))


def _view(root, files):
    warnings = []
    config, policy = DEFAULTS.copy(), capacity.validate_policy({})
    if files[CONFIG] is not None:
        try:
            config = _config(_json(files[CONFIG]))
        except ValueError:
            warnings.append("jobqueue.local.json 无效，保存会覆盖原队列配置。")
    invalid_policy = False
    if files[POLICY] is not None:
        try:
            policy = capacity.validate_policy(_json(files[POLICY]))
        except ValueError:
            invalid_policy = True
            warnings.append("capacity.local.json 无效，已显示默认预算，保存会覆盖原配额。")
    blob = files[VAULT]
    saved = False
    notice = ""
    if blob not in (None, NO_TOKEN):
        try:
            queue_vault.reveal(root, config["server"], blob)
            saved = True
        except ValueError:
            notice = "当前用户或服务器无法使用原凭据，请重新输入或清除令牌。"
    return dict(config=config, policy=policy, tokenSaved=saved, vaultAvailable=queue_vault.available(),
                stamp=_stamp(files), configured=bool(config["server"]), warning="".join(warnings),
                tokenWarning=notice, invalidPolicy=invalid_policy)


def read(root):
    return _view(root, _files(root))


def saved_token(root, server):
    server = normalize_server(server)
    require(settings(root)["server"] == server, "服务器地址已变化，请核对 JobQueue 配置")
    blob = _file(root / VAULT)
    require(blob not in (None, NO_TOKEN), "请先在配置面板保存当前服务器的令牌")
    return queue_vault.reveal(root, server, blob)


def dispatch_token(root, server):
    """仅用于原有本机调度 CLI。面板与托管调度不读取环境中的令牌。"""
    blob = _file(root / VAULT)
    if blob not in (None, NO_TOKEN):
        return saved_token(root, server)
    bound = os.environ.get("VIA_JOBQUEUE_SERVER")
    if bound is not None or blob == NO_TOKEN:
        require(bound and normalize_server(bound) == server,
                "请保存当前服务器的令牌，或同时设置匹配的 VIA_JOBQUEUE_SERVER 和 VIA_JOBQUEUE_TOKEN")
    return os.environ.get("VIA_JOBQUEUE_TOKEN", "")


def _form(body, files):
    require(body.get("stamp") == _stamp(files), STALE)
    raw = body.get("config")
    require(isinstance(raw, dict) and raw.keys() == DEFAULTS.keys(), "请完整填写 JobQueue 配置")
    config = _config(raw)
    token, clear = body.get("token", ""), body.get("clearToken", False)
    require(isinstance(token, str) and re.fullmatch(r"[!-~]{0,4096}", token), "令牌格式无效")
    require(type(clear) is bool and not (token and clear), "请只选择更新或清除令牌")
    return config, token, clear


def probe(root, body):
    """锁外探测，仅向用户填写的地址发送新令牌或发给同一地址的已存令牌。"""
    files = _files(root)
    config, token, clear = _form(body, files)
    require(not clear, "清除令牌后请先输入新令牌再测试连接")
    server = config["server"]
    if not token:
        require(files[VAULT] not in (None, NO_TOKEN), "请先输入当前服务器的令牌再测试连接")
        token = saved_token(root, server)
    require(stamp(root) == body["stamp"], STALE)
    result = Client(server, token, timeout=5).probe()
    require(stamp(root) == body["stamp"], STALE)
    return result


def _replace(path: Path, data: bytes | None):
    if data is None:
        path.unlink()
        return
    fd, filename = tempfile.mkstemp(dir=path.parent)
    temp = Path(filename)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _commit(root, before, updates):
    """先落密文，最后切换服务器。任何单文件失败均恢复已更改的文件。"""
    applied = []
    try:
        with capacity.edit_policy(root) if POLICY in updates else nullcontext():
            require(_files(root) == before, STALE)
            for name, data in updates.items():
                path = root / name
                require(_file(path) == before[name], STALE)
                try:
                    _replace(path, data)
                except OSError:
                    raise ValueError("保存失败，已保留原配置，请检查目录权限和文件占用") from None
                applied.append(name)
    except ValueError:
        recovered = True
        for name in reversed(applied):
            try:
                path = root / name
                require(_file(path) == updates[name], STALE)
                _replace(path, before[name])
            except (OSError, ValueError):
                recovered = False
        require(recovered, "队列配置恢复不完整，请核对记录目录后再派发")
        raise


def _encode(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def save(root, db, body, *, scheduler_running=False):
    """由工作台持记录锁调用。此入口只更改配置，不派发或授权任务。"""
    before = _files(root)
    config, token, clear = _form(body, before)
    raw = body.get("policy")
    require(isinstance(raw, dict) and raw.keys() == capacity.DEFAULTS.keys() and all(
        isinstance(raw[k], dict) and raw[k].keys() == v.keys() for k, v in capacity.DEFAULTS.items()),
        "请完整填写资源配额")
    policy = capacity.validate_policy(raw)
    old = _view(root, before)
    change_config = config != old["config"]
    change_policy = policy != old["policy"] or old["invalidPolicy"]
    if scheduler_running:
        require(not change_config and not token and not clear,
                "请先停止本机优化调度，等待当前轮询结束后再保存；本机并发预算可单独调整")
    if change_config:
        require(not any(not j.get("closed") for j in db.get("queueJobs", {}).values())
                and not any(not p.get("settled") for p in db.get("optimizations", {}).values()),
                "仍有未收尾作业或优化授权，请先收尾。可单独更新当前服务器的令牌或调整本机并发预算。")

    updates = {}
    if token:
        updates[VAULT] = queue_vault.protect(root, config["server"], token)
    elif clear or config["server"] != old["config"]["server"]:
        updates[VAULT] = NO_TOKEN
    else:
        require(not old["tokenWarning"], old["tokenWarning"])
    if change_policy:
        updates[POLICY] = _encode(policy)
    if change_config:
        updates[CONFIG] = _encode(config)
    _commit(root, before, updates)
    return read(root)
