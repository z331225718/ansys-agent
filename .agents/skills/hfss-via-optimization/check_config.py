"""离线预检过孔优化配置。仅 --snapshot 会写入配置历史，永远不调用求解器。"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import posixpath
import re
import sys
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile


BANDS, GEOMETRY, TDR, BUDGET = "频段与门限", "几何约束", "TDR 与扫频", "轮数"
ANTIPAD_LIMIT, AUTO = "Anti-pad 最大半径", "自动"
GROUPS = {
    BANDS: (7, ["起始频率", "分界频率", "截止频率", "主频段门限", "高频段门限", "主频段比较符", "高频段比较符"]),
    GEOMETRY: (16, ["调整 Anti-pad", "开窗形状", ANTIPAD_LIMIT, "Anti-pad 半径步长",
                    "调整 NFP", "NFP 最大直径", "NFP 直径步长", "最小铜间距"]),
    TDR: (26, ["目标差分阻抗", "TDR 允许偏差", "扫频上限"]),
    BUDGET: (29, ["最大试调轮数", "回退等待轮数"]),
}
FIELDS = {name: (group, start + i) for group, (start, names) in GROUPS.items()
          for i, name in enumerate(names)}
CHOICES = {
    "主频段比较符": ("≤", "<"), "高频段比较符": ("≤", "<"),
    "调整 Anti-pad": ("是", "否"), "开窗形状": ("跑道形", "双圆形"), "调整 NFP": ("是", "否"),
}
UNITS = {
    **dict.fromkeys([7, 8, 9, 28], "GHz"),
    10: "dB", 11: "dB",
    **dict.fromkeys([18, 19, 21, 22, 23], "mil"),
    26: "Ω", 27: "%", 29: "轮", 30: "轮",
}
IMPACTS = {
    BANDS: "检查已有数据是否覆盖新频段，再按新门限重评历史结果和最佳版本。",
    GEOMETRY: "重新核对当前版、最佳版及候选几何是否满足约束。",
    TDR: "重查扫频覆盖与 TDR 设置，统一条件后再比较。",
    BUDGET: "仅调整后续轮数和回退计划。",
}
FORMULA = object()


def discover(run_dir, model=None, config=None):
    if config is not None:
        return config
    dirs = [run_dir] + ([model.parent] if model else [])
    return next((d / "config.xlsx" for d in dirs if (d / "config.xlsx").is_file()), None)


def read_cells(path):
    """取字段、输入和单位，兼容共享字符串、富文本、内联字符串及相对工作表路径。"""
    def xml(name):
        if book.getinfo(name).file_size > 8 * 1024 * 1024:
            raise ValueError(f"配置表内容过大（{name}）")
        return ET.fromstring(book.read(name))

    def string(node):
        return "".join(t.text or "" for t in node.iterfind(".//{*}t")).strip()

    with ZipFile(path) as book:
        sheets = xml("xl/workbook.xml").findall(".//{*}sheet[@name='优化配置']")
        if len(sheets) != 1:
            raise ValueError("需要一张名为「优化配置」的工作表")
        ref = next((v for k, v in sheets[0].items() if k.endswith("}id")), None)
        rels = xml("xl/_rels/workbook.xml.rels")
        target = next((r.get("Target") for r in rels if r.get("Id") == ref), None)
        if not target:
            raise ValueError("找不到「优化配置」工作表内容")
        sheet = xml(posixpath.normpath(posixpath.join("xl", target)).lstrip("/"))
        shared = ([string(si) for si in xml("xl/sharedStrings.xml")]
                  if "xl/sharedStrings.xml" in book.namelist() else [])
        cells = {}
        for c in sheet.iterfind(".//{*}sheetData/{*}row/{*}c"):
            addr = c.get("r", "")
            if not re.fullmatch("[BCD][0-9]+", addr) or int(addr[1:]) < 7:
                continue
            if addr in cells:
                raise ValueError(f"{addr} 重复，请重新保存配置表")
            kind = c.get("t", "n")
            value = c.findtext("{*}v", "").strip()
            if c.find("{*}f") is not None:
                value = FORMULA
            elif kind == "s":
                if not value.isdecimal() or int(value) >= len(shared):
                    raise ValueError(f"{addr} 的字符串索引无效")
                value = shared[int(value)]
            elif kind == "inlineStr":
                value = string(c)
            elif kind not in ("n", "str"):
                value = f"非法单元格类型 {kind}"
            if addr.startswith("C") and kind in ("s", "str", "inlineStr") and value and value is not FORMULA:
                try:
                    float(value)
                except ValueError:
                    pass
                else:
                    value = "文本格式的数字"
            cells[addr] = value
        return cells


def validate(cells):
    rows, values, errors = {}, {}, {}
    for addr, label in cells.items():
        if addr.startswith("B") and label in FIELDS:
            rows.setdefault(label, []).append(addr[1:])

    def issue(name, message):
        group, row = FIELDS[name]
        locations = "、".join("C" + n for n in rows.get(name, [str(row)]))
        errors.setdefault(group, []).append(f"{locations} {name}　{message}")

    for name, (group, row) in FIELDS.items():
        if 17 <= row <= 19 and values.get("调整 Anti-pad") == "否":
            continue
        if 21 <= row <= 22 and values.get("调整 NFP") == "否":
            continue
        if name not in rows:
            issue(name, f"找不到字段，请恢复 B{row} 标签")
            continue
        if len(rows[name]) != 1:
            issue(name, "字段重复，请只保留一行")
            continue
        location = rows[name][0]
        unit = UNITS.get(row)
        if unit and cells.get("D" + location) != unit:
            issue(name, f"请核对数值并恢复 D{location} 的单位 {unit}")
            continue
        raw = cells.get("C" + location)
        # 实际上限由模型几何和最小铜间距决定，表内数字只能进一步收紧上限。
        if name == ANTIPAD_LIMIT and raw in (None, "", AUTO):
            values[name] = AUTO
        elif raw is None or raw == "":
            issue(name, "待填写")
        elif raw is FORMULA:
            issue(name, "请直接输入常数，不能使用公式")
        elif name in CHOICES:
            if raw not in CHOICES[name]:
                issue(name, "请选择 " + " 或 ".join(CHOICES[name]))
            else:
                values[name] = raw
        else:
            try:
                x = float(raw)
            except (TypeError, ValueError):
                x = math.nan
            if not math.isfinite(x):
                issue(name, "请留空、填“自动”或输入正数作为额外上限，不附加单位"
                      if name == ANTIPAD_LIMIT else "请填数字，不附加单位")
            elif name.endswith("门限"):
                if x >= 0:
                    issue(name, "请填负数，单位 dB")
                else:
                    values[name] = x
            elif name == "TDR 允许偏差" and not 0 < x < 1:
                issue(name, "请输入 0% 与 100% 之间的百分数，例如 5%")
            elif group == BUDGET and not x.is_integer():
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
    for left, right in [
        ("截止频率", "扫频上限"), ("Anti-pad 半径步长", ANTIPAD_LIMIT),
        ("NFP 直径步长", "NFP 最大直径"),
    ]:
        if left in values and right in values and values[right] != AUTO and values[left] > values[right]:
            issue(left, "不得超过" + right)
    if values.get("调整 Anti-pad") == values.get("调整 NFP") == "否":
        issue("调整 NFP", f"请与 C{rows['调整 Anti-pad'][0]} 的 Anti-pad 至少启用一项")
    return values, errors


def snapshot(run_dir, values):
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
    old = json.loads((folder / f"{previous}.json").read_bytes()) if previous else {}
    changed = [k for k in FIELDS if old.get(k) != values.get(k)] if previous else []
    affects = [msg for group, msg in IMPACTS.items() if any(FIELDS[k][0] == group for k in changed)]
    file = folder / f"{digest}.json"
    if digest != previous:
        if not file.exists():
            file.write_bytes(data)
        event = {"time": datetime.now(timezone.utc).isoformat(), "id": digest,
                 "previous": previous, "changed": changed, "impacts": affects}
        with log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    return {"path": str(file), "changed": changed, "impacts": affects}


def check(run_dir, model=None, config=None, save=False):
    path = discover(run_dir, model, config)
    if path is None or not path.is_file():
        prefix = f"找不到 {path}。" if path else "未找到 config.xlsx。"
        return {"ready": False, "example": str(Path(__file__).resolve().with_name("config.example.xlsx")),
                "errors": {"配置文件": [
            prefix + "请填写 config.example.xlsx 后另存为运行目录中的 config.xlsx，或用 --config 指定。"]}}
    preview = path.name.lower().endswith(".example.xlsx")
    values, errors = validate(read_cells(path))
    result = {"path": str(path), "preview": preview, "ready": not preview and not errors,
              "values": values, "errors": errors}
    if save and result["ready"]:
        result["snapshot"] = snapshot(run_dir, values)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, default=Path.cwd(), help="本次优化运行目录")
    parser.add_argument("--model", type=Path, help="初始工程路径，仅用于查找同目录的配置表")
    parser.add_argument("--config", type=Path, help="指定配置表，优先于自动查找")
    parser.add_argument("--json", action="store_true", help="返回 JSON")
    parser.add_argument("--snapshot", action="store_true", help="通过后保存有效配置并比较版本")
    args = parser.parse_args()
    try:
        result = check(args.run_dir, args.model, args.config, args.snapshot)
    except (OSError, BadZipFile, ET.ParseError, KeyError, ValueError, RuntimeError, IndexError, TypeError) as exc:
        result = {"ready": False, "errors": {"配置文件或历史记录": [f"无法处理，请检查文件。{exc}"]}}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result.get("path"):
            print(result["path"])
        if result.get("preview"):
            print("示例预览。请填好后另存为 config.xlsx。")
        if result.get("example"):
            print("可填写示例", result["example"])
        for group, items in result["errors"].items():
            print(f"【{group}】", *items, sep="\n")
        if result["ready"]:
            print("配置预检通过。未启动仿真。")
        if "snapshot" in result:
            record = result["snapshot"]
            print("配置快照", record["path"])
            if record["changed"]:
                print("变更项", "、".join(record["changed"]))
                print(*record["impacts"], sep="\n")
    return 0 if result["ready"] else 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
