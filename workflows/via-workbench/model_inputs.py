"""建模参数与附件。保存参数不推进原生步骤，导入 XML 也不读取其中指定的路径。"""
from __future__ import annotations

import base64
from hashlib import sha256
import math
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET

from evidence import require
from fast_setup import SERDES_112G
import layer_names


MAX_BYTES = 4 * 1024 * 1024
FILENAME = "model-inputs.xml"
FIELDS = {
    "cut": "model scope route",
    "stackup": "file",
    "drill": "signalMm groundMm backdrill toolMm stubMil toLayer",
    "copper": "mode nets reference",
    "component": "kind d1Um dmaxUm heightUm reference",
    "trace": "mode impedanceOhm reference pitchMil frequencyGHz trim",
    "setup": "mode setupName sweepName startGHz stopGHz stepMHz adaptiveGHz",
}
KEYS = tuple(FIELDS)
HINTS = {
    "cut": "已有局部工程位置。scope 为范围，route 为出线层，均可选。",
    "stackup": "file 仅填叠层 XML 文件名。另在工作台选择同名文件上传。",
    "drill": "信号孔、地孔主钻直径单位 mm，不适用填 na。backdrill 选 bottom/top/none。背钻时填刀径 mm、残桩 mil 和截止层。",
    "copper": "mode 选 keep/inspect/ground。等效接地需填区域网络和参考地。",
    "component": "kind 按端口形式选 bga/bump，与器件类别无关，均填参考地。bga 填 D1、Dmax 和高度，bump 填直径和高度，单位 μm。",
    "trace": "双 Edge。mode 选 existing/synthesize，均填阻抗 Ω 和参考层或网络。合成时填间距 mil、频率 GHz。trim 选 auto/keep。",
    "setup": "选填。留空保留已有设置，新任务默认 serdes112g。existing/custom 需指定设置和扫频名。custom 另填起止 GHz、步长 MHz、自适应 GHz（逗号分隔）。仅 Validate。",
}
CHOICES = {
    ("drill", "backdrill"): "bottom top none",
    ("copper", "mode"): "keep inspect ground",
    ("component", "kind"): "bga bump",
    ("trace", "mode"): "existing synthesize",
    ("trace", "trim"): "auto keep",
    ("setup", "mode"): "serdes112g existing custom",
}
NUMBERS = {
    "signalMm": "信号孔径", "groundMm": "地孔径", "toolMm": "背钻刀径", "stubMil": "残桩",
    "d1Um": "直径", "dmaxUm": "最大直径", "heightUm": "高度", "impedanceOhm": "阻抗",
    "pitchMil": "间距", "frequencyGHz": "频率", "startGHz": "起始频率", "stopGHz": "截止频率",
    "stepMHz": "扫频步长", "adaptiveGHz": "自适应频率",
}


def _xml(groups, board, template=False):
    root = ET.Element("viaModel", version="1")
    for key, fields in FIELDS.items():
        if key == "cut" and board:
            continue
        if template:
            root.append(ET.Comment(" " + HINTS[key] + " "))
        attrs = groups.get(key, {})
        names = ["mode"] if key == "setup" and attrs.get("mode") == "serdes112g" else fields.split()
        if key == "component" and "model" in attrs:
            names.insert(names.index("reference"), "model")  # 旧任务重选端口前保留原信息及字段顺序。
        ET.SubElement(root, key, {name: attrs.get(name, "") for name in names})
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True).decode() + "\n"


def _task_xml(task, groups):
    board = bool(task.get("boardId"))
    xml = _xml(groups, board)
    digest = task.get("modelInputsSha256")
    # 旧版模板自动写入空 model。仅当补回该空属性恰好还原已有摘要时保留它。
    if digest and sha256(xml.encode()).hexdigest() != digest and "model" not in groups.get("component", {}):
        legacy = _xml(dict(groups, component=dict(groups.get("component", {}), model="")), board)
        if sha256(legacy.encode()).hexdigest() == digest:
            return legacy
    return xml


def _filename(value):
    require(isinstance(value, str) and len(value) <= 255
            and re.fullmatch(r'[^/\\:*?"<>|\x00-\x1f\ud800-\udfff\ufffe\uffff]+\.xml', value, re.I),
            "请仅填写 XML 文件名，不含目录")
    return value


def _upload(body):
    name = _filename(body.get("filename"))
    data = body.get("data")
    require(isinstance(data, str) and 0 < len(data) <= 4 * ((MAX_BYTES + 2) // 3),
            "请选择非空且不超过 4 MiB 的 XML")
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError as exc:
        raise ValueError("请上传 Base64 编码的 UTF-8 XML 文件") from exc
    return name, raw, parse_xml(raw)


def parse_xml(raw):
    require(raw and len(raw) <= MAX_BYTES, "XML 文件不能超过 4 MiB")
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise ValueError("请使用 UTF-8 XML 文件") from exc
    require("\0" not in content and not re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", content, re.I),
            "XML 不允许 DTD、实体声明或空字符")
    encoding = re.match(r"""<\?xml\b[^>]*\bencoding\s*=\s*['"]([^'"]+)""", content, re.I)
    require(not encoding or encoding[1].lower() in ("utf-8", "utf8"), "请使用 UTF-8 XML 文件")
    try:
        return ET.fromstring(content)
    except ET.ParseError as exc:
        raise ValueError(f"XML 格式错误，{exc}") from exc


def stackup_counts(root, expected=None, *, source="BRD"):
    """BRD 索引的 signal_layers 包含信号及电源地导体。介质和图形层单独计数。"""
    require(not any(el.tag.startswith("{http://www.w3.org/2001/XInclude}") for el in root.iter()),
            "叠层 XML 不能引用外部文件")
    # Ansys Control can set its own namespace, then reset it with xmlns="" on Stackup.
    def named(el, label):
        return el.tag in (label, "{http://www.ansys.com/control}" + label)

    if named(root, "Control"):
        require(len(root) == 1 and named(root[0], "Stackup"), "请上传仅含叠层的 Ansys XML")
        root = root[0]
    require(named(root, "Stackup"), "请上传含 Stackup 的叠层 XML")
    groups = [group for group in root if named(group, "Layers")]
    require(len(groups) == 1, "叠层 XML 需要唯一的 Layers 层表")
    layers = list(groups[0])
    require(all(named(layer, "Layer") for layer in layers), "叠层 XML 的 Layers 含无法识别的层条目")
    require(layers and all(el.get("Name", "").strip() for el in layers), "叠层 XML 需要包含有名称的 Layer")
    types = [el.get("Type", "").strip().casefold() for el in layers]
    require(all(types), "叠层 XML 存在未声明 Type 的层，无法核对导体层数")
    names = [el.get("Name").strip().casefold() for el, kind in zip(layers, types)
             if kind in ("conductor", "signal", "dielectric")]
    require(len(names) == len(set(names)), "叠层 XML 的物理层名称重复，请核对层表")
    signal = types.count("conductor") + types.count("signal")
    dielectric = types.count("dielectric")
    require(signal, "叠层 XML 未找到导体层，请核对 Layer 的 Type（conductor 或 signal）")
    if expected is not None:
        require(type(expected) is int and expected > 0, f"无法确认{source}导体层数，请核对源板版次和索引")
        require(signal == expected,
                f"导体层数不匹配，{source} {expected} 层，XML {signal} 层（另有 {dielectric} 层介质）。"
                "请更换与此板次匹配的叠层 XML，未调用 Ansys 叠层导入")
    return dict(entries=len(layers), signal=signal, dielectric=dielectric)


def setup_defaults(values):
    """只对缺失或空白的设置启用预设。用户已填部分参数时保留原值并提示补齐。"""
    if not any(str(v).strip() for v in values.values()):
        return SERDES_112G.copy()
    return values


def _groups(task):
    groups = {key: dict(values) for key, values in task.get("modelInputs", {}).items()}
    groups["setup"] = setup_defaults(groups.get("setup", {}))
    if not task.get("boardId") and "cut" not in groups:
        groups["cut"] = {k: task[k] for k in ("model", "route") if task.get(k)}
    return groups


def _locked(task, key):
    return KEYS.index(key) < len(task["steps"]) or (key == "cut" and bool(task.get("boardId")))


def _number(field, value):
    if field in ("signalMm", "groundMm") and value == "na":
        return
    for token in value.split(",") if field == "adaptiveGHz" else [value]:
        require(re.fullmatch(r"[+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", token.strip()),
                f"请填写有效的{NUMBERS[field]}数值")
        n = float(token)
        require(math.isfinite(n) and (n > 0 or field in ("startGHz", "stubMil")),
                f"请核对{NUMBERS[field]}，数值须有限且大于零，起始频率和残桩可为零")


def _values(key, attrs):
    require(isinstance(key, str) and key in FIELDS and isinstance(attrs, dict), "请输入有效的建模参数组")
    allowed = set(FIELDS[key].split())
    if key == "component":
        allowed.add("model")  # 兼容旧模板的空属性。
    require(attrs.keys() <= allowed, f"建模组 {key} 含未知属性")
    values = {}
    for field, value in attrs.items():
        require(isinstance(value, str) and len(value) <= 2000
                and not re.search(r"[\x00-\x1f\ud800-\udfff\ufffe\uffff]", value),
                f"请核对 {field}，仅允许单行文本，最长 2000 字")
        value = value.strip()
        if not value:
            continue
        if key == "component" and (field == "model" or (field == "kind" and value.lower() == "connector")):
            raise ValueError("请在第 5 步按实际端口选择 BGA 或 Bump。导入旧版 XML 时请将 component 的 kind 改为 bga 或 bump，并移除 model 属性。")
        if field == "file":
            _filename(value)
        elif field in NUMBERS:
            _number(field, value)
        elif (key, field) in CHOICES:
            options = CHOICES[key, field]
            require(value in options.split(), f"{field} 请选择 {' / '.join(options.split())}")
        values[field] = value
    if key == "setup" and values.get("mode") == "serdes112g":
        require(all(SERDES_112G.get(k) == v for k, v in values.items()),
                "112G SerDes 预设的参数固定，如需修改请将 setup 的 mode 设为 custom")
        return SERDES_112G.copy()
    return values


def _merge(task, groups, root):
    require(root.tag == "viaModel" and root.attrib == {"version": "1"} and not (root.text or "").strip(),
            "请选择 viaModel 版本 1 的建模配置 XML")
    seen = set()
    for element in root:
        key = element.tag
        require(key not in seen and not len(element) and not (element.text or "").strip()
                and not (element.tail or "").strip(), "参数组不可重复、嵌套或含正文")
        seen.add(key)
        values = _values(key, element.attrib)
        if not values:
            continue
        previous = groups.get(key, {})
        if _locked(task, key):
            require(all(previous.get(k) == v for k, v in values.items()), f"{key} 已完成或由源板控制，不可修改")
        elif key == "setup" and "serdes112g" in (previous.get("mode"), values.get("mode")):
            # 切换模式时不把预设参数混入手填设置，尤其不能替缺少数据的 custom 补齐频点。
            groups[key] = values
        else:
            if key == "component" and "kind" in values:
                # 不同端口形式只沿用参考地。首次选择或分次补齐同一形式时保留已填尺寸。
                if previous.get("kind") and previous["kind"] != values["kind"]:
                    previous = {k: v for k, v in previous.items() if k == "reference"}
                previous.pop("model", None)
            groups[key] = {**previous, **values}


def _required(key, values):
    mode = values.get("mode")
    if key == "cut":
        return {"model": "已有局部工程位置"}
    if key == "drill":
        fields = dict(signalMm="信号孔径", groundMm="地孔径", backdrill="背钻方向")
        if values.get("backdrill") in ("bottom", "top"):
            fields.update(toolMm="背钻刀径", stubMil="残桩", toLayer="背钻截止层")
        return fields
    if key == "copper":
        fields = dict(mode="电源铜皮处理方式")
        if mode == "ground":
            fields.update(nets="等效网络", reference="参考地网络")
        return fields
    if key == "component":
        kind = values.get("kind")
        fields = dict(kind="器件端口形式（BGA 或 Bump）", reference="参考地网络")
        if kind in ("bump", "bga"):
            fields.update(d1Um="直径", heightUm="高度")
        if kind == "bga":
            fields.update(dmaxUm="最大直径")
        return fields
    if key == "trace":
        fields = dict(mode="走线端模式", impedanceOhm="阻抗", reference="参考层或网络", trim="切边方式")
        if mode == "synthesize":
            fields.update(pitchMil="间距", frequencyGHz="频率")
        return fields
    if key == "setup":
        fields = dict(mode="求解设置方式", setupName="设置名称", sweepName="扫频名称")
        if mode == "custom":
            fields.update(startGHz="起始频率", stopGHz="截止频率", stepMHz="扫频步长", adaptiveGHz="自适应频率")
        return fields
    return {}


def _file(path):
    require(path.is_absolute() and ".." not in path.parts and path.resolve() == path,
            "建模文件或目录含链接，请核对任务目录")
    if path.exists():
        require(path.is_file() and path.stat().st_nlink == 1, "建模文件不是独立的普通文件")
    return path


def _read(path):
    with _file(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "建模文件超过 4 MiB，请核对原文件")
    return raw


def _write(path, raw, *, check=None):
    _file(path).parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(raw)
        if check is not None:
            check()
        temp.replace(_file(path))
    finally:
        temp.unlink(missing_ok=True)


def _check_config(task, path, incoming=None):
    digest = task.get("modelInputsSha256")
    if _file(path).exists():
        raw = _read(path)
        require(sha256(raw).hexdigest() == digest or raw == incoming,
                f"建模配置已在工作台外修改，请重新导入此文件以同步更改，{path}")
    elif digest:
        require(incoming is not None, f"建模配置文件缺失，请重新导入配置，原位置为 {path}")


def _check_stackup(task, folder, expected, board_count, *, collect=None):
    info = task.get("stackupFile")
    require(info, f"请上传叠层 XML 文件 {expected}".strip())
    require(expected == info.get("name"), "请上传与预期文件名一致的叠层 XML")
    digest = info.get("sha256")
    require(isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest), "请重新上传叠层 XML")
    path = folder / "stackup" / (digest + ".xml")
    require(str(path) == info.get("path"), "叠层文件路径不匹配，请重新上传")
    raw = _read(path)
    require(len(raw) == info.get("size") and sha256(raw).hexdigest() == digest,
            "叠层文件摘要已变化，请重新上传叠层 XML")
    # 旧附件只保存了条目总数，始终从已核对摘要的文件重算，不回写历史记录。
    document = parse_xml(raw)
    counts = stackup_counts(document, board_count)
    if collect is not None:
        collect.extend(_conductors(document))
    return counts


def _conductors(document):
    layers = next(node for node in document.iter() if node.tag.rsplit("}", 1)[-1] == "Layers")
    return [node.get("Name").strip() for node in layers
            if node.get("Type", "").strip().casefold() in ("signal", "conductor")]


def _layer_values(key, values, names, nets):
    """解析当前可用层表。网络名称不按层号展开，未能匹配的旧输入留给原生回读核对。"""
    if not names:
        return
    for group, field, label in (("cut", "route", "出线层"), ("drill", "toLayer", "背钻目标层")):
        if key == group and values.get(field):
            values[field] = layer_names.resolve(values[field], names, label=label, required=False)
    if key == "trace" and values.get("reference"):
        def resolve(name):
            if name in nets:
                return name
            expanded = layer_names.resolve(name, names, label="参考层", required=False)
            # 只有输入原词才能作为网络匹配，不能让层号展开后误认同名网络。
            return name if expanded in nets else expanded

        def group(match):
            raw = match.group()
            name = raw.strip()
            if name and (name in nets or layer_names.candidates(name, names)):
                return raw.replace(name, resolve(name), 1)
            return re.sub(r"\S+", lambda m: resolve(m.group()), raw)

        values["reference"] = re.sub(r"[^,，/]+", group, values["reference"])


def _validate_group(key, values):
    issues = [f"请填写或选择{label}" for attr, label in _required(key, values).items() if not values.get(attr)]
    if key == "drill" and values.get("backdrill") in ("top", "bottom") and values.get("signalMm") == "na":
        issues.append("信号孔不适用时不能背钻，请选择不背钻或填写信号孔径")
    if key == "setup" and values.get("mode") == "custom" and values.get("startGHz") and values.get("stopGHz"):
        if float(values["startGHz"]) >= float(values["stopGHz"]):
            issues.append("扫频截止频率须大于起始频率")
    return issues


def plan(task, folder, board_count=None):
    """只读预检。最新的原盘内容只用于核对摘要，用户手改的 XML 需显式导入。"""
    board = bool(task.get("boardId"))
    groups = _groups(task)
    issues = {key: [] for key in KEYS}
    counts = None
    layers = []
    path = folder / FILENAME if folder is not None else None
    pending = [key for key in KEYS if not _locked(task, key)]
    for key in pending:
        try:
            values = _values(key, groups.get(key, {}))
            issues[key] = _validate_group(key, values)
            if key == "stackup" and folder is not None:
                counts = _check_stackup(task, folder, values.get("file", ""), board_count, collect=layers)
        except (ValueError, OSError, RuntimeError) as exc:
            issues[key].append(f"叠层文件不可用，请重新上传，{exc}" if isinstance(exc, OSError) else str(exc))
    if "stackup" not in pending and folder is not None and task.get("stackupFile"):
        try:
            _check_stackup(task, folder, groups.get("stackup", {}).get("file", ""), board_count, collect=layers)
        except (OSError, ValueError, RuntimeError):
            pass
    try:
        require(path is not None, "任务目录不可用，请检查项目磁盘")
        _check_config(task, path)
    except (ValueError, OSError, RuntimeError) as exc:
        for key in pending:
            issues[key].insert(0, str(exc))
    ready = [key for key in KEYS if not issues[key]]
    return dict(issues=issues, readyKeys=ready, ready=len(ready) == len(KEYS),
                boardSignalCount=board_count, stackupCounts=counts, conductorLayers=layers,
                nextKey=next((k for k in KEYS if issues[k]), ""),
                xml=_task_xml(task, groups), template=_xml({}, board, template=True), xmlPath=str(path or ""))


def apply(task, folder, body, board_count=None, *, index=None):
    """调用方持有工作台锁。先完整校验候选值，再发布 XML，最后更新任务记录。"""
    require(task.get("phase") == 0 and task.get("mode", "active") == "active", "仅可在建模阶段编辑输入")
    require(folder is not None and len(task["steps"]) < len(KEYS), "任务目录不可用或建模已完成")
    groups = _groups(task)
    op = body.get("action")
    attachment = incoming = None
    if op == "modelInputs":
        key = body.get("key")
        values = _values(key, body.get("values"))
        require(not _locked(task, key), "该步骤已完成或由源板控制，不可修改")
        if key == "component" and "kind" not in values:
            previous = groups.get(key, {})
            require(str(previous.get("kind", "")).strip().lower() != "connector" and not previous.get("model"),
                    "请在第 5 步选择 BGA 或 Bump，再保存并替换旧版连接器参数。")
        groups[key] = setup_defaults(values) if key == "setup" else values
        label = ("局部工程", "叠层与材料", "孔径与背钻", "局部电源铜皮", "器件端口", "走线端口", "求解设置")
        message = f"已保存{label[KEYS.index(key)]}的建模输入"
    elif op == "modelImport":
        name, incoming, root = _upload(body)
        _merge(task, groups, root)
        message = f"已合并建模配置 {name} 的非空参数"
    elif op == "stackupUpload":
        require(not _locked(task, "stackup"), "叠层步骤已完成，不可替换附件")
        name, raw, root = _upload(body)
        counts = stackup_counts(root, board_count)
        expected = groups.get("stackup", {}).get("file")
        require(not expected or expected == name or body.get("replaceExpected") == expected,
                f"请选择预期的叠层文件 {expected}，或确认更换文件")
        digest = sha256(raw).hexdigest()
        target = folder / "stackup" / (digest + ".xml")
        groups["stackup"] = dict(file=name)
        attachment = dict(name=name, path=str(target), sha256=digest, size=len(raw), layerCount=counts["entries"])
        message = f"已保存叠层文件 {name}，导体 {counts['signal']} 层，介质 {counts['dielectric']} 层"
    else:
        raise ValueError("未知建模输入操作")
    # 表单、导入建模配置、后补叠层三个入口采用相同规则。已回读步骤不改写。
    layers = []
    if attachment:
        layers = _conductors(root)
    elif task.get("stackupFile"):
        try:
            _check_stackup(task, folder, groups.get("stackup", {}).get("file", ""), board_count, collect=layers)
        except (OSError, ValueError, RuntimeError):
            pass
    elif index:
        layers = index.get("layers", [])
    nets = set((index or {}).get("nets", ()))
    nets.add(groups.get("component", {}).get("reference"))
    for section in ("cut", "drill", "trace"):
        if section in groups and not _locked(task, section) and (op != "modelInputs" or section == key):
            _layer_values(section, groups[section], layers, nets)
    path = folder / FILENAME
    xml = _task_xml(task, groups).encode()
    try:
        # 附件以内容摘要命名。只在配置发布成功后切换任务引用，不替换旧版叠层。
        created = False
        if attachment:
            _check_config(task, path, incoming)
            created = not _file(target).exists()
            _write(target, raw)
        try:
            _write(path, xml, check=lambda: _check_config(task, path, incoming))
        except (OSError, RuntimeError, ValueError):
            if created and _read(target) == raw:
                target.unlink()
            raise
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"无法保存建模输入，{exc}") from exc
    task.update(modelInputs=groups, modelInputsSha256=sha256(xml).hexdigest())
    if attachment:
        task["stackupFile"] = attachment
    return message
