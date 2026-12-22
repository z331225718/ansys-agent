"""用 Python 标准库离线预检 config.xml。只有 --snapshot 才写入配置历史，不启动求解。"""
import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import sys
import tempfile
from xml.etree import ElementTree as ET


def _load_quantize():
    path = Path(__file__).resolve().parent / "quantize.py"
    spec = importlib.util.spec_from_file_location("_hfss_via_quantize", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载量化模块：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_quantize = _load_quantize()


BANDS, GEOMETRY, TDR, BUDGET = "频段与门限", "几何约束", "TDR 与扫频", "轮数"
ANTIPAD_LIMIT, AUTO = "Anti-pad 最大半径", "自动"
# 保持有效值的字段名和单位不变，已有任务可沿用 JSON 快照。
FIELDS = {
    "起始频率": (BANDS, "bands", "startGHz"),
    "分界频率": (BANDS, "bands", "splitGHz"),
    "截止频率": (BANDS, "bands", "stopGHz"),
    "主频段门限": (BANDS, "bands.primary", "limitDb"),
    "高频段门限": (BANDS, "bands.high", "limitDb"),
    "主频段比较符": (BANDS, "bands.primary", "op"),
    "高频段比较符": (BANDS, "bands.high", "op"),
    "调整 Anti-pad": (GEOMETRY, "geometry.antiPad", "enabled"),
    "开窗形状": (GEOMETRY, "geometry.antiPad", "shape"),
    ANTIPAD_LIMIT: (GEOMETRY, "geometry.antiPad", "maxRadiusMil"),
    "调整 NFP": (GEOMETRY, "geometry.nfp", "enabled"),
    "NFP 最大直径": (GEOMETRY, "geometry.nfp", "maxDiameterMil"),
    "调整参考地补铜": (GEOMETRY, "geometry.groundPatch", "enabled"),
    "最小铜间距": (GEOMETRY, "geometry", "minCopperGapMil"),
    "目标差分阻抗": (TDR, "tdr", "targetOhm"),
    "TDR 允许偏差": (TDR, "tdr", "tolerancePct"),
    "扫频上限": (TDR, "tdr", "fmaxGHz"),
    "最大试调轮数": (BUDGET, "budget", "maxTrials"),
    "回退等待轮数": (BUDGET, "budget", "patience"),
}
CHOICES = {
    "op": {"lt": "<", "le": "≤"},
    "enabled": {"true": "是", "false": "否"},
    "shape": {"racetrack": "跑道形", "circles": "双圆形"},
}
IMPACTS = {
    BANDS: "检查已有数据是否覆盖新频段，再按新门限重评历史结果和最佳版本。",
    GEOMETRY: "重新核对当前版、最佳版及候选几何是否满足约束。",
    TDR: "重查扫频覆盖与 TDR 设置，统一条件后再比较。",
    BUDGET: "仅调整后续轮数和回退计划。",
}

def discover(run_dir, model=None, config=None):
    if config is not None:
        return config
    dirs = [run_dir] + ([model.parent] if model else [])
    return next((d / "config.xml" for d in dirs if (d / "config.xml").is_file()), None)


def check_encoding(data):
    """解码后解析会忽略原始编码声明，先在原字节上核对。"""
    declaration = re.match(rb"""(?:\xef\xbb\xbf)?<\?xml\s+[^?]*?\bencoding\s*=\s*["']([^"']+)["']""", data)
    if b"\x00" in data or (declaration and declaration[1].lower() not in (b"utf-8", b"utf8")):
        raise ValueError("请用 UTF-8 保存优化配置，并核对 XML 首行的编码声明。")


def parse_xml(data):
    """只接受模板结构，防止未知字段或重复设置悄悄改变优化约束。"""
    if len(data) > 4 * 1024 * 1024:
        raise ValueError("优化配置文件不能超过 4 MB")
    check_encoding(data)
    text = data.decode("utf-8-sig")
    if "<!DOCTYPE" in text:
        raise ValueError("配置中不支持 DOCTYPE，请使用示例中的普通 XML")
    root = ET.fromstring(text)
    if root.tag != "viaOptimization":
        raise ValueError("根节点应为 viaOptimization，请核对是否选成叠层 XML")
    if root.get("version") != "1":
        raise ValueError('viaOptimization 需要 version="1"')
    # 旧 XML 的几何步长只在原节点接受，不进入有效值、优化决策或新快照。
    allowed = {"": {"version"}, "geometry.antiPad": {"stepMil"}, "geometry.nfp": {"stepMil"}}
    for _, node, key in FIELDS.values():
        allowed.setdefault(node, set()).add(key)
    nodes = {}

    def visit(element, node):
        label = node or root.tag
        if "." in element.tag or node not in allowed:
            raise ValueError(f"未知节点 {label}")
        if node in nodes:
            raise ValueError(f"重复节点 {label}")
        nodes[node] = element.attrib
        for attr in element.attrib:
            if attr not in allowed[node]:
                raise ValueError(f"未知属性 {label}.{attr}，请按配置示例核对拼写")
        if (element.text or "").strip() or (element.tail or "").strip():
            raise ValueError(f"{label} 存在额外文字，数值须填在对应属性的引号内")
        for child in element:
            visit(child, f"{node}.{child.tag}" if node else child.tag)

    visit(root, "")
    return nodes


def validate(nodes):
    values, errors = {}, {}

    def issue(name, message):
        group, node, attr = FIELDS[name]
        errors.setdefault(group, []).append(f"{node}.{attr} {name}　{message}")

    for name, (group, node, attr) in FIELDS.items():
        if node == "geometry.groundPatch" and node not in nodes:
            continue  # 旧 XML 沿用 Anti-pad 开关，保留旧快照摘要
        attrs = nodes.get(node, {})
        if attr != "enabled" and attrs.get("enabled", "").strip() == "false":
            continue
        raw = attrs.get(attr, "").strip()
        if name == ANTIPAD_LIMIT and raw in ("", "auto"):
            values[name] = AUTO
        elif not raw:
            issue(name, "待填写")
        elif attr in CHOICES:
            if raw not in CHOICES[attr]:
                issue(name, "请选择 " + " 或 ".join(CHOICES[attr]))
            else:
                values[name] = CHOICES[attr][raw]
        else:
            try:
                exact = Decimal(raw) if "_" not in raw else Decimal("NaN")
                x = float(exact)
                if x == 0 and exact != 0:
                    raise ValueError("非零值精度超出支持范围")
            except (ValueError, InvalidOperation, OverflowError):
                x = math.nan
            if not math.isfinite(x):
                issue(name, "请填 auto 或正数，不附加单位" if name == ANTIPAD_LIMIT
                      else "请填数字，不附加单位")
            elif name.endswith("门限"):
                if x >= 0:
                    issue(name, "请填负数，单位 dB")
                else:
                    values[name] = x
            elif attr == "tolerancePct":
                # 模板中的 5 表示 5%，快照使用比例 0.05。
                if not 0 < x < 100 or x / 100 == 0:
                    issue(name, "请输入 0 至 100 之间的数，例如 5 表示 ±5%")
                else:
                    values[name] = float(exact / 100)
            elif group == BUDGET and exact != int(x):
                issue(name, "请填整数")
            elif x <= 0 and name not in ("起始频率", "回退等待轮数"):
                issue(name, "须大于 0")
            elif x < 0:
                issue(name, "不能为负数")
            else:
                values[name] = int(x) if group == BUDGET else x

    for left, right in [("起始频率", "分界频率"), ("分界频率", "截止频率")]:
        if left in values and right in values and values[left] >= values[right]:
            issue(right, "须大于" + left)
    if "截止频率" in values and "扫频上限" in values and values["截止频率"] > values["扫频上限"]:
        issue("截止频率", "不得超过扫频上限")
    if values.get("调整 Anti-pad") == values.get("调整 NFP") == values.get("调整参考地补铜", "否") == "否":
        issue("调整 NFP", "请在 Anti-pad、NFP 和参考地补铜中至少启用一项")
    return values, errors


def archive_xml(run_dir, data):
    """按原文字节摘要留档，保留 BOM、批注和行尾。"""
    folder = run_dir / "config-history"
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()
    path = folder / f"{digest}.xml"
    if path.exists():
        if path.stat().st_size != len(data) or path.read_bytes() != data:
            raise ValueError("配置原文存档与摘要不一致，请核对历史文件")
    else:
        stream = tempfile.NamedTemporaryFile(dir=folder, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(data)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    return digest


def snapshot(run_dir, values, *, xml=None):
    folder = run_dir / "config-history"
    folder.mkdir(parents=True, exist_ok=True)
    data = json.dumps(values, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    log = folder / "events.jsonl"
    previous = None
    if log.exists():
        previous = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["id"]
        if not re.fullmatch("[0-9a-f]{64}", previous):
            raise ValueError("上次配置记录编号无效")
    old = {}
    if previous:
        raw = (folder / f"{previous}.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != previous:
            raise ValueError("上次配置快照内容与编号不一致")
        old = json.loads(raw)
        if not isinstance(old, dict):
            raise ValueError("上次配置快照内容无效")
        # 有效约束未变时沿用已签收的版本，原始快照仍按原字节校验。
        if {k: v for k, v in old.items() if k not in ("Anti-pad 半径步长", "NFP 直径步长")} == values:
            digest = previous
    changed = [k for k in FIELDS if old.get(k) != values.get(k)] if previous else []
    affects = [msg for group, msg in IMPACTS.items() if any(FIELDS[k][0] == group for k in changed)]
    xml_hash = archive_xml(run_dir, xml) if xml is not None else None
    file = folder / f"{digest}.json"
    if digest != previous:
        if not file.exists():
            file.write_bytes(data)
        event = {"time": datetime.now(timezone.utc).isoformat(), "id": digest,
                 "previous": previous, "changed": changed, "impacts": affects}
        if xml_hash:
            event["xmlHash"] = xml_hash
        with log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    record = {"path": str(file), "changed": changed, "impacts": affects}
    if xml_hash:
        record["xmlHash"] = xml_hash
    return record


_LEGACY_STEP_NODES = (
    ("geometry.antiPad", "stepMil", "Anti-pad 半径步长"),
    ("geometry.nfp", "stepMil", "NFP 直径步长"),
)


def collect_warnings(nodes, values):
    """基于原始 XML nodes 与有效 values 生成非阻断警告，绝不拦截旧配置或篡改快照。"""
    warnings = []
    nodes = nodes if isinstance(nodes, dict) else {}
    values = values if isinstance(values, dict) else {}

    for node, attr, label in _LEGACY_STEP_NODES:
        attrs = nodes.get(node)
        if not isinstance(attrs, dict):
            continue
        raw = str(attrs.get(attr, "")).strip()
        if not raw:
            continue
        try:
            dec = _quantize.to_decimal(raw, name=label)
        except ValueError:
            warnings.append(
                f"{node}.{attr} {label}　旧配置值 {raw!r} 不是有效正数；"
                "该属性已从有效快照移除，运行时由 0.5mil 工程步进接管（仅提示，不拦截）。"
            )
            continue
        if dec <= 0:
            warnings.append(
                f"{node}.{attr} {label}　旧配置值 {_quantize.format_quantity(dec, 'mil')} 须为正数；"
                "该属性已从有效快照移除，运行时由 0.5mil 工程步进接管（仅提示，不拦截）。"
            )
        elif not _quantize.is_step_multiple(dec, "mil"):
            warnings.append(
                f"{node}.{attr} {label}　旧配置值 {_quantize.format_quantity(dec, 'mil')} "
                "不是 0.5mil 的正整数倍；该属性已从有效快照移除，运行时由 0.5mil 工程步进接管（仅提示，不拦截）。"
            )
        else:
            warnings.append(
                f"{node}.{attr} {label}　旧配置值 {_quantize.format_quantity(dec, 'mil')} "
                "已从有效快照移除，运行时统一由 0.5mil 工程步进接管（仅提示，不拦截）。"
            )

    for name in (ANTIPAD_LIMIT, "NFP 最大直径"):
        val = values.get(name)
        if val != AUTO and type(val) in (int, float) and math.isfinite(val) and val > 0:
            if not _quantize.is_on_grid(val, "mil"):
                _, node, attr = FIELDS[name]
                floor_val = _quantize.quantize_value(val, "mil", mode="floor").quantized
                warnings.append(
                    f"{node}.{attr} {name}　当前值 {_quantize.format_quantity(val, 'mil')} "
                    f"未落在 0.5mil 工程网格上；下发前将按 0.5mil ROUND_FLOOR 向内安全对齐至 "
                    f"{_quantize.format_quantity(floor_val, 'mil')}（快照保留原值，不拦截）。"
                )
    return warnings


def check(run_dir, model=None, config=None, save=False):
    path = discover(run_dir, model, config)
    example = str(Path(__file__).resolve().with_name("config.example.xml"))
    if path is None or not path.is_file():
        prefix = f"找不到 {path}。" if path else "未找到 config.xml。"
        return {"ready": False, "example": example, "errors": {"配置文件": [
            prefix + "请复制 config.example.xml 为任务目录中的 config.xml，或用 --config 指定。"]},
            "warnings": []}
    preview = path.name.lower().endswith(".example.xml")
    try:
        if path.suffix.lower() != ".xml":
            raise ValueError("请指定 UTF-8 编码的 config.xml 文件")
        with path.open("rb") as stream:
            data = stream.read(4 * 1024 * 1024 + 1)
        nodes = parse_xml(data)
        values, errors = validate(nodes)
        warnings = collect_warnings(nodes, values)
    except (OSError, ValueError, ET.ParseError) as exc:
        values = {}
        errors = {"配置文件": [f"请检查 UTF-8 XML 文件。{exc}"]}
        warnings = []
    result = {"path": str(path), "preview": preview, "ready": not preview and not errors,
              "values": values, "errors": errors, "warnings": warnings}
    if save and result["ready"]:
        result["snapshot"] = snapshot(run_dir, values, xml=data)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, default=Path.cwd(), help="本次优化运行目录")
    parser.add_argument("--model", type=Path, help="初始工程路径，仅用于查找同目录的优化配置 XML")
    parser.add_argument("--config", type=Path, help="指定优化配置 XML，优先于自动查找")
    parser.add_argument("--json", action="store_true", help="返回 JSON")
    parser.add_argument("--snapshot", action="store_true", help="通过后保存有效配置并比较版本")
    args = parser.parse_args()
    try:
        result = check(args.run_dir, args.model, args.config, args.snapshot)
    except (OSError, KeyError, ValueError, RuntimeError, IndexError, TypeError) as exc:
        result = {"ready": False, "errors": {"配置文件或历史记录": [f"无法处理，请检查文件。{exc}"]}}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result.get("path"):
            print(result["path"])
        if result.get("preview"):
            print("示例预览。请填好后另存为 config.xml。")
        if result.get("example"):
            print("可填写示例", result["example"])
        for group, items in result["errors"].items():
            print(f"【{group}】", *items, sep="\n")
        if result.get("warnings"):
            print("【提示】", *result["warnings"], sep="\n")
        if result["ready"]:
            print("配置预检通过。未启动仿真。")
        if "snapshot" in result:
            record = result["snapshot"]
            print("配置快照", record["path"])
            print("原文存档", Path(record["path"]).with_name(record["xmlHash"] + ".xml"))
            if record["changed"]:
                print("变更项", "、".join(record["changed"]))
                print(*record["impacts"], sep="\n")
    return 0 if result["ready"] else 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
