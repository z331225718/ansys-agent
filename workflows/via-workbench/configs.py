"""过孔工作台的离线配置。原始 XML 按文件内容留档，快照由随附预检器按有效值生成。"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import threading
from xml.etree import ElementTree as ET


MAX_BYTES = 4 * 1024 * 1024
_LOCK = threading.RLock()
_SOURCE = "config-source.json"
_PREVIOUS = object()  # CLI helpers may explicitly reuse a prior local binding.
_HISTORY = "config-history"


def _skill_dir():
    # 只从仓库随附的技能加载，任务目录、工程目录和当前工作目录均不参与模块搜索。
    here = Path(__file__).resolve().parent
    for root in (here.parent, here.parent.parent):
        folder = root / ".agents" / "skills" / "hfss-via-optimization"
        if (folder / "check_config.py").is_file() and (folder / "config.example.xml").is_file():
            return folder
    raise ValueError("未找到随附的过孔优化配置预检器及 XML 模板。")


def template_path() -> Path:
    return _SKILL / "config.example.xml"


_SKILL = _skill_dir()
_spec = importlib.util.spec_from_file_location("_via_config_checker", _SKILL / "check_config.py")
_checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_checker)


def _read(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("配置文件大小不能超过 4 MB。")
    return data


def _validate(data):
    """只校验准备保存的那一份字节，结构错误时不替换原文件。"""
    if not isinstance(data, bytes) or not data or len(data) > MAX_BYTES:
        raise ValueError("配置文件不能为空，大小不能超过 4 MB。")
    # 旧版预检器只核对解码结果。新版本在 parse_xml 里统一检查原字节及编码声明。
    if not hasattr(_checker, "check_encoding"):
        declaration = re.match(rb"""(?:\xef\xbb\xbf)?<\?xml\s+[^?]*?\bencoding\s*=\s*["']([^"']+)["']""", data)
        if b"\x00" in data or (declaration and declaration[1].lower() not in (b"utf-8", b"utf8")):
            raise ValueError("请用 UTF-8 保存优化配置，并核对 XML 首行的编码声明。")
    try:
        nodes = _checker.parse_xml(data)
    except (ET.ParseError, UnicodeError) as exc:
        raise ValueError(f"无法读取 UTF-8 XML 配置。{exc}") from exc
    if not any(nodes.get(node) for _, node, _ in _checker.FIELDS.values()):
        raise ValueError("没有可识别的优化参数，请从 config.example.xml 开始填写。")
    values, errors = _checker.validate(nodes)
    warnings = _checker.collect_warnings(nodes, values) if hasattr(_checker, "collect_warnings") else []
    return values, errors, warnings


def _replace(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _bind(task_dir, source, path):
    info = {"source": source, "path": str(path.absolute())}
    _replace(task_dir / _SOURCE, json.dumps(info, ensure_ascii=False).encode("utf-8"))


def _archive_xml(task_dir, data):
    if hasattr(_checker, "archive_xml"):
        _checker.archive_xml(task_dir, data)
        return
    # 兼容仍使用旧版独立预检器的工作台。
    path = task_dir / _HISTORY / (hashlib.sha256(data).hexdigest() + ".xml")
    if not path.exists():
        _replace(path, data)
    elif _read(path) != data:
        raise ValueError("配置原文存档与摘要不一致，请核对历史文件")


def _locate(task_dir, model):
    # An explicitly passed None means no current project grant. A stored binding
    # cannot extend a revoked grant or follow a different model after rework.
    use_bound = model is _PREVIOUS
    if use_bound:
        model = None
    marker = task_dir / _SOURCE
    if marker.is_file():
        info = json.loads(marker.read_bytes())
        if info["source"] == "uploaded":
            return "uploaded", task_dir / "config.xml"
        path = Path(info["path"])
        if info["source"] != "model" or not path.is_absolute() or path.name not in ("config.xml", "config.xlsx"):
            raise ValueError("配置文件来源记录无效，请重新导入正式配置。")
        # 旧版的来源记录仍指向原工程目录，只查找同目录的 XML，保留原文件。
        path = path.with_name("config.xml")
        if use_bound or model is not None and path == model.absolute().with_name("config.xml"):
            if path.is_symlink():
                raise ValueError("请使用工程目录内的普通配置文件，不接受链接。")
            return "model", path
    if model is not None and model.with_name("config.xml").is_symlink():
        model = None
    path = _checker.discover(task_dir, model)
    if path is None:
        return "missing", None
    source = "uploaded" if path.parent == task_dir else "model"
    _bind(task_dir, source, path)
    return source, path


def _compare(task_dir, result):
    """只读比较最新一次冻结的有效值，不把上个版本的编号用于已修改的配置。"""
    history = task_dir / _HISTORY
    log = history / "events.jsonl"
    if not log.is_file():
        return
    previous = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["id"]
    if not re.fullmatch("[0-9a-f]{64}", previous):
        raise ValueError("上次配置记录编号无效。")
    raw = (history / f"{previous}.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != previous:
        raise ValueError("上次配置快照内容与编号不一致。")
    old = json.loads(raw)
    if not isinstance(old, dict):
        raise ValueError("上次配置快照内容无效。")
    changed = [k for k in _checker.FIELDS if old.get(k) != result["values"].get(k)]
    result["changed"] = changed
    result["impacts"] = [msg for group, msg in _checker.IMPACTS.items()
                         if any(_checker.FIELDS[k][0] == group for k in changed)]
    if not changed:
        result["snapshot"] = previous


def _inspect(task_dir, model, freeze, expected_hash=None):
    result = dict(ready=False, source="missing", preview=False, filename="", path="", values={},
                  errors={}, warnings=[], hash="", snapshot="", changed=[], impacts=[])
    try:
        source, path = _locate(task_dir, model)
        if path is None or not path.is_file():
            result.update(preview=True, filename=template_path().name)
            result["values"], result["errors"], result["warnings"] = _validate(_read(template_path()))
            if path is not None:
                result["errors"]["配置文件"] = [f"已绑定的配置文件不存在，请恢复 {path} 或重新导入。"]
            return result
        result.update(source=source, filename=path.name, path=str(path.absolute()))
        data = _read(path)
        result["hash"] = hashlib.sha256(data).hexdigest()
        if expected_hash is not None and result["hash"] != expected_hash:
            raise ValueError("配置文件已变化，请重新核对后再冻结。")
        result["values"], result["errors"], result["warnings"] = _validate(data)
        if not result["errors"]:
            _compare(task_dir, result)
            if freeze:
                if hasattr(_checker, "archive_xml"):
                    record = _checker.snapshot(task_dir, result["values"], xml=data)
                else:
                    _archive_xml(task_dir, data)
                    record = _checker.snapshot(task_dir, result["values"])
                result.update(snapshot=Path(record["path"]).stem, changed=record["changed"],
                              impacts=record["impacts"])
            result["ready"] = True
    except (OSError, ValueError, LookupError, TypeError) as exc:
        detail = (str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError)
                  else "无法读取或保存配置，请检查文件、来源记录以及快照历史。")
        result.update(ready=False, snapshot="", errors={"配置文件或历史记录": [detail]})
    return result


def inspect_config(task_dir: Path, model: Path | None = _PREVIOUS) -> dict:
    """锁定首次发现的正式配置来源，此后每次重读，缺少配置时仅预览示例。"""
    with _LOCK:
        return _inspect(task_dir, model, False)


def freeze_config(task_dir: Path, model: Path | None = _PREVIOUS, *, expected_hash: str | None = None) -> dict:
    """重新预检，只冻结有效的正式配置。可传入用户最近核对的文件哈希。"""
    with _LOCK:
        return _inspect(task_dir, model, True, expected_hash)


def import_config(task_dir: Path, filename: str, data: bytes, *, model=_PREVIOUS) -> dict:
    """导入时忽略客户端路径。允许待补字段，文件结构错误则保留上一份正式配置。"""
    name = filename.strip().casefold() if isinstance(filename, str) else ""
    if not name.endswith(".xml") or name.endswith(".example.xml"):
        raise ValueError("请将填写后的示例另存为 config.xml，上传正式 XML 配置文件。")
    _validate(data)
    with _LOCK:
        target = task_dir / "config.xml"
        try:
            source, bound = _locate(task_dir, model)
            for previous in {bound, target}:
                if previous is None or not previous.is_file():
                    continue
                old = _read(previous)
                if old != data:
                    _archive_xml(task_dir, old)
            # 先绑定任务目录。如文件被占用导致替换失败，恢复此前的来源。
            if source != "uploaded":
                _bind(task_dir, "uploaded", target)
            try:
                _replace(target, data)
            except OSError:
                if source == "model":
                    _bind(task_dir, source, bound)
                elif source == "missing":
                    (task_dir / _SOURCE).unlink(missing_ok=True)
                raise
        except (OSError, LookupError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("无法保存配置文件，请检查任务目录和配置记录，并关闭正在编辑的文件。") from exc
        return _inspect(task_dir, None, False)
