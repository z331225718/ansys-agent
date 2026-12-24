"""工作台记录与任务切换。原生导入和裁剪由独立进程执行。"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
import sys
import tempfile
import time
import uuid


def _load_quantize():
    path = Path(__file__).resolve().parents[2] / ".agents" / "skills" / "hfss-via-optimization" / "quantize.py"
    spec = importlib.util.spec_from_file_location("_via_workbench_quantize", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载量化模块：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_quantize = _load_quantize()

import agent_run
import board_ground
import board_impedance
import board_jobs
import boards
import case_control as cases
import configs
import fast_model
import ground_patch
import layer_names
import model_inputs
import memory_v1
import tdr_flatness
import task_removal
from project_paths import resolve_project, storage_available, task_directory, task_folder_name, task_name
from dag import board_progress, project, STEP_IDS
from evidence import evidence, require, text
from scoring import annotate_reflections, current_rounds, record, regrade, valid_observation
import result_storage
import round_plots

PHASES = ["初始建模", "人工审模", "配置预检", "第 0 轮基线", "逐轮优化", "交付归档"]
MODELING = ["局部裁剪", "叠层与材料", "孔径与背钻", "局部电源铜皮", "器件端口", "走线端口", "求解设置"]
TRIAL = ["判断方向", "方案预览", "修改与回读", "求解与取数", "对比与决定"]


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def replace_record(source, target):
    """Windows 短暂占用时只重试同一个临时文件的原子替换，绝不重做业务操作。"""
    for delay in (0.02, 0.05, 0.1, 0.2):
        try:
            source.replace(target)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
    source.replace(target)


def log(t, title, details):
    t["history"].append(dict(time=now(), title=title, detail=details, phase=t["phase"], cycleId=t["cycleId"]))


def _system_name(task):
    return f"{task['p']} · {task['refdes']}"


def create(body, context=False, *, existing=None):
    fields = {"refdes":"器件位号","interface":"器件界面","p":"P 网络",
              "n":"N 网络","model":"工程位置","version":"版本","design":"设计名","route":"出线层","pins":"引脚"}
    t = {k: text(body, k, label, k in ("route","design","pins","model","version")) for k,label in fields.items()}
    require(t["p"] != t["n"], "P 和 N 必须是两条不同的网络")
    require(not re.search(r"[\s,，、;；/|+&]", t["refdes"]), "每个任务请只填写一个器件位号")
    for k in ("refdes", "p", "n", "interface"):
        evidence(t, k, fields[k])
    require(all(not re.search(r"[,，、;；\r\n]", t[k]) for k in ("p", "n")), "每个极性请只填写一个网络")
    system_name = _system_name(t)
    # 旧任务重新选网时保留原名，即使旧显示名不能用作 Windows 目录名。
    name = existing["name"] if existing is not None else task_name(body.get("name"))
    t.update(name=name, systemName=system_name, nameVersion=0)
    t.update(id=uuid.uuid4().hex[:14], phase=0, mode="active", history=[], steps=[], rounds=[],
             trial=[], best=None, observation=None, frozen="", used=0, submission=None, attempts=[], regrades=[], roundStart=0, resumeVersion=None,
             checks=[], layers=[], direction="", cycleId=1, reviewHistory=[], frozenHash="", intent=None, adjustment=None)
    approved = context and body.get("verified") is True
    if approved:
        for key in ("layers","checks","sha256"):
            if key in body:
                t[key] = body[key]
        t["local"] = True
    if approved or (not context and body.get("reviewed") is True):
        require(t["model"] and t["version"], "请指定已签收模型及版本")
        t.update(phase=2, signed=t["version"])
        evidence(t, "model", "签收工程位置")
        evidence(t, "version", "签收版本")
        if approved:
            check_source(t, Path(t["model"]))
        t["verification"] = "digest" if approved else "manual"
        log(t, "导入已审模型", "已核对本地签收记录和文件摘要" if approved else
            evidence(body, "evidence", "审模备注", optional=True) or f"登记已有审模版本 {t['version']}")
    else:
        t["modelInputs"] = {"setup": model_inputs.setup_defaults({})}
        log(t, "建立任务", t["refdes"] + " · " + t["interface"] + " · 单个器件区域")
    return t


def create_target(board, index, body, *, existing=None):
    selected = boards.selection(index, body)
    # 目标的网名和引脚已匹配索引，不能同时传入用户自填的工程位置和签收信息。
    fields = {k: body.get(k, "") for k in ("name", "p", "n", "refdes", "interface", "route")}
    task = create(dict(fields, design=index["design"], pins=f"{selected['pPin']} / {selected['nPin']}"),
                  existing=existing)
    task["route"] = layer_names.resolve(task["route"], index["layers"], label="出线层", required=False)
    task.update(boardId=board["id"], project=board["project"], sourceFilename=board["filename"],
                sourceSha256=board["sha256"], cut=None, cutHistory=[], **selected)
    if board.get("projectPath"):
        task["projectPath"] = board["projectPath"]
    return task


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check_source(task, model):
    digests = task.get("sha256")
    if not digests and not task.get("local"):
        return
    require(model and isinstance(digests, dict) and digests, "本地签收记录缺少文件摘要，请重新核实。")
    root = model.resolve().parent
    checked = set()
    for name, digest in digests.items():
        path = (root / name).resolve()
        require(path.is_relative_to(root) and path.is_file() and sha(path) == digest,
                "签收模型文件有变化，请重新审模")
        checked.add(path)
    require(model.resolve() in checked, "缺少签收工程本身的校验摘要")


def project_model(value, project_root):
    """Only explicitly trusted, local project directories participate in discovery."""
    if not value or not project_root:
        return None
    candidate = Path(value)
    if (not candidate.is_absolute() or value.startswith(("//", "\\\\")) or
            ".." in candidate.parts or not candidate.is_relative_to(project_root)):
        return None
    try:
        if not candidate.name or candidate.name == ".":
            return None
        target = candidate.resolve()
        if target.is_relative_to(project_root) and target.is_file():
            return target
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def migrate_task(t):
    """按旧版日志补齐续调和周期标识，保留原始判定和实际提交次数。"""
    # 只更新工作台使用的约束，不改冻结版本号、XML 摘要和历史快照。
    for field in ("frozenValues", "policy"):
        values = t.get(field) or {}
        values.pop("Anti-pad 半径步长", None)
        values.pop("NFP 直径步长", None)
    t["systemName"] = _system_name(t)
    t.setdefault("nameVersion", 0)
    if not t.get("name"):
        t["name"] = t["systemName"]
    if "roundStart" not in t:
        start = len(t["rounds"])
        if t["best"]:
            start = next((i for i in range(start - 1, -1, -1) if t["rounds"][i]["number"] == 0), start)
        t["roundStart"] = start
    if "resumeVersion" not in t:
        t["resumeVersion"] = (t["rounds"][-1]["version"] if t["observation"] and t["rounds"]
                              else (t["best"] or {}).get("version"))
    t.setdefault("attempts", [])
    t.setdefault("submission", None)
    t.setdefault("regrades", [])
    t.setdefault("intent", None)
    t.setdefault("adjustment", None)
    t.setdefault("reviewHistory", [])
    t.setdefault("frozenHash", "")
    if "cycleId" not in t:
        # 旧版只有日志能区分重名记录。找不到所属周期的历史重评不用于续调。
        cycle = 1
        grades = iter(t["regrades"])
        attempts = iter(t["attempts"])
        rounds = iter(t["rounds"])
        row = next(rounds, None)
        for event in t["history"]:
            title = event["title"]
            event["cycleId"] = cycle
            if title.startswith("退回 "):
                cycle += 1
            elif title == "按新门限重评":
                next(grades, {})["cycleId"] = cycle
            elif "轮 · 登记提交 " in title:
                next(attempts, {})["cycleId"] = cycle
            elif row and title == f"第 {row['number']} 轮 · {row.get('decision')}":
                row["cycleId"] = cycle
                row = next(rounds, None)
        t["cycleId"] = cycle
        for row in t["rounds"][t["roundStart"]:]:
            row["cycleId"] = cycle
        for row in (t.get("best"), t.get("submission")):
            if row:
                row["cycleId"] = cycle
        for row in grades:
            row["cycleId"] = 1 if cycle == 1 else None
        if cycle > 1 and not t["best"] and not any(
                e["cycleId"] == cycle and e["title"] == "调整方向" for e in t["history"]):
            t["direction"] = ""
    if (t.get("observation") and not t["submission"] and not t["intent"] and not t["trial"]
            and not valid_observation(t, t.get("frozenValues") or {})):
        t.update(observation=None, resumeVersion=(t["best"] or {}).get("version"))
    if t["phase"] == 0:
        # 只补未完成任务的空设置。保留原 XML 和文件摘要，拒收旧输入的回执。
        groups = t.get("modelInputs", {})
        setup = model_inputs.setup_defaults(groups.get("setup", {}))
        if setup != groups.get("setup"):
            bound = t.get("modelInputHash") and t["modelInputHash"] == _input_hash(t)
            t["modelInputs"] = dict(groups, setup=setup)
            if bound:
                t["modelInputHash"] = _input_hash(t)


def _find_duplicate_adjustment(t, adj):
    """在当前审模周期下按精确物理尺寸查找与历史轮次相同的调整记录，不对历史旧值重新量化。"""
    if not isinstance(t, dict) or not isinstance(adj, dict):
        return None
    target_sig = _quantize.geometry_signature(adj, quantize_values=False)
    if not target_sig:
        return None
    cycle = t.get("cycleId", 1)
    start = t.get("roundStart", 0)

    def matches(other):
        if not isinstance(other, dict):
            return False
        other_sig = _quantize.geometry_signature(other, quantize_values=False)
        return other_sig == target_sig

    for row in t.get("rounds", [])[start:]:
        if row.get("cycleId", 1) != cycle or not row.get("number"):
            continue
        if matches(row.get("adjustment")):
            return {"round": row["number"], "version": row.get("version", ""), "signature": target_sig}
        sub = row.get("submission") or {}
        if matches(sub.get("adjustment")):
            return {"round": row["number"], "version": row.get("version", ""), "signature": target_sig}
    for attempt in t.get("attempts", []):
        if (attempt.get("cycleId", 1) != cycle or attempt.get("roundStart", 0) != start
                or not attempt.get("number")
                or attempt.get("status") not in ("recorded", "collected", "submitted")):
            continue
        if matches(attempt.get("adjustment")):
            return {"round": attempt["number"], "version": attempt.get("version", ""), "signature": target_sig}
    return None


def _annotate_duplicate(t, adj):
    dup = _find_duplicate_adjustment(t, adj)
    if not dup:
        return
    adj["duplicateOf"] = {"round": dup["round"], "version": dup["version"]}
    if "perLayer" in adj:
        target = adj.get("geometrySignature") or _quantize.geometry_signature(adj)
        msg = (f"该联合开窗量化签名 {target} "
               f"与第 {dup['round']} 轮（版号 {dup['version']}）重复，建议确认是否跳过以免浪费求解预算。")
    else:
        unit = _quantize.normalize_unit(adj.get("unit", "mil"))
        msg = (f"该量化尺寸 {_quantize.format_quantity(adj['afterMil'], unit)} "
               f"与第 {dup['round']} 轮（版号 {dup['version']}）重复，建议确认是否跳过以免浪费求解预算。")
    warnings = list(adj.get("warnings") or [])
    if msg not in warnings:
        warnings.append(msg)
    adj["warnings"] = warnings
    log(t, "量化尺寸重复提示", msg)


_QUANT_MARKERS = (
    "proposedMil",
    "proposedAfterMil",
    "quantizationStep",
    "quantized",
    "limitGridMil",
    "geometrySignature",
    "padDiameterGridMil",
    "duplicateOf",
)
_SINGLE_REQUIRED_QUANT_FIELDS = (
    "unit",
    "proposedMil",
    "afterMil",
    "limitGridMil",
    "quantizationStep",
    "quantized",
    "geometrySignature",
)
_NFP_REQUIRED_QUANT_FIELDS = ("padDiameterMil", "padDiameterGridMil")
_PER_LAYER_TOP_REQUIRED_FIELDS = ("quantized", "geometrySignature")


def _adjustment_is_legacy(adj):
    """仅当记录顶层及全部子层均不含任何 _QUANT_MARKERS 键时，才认定为纯旧记录。"""
    if not isinstance(adj, dict):
        return False
    if any(k in adj for k in _QUANT_MARKERS):
        return False
    if "perLayer" in adj:
        pair = adj.get("perLayer")
        if not isinstance(pair, list) or not pair:
            return False
        if any(not isinstance(part, dict) or any(k in part for k in _QUANT_MARKERS) for part in pair):
            return False
    return True


def _field_matches(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def _verify_single_quant_fields(stored, recomputed, label="调整记录"):
    required = list(_SINGLE_REQUIRED_QUANT_FIELDS)
    if recomputed.get("kind") == "nfp":
        required.extend(_NFP_REQUIRED_QUANT_FIELDS)
    for field in required:
        require(field in stored and stored.get(field) is not None,
                f"{label}缺少必需的量化字段 {field}，拒绝生成意图")
        require(_field_matches(stored[field], recomputed[field]),
                f"{label}字段 {field}（{stored[field]!r}）与重算结果（{recomputed[field]!r}）不一致，拒绝生成意图")


def _verify_quantized_adjustment(adj, values):
    """对新量化记录执行必需字段完备性校验，并逐项比对重算结果。"""
    if "perLayer" in adj:
        pair = adj.get("perLayer")
        if isinstance(pair, list) and pair:
            has_step = [isinstance(part, dict) and part.get("quantizationStep") is not None for part in pair]
            if any(has_step) and not all(has_step):
                raise ValueError("联合开窗各层量化字段不完整或新旧混用，拒绝放行")
    recomputed = adjustment(adj, values, legacy=False)
    if "perLayer" in adj:
        pair = adj.get("perLayer")
        require(isinstance(pair, list) and len(pair) == len(recomputed["perLayer"]),
                "联合开窗 perLayer 结构与重算结果不一致，拒绝生成意图")
        for field in _PER_LAYER_TOP_REQUIRED_FIELDS:
            require(field in adj and adj.get(field) is not None,
                    f"联合开窗顶层缺少必需的量化字段 {field}，拒绝生成意图")
            require(_field_matches(adj[field], recomputed[field]),
                    f"联合开窗顶层字段 {field}（{adj[field]!r}）与重算结果（{recomputed[field]!r}）不一致，拒绝生成意图")
        for stored_part, rec_part in zip(pair, recomputed["perLayer"]):
            layer_label = f"联合开窗层 {rec_part.get('layer', '?')}"
            _verify_single_quant_fields(stored_part, rec_part, label=layer_label)
    else:
        _verify_single_quant_fields(adj, recomputed, label="调整记录")
    return recomputed


def _require_exact_number(value, label, *, allow_zero=True):
    """校验有限数值并确保可无损转换为 IEEE-754 float64，返回 (Decimal, float)。"""
    require(type(value) in (float, int) and value >= 0 and value < float("inf"),
            f"请核对{label}（须为有限非负数）")
    dec = _quantize.to_decimal(value, name=label)
    if not allow_zero:
        require(dec > 0, f"请核对{label}（须为正数）")
    exact = _quantize.to_exact_float(dec, name=label)
    return dec, exact


def _raw_size_limit(values, name, size, limit_dec, unit):
    cap = values[name + " 最大" + size]
    if cap == "自动":
        return limit_dec
    return min(limit_dec, _quantize.convert_length(cap, "mil", unit))


def quantize_proposal(value, values, *, kind, limit_mil, unit="mil", pad_diameter_mil=None):
    """在改模与构建候选前，先按冻结配置和工程步进计算唯一合法的目标尺寸。

    - 配置上限（`Anti-pad 最大半径` / `NFP 最大直径`）固定为 `mil`，会按精确定义
      `1 mil = 0.0254 mm` 换算至 `unit` 后再比较并执行 `ROUND_FLOOR` 向内对齐；
    - `pad_diameter_mil`（仅 NFP）按 `ROUND_CEILING` 向内对齐作为安全下界；
    - 全程使用 `Decimal` 与 IEEE-754 精确表示校验，越界或无合法网格点直接抛 `ValueError`。
    """
    require(kind in ("antiPad", "nfp"), "请选择 Anti-pad 或 NFP")
    anti = kind == "antiPad"
    name, size = ("Anti-pad", "半径") if anti else ("NFP", "直径")
    require(values.get("调整 " + name) == "是", f"冻结配置未启用 {name}")
    norm_unit = _quantize.normalize_unit(unit)
    grid_step = _quantize.step_for_unit(norm_unit)

    proposed_dec, proposed_val = _require_exact_number(value, "原始提议尺寸")
    limit_dec, limit_val = _require_exact_number(limit_mil, f"实测上限（{norm_unit}）")

    raw_limit_dec = _raw_size_limit(values, name, size, limit_dec, norm_unit)
    limit_grid_dec = _quantize.quantize_value(raw_limit_dec, norm_unit, mode="floor").quantized

    pad_dec = None
    pad_val = None
    pad_grid_dec = None
    if not anti:
        require(pad_diameter_mil is not None,
                "新 NFP 提议必须提供目标信号孔功能 Pad 外径（padDiameterMil）")
        pad_dec, pad_val = _require_exact_number(
            pad_diameter_mil, f"目标信号孔功能 Pad 外径（{norm_unit}）", allow_zero=False
        )
        pad_grid_dec = _quantize.quantize_value(pad_dec, norm_unit, mode="ceil").quantized
        require(proposed_dec >= pad_dec,
                f"NFP 直径不得小于该信号孔功能 Pad 外径 {_quantize.format_quantity(pad_dec, norm_unit)}")

    require(proposed_dec <= raw_limit_dec,
            f"{name} {size}超过实测或配置上限（上限 {_quantize.format_quantity(raw_limit_dec, norm_unit)}）")
    q_res = _quantize.quantize_in_bounds(
        proposed_dec, norm_unit, low=pad_dec, high=raw_limit_dec, clamp=False,
    )
    after_dec = q_res.quantized
    require(after_dec > 0, "量化后目标尺寸须大于 0")
    after_val = _quantize.to_exact_float(after_dec, name="量化目标尺寸")
    out = dict(
        kind=kind,
        unit=norm_unit,
        proposedMil=proposed_val,
        afterMil=after_val,
        limitMil=limit_val,
        limitGridMil=_quantize.to_exact_float(limit_grid_dec, name="安全上限网格值"),
        quantizationStep=_quantize.to_exact_float(grid_step, name="步进值"),
        quantized=(proposed_dec != after_dec),
    )
    if pad_dec is not None and pad_grid_dec is not None:
        out["padDiameterMil"] = pad_val
        out["padDiameterGridMil"] = _quantize.to_exact_float(pad_grid_dec, name="功能 Pad 下界网格值")
    return out


def adjustment(body, values, *, task=None, legacy=False, root=None):
    """核验登记的原生回读证据并核对工程步进量化目标。

    - 新提议/登记（`legacy=False`）：先量化提议值（`proposedMil` 或缺省 `afterMil`），
      再严格核对实测回读 `afterMil == expected_after`，绝不静默篡改非网格实测值。
    - 历史/旧在途复核（`legacy=True`）：仅校验基础字段与物理边界，不重新量化也不改写原值。
    """
    if body.get("kind") == "groundPatch":
        result = ground_patch.validate(body, values, task)
        if root is not None:
            base = next((r for r in reversed(current_rounds(task))
                         if r["version"] == task["resumeVersion"]), None)
            round_plots.confirm_reference_peak(root, task, base, result)
        elif "routePeakPs" in body:
            result["routePeakPs"] = body["routePeakPs"]
        return result
    names = []
    if task and task.get("verification") != "reviewed":
        names = [x["name"] for x in task.get("layers", []) if isinstance(x, dict) and x.get("name")]
    if "perLayer" not in body:
        return _single_adjustment(body, values, names, legacy=legacy)
    # 两个相关参考层可验证同一个假设。各自的上限、原尺寸和净距不能混用。
    pair = body["perLayer"]
    require(body.get("kind") == "antiPad" and isinstance(pair, list) and len(pair) == 2,
            "联合开窗仅支持两层 Anti-pad")
    require(not any(k in body for k in ("layer", "bridge", "beforeMil", "afterMil", "limitMil", "gapMil")),
            "联合开窗请将各层尺寸、加桥与净距分别放入 perLayer")
    require(body.get("netChanged") is True and body.get("validated") is True,
            "请核实联合开窗实铜变化并完成 Validate")
    if not legacy:
        for obj in [body, *pair]:
            if isinstance(obj, dict) and "unit" in obj:
                _quantize.normalize_unit(obj["unit"])
    top_unit = None
    if "unit" in body and body.get("unit") is not None:
        top_unit = _quantize.normalize_unit(body["unit"])
    rows = []
    for item in pair:
        require(isinstance(item, dict) and "perLayer" not in item and item.get("kind", "antiPad") == "antiPad",
                "请分别提供两层 Anti-pad 回读")
        item_body = dict(item, kind="antiPad")
        if "unit" in item and item.get("unit") is not None:
            item_unit = _quantize.normalize_unit(item["unit"])
            if top_unit is not None:
                require(item_unit == top_unit, "联合开窗顶层与各层单位不一致")
            item_body["unit"] = item_unit
        elif top_unit is not None:
            item_body["unit"] = top_unit
        rows.append(_single_adjustment(item_body, values, names, legacy=legacy))
    a, b = [item["layer"] for item in rows]
    require(not layer_names.candidates(a, [b]) and not layer_names.candidates(b, [a]),
            "联合开窗须对应两个不同的物理层")
    result = dict(kind="antiPad", perLayer=rows, netChanged=True, validated=True,
                  readback=evidence(body, "readback", "联合开窗回读与 Validate 依据"))
    row_units = {item.get("unit") for item in rows if item.get("unit") is not None}
    if top_unit is not None and len(row_units) <= 1:
        result["unit"] = top_unit
    elif len(row_units) == 1 and all(item.get("unit") is not None for item in rows):
        result["unit"] = next(iter(row_units))
    if not legacy:
        result["quantized"] = any(item.get("quantized") for item in rows)
        sig = _quantize.geometry_signature(result)
        if sig is not None:
            result["geometrySignature"] = sig
    return result


def _single_adjustment(body, values, names, *, legacy=False):
    kind = body.get("kind")
    require(kind in ("antiPad", "nfp"), "请选择 Anti-pad 或 NFP")
    anti = kind == "antiPad"
    name, size = ("Anti-pad", "半径") if anti else ("NFP", "直径")
    require(values.get("调整 " + name) == "是", f"冻结配置未启用 {name}")
    require(body.get("netChanged") is True, "须核实实铜净变化，未改变实铜请跳过求解")
    require(body.get("validated") is True, "请先完成回读和 Validate 校验")
    bridge = body.get("bridge", False)
    require(type(bridge) is bool and (not bridge or anti and values.get("开窗形状") == "跑道形"),
            "加桥仅适用于跑道形 Anti-pad")
    unit = _quantize.normalize_unit(body.get("unit", "mil"))
    grid_step = _quantize.step_for_unit(unit)
    grid_label = _quantize.format_quantity(grid_step, unit)
    result = dict(kind=kind, layer=evidence(body, "layer", "实际层"), bridge=bridge,
                  readback=evidence(body, "readback", "实铜差异、回读及 Validate 依据"),
                  netChanged=True, validated=True)
    if names:
        result["layer"] = layer_names.resolve(result["layer"], names, label="物理层", required=False)
    labels = {
        "beforeMil": f"修改前尺寸（{unit}）",
        "afterMil": f"修改后实测尺寸（{unit}）",
        "limitMil": f"可达上限（{unit}）",
        "gapMil": f"最小铜间距（{unit}）",
    }
    decs = {}
    for key in ("beforeMil", "afterMil", "limitMil", "gapMil"):
        dec, exact = _require_exact_number(body.get(key), labels[key])
        decs[key] = dec
        result[key] = exact
    before_dec = decs["beforeMil"]
    after_dec = decs["afterMil"]
    limit_dec = decs["limitMil"]
    gap_dec = decs["gapMil"]

    # 冻结配置中的上限与最小铜间距固定为 mil，必须精确换算到当前 unit 再比较。
    raw_limit_dec = _raw_size_limit(values, name, size, limit_dec, unit)
    min_gap_dec = _quantize.convert_length(values["最小铜间距"], "mil", unit)
    require(before_dec <= raw_limit_dec,
            f"{name} 原{size}超过实测或配置上限（上限 {_quantize.format_quantity(raw_limit_dec, unit)}）")

    if legacy:
        if not anti and "padDiameterMil" in body:
            pad_dec, pad_val = _require_exact_number(
                body["padDiameterMil"], f"目标信号孔功能 Pad 外径（{unit}）", allow_zero=False
            )
            require(after_dec >= pad_dec,
                    f"NFP 直径不得小于该信号孔功能 Pad 外径 {_quantize.format_quantity(pad_dec, unit)}")
            result["padDiameterMil"] = pad_val
        require(after_dec <= raw_limit_dec,
                f"{name} {size}超过实测或配置上限（上限 {_quantize.format_quantity(raw_limit_dec, unit)}）")
        require(after_dec > 0 and (before_dec > 0 or not anti), "尺寸须为正，首次添加 NFP 时原直径可填 0")
        require(before_dec != after_dec or bridge, "尺寸无变化，请检查实铜差异")
        require(gap_dec >= min_gap_dec,
                f"实测铜间距 {_quantize.format_quantity(gap_dec, unit)} 小于配置要求 {_quantize.format_quantity(min_gap_dec, unit)}")
        if "unit" in body and body.get("unit") is not None:
            result["unit"] = unit
        if "proposedMil" in body and body.get("proposedMil") is not None:
            result["proposedMil"] = body["proposedMil"]
        return result

    if "proposedMil" in body and body.get("proposedMil") is not None:
        raw_proposed = body.get("proposedMil")
    elif "proposedAfterMil" in body and body.get("proposedAfterMil") is not None:
        raw_proposed = body.get("proposedAfterMil")
    else:
        raw_proposed = result["afterMil"]
    proposed_dec, proposed_val = _require_exact_number(raw_proposed, f"原始提议尺寸（{unit}）")
    limit_grid_dec = _quantize.quantize_value(raw_limit_dec, unit, mode="floor").quantized

    low_bound = None
    low_grid_dec = None
    # 新 NFP 强制要求目标信号孔功能 Pad 外径，仅 legacy=True 允许兼容历史缺项。
    if not anti:
        require("padDiameterMil" in body and body.get("padDiameterMil") is not None,
                "新 NFP 提议必须提供目标信号孔功能 Pad 外径（padDiameterMil）")
        pad_dec, pad_val = _require_exact_number(
            body["padDiameterMil"], f"目标信号孔功能 Pad 外径（{unit}）", allow_zero=False
        )
        low_bound = pad_dec
        low_grid_dec = _quantize.quantize_value(pad_dec, unit, mode="ceil").quantized
        require(proposed_dec >= pad_dec,
                f"NFP 直径不得小于该信号孔功能 Pad 外径 {_quantize.format_quantity(pad_dec, unit)}")
        result["padDiameterMil"] = pad_val
        result["padDiameterGridMil"] = _quantize.to_exact_float(low_grid_dec, name="功能 Pad 下界网格值")

    require(proposed_dec <= raw_limit_dec,
            f"{name} {size}超过实测或配置上限（上限 {_quantize.format_quantity(raw_limit_dec, unit)}）")
    # 先量化提议值，再强制核对工程实际回读值是否与量化目标一致，绝不静默改写非网格回读。
    q_res = _quantize.quantize_in_bounds(
        proposed_dec, unit, low=low_bound, high=raw_limit_dec, clamp=False,
    )
    expected_after_dec = q_res.quantized
    require(
        after_dec == expected_after_dec,
        f"实测回读尺寸 {_quantize.format_quantity(after_dec, unit)} 与工程步进量化目标 "
        f"{_quantize.format_quantity(expected_after_dec, unit)} 不一致，"
        f"请先按 {_quantize.format_quantity(expected_after_dec, unit)} 修改实铜并重新回读后再登记",
    )
    expected_after_val = _quantize.to_exact_float(expected_after_dec, name="量化目标尺寸")
    result["afterMil"] = expected_after_val

    require(expected_after_dec > 0 and (before_dec > 0 or not anti), "尺寸须为正，首次添加 NFP 时原直径可填 0")
    require(before_dec != expected_after_dec or bridge, "尺寸无变化，请检查实铜差异")
    require(gap_dec >= min_gap_dec,
            f"实测铜间距 {_quantize.format_quantity(gap_dec, unit)} 小于配置要求 {_quantize.format_quantity(min_gap_dec, unit)}")

    result.update(
        unit=unit,
        proposedMil=proposed_val,
        limitGridMil=_quantize.to_exact_float(limit_grid_dec, name="安全上限网格值"),
        quantizationStep=_quantize.to_exact_float(grid_step, name="步进值"),
        quantized=(proposed_dec != expected_after_dec),
    )
    sig = _quantize.geometry_signature(result)
    if sig is not None:
        result["geometrySignature"] = sig
    if before_dec and not _quantize.is_on_grid(before_dec, unit):
        result["warnings"] = [
            f"实测起始值 {_quantize.format_quantity(before_dec, unit)} 未在 {grid_label} 网格上，"
            f"首步已直接过渡至工程网格值 {_quantize.format_quantity(expected_after_dec, unit)}。"
        ]
    return result


def prepare(t, body, *, native_entry=None):
    require(not t["intent"] and not t["submission"], "先核对在途作业，禁止重复派发")
    baseline = t["phase"] == 3
    version = evidence(body, "version", "作业版号")
    detail = evidence(body, "detail", "授权和派发依据")
    evidence(t, "signed", "已签收版本")
    if not baseline:
        evidence(t, "resumeVersion", "可恢复出发版")
        require(len(t["trial"]) == 3 and t["adjustment"], "请先登记修改、实铜回读和 Validate 依据")
        require(not t.get("observation") or valid_observation(t, t["frozenValues"]),
                "旧版观察期缺少可比 TDR，请中断未提交的旧方案，核对保留版后重新试调")
        if t["adjustment"].get("kind") == "groundPatch":
            adjustment(t["adjustment"], t["frozenValues"], task=t)
        elif _adjustment_is_legacy(t["adjustment"]):
            adjustment(t["adjustment"], t["frozenValues"], legacy=True)
        else:
            _verify_quantized_adjustment(t["adjustment"], t["frozenValues"])
        require(t["used"] < t["frozenValues"]["最大试调轮数"], "试调预算已用尽")
        require(version != t["signed"] and not any(
            x["version"] == version for x in t["rounds"][t["roundStart"]:]),
            "请保留签收版和已评估版本，给候选使用独立版号")
    number = 0 if baseline else t["used"] + 1
    t["intent"] = dict(intentId=uuid.uuid4().hex, version=version, number=number,
                       baseVersion=t["signed"] if baseline else t["resumeVersion"],
                       cycleId=t["cycleId"], roundStart=t["roundStart"], snapshot=t["frozen"], frozenHash=t["frozenHash"],
                       detail=detail, time=now(), adjustment=t["adjustment"])
    import memory_host
    memory_host.prepare(t, version, native_entry)
    memory_v1.bind(t, body)
    t["attempts"].append(dict(t["intent"], status="prepared", steps=list(t["trial"])))
    log(t, f"第 {number} 轮 · 登记派发意图", f"{version} · {detail}")


def submit(t, body, *, queue_instance=None):
    memory_v1.check_lock(t, body)
    intent = t["intent"]
    require(intent and intent["intentId"] == body.get("intentId"), "请核对当前派发意图，勿重复提交")
    require(bool(intent.get("queueManaged")) == (queue_instance is not None),
            "该计划由 JobQueue 托管，请先核对队列回执，不可手工绑定")
    require(evidence(body, "version", "作业版号") == intent["version"], "作业版号与派发意图不一致")
    job = evidence(body, "jobId", "本任务唯一的外部提交编号")
    detail = evidence(body, "detail", "外部提交依据")
    require(not any(a.get("jobId") == job and (queue_instance is None or a.get("queueInstance") == queue_instance)
                    for a in t["attempts"]), "该提交已记账，请勿重复提交")
    number = intent["number"]
    if number:
        t["used"] += 1
    t["submission"] = dict(intent, jobId=job, preparedAt=intent["time"], preparation=intent["detail"],
                           detail=detail, time=now())
    t["attempts"][-1].update(t["submission"], status="submitted")
    t["intent"] = None
    log(t, f"第 {number} 轮 · 登记提交 {job}", f"{intent['version']} · {detail}")


def queue_bind(db, t, *, instance, job_id, intent_id, version, created_at):
    """仅登记已核实的远端回执。调用方持记录锁，连同队列状态及修订号一次写入。"""
    require(isinstance(instance, str) and instance.strip() and type(job_id) is int and job_id > 0
            and isinstance(created_at, str) and created_at.strip(), "JobQueue 实例、作业号或创建时间无效")
    # 任务收尾或删除后仍保留索引。不同实例允许使用相同的外部编号。
    key = json.dumps([instance, job_id], separators=(",", ":"))
    receipt = dict(caseId=t["id"], intentId=intent_id, version=version, createdAt=created_at)
    receipts = db.get("queueReceipts", {})
    if key in receipts:
        require(receipts[key] == receipt, "该 JobQueue 作业已登记，任务、派发计划、版本或创建时间不一致")
        return False
    require(db["tasks"].get(t["id"]) is t, "请重新读取任务后核对队列回执")
    intent = t["intent"]
    require(intent and intent.get("queueManaged") is True and intent["intentId"] == intent_id
            and intent["version"] == version
            and not t["submission"] and t["attempts"] and t["attempts"][-1].get("intentId") == intent_id
            and intent.get("queueInstance", instance) == instance, "请核对 JobQueue 托管计划与实例")
    require(t["phase"] in (3, 4) and intent["number"] == (0 if t["phase"] == 3 else t["used"] + 1)
            and intent["cycleId"] == t["cycleId"] and intent["roundStart"] == t["roundStart"]
            and intent["snapshot"] == t["frozen"] and intent["frozenHash"] == t["frozenHash"],
            "作业与当前审模周期、轮次或冻结配置不一致")
    # 已发出的作业即使遇到暂停或接手也要记账，不通过此入口启动求解。
    submit(t, dict(intentId=intent_id, version=version, jobId=str(job_id),
                   detail=f"JobQueue 回执 · 创建时间 {created_at}"), queue_instance=instance)
    for entry in (t["submission"], t["attempts"][-1]):
        entry.update(queueInstance=instance, queueCreatedAt=created_at)
    db.setdefault("queueReceipts", {})[key] = receipt
    return True


def close_attempt(t, status, detail):
    if status != "recorded":
        memory_v1.reconcile(t, abort=True)
    if t["intent"] or t["submission"]:
        t["attempts"][-1].update(status=status, closedAt=now(), outcome=detail)
        t.update(intent=None, submission=None)
    t["adjustment"] = None


def confirm(t, c):
    values = c["values"]
    policy = {k: x for k, x in values.items() if k not in ("最大试调轮数", "回退等待轮数")}
    if t["frozen"] and t["frozen"] != c["snapshot"]:
        old = t.get("policy") or {}
        changes = {k for k in old.keys() | policy.keys() if old.get(k) != policy.get(k)}
        if changes and t["phase"] == 4 and t["best"] and changes <= {
                "主频段门限", "主频段比较符", "高频段门限", "高频段比较符"}:
            regrade(t, c)
        elif changes:
            t.update(best=None, observation=None, phase=3, resumeVersion=None, roundStart=len(t["rounds"]))
            log(t, "配置变更", "保留历史，按新配置重新核实范围、几何与基线，已有可比证据可复用。")
    t.update(frozen=c["snapshot"], frozenHash=c["hash"], frozenValues=values, phase=max(3, t["phase"]), policy=policy)
    if t["observation"] is not None:
        left = min(t["observation"], values["回退等待轮数"], values["最大试调轮数"] - t["used"])
        if left <= 0:
            t.update(observation=None, resumeVersion=t["best"]["version"])
        else:
            t["observation"] = left
    log(t, "确认配置 " + t["frozen"][:8], "已记录当前配置文件，未启动求解")


def _input_hash(task):
    """同一份输入在其他板、不同裁剪或返工周期不能用来回填旧结果。"""
    target = [task.get(k) for k in ("boardId", "p", "n", "refdes", "pPin", "nPin", "interface", "bbox")]
    if task.get("traceWidthMm"):
        target.append(task["traceWidthMm"])
    if task.get("impedance"):
        target.append(task["impedance"])
    identity = [task["id"], task["cycleId"], target, (task.get("cut") or {}).get("jobId"),
                task["modelInputsSha256"], task["modelInputs"], task.get("stackupFile")]
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _file_stamp(path):
    require(path.resolve() == path and path.is_file(), "原生工程文件不可用")
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _review_artifacts(task, folder, model):
    """以审模通过时保存的两份文件为准。仅信任本案本批的固定路径。"""
    require(task.get("local") and re.fullmatch(r"Build-[0-9a-f]{12}", task["version"]),
            "送审批次不明确，请核对本任务的生成记录")
    out = folder / "modeling" / task["version"][6:]
    require(model == out / "Initial.aedt" and str(model) == task["model"] and out.resolve() == out,
            "送审工程与本任务的建模目录不符")
    names = ("Initial.aedt", "Initial.aedb/edb.def")
    generated = task.get("generatedSha256", task.get("sha256"))
    require(isinstance(generated, dict) and set(generated) == set(names), "缺少原始建模文件摘要")

    def snapshot():
        require(not (out / "Initial.aedt.lock").exists(), "请保存并关闭当前 AEDT 工程，待工程锁释放后再通过审模")
        stamps = []
        for name in names:
            path = out / name
            stamp = _file_stamp(path)
            require(stamp[2] and path.stat().st_nlink == 1, f"请核对 {name}，不能签收空文件或硬链接")
            stamps.append(stamp)
        return stamps

    try:
        before = snapshot()
        current = fast_model.artifacts(out)
        require(before == snapshot(), "签收过程中工程仍在变化，请等待保存完成再点击通过")
    except OSError as exc:
        raise ValueError(f"读取送审工程失败，请核对文件和保存状态，{exc}") from exc
    return generated, current


@lru_cache(maxsize=32)
def _artifact_sha(path, stamp):
    """1.3 的旧回执没有文件标识。仅在首次读取或文件变化时重新计算摘要。"""
    return sha(path)


def _native_validated(task, folder):
    """仅核查生成时的 Validate 回执。手改后的文件由工程师单独签收。"""
    if (task["phase"] != 1 or task.get("signed") or task.get("verification") != "native"
            or not task.get("local") or not re.fullmatch(r"Build-[0-9a-f]{12}", task["version"])):
        return False
    out = folder / "modeling" / task["version"][6:]
    report = out / "readback.json"
    if (task["model"] != str(out / "Initial.aedt")
            or task["checks"] != [dict(label="建模回读", value=str(report))]
            or report.resolve() != report or not report.is_file() or report.stat().st_size > 4 * 1024 * 1024):
        return False
    event = next((h for h in reversed(task["history"]) if h["title"] == "快速建模回读"), None)
    if not event or event["detail"] != str(report) or event["cycleId"] != task["cycleId"]:
        return False
    raw = report.read_bytes()
    if "reportSha256" in event and hashlib.sha256(raw).hexdigest() != event["reportSha256"]:
        return False
    data = json.loads(raw)
    files = ("Initial.aedt", "Initial.aedb/edb.def")
    if not (isinstance(data, dict) and data["validated"] is True and data["solved"] is False
            and data["id"] == task["id"] and data["modelInputHash"] == task["modelInputHash"] == _input_hash(task)
            and data["cutSha256"] == task["cut"]["aedbSha256"] and data["xmlSha256"] == task["stackupFile"]["sha256"]
            and len(task["steps"]) == len(MODELING) and data["details"] == task["steps"][1:]
            and data["sha256"] == task["sha256"] and set(task["sha256"]) == set(files)):
        return False
    for name in files:
        path = out / name
        stamp = _file_stamp(path)
        if (list(stamp) != event.get("fileStamps", {}).get(name)
                and _artifact_sha(path, stamp) != task["sha256"][name]):
            return False
    return True


class Workbench:
    target = None
    task_drafts = False
    selection = None
    view_revision = None

    def __init__(self, root: Path, context: Path | None = None, *, project_root: Path | None = None):
        self.project_root = project_root.resolve() if project_root else None
        require(not self.project_root or (self.project_root.is_dir() and self.project_root.parent != self.project_root),
                "请选择具体的可信工程目录")
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.file = self.root / "workbench.json"
        if not self.file.exists():
            db = dict(revision=0, current=None, tasks={}, boards={}, boardId=None)
            if context:
                t = create(json.loads(Path(context).read_bytes()), context=True)
                self.add_task(db, t)
            self.write(db)

    def read(self):
        db = json.loads(self.file.read_bytes())
        db.setdefault("boards", {})
        db.setdefault("boardId", None)
        for task in db["tasks"].values():
            migrate_task(task)
        return db

    def advance_cut(self, db, task):
        """只自动登记原生回读。人工审模针对最后生成的 AEDT 工程。"""
        cut = task.get("cut")
        if (not cut or task["phase"] != 0 or task["mode"] != "active"
                or not task.get("boardId") or cut.get("status") != "ready"
                or not storage_available(self.root, task)):
            return False
        first = not task["steps"]
        if not first and not boards.just_cut(task):
            return False  # 保留历史人工复核记录，不干预已在后续步骤的工作副本。
        try:
            board = db["boards"][task["boardId"]]
            boards.check_readback(task, board, board_jobs.cut_request(self.root, task))
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            cut.update(status="failed", verified=False, error=f"裁剪回读不匹配，{exc}。请核对并重新裁剪。")
        else:
            if board_jobs.check_copy(self.root, task, reviewing=first):
                if not first:
                    return False
                cut.update(autoVerified=True, verifiedAt=now())
                task["model"] = cut["aedb"]
                detail = f"自动回读 {cut['jobId']} · {cut['evidence']}"
                task["steps"].append(detail)
                log(task, MODELING[0], detail)
                return True
        if not first:
            task.update(steps=[], model="")
            cut["autoVerified"] = False
        log(task, "裁剪回读失败", cut["error"])
        return True

    def refreshed(self):
        db = self.read()
        changed = board_jobs.refresh(self.root, db)
        for task in db["tasks"].values():
            changed |= self.advance_cut(db, task)
        if changed:
            db["revision"] += 1
            self.write(db)
        return db

    def write(self, db):
        for task in db["tasks"].values():
            memory_v1.reconcile(task)
            memory_v1.expire(task)
            if task.get("modelInputsSha256"):
                task["modelInputHash"] = _input_hash(task)
        # Also catch background cut completions and legacy single-case edits.
        cases.reconcile(db, self.read() if self.file.exists() else {"tasks": {}})
        self._save_records(db)

    def _save_records(self, db):
        with tempfile.NamedTemporaryFile(dir=self.root,delete=False) as f:
            f.write(json.dumps(db,ensure_ascii=False,indent=2,allow_nan=False).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        replace_record(Path(f.name), self.file)

    def locations(self, t):
        model = (Path(t["model"]) if t.get("local") and t["model"]
                 else project_model(t.get("model"), self.project_root) if t.get("signed") else None)
        return task_directory(self.root, t), model

    def add_task(self, db, task):
        task["taskFolder"] = task_name(task["name"])
        directory, _ = self.locations(task)
        for other in db["tasks"].values():
            if Path(other.get("projectPath") or self.root) == directory.parent.parent:
                require(directory.name.casefold() not in (other["name"].casefold(), task_folder_name(other).casefold()),
                        "项目内已有同名任务，请换一个任务名称")
        try:
            # 独占创建整个目录，不能接管用户文件夹或仅删除了记录的旧工程。
            directory.mkdir(parents=True, exist_ok=False)
            (directory / "modeling").mkdir()
            task_removal.bind(task, directory)
        except FileExistsError as exc:
            raise ValueError("同名任务目录已存在，请换一个任务名称，原文件已保留") from exc
        except OSError as exc:
            raise ValueError(f"无法在项目目录创建任务，{exc}") from exc
        db["tasks"][task["id"]] = task
        db["current"] = task["id"]

    def board_signal_count(self, db, task):
        """按任务绑定的板次核对，不能用工作台当前打开的其他板。0 表示板次未核实。"""
        if not task.get("boardId") or task["phase"] != 0:
            return None
        try:
            board = db["boards"][task["boardId"]]
            boards.check_binding(task, board)
            layers = board.get("layers") or board_jobs.load_index(self.root, board)["layers"]
            if (isinstance(layers, list) and all(isinstance(name, str) and name.strip() for name in layers)
                    and len(set(layers)) == len(layers)):
                return len(layers)
        except (KeyError, ValueError, TypeError, OSError, RuntimeError):
            pass
        return 0

    def case_rows(self, db):
        rows = []
        for ident, t in db["tasks"].items():
            cut = t.get("cut") or {}
            running = cut.get("status") == "running"
            error = "局部裁剪失败，请查看任务详情" if cut.get("status") == "failed" and not t["steps"] else ""
            ready = False
            try:
                folder, _ = self.locations(t)
                progress = fast_model.progress(folder)
                running |= bool(progress)
                if progress == fast_model.INTERRUPTED:
                    error = progress
                if t["phase"] == 0 and t.get("modelInputHash") and not running:
                    plan = model_inputs.plan(t, folder, self.board_signal_count(db, t))
                    ready = fast_model.plan(t, plan)["available"]
            except (ValueError, OSError, RuntimeError):
                error = "任务目录或建模输入不可用"
            row = {k: t.get(k, "") for k in ("id", "project", "name", "systemName", "nameVersion", "refdes", "p", "n", "interface",
                                               "boardId", "phase", "mode", "version", "used")}
            row.update(revision=cases.version(db, ident), stage=PHASES[t["phase"]],
                       owner=cases.holder(db, ident), running=running, cutting=cut.get("status") == "running", error=error,
                       readyToBuild=ready and not error, best=(t.get("best") or {}).get("version", ""),
                       pending=bool(t.get("intent") or t.get("submission")))
            rows.append(row)
        return rows

    def state(self, case_id=None, *, claim_key=None):
        db = self.refreshed()
        scoped = case_id is not None
        ident = case_id if scoped else db["current"]
        task = db["tasks"].get(ident)
        require(not scoped or task is not None, "找不到这个任务")
        board = db["boards"].get(task.get("boardId") if scoped else db["boardId"])
        owner = cases.holder(db, ident)
        owns = claim_key is not None and cases.owns(db, ident, claim_key)
        c = {}
        plan = None
        if task:
            try:
                folder, model = self.locations(task)
            except (ValueError, OSError, RuntimeError) as exc:
                task.update(directory="", projectConfigAllowed=False, storageError=str(exc))
                c = dict(ready=False, source="missing", preview=False, filename="", path="", values={},
                         errors={"项目目录": [str(exc)]}, hash="", snapshot="", changed=[], impacts=[])
            else:
                c = configs.inspect_config(folder, model)
                task["directory"] = str(folder)
                round_plots.restore_flatness(self.root, task)
                task["projectConfigAllowed"] = model is not None
                if task["phase"] == 0:
                    plan = model_inputs.plan(task, folder, self.board_signal_count(db, task))
                    source = db["boards"].get(task.get("boardId"))
                    if source and not plan["conductorLayers"] and not task.get("stackupFile"):
                        plan["conductorLayers"] = source.get("layers") or []
            task["stale"] = bool(task["frozen"] and (not c["ready"] or c["snapshot"] != task["frozen"]))
        interruption = None
        if not scoped and task and task.get("submission") and not task.get("storageError"):
            import local_solve
            interruption = local_solve.interruption(self, db, task)
        dag = project(task, c, PHASES, MODELING, TRIAL, interruption) if task else board_progress(board)
        if (plan and task.get("modelInputHash") and task["mode"] == "active"
                and (task["steps"] or not task.get("boardId"))
                and STEP_IDS[0][len(task["steps"])] in plan["readyKeys"]):
            prefix = "返工中。" if task.get("returned") else ""
            dag["detail"] = prefix + ("建模参数已齐全。" if plan["ready"] else "当前步骤的参数已齐全。") + "请交给助手执行并回读，或继续填写其他步骤。"
        native = fast_model.plan(task, plan)
        if plan and (step := fast_model.progress(folder)):
            if step == fast_model.INTERRUPTED:
                native = dict(available=False, running=False, interrupted=True, reason=step)
                dag.update(headline="快速建模 · 需要核对", detail=step + "。请查看最近批次的 failure.txt 和进程状态。")
            else:
                native = dict(available=False, running=True, reason=step)
                dag.update(headline="快速建模 · " + step, detail="正在处理独立副本，重开核验通过后统一登记。请勿重复启动。")
        elif native["available"] and owner and not owns:
            native = dict(available=False, reason="任务已被认领，请由负责人执行")
            dag["detail"] = native["reason"]
        elif native["available"]:
            dag["detail"] = "快速建模已就绪。交给助手可一次完成叠层到 Validate，随后等待审模。"
        context = dict(caseId=ident, revision=cases.version(db, ident), workspaceRevision=db["revision"],
                       ownsClaim=owns) if scoped else dict(revision=db["revision"], cases=self.case_rows(db))
        import optimizer
        context["optimizations"] = optimizer.rows(db, [ident] if scoped else None)
        context["resultStorage"] = result_storage.view(db, ident if scoped else None)
        context["roundPlots"] = round_plots.view(self.root, task, db.get("optimizations", {}).get(ident))
        import antipad_extract
        import antipad_plots
        preview_layers = (task.get("layers") if task else None) or antipad_extract.cached_layers(self.root, task) or []
        context["antipadPreview"] = antipad_extract.status(self.root, task)
        context["antipadLayers"] = preview_layers
        context["antipadPlots"] = antipad_plots.view(
            self.root, task, db.get("optimizations", {}).get(ident), layers=preview_layers)
        context["plotSources"] = round_plots.sources(db, task)
        if not scoped:
            import via_queue
            context["queue"] = via_queue.dashboard(self.root, db)
            if task and task["phase"] == 2 and c.get("ready") and not owner:
                context["autoQueueLabel"] = agent_run.queue_label(self.root)
            if task and task["phase"] in (3, 4):
                draft = dict(db, revision=cases.version(db, ident)) if self.task_drafts else db
                context["baselinePlan"] = agent_run.plan(self, draft, task, owner)
            if task and task.get("automation"):
                context["autoNext"] = agent_run.next_action(self, task, db["tasks"])
            if interruption:
                context["localInterruption"] = interruption
                plan_info = context["baselinePlan"]
                if plan_info.get("available"):
                    plan_info.update(reason=interruption["reason"],
                                     prompt="仅核对本机原单 " + interruption["jobId"] +
                                     "。核对 autoNext.action=check 和 jobId，原样运行 argv 一次后报告回执与现有结果。"
                                     "不派发、不求解、不登记、不修改。由工程师决定是否一键解除中断。")
        if task:
            annotate_reflections(task["rounds"])
            if task["phase"] == 4 and task.get("resumeVersion"):
                context["tdrPlan"] = (context.get("autoNext") or {}).get("tdrPlan") or tdr_flatness.plan(task)
            task.pop("memoryV1", None)
            task.pop("correctionsV1", None)
        return dict(**context, resourceRoot=str(self.root.resolve()), owner=owner, task=task, config=c, modelPlan=plan,
                    nativePlan=native, phases=PHASES, modeling=MODELING, trialSteps=TRIAL,
                    canPickProjectPath=sys.platform == "win32",
                    dag=dag,
                    board=board, boards=([board] if board else []) if scoped else list(db["boards"].values()),
                    tasks=[{k:t.get(k) for k in ("id","name","systemName","nameVersion","phase","mode","version","boardId",
                                                 "p","n","refdes","interface","project","projectPath")}
                           for t in ([task] if scoped else db["tasks"].values())])

    def case_action(self, body):
        op = body["action"]
        if op == "teamStatus":
            db = self.read()
            selected = cases.team_tasks(db, body)
            rows = []
            for row in self.case_rows(dict(db, tasks=selected)):
                task = selected[row["id"]]
                validated = False
                if task["phase"] == 1 and not row["error"]:
                    try:
                        folder, _ = self.locations(task)
                        validated = _native_validated(task, folder)
                    except (ValueError, OSError, RuntimeError, TypeError, KeyError, AttributeError):
                        pass  # 回执已损坏或项目不可用，不泄露本地路径。
                rows.append(dict(id=row["id"], revision=row["revision"], readyToBuild=row["readyToBuild"],
                                 owned=bool(row["owner"]), running=row["running"], mode=row["mode"],
                                 nativeValidated=validated))
            return dict(cases=rows)
        if op == "caseList":
            db = self.refreshed()
            return dict(revision=db["revision"], cases=self.case_rows(db))
        key = body.get("claimKey")
        if op in ("caseState", "caseSummary"):
            ident = text(body, "id", "任务编号")
            require(ident == body["id"] == body.get("caseId", ident), "请核对任务编号")
            state = self.state(ident, claim_key=key)
            if op == "caseSummary":
                from sync import summary
                return summary(state)
            return state
        db = self.refreshed()
        task = cases.authorize(db, body)
        ident = task["id"]
        import optimizer
        optimizer.guard(db, ident, op)
        if op == "caseClaim":
            require(not agent_run.active(task), "本案正在自动优化，请先由工程师接手")
            folder, _ = self.locations(task)
            require(not fast_model.progress(folder), "正在建模，请核对原作业后再认领")
            log(task, "认领任务", cases.holder(db, ident))
        elif op == "caseRelease":
            folder, _ = self.locations(task)
            require(not fast_model.progress(folder), "建模尚未退出，请核对原作业后再交还")
            log(task, "交还任务", cases.holder(db, ident))
            del db["claims"][ident]
        else:
            require(task.get("boardId") == body.get("boardId", task.get("boardId")), "任务和源板不一致")
            require(op != "abort" or not (task.get("submission") or {}).get("queueManaged"),
                    "托管作业请交还工程师在工作台人工记录中断")
            if op == "step" and task["phase"] in (0, 4):
                phase = task["phase"]
                steps = task["steps" if phase == 0 else "trial"]
                prefix = "model" if phase == 0 else "trial"
                require(len(steps) < len(STEP_IDS[phase])
                        and body.get("stepId") == prefix + "." + STEP_IDS[phase][len(steps)],
                        "步骤不匹配，请核对当前 dag.currentStep，勿重复登记")
                require(not steps or text(body, "detail", "步骤依据") != steps[-1],
                        "证据与上一步相同，请核对已登记的回执")
                if phase == 0 and len(steps) == 6:
                    model = Path(text(body, "model", "送审工程"))
                    folder, _ = self.locations(task)
                    require(model.is_absolute() and model.resolve().is_relative_to(folder)
                            and model.is_file(), "多任务送审请使用本任务目录内已保存的工程")
            self.change(task, body, op, self.board_signal_count(db, task), db.get("boards", {}).get(task.get("boardId")))
            if op in cases.CONTROL:
                db.get("claims", {}).pop(ident, None)
        db["revision"] += 1
        self._save_action(db, task if op == "record" else None, body)
        return self.state(ident, claim_key=key)

    def _save_action(self, db, scored, body):
        if scored:
            pair = round_plots.manual(self, db, scored, body.get("plotInputs"))
            import memory_host
            memory_host.before_record(scored, pair)
            memory_v1.register(self, scored, pair, body, "manual")
        self.write(db)
        if scored:
            result_storage.sweep(self, db)

    def _finish_local_build(self, body):
        """只接收原任务仍在执行的单案建模批次。页面选择和其他任务可以独立推进。"""
        import optimizer
        db = self.refreshed()
        task = cases.lookup(db, body)
        ident = task["id"]
        require(body["action"] == "builtModel" and "caseId" not in body and "claimKey" not in body
                and type(body.get("revision")) is int and 0 <= body["revision"] <= db["revision"]
                and type(body["buildCaseRevision"]) is int and body["buildCaseRevision"] == cases.version(db, ident),
                "原任务版本已改变，请核对建模记录" + cases.revision_hint(db, ident))
        require(not cases.holder(db, ident) and task["mode"] == "active" and task["phase"] == 0,
                "任务归属或阶段已变化，不能登记本批次")
        optimizer.guard(db, ident, "builtModel")
        board = db["boards"].get(task.get("boardId"))
        require(board and body.get("boardId", board["id"]) == board["id"], "任务和源板不一致")
        boards.check_binding(task, board)
        folder, _ = self.locations(task)
        lock = folder / "modeling" / "build.lock"
        try:
            with lock.open(encoding="utf-8") as stream:
                run = stream.readline(64).strip()
        except OSError:
            raise ValueError("未找到本批次建模锁，请核对原任务") from None
        require(run and run == body.get("run"), "建模批次已变化，不能登记旧回读")
        self.change(task, body, "builtModel", self.board_signal_count(db, task), board)
        db["revision"] += 1
        self.write(db)
        return self.state(ident)

    def act(self, body):
        require(type(body) is dict and isinstance(body.get("action"), str), "请提供工作台操作")
        op = body["action"]
        if self.target:
            require(body.get("id") == self.target and not {"caseId", "claimKey", "buildCaseRevision"}.intersection(body)
                    and (op in agent_run.ACTIONS or op in cases.EVENTS - {"builtModel"}),
                    "仅可登记原交接任务的工作记录")
        if "buildCaseRevision" in body:
            return self._finish_local_build(body)
        if op in ("optimizeStatus", "optimizeRun"):
            import optimizer
            return optimizer.action_locked(self, body)
        if op == "queueStatus":
            import via_queue
            return via_queue.dashboard(self.root, self.read())
        if op == "antipadPreview":
            import antipad_extract
            import antipad_plots
            db = self.read()
            ident = body.get("id") or db["current"]
            task = db["tasks"].get(ident)
            require(task is not None, "找不到这个任务")
            if body.get("finalReport") is True:
                import final_report
                status = final_report.prepare_geometry(self.root, task)
                return dict(revision=db["revision"], id=ident, state=status)
            res = antipad_extract.preview(self.root, task, force=bool(body.get("force")))
            if res.get("state") == "ready" and res.get("layers"):
                res["antipadPlots"] = antipad_plots.view(
                    self.root, task, db.get("optimizations", {}).get(ident), layers=res["layers"])
            return dict(revision=db["revision"], id=ident, **res)
        if op in cases.READ or op in ("caseClaim", "caseRelease") or "caseId" in body or "claimKey" in body:
            return self.case_action(body)
        require(type(body.get("revision")) is int, "记录已更新，请刷新后重试")
        if op == "renameTask":
            raise ValueError("任务名称创建后不能修改")
        # 文件分块和地孔预览轮询不推进其他任务的原生作业，结束上传时再合并状态。
        queries = ("boardChunk", "boardOffset", "boardGround", "boardImpedance", "boardImpedanceStackup")
        db = self.read() if op in queries else self.refreshed()
        # 已开启的上传只操作自己的暂存文件。完成时在锁内向最新记录追加板次。
        if op in ("boardChunk", "boardOffset", "boardFinish"):
            require(0 <= body["revision"] <= db["revision"], "上传修订号无效")
        elif self.target:
            require(cases.version(db, self.target) == body["revision"],
                    "该任务版本已变化，请重新读取原任务" + cases.revision_hint(db, self.target))
        elif self.selection and op in ("select", "boardHome", "boardOpen", "new", "boardTarget"):
            # 导航和新增基于最新列表，仍要检查板次归属、引脚和项目路径。
            require(0 <= body["revision"] <= db["revision"], "记录已更新，请刷新后重试")
        elif (self.view_revision is not None and db["current"] and self.selection == "task/" + db["current"]
              and body.get("id") == db["current"] and op in (
                  "modelInputs", "modelImport", "stackupUpload", "boardCut", "boardBox", "editTarget",
                  "note", "direction", "approve", "return", "back", "upload", "freeze", "pause", "manual",
                  "resume", "step", "prepare", "submit", "abort", "record", "finish")):
            require(0 <= body["revision"] <= db["revision"] and cases.version(db, db["current"]) == self.view_revision,
                    "本任务已更新，请刷新后核对，勿重复提交")
        else:
            require(db["revision"] == body["revision"], "记录已更新，请刷新后重试")
        if op in ("boardCut", "boardBox", "editTarget"):
            require(not cases.holder(db, db["current"]), "任务已被认领，请先接手该任务")
        if op in ("deleteProject", "deleteBoard"):
            self.remove_records(db, body)
        elif op in ("boardOpen", "boardHome"):
            board_id = None
            if op == "boardOpen":
                board_id = text(body, "boardId", "源板")
                require(board_id in db["boards"], "找不到这版源板")
            db.update(boardId=board_id, current=None)
        elif op in ("boardBegin", "boardChunk", "boardOffset", "boardFinish", "boardRetry", "boardCut"):
            if op == "boardCut":
                self.edit_region(db, body)
            result = board_jobs.action(self.root, db, body)
            if result is not None:
                return result
        elif op == "boardBox":
            self.edit_region(db, body)
        elif op == "editTarget":
            board = self.selected_board(db, body)
            task = db["tasks"].get(db["current"])
            require(task and task["id"] == body.get("id"), "请重新选择当前目标")
            require("name" not in body or body["name"] == task["name"], "任务名称创建后不能修改")
            boards.check_binding(task, board)
            require(task["mode"] == "active" and task["phase"] == 0 and not task["steps"]
                    and not task["rounds"] and not task["intent"] and not task["submission"]
                    and (task.get("cut") or {}).get("status") in (None, "failed"),
                    "只可修改待裁剪且尚无仿真结果的目标")
            index = board_jobs.load_index(self.root, board)
            folder, _ = self.locations(task)
            fields, match, attachment = board_impedance.resolve(self.root, board, index, body, task, folder)
            fields.setdefault("traceWidthMm", task.get("traceWidthMm", ""))
            updated = create_target(board, index, fields, existing=task)
            boards.reset_cut(task)
            keys = ("systemName", "p", "n", "refdes", "pPin", "nPin", "interface", "route", "pins", "bbox",
                    "anchorPins", "otherPins", "traceWidthMm")
            log(task, "修改优化目标", f"原目标 {task['refdes']} · {task['p']} / {task['n']}，请重新核对参数与裁剪范围")
            task.update({key: updated[key] for key in keys})
            board_impedance.bind(task, folder, index, match, attachment)
        elif op in ("boardSearch", "boardPins", "boardGround", "boardTarget",
                    "boardImpedance", "boardImpedanceStackup"):
            board = self.selected_board(db, body)
            require(board["status"] == "ready", "请等待源板导入和索引回读成功")
            index = board_jobs.load_index(self.root, board)
            if op == "boardGround":
                return dict(revision=db["revision"], **board_ground.preview(self.root, board, index, body))
            if op == "boardImpedanceStackup":
                return dict(revision=db["revision"], **board_impedance.upload(self.root, board, index, body))
            if op == "boardImpedance":
                task = folder = None
                if body.get("taskId"):
                    task = db["tasks"].get(db["current"])
                    require(task and task["id"] == body["taskId"], "请重新选择当前目标")
                    boards.check_binding(task, board)
                    folder, _ = self.locations(task)
                preview = board_impedance.preview(self.root, board, index, body, task, folder)
                return dict(revision=db["revision"], **preview)
            if op != "boardTarget":
                query = boards.search if op == "boardSearch" else boards.pair
                return dict(revision=db["revision"], **query(index, body))
            fields, match, attachment = board_impedance.resolve(self.root, board, index, body)
            t = create_target(board, index, fields)
            self.add_task(db, t)
            if attachment:
                board_impedance.bind(t, self.locations(t)[0], index, match, attachment)
        elif op == "new":
            t = create(body)
            t["project"] = text(body, "project", "项目名称")
            require(len(t["project"]) <= 120, "项目名称最长 120 字")
            t["projectPath"] = resolve_project(self.root, db, t["project"], body.get("projectPath"))
            self.add_task(db, t)
            db["boardId"] = None
        elif op == "select":
            target = text(body,"id","任务")
            require(target in db["tasks"], "找不到这个任务")
            db["current"] = target
            db["boardId"] = db["tasks"][target].get("boardId")
        else:
            require(db["current"] and body.get("id")==db["current"], "请重新选择任务")
            task = db["tasks"][db["current"]]
            import optimizer
            optimizer.guard(db, task["id"], op)
            if op in cases.CONTROL:
                db.get("claims", {}).pop(task["id"], None)
            else:
                require(not cases.holder(db, task["id"]), "任务已被认领，请先接手该任务")
            if task.get("boardId"):
                require(task["boardId"] == db["boardId"] == body.get("boardId", db["boardId"]),
                        "任务和源板不一致，请重新选择任务")
            if op in agent_run.ACTIONS:
                agent_run.advance(self, db, task, body)
                db["revision"] += 1
                self.write(db)
                if op == "autoRecord":
                    result_storage.sweep(self, db)
                return self.state()
            if op == "deleteTask":
                require(not agent_run.active(task), "本案正在自动优化，请先接手")
                import capacity
                require(not any(entry["id"] == task["id"] for entry in capacity.snapshot(self.root)["entries"]),
                        "任务正在排队或占用资源，请先核对作业再删除")
                # remove 统一检查在途 intent/submission，包含未收尾的 JobQueue 作业。
                ticket = task_removal.remove(self.root, db, task, body)
                try:
                    db["revision"] += 1
                    self.write(db)
                except Exception:
                    if ticket:
                        task_removal.rollback(ticket)
                    raise
                warning = task_removal.finish(ticket) if ticket else None
                return dict(self.state(), removalWarning=warning)
            if op == "releaseInterrupted":
                import local_solve
                local_solve.release_interrupted(self, db, task, body)
                return self.state()
            self.change(task, body, op, self.board_signal_count(db, task), db.get("boards", {}).get(task.get("boardId")))
        db["revision"] += 1
        self._save_action(db, task if op == "record" else None, body)
        return self.state()

    def remove_records(self, db, body):
        """从锁内最新记录推导范围，整批核对成功后才移除。此路径不操作项目文件。"""
        import capacity
        import optimizer

        require(body.get("confirmDelete") is True and body.get("removeFiles", False) is False,
                "请确认仅删除工作台记录，保留磁盘文件")
        whole = body["action"] == "deleteProject"
        project_name = body.get("project")
        require(isinstance(project_name, str) and (not whole or project_name.strip()), "请核对项目名称")
        if whole:
            board_ids = {key for key, b in db["boards"].items() if b.get("project") == project_name}
        else:
            key = text(body, "boardId", "板次编号")
            require(key in db["boards"] and (db["boards"][key].get("project") or "") == project_name,
                    "找不到该项目的板次，请刷新后重试")
            board_ids = {key}
        task_ids = {key for key, task in db["tasks"].items()
                    if task.get("boardId") in board_ids or
                    (whole and not task.get("boardId") and task.get("project") == project_name)}
        require(board_ids or task_ids, "项目不存在，请刷新后重试")
        for name, expected in (("boardIds", board_ids), ("taskIds", task_ids)):
            given = body.get(name)
            require(isinstance(given, list) and len(given) == len(expected)
                    and all(isinstance(k, str) for k in given) and set(given) == expected,
                    "板次或任务清单已变化，请刷新后重新确认")
        for key in board_ids:
            b = db["boards"][key]
            require(b.get("status") != "importing", f"板次 {b['name']} 正在导入，请等待作业结束")
        if task_ids:
            require(not any(e["id"] in task_ids for e in capacity.snapshot(self.root)["entries"]),
                    "项目内有任务正在排队或占用资源，请先核对作业")
            require(not any(j["id"] in task_ids and j.get("closed") is not True
                            for j in db.get("queueJobs", {}).values()), "请先收尾关联的 JobQueue 作业")
        for key in sorted(task_ids):
            task = db["tasks"][key]
            try:
                require(not agent_run.active(task), "本案正在自动优化，请先接手")
                require(key not in db.get("claims", {}), "请先核对进度并交还已认领的任务")
                optimizer.guard(db, key, body["action"])
                plan = db.get("optimizations", {}).get(key)
                require(not plan or plan.get("settled") is True, "请先核对优化计划是否收尾")
                task_removal.check_idle(task)
                task_removal.check_build_lock(self.root, task)
            except ValueError as exc:
                raise ValueError(f"任务 {task['name']}（{key}）暂不能删除。{exc}") from exc

        # 已结算的回执与优化证据仍用于防重。write 会同步清理任务版本和归属。
        if whole:
            generations = db.setdefault("projectGenerations", {})
            generations[project_name] = generations.get(project_name, 0) + 1
        for key in board_ids:
            db.setdefault("retiredBoardIds", {})[key] = db["revision"] + 1
            del db["boards"][key]
        for key in task_ids:
            del db["tasks"][key]
        if db.get("current") in task_ids:
            db["current"] = None
        if db.get("boardId") in board_ids:
            db["boardId"] = None

    @staticmethod
    def selected_board(db, body):
        board_id = text(body, "boardId", "源板")
        require(board_id == db["boardId"] and board_id in db["boards"], "请重新选择当前源板")
        return db["boards"][board_id]

    def edit_region(self, db, body):
        board = self.selected_board(db, body)
        task = db["tasks"].get(db["current"])
        require(task and body.get("id") == task["id"], "请重新选择当前目标")
        index = board_jobs.load_index(self.root, board)
        if body["action"] == "boardBox":
            folder, _ = self.locations(task)
            body, match, attachment = board_impedance.resolve(self.root, board, index, body, task, folder)
            body["_matchChanged"] = match != task.get("impedance") or bool(body.get("stackupKey"))
        bbox = boards.check_edit(task, board, index, body)
        if body["action"] == "boardBox":
            width = boards.trace_width(body.get("traceWidthMm", task.get("traceWidthMm", "")))
            boards.reset_cut(task)
            task.update(steps=[], model="", bbox=bbox, traceWidthMm=width)
            board_impedance.bind(task, folder, index, match, attachment)
            log(task, "调整裁剪框", f"{bbox} mm · P/N " + (f"线宽 {width} mm" if width else "保留原宽"))

    def change(self, t, b, op, board_count=None, board=None):
        phase = t["phase"]
        require(phase != 5, "任务已归档，可导出历史记录")
        if op == "note":
            log(t,"工作备注",text(b,"detail","备注"))
            return
        if op in ("pause","manual","resume"):
            require((op=="resume") == (t["mode"]!="active"), "当前状态不支持此操作")
            detail = text(b, "detail", "交接或复核说明", t["mode"]!="manual")
            if agent_run.active(t):
                t["automation"]["state"] = {"pause":"paused", "manual":"interrupted", "resume":"running"}[op]
            t["mode"] = {"pause":"paused","manual":"manual","resume":"active"}[op]
            log(t, {"pause":"暂停后续","manual":"工程师接手","resume":"恢复工作"}[op],detail or PHASES[phase])
            return
        require(t["mode"]=="active","暂停或接手期间请先恢复工作")
        require(not agent_run.active(t), "自动优化中，请先接手再手动处理，切勿重复派发")
        folder, model = self.locations(t)
        pending = t["intent"] or t["submission"]
        if pending:
            require(op in ("step", "submit", "record", "abort"), "请先核对并收尾在途作业，不可覆盖或绕过派发记录")
            if pending.get("queueManaged"):
                require(t["submission"], "派发计划由 JobQueue 托管，请先核对队列回执")
                terminal = pending.get("queueTerminal")
                if op == "abort":
                    require(terminal in ("SUCCEEDED", "FAILED", "CANCELLED"), "JobQueue 作业尚未结束，不能手工中断记账")
                elif op in ("step", "record"):
                    require(terminal == "SUCCEEDED" and pending.get("queueMode") == "real",
                            "仅可登记已成功的真实 JobQueue 作业结果")
        if op == "back":
            require((t.get("cut") or {}).get("status") != "running", "裁剪进行中，请等待回读")
            if phase in (0, 1):
                previous = len(t["steps"]) - 1 if phase == 0 else 6
                target = b.get("step", previous)
                require(type(target) is int and 0 <= target <= previous, "只能退回已完成的步骤")
                op, b = "return", dict(step=target, detail="回到已完成的步骤修改参数并重新核对")
            elif phase == 2:
                require(t.get("signed") and not t["trial"], "请先核对审模版本和当前试调")
                log(t, "返回审模", f"撤回 {t['signed']} 的审模确认，保留原工程和配置")
                t.update(phase=1, signed="")
                return
            elif phase == 3:
                log(t, "返回优化配置", "撤回配置确认 " + t["frozen"][:8] + "，保留已上传的文件")
                t.update(phase=2, frozen="", frozenHash="", frozenValues={}, policy={})
                return
            else:
                require(phase == 4 and 0 < len(t["trial"]) <= 3, "只能退回尚未派发的试调步骤")
                memory_v1.reconcile(t, abort=True)
                t["trial"].pop()
                t["adjustment"] = None
                log(t, "返回试调", "重新核对" + TRIAL[len(t["trial"])] + "，原模型和已用预算保持不变")
                return
        if op in ("modelInputs", "modelImport", "stackupUpload"):
            if op == "stackupUpload" and t.get("impedance"):
                _, raw, _ = model_inputs._upload(b)
                require(hashlib.sha256(raw).hexdigest() == t["impedance"]["stackupSha256"],
                        "当前线宽按已绑定叠层综合。请在调整裁剪框时选择新 XML 重新测算，或先切换手动线宽。")
            index = None
            if board and (op != "modelInputs" or b.get("key") in ("drill", "trace")):
                try:
                    index = board_jobs.load_index(self.root, board)
                except (OSError, ValueError, RuntimeError, KeyError):
                    pass  # 旧任务的索引可能已不在本机，仍由已核对的叠层附件提供候选。
            detail = model_inputs.apply(t, folder, b, board_count, index=index)
            log(t, "保存建模参数", detail)
            return
        if op == "direction":
            t["direction"] = text(b,"detail","调整方向")
            log(t,"调整方向",t["direction"])
        elif op == "builtModel" and phase == 0:
            eligibility = fast_model.plan(t, model_inputs.plan(t, folder, board_count))
            require(eligibility["available"], eligibility["reason"])
            result, report = fast_model.report_for(t, folder, b)
            for detail in result["details"]:
                self.change(t, dict(detail=detail, modelInputHash=b["modelInputHash"],
                                    model=str(report.parent / "Initial.aedt"), version="Build-" + b["run"],
                                    validated=result["validated"]), "step", board_count)
            t.update(verification="native", local=True, sha256=result["sha256"],
                     checks=[dict(label="建模回读", value=str(report))])
            log(t, "快速建模回读", str(report))
            # report_for 刚核过这两份文件的完整摘要，团队轮询只需比对文件标识。
            t["history"][-1].update(reportSha256=b["reportSha256"], fileStamps={
                name: list(_file_stamp(report.parent / name)) for name in result["sha256"]})
        elif op == "step" and phase==0:
            i = len(t["steps"])
            detail = evidence(b,"detail","实际结果与证据")
            require(i != 0 or not t.get("boardId"), "请先完成局部裁剪并等待自动回读")
            if t.get("modelInputHash"):
                require(b.get("modelInputHash") == t["modelInputHash"] == _input_hash(t),
                        "建模参数或任务版本有变化，请重新读取并按当前参数核对")
                key = STEP_IDS[0][i]
                issues = model_inputs.plan(t, folder, board_count)["issues"][key]
                require(not issues, "请先补齐当前建模参数。" + "；".join(issues))
                if i == 0:
                    local = t["modelInputs"].get("cut", {})
                    t["model"] = local.get("model") or t["model"]
                    t["route"] = local.get("route") or t.get("route", "")
            if i==6:
                require(b.get("validated") is True,"核实配对和 Validate 结果再提交审模")
                require(evidence(b,"version","送审版本") != t.get("returned"), "返工后请给出新的送审版本号")
                aedt = evidence(b, "model", "模型位置")
                require(Path(aedt).suffix.lower() == ".aedt", "请先保存最终 .aedt 工程并填写其文件位置")
                t.update(model=aedt, version=b["version"].strip(),
                         verification="manual", local=False, sha256={})
            t["steps"].append(detail)
            log(t,MODELING[i],detail)
            if t.get("modelInputHash"):
                t["history"][-1]["modelInputHash"] = t["modelInputHash"]
            if i==6:
                t["phase"]=1
        elif op == "approve" and phase==1:
            require(type(b.get("cycleId")) is int and all(b.get(k) == t[k] for k in ("version", "model", "cycleId")),
                    "送审工程或版本已变化，请刷新后重新核对")
            review = {}
            detail = "人工审模通过"
            if t.get("verification") in ("native", "reviewed"):
                generated, current = _review_artifacts(t, folder, model)
                changed = [name for name in current if generated[name] != current[name]]
                t.update(generatedSha256=generated, sha256=current, verification="reviewed" if changed else "native")
                review = dict(generatedSha256=generated, signedSha256=current, changedFiles=changed)
                detail = ("人工签收手改版，后续使用当前保存的工程。原 Validate 仅对应生成版"
                          if changed else "人工签收原生建模版")
            t.update(phase=2, signed=t["version"])
            log(t, "签收 "+t["version"], f"{detail} · {t['model']}")
            t["history"][-1].update(review)
        elif op == "return" and phase in (0, 1, 2, 3, 4):
            require(not t["submission"] and len(t["trial"]) != 4, "请先收尾已提交试调或登记中断，再退回建模")
            i = b.get("step")
            require(type(i) is int and 0<=i<7 and (phase != 0 or i < len(t["steps"])),"请选择已完成的返工步骤")
            reason = evidence(b, "detail", "返工原因")
            log(t,"退回 "+MODELING[i],reason)
            t["reviewHistory"].append(dict(
                cycleId=t["cycleId"], version=t["version"], model=t["model"], signed=t.get("signed"),
                sha256=t.get("sha256", {}), verification=t.get("verification"), direction=t["direction"],
                frozen=t["frozen"], frozenHash=t["frozenHash"], steps=t["steps"], adjustment=t["adjustment"],
                modelInputs=t.get("modelInputs", {}), stackupFile=t.get("stackupFile"),
                traceWidthMm=t.get("traceWidthMm", ""), impedance=t.get("impedance"),
                modelInputHash=t.get("modelInputHash"), time=now(), reason=reason, step=i))
            if i == 0 and t.get("boardId"):
                boards.reset_cut(t)
                t["model"] = ""
            if t["trial"]:
                log(t,"中断当前试调"," / ".join(t["trial"]))
            t.pop("generatedSha256", None)
            if i == 1 and t.get("boardId") and (t.get("cut") or {}).get("autoVerified"):
                t["model"] = t["cut"]["aedb"]
            t.update(phase=0, returned=t["version"] if phase else t.get("returned", ""), steps=(t["steps"] or ["沿用此前签收记录"]*7)[:i], frozen="",signed="",
                     best=None, trial=[],observation=None, layers=[],checks=[],sha256={},local=False,
                     cycleId=t["cycleId"]+1, direction="", adjustment=None, frozenHash="",
                     roundStart=len(t["rounds"]), resumeVersion=None, frozenValues={}, policy={}, verification=None)
        elif op=="upload" and phase>=2:
            require(not t["trial"],"先收尾本轮或记录中断，再替换配置")
            raw = base64.b64decode(text_filename_data(b),validate=True)
            c = configs.import_config(folder, text(b,"filename","配置文件名"), raw, model=model)
            log(t,"导入配置","预检通过" if c["ready"] else "待补充字段")
        elif op=="freeze" and phase>=2:
            require(not t["trial"],"先处理本轮未完成的步骤")
            config = configs.inspect_config(folder,model)
            require(config["ready"] and config["hash"] == b.get("hash"), "配置文件已变化或仍有缺项，请重新检查")
            check_source(t,model)
            c = configs.freeze_config(folder, model, expected_hash=b["hash"])
            require(c["ready"] and c["snapshot"] and c["hash"]==b.get("hash"),"配置文件有变化，请刷新")
            confirm(t, c)
        elif op == "abort" and (pending or phase == 4 and t["trial"]):
            reason = evidence(b, "detail", "中断原因")
            if t["intent"]:
                require(b.get("notSubmitted") is True, "请先核实外部未提交，已提交须先绑定作业编号")
            log(t, "中断基线" if phase == 3 else "中断试调", " · ".join([*t["trial"], reason]))
            close_attempt(t, "cancelled" if t["intent"] else "aborted", reason)
            if phase == 4:
                t.update(trial=[], observation=None, resumeVersion=t["best"]["version"])
        elif op == "submit" and phase in (3, 4):
            # 外部作业已发出。即使现场 XML 或模型文件变更，也先用原快照绑定真实回执。
            submit(t, b)
        elif op in ("record", "step", "prepare") and phase in (3, 4):
            memory_v1.check_lock(t, b)
            require(not t["intent"], "请核对在途作业并登记提交编号，未派发时请确认后中断")
            check_source(t, model)
            # 已提交和旧版已取数的轮次保留原快照。变更从下一轮起生效。
            if t["submission"] or len(t["trial"]) == 4:
                c = {"values": t["frozenValues"], "snapshot": t["frozen"]}
            else:
                c = configs.inspect_config(folder, model)
                require(c["ready"] and c["snapshot"] == t["frozen"], "配置有变化，请复核后继续")
            if op == "record":
                evidence(b, "result", "结果与时域判断")
                record(t, b, c)
                import antipad_plots
                antipad_plots.record(self.root, t, t["rounds"][-1])
                close_attempt(t, "recorded", t["rounds"][-1]["decision"])
            elif op == "prepare":
                prepare(t, b)
            else:
                i = len(t["trial"])
                require(phase == 4 and i < 4, "请按当前阶段登记")
                if i == 3:
                    require(t["submission"], "请先登记外部提交及作业编号，再登记取数")
                else:
                    require(t["used"] < c["values"]["最大试调轮数"], "试调预算已用尽")
                detail = evidence(b, "detail", "步骤依据")
                if i == 2:
                    round_plots.restore_flatness(self.root, t)
                    t["adjustment"] = adjustment(b, c["values"], task=t, root=self.root)
                    tdr_flatness.bind(t, b, t["adjustment"], locked=(memory_v1.active(t) or {}).get("target"))
                    _annotate_duplicate(t, t["adjustment"])
                t["trial"].append(detail)
                if i == 3:
                    t["attempts"][-1].update(status="collected", collection=detail)
                log(t, TRIAL[i], detail)
        elif op=="finish":
            require(not t["trial"], "先收尾本轮或记录中断")
            require((t.get("cut") or {}).get("status") != "running", "请等裁剪回读完成后再归档")
            log(t,"结束并归档",text(b,"detail","结论或停止原因"))
            t["phase"]=5
        else:
            raise ValueError("当前阶段不支持这项操作")


def text_filename_data(b):
    raw=b.get("data")
    require(isinstance(raw,str) and len(raw) <= 5600000, "上传的配置文件过大或格式不正确")
    return raw


if __name__=="__main__":
    # 读取状态可能接收后台完成的结果，命令行与两种服务宿主共用同一记录锁。
    from serve import record_lock

    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    params=parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    with record_lock(params.root.resolve()):
        state = Workbench(params.root).state()
    print(json.dumps(state,ensure_ascii=False,indent=2))
