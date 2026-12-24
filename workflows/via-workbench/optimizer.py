"""逐案授权、单一执行者、可重启的 JobQueue 优化。网络凭据仅供本机调度器。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import time
import uuid

import case_control as cases
import configs
import antipad_plots
from evidence import require, evidence
import scoring
import result_storage
import round_plots
from serve import record_lock
import via_queue
import workflow


PUBLIC = ("id", "runId", "revision", "mode", "state", "stage", "detail", "used", "limit", "best",
          "ownerId", "rootId", "execution", "settled")
RESULT = ("version", "baseVersion", "jobId", "intentId", "projectHash", "curveHash", "main", "mainFreq",
          "high", "highFreq", "mainOK", "highOK", "decision", "samples", "metric")
FINAL = ("completed", "failed")
SESSION = re.compile(r"[\w.:-]{1,128}")


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _brief(p, t):
    row = {key: p[key] for key in PUBLIC}
    row.update({k: p[k] for k in ("cycle", "frozenHash", "bestOnly", "purgeStaging") if k in p})
    row["used"] = t["used"] if p["state"] not in FINAL else p["used"]
    row["rounds"] = [{k: r[k] for k in (*RESULT, "reportHash", "archiveHash", "adjustment",
                                        "antipadKey", "antipadHash") if k in r}
                     for r in p["rounds"]]
    if t["mode"] != "active" and p["state"] not in FINAL:
        row.update(state="paused", stage="等待工程师", detail="任务已暂停或接手，请先核实队列")
    return row


def rows(db, ids=None):
    plans = db.get("optimizations", {})
    result = [_brief(plans[i], db["tasks"][i]) for i in (ids if ids is not None else plans)
              if i in plans and i in db["tasks"]]
    for plan in result:
        for r in plan["rounds"]:
            job = db.get("queueJobs", {}).get(r["intentId"], {})
            if job.get("storage") and job.get("id") == plan["id"]:
                r["storageState"] = job["storage"]["state"]
    return result


def guard(db, ident, op):
    p = db.get("optimizations", {}).get(ident)
    if p and p["state"] not in FINAL:
        require(op in cases.CONTROL, "本案已有授权计划。请先暂停或在本机核对计划，不可重复派发或改写")
        if p["state"] == "ready":
            p.update(state="failed", stage="授权已撤销", detail="人工介入后须按最新版本重新授权", settled=True)


def _save(wb, db):
    db["revision"] += 1
    wb.write(db)


def _check_source(wb, t):
    project, trusted = wb.locations(t)
    workflow.check_source(t, Path(t["model"]))
    cfg = configs.inspect_config(project, trusted)
    require(cfg["ready"] and cfg["snapshot"] == t["frozen"] and cfg["hash"] == t["frozenHash"]
            and cfg["values"] == t["frozenValues"], "配置或签收来源变化，请先核实")
    return project


def _loads_strict_json(raw_bytes):
    """保留十进制精度，在任意深度的对象转换为 dict 前拒绝重键。"""
    def unique_object(pairs):
        obj = {}
        for key, value in pairs:
            require(key not in obj, f"合成包 JSON 含重复键 {key!r}")
            obj[key] = value
        return obj

    def invalid_constant(token):
        raise ValueError(f"合成包 JSON 含非有限数值 {token}")

    try:
        return json.loads(raw_bytes, parse_float=Decimal, object_pairs_hook=unique_object,
                          parse_constant=invalid_constant)
    except (InvalidOperation, RecursionError) as exc:
        raise ValueError("合成包 JSON 数值或嵌套深度超出支持范围") from exc


def _manifest(entry, mode, adj=None, *, frozen_values=None):
    _verify_package_adjustment(entry, mode, adj, frozen_values=frozen_values)
    with tempfile.TemporaryDirectory() as tmp:
        return via_queue._pack(entry, Path(tmp) / "inspect.zip")


_SIZE_KEYS = (
    ("radiusMil", "antiPad", "mil"),
    ("diameterMil", "nfp", "mil"),
    ("afterMil", None, "mil"),
    ("radiusMm", "antiPad", "mm"),
    ("diameterMm", "nfp", "mm"),
    ("afterMm", None, "mm"),
)
_CONTAINER_KEYS = ("adjustment", "adjustments", "perLayer", "layers", "antiPad", "nfp", "geometry")
_MAPPING_META_KEYS = {"unit", "kind"}
# 辅助尺寸和量化标记也是几何声明，但不能代替实际回读尺寸。
_AUX_LENGTH_KEYS = {
    base + suffix
    for base in ("padDiameter", "proposed", "proposedAfter", "before", "limit", "gap",
                 "padDiameterGrid", "limitGrid", "pitch", "optimum", "traceWidth")
    for suffix in ("Mil", "Mm")
} | {"quantizationStep"}
_RECORD_KEYS = {"layer", *_CONTAINER_KEYS, *(key for key, _, _ in _SIZE_KEYS),
                *_AUX_LENGTH_KEYS, "bridge", "geometrySignature", "quantized"}
_GEOMETRY_KEYS = _RECORD_KEYS | _MAPPING_META_KEYS


def _merge_unit(outer, inner, path):
    norm_inner = workflow._quantize.normalize_unit(inner)
    require(outer is None or norm_inner == outer,
            f"包内单位冲突（{path}）：外层 {outer} 与内层 {norm_inner} 不一致，拒绝授权")
    return norm_inner


def _merge_kind(outer, inner, path):
    norm_inner = workflow._quantize._norm_kind(inner, default="")
    require(norm_inner in ("antiPad", "nfp"), f"包内几何类型非法（{path}）：{inner!r}")
    require(outer is None or norm_inner == outer,
            f"包内几何类型冲突（{path}）：外层 {outer} 与内层 {norm_inner} 不一致，拒绝授权")
    return norm_inner


def _merge_layer(outer, inner, path):
    layer = workflow._quantize._norm_layer(inner)
    require(layer, f"包内层名非法（{path}）：{inner!r}")
    require(outer is None or layer == outer,
            f"包内层名冲突（{path}）：外层 {outer} 与内层 {layer} 不一致，拒绝授权")
    return layer


def _positive_size(value, path):
    size = workflow._quantize._bounded_decimal(value, name=f"包内尺寸 {path}")
    require(size > 0, f"包内尺寸 {path} 必须为正数")
    return size


def _check_package_metadata(sample):
    """只有已知的几何容器可承载回读，防止把尺寸藏在普通元数据中。"""
    pending = [sample]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            for key, value in item.items():
                if item is sample and key in _GEOMETRY_KEYS:
                    continue
                require(key not in _GEOMETRY_KEYS and not key.endswith(("Mil", "Mm")),
                        f"包内几何字段 {key} 未知或不在可核验的几何容器中")
                pending.append(value)


def _check_aux_bounds(aux, path):
    if "limit" in aux and "before" in aux:
        require(aux["before"] <= aux["limit"], f"包内 {path}.before 超过尺寸上限")
    for label, mm in aux.get("proposals", ()):
        require("limit" not in aux or mm <= aux["limit"], f"包内 {label} 超过尺寸上限")
        # padDiameter 隐含 NFP 类型，首次添加时 before 可为零。
        require("padDiameter" not in aux or mm >= aux["padDiameter"], f"包内 NFP {label} 小于 Pad 外径")


def _check_aux_geometry(node, path, unit, inherited):
    """按毫米精确比较物理边界，子层不能放宽外层已声明的约束。"""
    q = workflow._quantize
    aux = dict(inherited)
    for key in _AUX_LENGTH_KEYS.intersection(node):
        label = f"{path}.{key}"
        if key in ("beforeMil", "beforeMm", "gapMil", "gapMm"):
            size = q._bounded_decimal(node[key], name=f"包内尺寸 {label}")
            require(size >= 0, f"包内尺寸 {label} 不能为负数")
        else:
            size = _positive_size(node[key], label)
        if key == "quantizationStep":
            continue
        suffix = "Mil" if key.endswith("Mil") else "Mm"
        field_unit = _merge_unit(unit, suffix, label)
        base = key[:-len(suffix)]
        if base in ("proposed", "proposedAfter"):
            # 逐项保留外层与本层的提议，避免覆盖较小值或污染兄弟层。
            mm = q.convert_length(size, field_unit, "mm")
            aux["proposals"] = aux.get("proposals", ()) + ((label, mm),)
        elif base in ("before", "limit", "padDiameter", "padDiameterGrid"):
            mm = q.convert_length(size, field_unit, "mm")
            combine = min if base == "limit" else max
            aux[base] = combine(aux.get(base, mm), mm)
    _check_aux_bounds(aux, path)
    for key in ("bridge", "quantized"):
        if key in node:
            require(type(node[key]) is bool, f"包内几何标记 {path}.{key} 必须为布尔值")
    if "bridge" in node:
        require("bridge" not in aux or aux["bridge"] == node["bridge"], f"包内 {path}.bridge 与外层冲突")
        aux["bridge"] = node["bridge"]
    if "geometrySignature" in node:
        signature = node["geometrySignature"]
        require(isinstance(signature, str) and signature.strip(), f"包内几何签名 {path}.geometrySignature 非法")
    return aux


@dataclass(frozen=True)
class _PackageSize:
    layer: str | None
    kind: str | None
    size: Decimal
    unit: str
    label: str
    aux: dict


def _package_size(layer, kind, value, unit, label, aux):
    size = _positive_size(value, label)
    mm = workflow._quantize.convert_length(size, unit, "mm")
    require("limit" not in aux or mm <= aux["limit"], f"包内尺寸 {label} 超过上限")
    if kind == "nfp":
        require(not aux.get("bridge"), f"包内 NFP {label} 禁止加桥")
        require("padDiameter" not in aux or mm >= aux["padDiameter"], f"包内 NFP {label} 直径小于 Pad 外径")
    return _PackageSize(layer, kind, size, unit, label, aux)


def _extract_package_sizes(node, *, layer=None, kind=None, unit=None, path="root", mapping=False,
                           inherited=(), signatures=None):
    """沿容器逐级核对几何声明。每个分支必须产生尺寸，只有容器可直接使用层名映射。"""
    require(isinstance(node, dict) and node, f"包内几何条目 {path} 必须为非空对象")
    if "kind" in node:
        kind = _merge_kind(kind, node["kind"], path)
    if "unit" in node:
        unit = _merge_unit(unit, node["unit"], path)
    if "layer" in node:
        layer = _merge_layer(layer, node["layer"], path)

    aux = _check_aux_geometry(node, path, unit, inherited)
    if "padDiameter" in aux or "padDiameterGrid" in aux:
        kind = _merge_kind(kind, "nfp", path)
    facts = []
    if mapping and _RECORD_KEYS.isdisjoint(node):
        layers = {}
        for key, value in node.items():
            if key in _MAPPING_META_KEYS:
                continue
            label = f"{path}.{key}"
            mapped = _merge_layer(layer, key, label)
            require(mapped not in layers, f"包内几何层 {mapped}（{label}）重复声明")
            layers[mapped] = (value, label)
        for mapped, (value, label) in layers.items():
            if isinstance(value, dict):
                facts.extend(_extract_package_sizes(value, layer=mapped, kind=kind, unit=unit, path=label,
                                                    inherited=aux, signatures=signatures))
            else:
                facts.append(_package_size(mapped, kind, value, unit or "mil", label, aux))
        require(facts, f"包内几何映射 {path} 缺少尺寸")
        return facts

    if path != "root":
        # 不能因识别到一条记录而忽略同级的额外层名映射。
        unknown = node.keys() - _GEOMETRY_KEYS
        require(not unknown, f"包内几何条目 {path} 含未知字段或混合层名映射 {sorted(unknown)}")

    for key, field_kind, field_unit in _SIZE_KEYS:
        if key in node:
            label = f"{path}.{key}"
            if field_kind:
                kind = _merge_kind(kind, field_kind, label)
            unit = _merge_unit(unit, field_unit, label)
            facts.append(_package_size(layer, kind, node[key], unit, label, aux))
    require(len(facts) <= 1, f"包内几何条目 {path} 重复声明尺寸")

    for key in _CONTAINER_KEYS:
        if key not in node:
            continue
        label = f"{path}.{key}"
        child_kind = kind
        if key in ("antiPad", "nfp", "perLayer"):
            child_kind = _merge_kind(kind, "antiPad" if key == "perLayer" else key, label)
        child = node[key]
        require(isinstance(child, (dict, list)) and child, f"包内几何容器 {label} 必须为非空对象或数组")
        if isinstance(child, list):
            for idx, item in enumerate(child):
                facts.extend(_extract_package_sizes(item, layer=layer, kind=child_kind,
                                                    unit=unit, path=f"{label}[{idx}]",
                                                    inherited=aux, signatures=signatures))
        else:
            facts.extend(_extract_package_sizes(child, layer=layer, kind=child_kind,
                                                unit=unit, path=label, mapping=True,
                                                inherited=aux, signatures=signatures))
    require(facts, f"包内几何条目 {path} 缺少尺寸")
    if signatures is not None and "geometrySignature" in node:
        # 根级与联合容器声明整体签名，单层包装及映射条目绑定实际层名。
        target = facts[0].layer if path != "root" and len(facts) == 1 else None
        signatures.append((target, node["geometrySignature"], path))
    return facts


def _verify_package_adjustment(entry, mode, adj, *, frozen_values=None):
    """严格核对 mock 配对输入，候选还须逐层匹配申报回读尺寸。"""
    if mode != "mock":
        return
    edb = entry.with_suffix(".aedb")
    paired = edb / "edb.def"
    require(entry.stat().st_size <= 65536 and list(edb.iterdir()) == [paired]
            and paired.stat().st_size <= 65536, "仅允许隔离的合成算例")
    sample = _loads_strict_json(entry.read_bytes())
    other = _loads_strict_json(paired.read_bytes())
    require(isinstance(sample, dict) and sample.get("synthetic") is True
            and other == sample and other.get("synthetic") is True, "模拟优化只接受配对的合成输入")
    _check_package_metadata(sample)
    if _GEOMETRY_KEYS.isdisjoint(sample):
        return

    q = workflow._quantize
    kind = _merge_kind(None, adj.get("kind", "antiPad"), "申报") if adj is not None else None
    signatures = []
    facts = _extract_package_sizes(sample, kind=kind, signatures=signatures)
    # Python 的 True == 1，配对对象相等也必须单独校验另一份文件的尺寸类型。
    _extract_package_sizes(other, kind=kind)
    # 基线没有申报层可供比对，仍须跨数组条目和不同容器核对所有显式层名。
    seen = set()
    for fact in facts:
        layer, label = fact.layer, fact.label
        if layer is None:
            require(len(facts) == 1 or label.count(".") == 1, f"包内尺寸 {label} 缺少层名")
            continue
        require(layer not in seen, f"包内几何层 {layer}（{label}）重复声明")
        seen.add(layer)
    if adj is None:
        return

    cap_key = "NFP 最大直径" if kind == "nfp" else "Anti-pad 最大半径"
    cap = frozen_values[cap_key] if frozen_values is not None else "自动"
    cap_mm = None if cap == "自动" else q.convert_length(cap, "mil", "mm")
    expected = {}
    bounds = {}
    layer_signatures = {}
    for row in adj.get("perLayer", [adj]):
        layer = _merge_layer(None, row.get("layer"), "申报")
        require(layer not in expected, f"申报层 {layer} 重复声明")
        if "kind" in row:
            _merge_kind(kind, row["kind"], "申报")
        unit = q.normalize_unit(row.get("unit", adj.get("unit", "mil")))
        # 申报字段虽以 Mil 结尾，实际单位由该层 unit 决定。物理边界不能用网格值替代。
        limits = [] if cap_mm is None else [cap_mm]
        if "limitMil" in row:
            limits.append(q.convert_length(row["limitMil"], unit, "mm"))
        pad_mm = (q.convert_length(row["padDiameterMil"], unit, "mm")
                  if kind == "nfp" and "padDiameterMil" in row else None)
        bounds[layer] = (min(limits, default=None), pad_mm)
        expected[layer] = dict(kind=kind, layer=layer, unit=unit, bridge=bool(row.get("bridge", False)),
                               afterMil=q._bounded_decimal(row["afterMil"], name="申报回读尺寸"))
        if "perLayer" in adj:
            signature = q.geometry_signature(expected[layer], quantize_values=False)
            require(signature and signature == row.get("geometrySignature", signature),
                    f"申报层 {layer} 的 geometrySignature 与回读不一致")
            layer_signatures[layer] = signature

    covered = {}
    for fact in facts:
        layer, size, unit, label = fact.layer, fact.size, fact.unit, fact.label
        if layer is None and len(expected) == 1:
            layer = next(iter(expected))
        if layer is None:
            # 联合开窗的合成曲线使用根级汇总尺寸；它不能代替任何一层回读。
            require(label.count(".") == 1 and any(
                q.lengths_equal(size, unit, row["afterMil"], row["unit"]) for row in expected.values()
            ), f"包内尺寸 {label} 缺少层名或与联合开窗申报回读不一致")
            continue
        require(layer in expected, f"包内几何层 {layer}（{label}）不在申报层集合 {sorted(expected)} 中")
        # 所有类型已逐级与唯一的申报 kind 合并，层名去重同时覆盖 (layer, kind)。
        require(layer not in covered, f"包内几何层 {layer}（类型 {fact.kind}，{label}）重复声明")
        row = expected[layer]
        exp_unit, exp_size = row["unit"], row["afterMil"]
        if not q.lengths_equal(size, unit, exp_size, exp_unit):
            raise ValueError(
                f"包内层 {layer} 实际尺寸 {q.format_quantity(size, unit)}（{label}）"
                f"与申报回读 {q.format_quantity(exp_size, exp_unit)} 不一致，拒绝授权"
            )

        # 同一容器的各层可共用祖先提议，但各自的申报边界只对本层生效。
        aux = dict(fact.aux)
        limit_mm, pad_mm = bounds[layer]
        if limit_mm is not None:
            aux["limit"] = min(aux.get("limit", limit_mm), limit_mm)
        if pad_mm is not None:
            aux["padDiameter"] = max(aux.get("padDiameter", pad_mm), pad_mm)
        _check_aux_bounds(aux, f"层 {layer}")
        bridge = aux.get("bridge", row["bridge"])
        require(bridge == row["bridge"], f"包内层 {layer}（{label}）bridge 与申报不一致")
        covered[layer] = dict(kind=fact.kind, layer=layer, afterMil=size, unit=unit, bridge=bridge)

    missing = sorted(expected.keys() - covered.keys())
    require(not missing, f"包内几何信息缺少申报层 {missing}，须完整覆盖申报层集合 {sorted(expected)}")

    # 直接使用精确物理回读值，避免跨单位的包内尺寸被再次量化。
    rows = list(covered.values())
    actual = dict(kind=kind, perLayer=rows) if "perLayer" in adj else rows[0]
    declared = q.geometry_signature(adj, quantize_values=False)
    require(declared and declared == adj.get("geometrySignature", declared)
            and declared == q.geometry_signature(actual, quantize_values=False), "包内几何与申报签名不一致")
    for target, signature, path in signatures:
        wanted = layer_signatures[target] if target is not None and "perLayer" in adj else declared
        require(signature == wanted, f"包内 {path}.geometrySignature 与申报签名不一致")


def _eligible(db, ident, revision):
    t = db["tasks"].get(ident)
    require(t and type(revision) is int and cases.version(db, ident) == revision and not cases.holder(db, ident)
            and t["mode"] == "active" and t["phase"] == 3 and t["signed"] and t["frozen"]
            and not workflow.agent_run.active(t)
            and not (t["intent"] or t["submission"] or t["trial"] or t["used"] or t["best"]),
            "需当前版本、未认领、已审且已冻结的第 0 轮工程")
    return t


def authorize(root, ident, revision, plan, *, allow_real=False, project_root=None, purge_staging=False):
    """本机离线授权。冻结全部允许上传的工程清单，不发起网络请求。"""
    manager = via_queue.Manager(root, project_root=project_root)
    config = via_queue.settings(manager.root)
    with manager.locked() as db:
        t = _eligible(db, ident, revision)
    folder = _check_source(manager.wb, t)
    mode, ports = plan["mode"], plan["ports"]
    require(mode == "mock" or mode == "real" and allow_real is True and config["allowReal"],
            "真实计划需要服务配置和逐案求解授权")
    require(isinstance(ports, list) and all(type(x) is int for x in ports)
            and sorted(ports) == [1, 2, 3, 4], "明确四端口顺序，输入 P、N 及输出 P、N")
    design, setup = plan.get("design", ""), plan.get("setup", "")
    if mode == "real":
        require(design == t.get("design") and all(re.fullmatch(r"[\w][\w.-]*", s) for s in (design, setup))
                and plan.get("reviewed") is True, "请核对设计、设置、几何、端口及逐项授权")
    candidates = plan["candidates"]
    limit = t["frozenValues"]["最大试调轮数"]
    require(isinstance(candidates, list) and 0 < len(candidates) <= 100 and limit > 0, "请提供有限候选及试调预算")
    items = [dict(version=t["signed"], entry=t["model"], baseVersion=t["signed"], detail="授权基线")]
    versions = {t["signed"].casefold()}
    seen_sigs = {}
    for change in candidates:
        version = change["version"]
        require(re.fullmatch(r"[\w][\w.-]{0,79}", version) and version.casefold() not in versions
                and change["baseVersion"] in [i["version"] for i in items]
                and Path(change["entry"]).parent == folder / "candidates" / version,
                "请使用本案独立的候选版本、工程路径和出发版")
        evidence(change, "detail", "改动依据")
        adj = workflow.adjustment(change, t["frozenValues"], task=t)
        sig = adj.get("geometrySignature") or workflow._quantize.geometry_signature(adj)
        if sig is not None:
            require(sig not in seen_sigs,
                    f"候选 {version} 量化后几何签名 {sig} 与同批候选 {seen_sigs.get(sig)} 重复，请去重后再授权")
            dup = workflow._find_duplicate_adjustment(t, adj)
            require(not dup,
                    f"候选 {version} 量化后几何签名 {sig} 与第 {(dup or {}).get('round')} 轮（版号 {(dup or {}).get('version')}）重复，请勿重复派发")
            seen_sigs[sig] = version
        if mode == "real":
            evidence(change, "preview", "几何预览证据")
            evidence(change, "direction", "试调方向")
        items.append(dict(change, **adj))
        versions.add(version.casefold())
    for idx, item in enumerate(items):
        entry = Path(item["entry"])
        item["projectHash"] = digest(_manifest(entry, mode, item if idx > 0 else None,
                                               frozen_values=t["frozenValues"]))
    require(len({i["projectHash"] for i in items}) == len(items), "工程包重复，请核对候选")
    p = dict(id=ident, revision=revision, runId=uuid.uuid4().hex, mode=mode, ports=ports, items=items,
             bestOnly=True, purgeStaging=purge_staging is True,
             state="ready", stage="已授权", detail="等待 DSH 分派", used=0, limit=limit, best="", rounds=[],
             ownerId="", rootId="", execution="", settled=False, ticket="", index=0, settings=config,
             design=design, setup=setup, frozen=t["frozen"], cycle=t["cycleId"], frozenHash=t["frozenHash"])
    with manager.locked() as db:
        _eligible(db, ident, revision)
        require(via_queue.settings(manager.root) == config, "授权核对期间队列配置变化，请重新核对服务器")
        plans = db.setdefault("optimizations", {})
        if ident in plans:
            require(plans[ident]["state"] in FINAL, "本案已有未结束的授权")
            db.setdefault("optimizationHistory", []).append(plans[ident])
        plans[ident] = p
        _save(manager.wb, db)
    return _brief(p, t)


def action_locked(wb, body):
    db = wb.read()
    if body["action"] == "optimizeStatus":
        ids = body.get("ids")
        require(isinstance(ids, list) and 1 <= len(ids) <= 3 and all(isinstance(i, str) for i in ids)
                and len(set(ids)) == len(ids), "请指定 1–3 个不同的任务编号")
        return dict(cases=rows(db, ids))
    require(set(body) == {"action", "id", "revision", "runId", "ownerId", "rootId", "execution"}
            and body["action"] == "optimizeRun", "仅允许执行已授权计划")
    ident, owner, root, execution = [body[k] for k in ("id", "ownerId", "rootId", "execution")]
    plans = db.get("optimizations", {})
    p = plans.get(ident)
    require(p and p["runId"] == body["runId"] and p["revision"] == body["revision"]
            and p["state"] == "ready" and not p["ownerId"], "授权已失效或已被执行，禁止再次派发")
    require(all(isinstance(x, str) and SESSION.fullmatch(x) for x in (owner, root))
            and execution in ("serial", "parallel") and (owner == root) == (execution == "serial"),
            "请核对执行者、根会话及执行方式")
    t = _eligible(db, ident, body["revision"])
    for other in plans.values():
        if other["ownerId"] and not other["settled"]:
            require(other["ownerId"] != owner and
                    (other["rootId"] != root or execution == other["execution"] == "parallel"),
                    "该会话还有未收尾的优化作业，禁止并行启动下一项")
    p.update(ownerId=owner, rootId=root, execution=execution, state="requested", stage="已分派",
             detail="等待本机授权调度器", startedAt=workflow.now())
    workflow.log(t, "优化计划已绑定", p["runId"] + " · " + execution + " · " + owner)
    _save(wb, db)
    return dict(cases=[_brief(p, t)])


def request(root, body):
    manager = via_queue.Manager(root)
    with record_lock(manager.root):
        return action_locked(manager.wb, body)


def status(root):
    manager = via_queue.Manager(root)
    with manager.locked() as db:
        return dict(cases=rows(db))

def _finish(t, p, detail, state="completed"):
    require(not t["intent"] and not t["submission"], "请先核对未结束的作业")
    p.update(state=state, stage="已收尾", settled=True, detail=detail, ticket="", used=t["used"],
             completedAt=workflow.now())
    if p["mode"] == "mock":
        t.update(phase=3, trial=[], observation=None, resumeVersion=None, adjustment=None)
    workflow.log(t, "优化收尾 · " + p["mode"], detail)


def _prepare(t, p, root):
    require(t["frozen"] == p["frozen"] and t["cycleId"] == p["cycle"]
            and t["frozenHash"] == p["frozenHash"] and not (t["intent"] or t["submission"] or t["trial"]),
            "审模周期或冻结快照不一致")
    item = p["items"][p["index"]]
    if p["index"]:
        require(t["resumeVersion"] == item["baseVersion"], "候选出发版不同")
        t["trial"] = [item.get("direction", item["detail"]), item.get("preview", item["readback"]), item["detail"]]
        if p["mode"] == "real":
            round_plots.restore_flatness(root, t)
        t["adjustment"] = workflow.adjustment(item, t["frozenValues"], task=t,
                                              root=root if p["mode"] == "real" else None)
        if p["mode"] == "real":
            workflow.tdr_flatness.bind(t, item, t["adjustment"])
    workflow.prepare(t, item)
    grant = dict(projectHash=item["projectHash"], runId=p["runId"], mode=p["mode"], settings=p["settings"],
                 bestOnly=p.get("bestOnly", False), purgeStaging=p.get("purgeStaging", False),
                 selector=f"{p['design']}:Nominal:{p['setup']}" if p["mode"] == "real" else "")
    t["intent"]["optimization"] = grant
    p.update(ticket=t["intent"]["intentId"], state="running", stage="准备 " + item["version"], detail="等待本机派发")


def _proof(manager, t, p, row):
    import opt_curves
    item = p["items"][p["index"]]
    ticket, job = p["ticket"], row["jobId"]
    bound = t["submission"] or {}
    require(row["closed"] and row["fetched"] and row["state"] == "SUCCEEDED"
            and row["mode"] == p["mode"] and row["id"] == p["id"] and row["intentId"] == ticket
            and row["version"] == item["version"] and digest(row["manifest"]) == item["projectHash"]
            and bound.get("intentId") == ticket and bound.get("jobId") == str(job)
            and bound.get("queueTerminal") == "SUCCEEDED" and bound["optimization"]["runId"] == p["runId"],
            "本案的输入、结果与回执不匹配")
    folder = via_queue._folder(manager.root, ticket)
    actual = {name: sha for name, (_, sha) in via_queue._outputs(folder / "result").items()}
    require(actual == row.get("outputHashes") and actual["_jobqueue_run_summary.json"] == bound["queueReportHash"]
            and workflow.sha(folder / "input.zip") == row["archiveHash"], "结果或输入包已变化")
    curves = [name for name in actual if name.lower().endswith(".s4p")]
    require(len(curves) == 1, "结果必须包含唯一一份四端口曲线")
    metrics = opt_curves.evaluate(folder / "result" / curves[0], t["frozenValues"], ports=p["ports"])
    require(metrics["curveHash"] == actual[curves[0]], "读取期间曲线变化")
    metrics.update(version=item["version"], baseVersion=item["baseVersion"], jobId=job, intentId=ticket,
                   projectHash=item["projectHash"], archiveHash=row["archiveHash"], curve=curves[0],
                   reportHash=bound["queueReportHash"])
    if p["index"] and p["mode"] == "mock":
        fields = ("kind", "layer", "beforeMil", "afterMil", "proposedMil", "limitMil", "gapMil", "bridge",
                  "unit", "limitGridMil", "quantizationStep", "quantized", "geometrySignature", "duplicateOf",
                  "padDiameterMil", "padDiameterGridMil")
        adj = bound["adjustment"]
        metrics["adjustment"] = {k: adj[k] for k in fields if k in adj}
        if adj["kind"] == "groundPatch":
            metrics["adjustment"] = adj
        elif "perLayer" in adj:
            metrics["adjustment"]["perLayer"] = [{k: part[k] for k in fields if k in part} for part in adj["perLayer"]]
    return metrics


def _unique_result(db, result):
    for other in db["optimizations"].values():
        for prior in other["rounds"]:
            require(prior["curveHash"] != result["curveHash"] and
                    (prior["gridHash"], prior["matrixHash"]) != (result["gridHash"], result["matrixHash"]),
                    "已有相同的原始曲线或带内矩阵，请核对归属")


def _collect(t, p, result, review):
    import opt_curves
    prior = next((r for r in p["rounds"] if r["version"] == p["best"]), None)
    verdict = opt_curves.compare(prior, result) if prior else None
    if p["mode"] == "mock":
        # No synthetic score enters t.best, t.rounds or the engineering delivery path.
        keep = not prior or verdict["better"] and not verdict["needsBandReview"]
        if keep:
            p["best"] = result["version"]
        result["decision"] = "模拟保留 " + p["best"]
        workflow.close_attempt(t, "simulation", result["decision"])
        t.update(phase=4, trial=[], resumeVersion=p["best"])
    else:
        require(review and review["verified"] is True and review["jobId"] == result["jobId"]
                and review["curveHash"] == result["curveHash"] and review["runId"] == p["runId"]
                and type(review["dip"]) is bool and review["converged"] is True,
                "需本次作业的工程师核验记录")
        body = {k: review[k] for k in ("verified", "dip", "direction", "evidence", "result", "tdrWindow",
                                       "tdrOffset", "tdrRipple", "flatter", "bandEvidence", "bandBetter") if k in review}
        for key in ("tdrWindow", "result", "evidence", "direction"):
            evidence(body, key, "工程师复核依据")
        require(all(k in body for k in ("tdrOffset", "tdrRipple")), "请记录 TDR 偏移与起伏")
        body.update({k: result[k] for k in ("main", "mainFreq", "high", "highFreq", "version")})
        if prior:
            t["trial"].append("工程师已核验 " + result["curveHash"])
        scoring.record(t, body, {"values": t["frozenValues"]})
        result["decision"] = t["rounds"][-1]["decision"]
        p["best"] = t["best"]["version"]
        workflow.close_attempt(t, "recorded", result["decision"])
    p["rounds"].append(result)
    p.update(ticket="", used=t["used"], stage="已核对 " + result["version"], detail=result["decision"])
    p.pop("awaitReview", None)
    best = next(r for r in p["rounds"] if r["version"] == p["best"])
    seen = {r["version"] for r in p["rounds"]}
    index = next((i for i, x in enumerate(p["items"]) if x["baseVersion"] == t["resumeVersion"]
                  and x["version"] not in seen), None)
    if review and review["dip"]:
        _finish(t, p, "插损异常，保留原版并停止")
    elif best["mainOK"] and best["highOK"]:
        _finish(t, p, "两段回损达标，按计划停止")
    elif p["used"] >= p["limit"]:
        _finish(t, p, "试调预算用尽")
    elif index is None:
        _finish(t, p, "无匹配出发版的剩余授权候选")
    else:
        p["index"] = index


@contextmanager
def _exclusive(manager, run_id):
    require(re.fullmatch(r"[0-9a-f]{32}", run_id), "计划编号无效")
    # Ensure concurrent first polls resolve a missing run under a stable parent.
    # On Windows a parent appearing during resolve() can change the path prefix.
    parent = manager.root / "optimizations"
    parent.mkdir(exist_ok=True)
    require(parent.resolve() == parent, "计划目录不可为链接")
    directory = parent / run_id
    require(directory.resolve() == directory, "计划目录不可为链接")
    with record_lock(directory):
        yield


def _score(manager, db, task, plan, result, review, plots):
    job = db["queueJobs"][result["intentId"]]
    _collect(task, plan, result, review)
    round_plots.save(manager.root, task, result, plots, job)
    if plan["mode"] == "real":
        task["rounds"][-1].update(plotKey=result["plotKey"], plotHash=result["plotHash"])
        snapshot = antipad_plots.record(manager.root, task, task["rounds"][-1])
        if snapshot:
            result.update(antipadKey=task["rounds"][-1]["antipadKey"],
                          antipadHash=task["rounds"][-1]["antipadHash"])
    else:
        snapshot = antipad_plots.record(manager.root, task, result, rounds=plan["rounds"])
        if snapshot:
            result.update(antipadKey=result["antipadKey"], antipadHash=result["antipadHash"])
    if plan["mode"] == "mock":
        result_storage.schedule(db, task, plan)
    else:
        import memory_v1
        import memory_host
        memory_host.before_record(task, plots)
        memory_v1.register(manager.wb, task, plots, review, "plan")


def _advance(manager, ident, run_id, *, review=None):
    with manager.locked() as db:
        p, t = db["optimizations"][ident], db["tasks"][ident]
        require(p["runId"] == run_id, "优化计划已变化")
        if p["state"] not in ("requested", "running"):
            return
        if t["mode"] != "active":
            return
        if not p["ticket"]:
            _prepare(t, p, manager.root)
            _save(manager.wb, db)
        ticket = p["ticket"]
        item = p["items"][p["index"]]
        row = db.get("queueJobs", {}).get(ticket)
        revision = cases.version(db, ident)
    if not row:
        require(via_queue.settings(manager.root) == p["settings"], "队列配置变化")
        manager.enqueue(ident, revision, ticket, item["version"], item["entry"], mode=p["mode"],
                        authorize_solve=p["mode"] == "real", design=p["design"], setup=p["setup"],
                        optimization=t["intent"]["optimization"])
    if not row or not row["closed"]:
        manager.advance(ticket, dispatch=True)
    with manager.locked() as db:
        t, p, row = db["tasks"][ident], db["optimizations"][ident], db["queueJobs"][ticket]
        require(p["runId"] == run_id and p["ticket"] == ticket, "计划已变化")
        if not row["closed"]:
            stage = item["version"] + " · " + row["state"]
            if p["stage"] != stage or p["detail"] != row["detail"]:
                p.update(stage=stage, detail=row["detail"], used=t["used"])
                _save(manager.wb, db)
            return
        if not row["fetched"]:
            if t["submission"]:
                require(t["submission"]["intentId"] == ticket, "未找到原始提交")
                workflow.close_attempt(t, "aborted", row["detail"])
                t.update(trial=[], observation=None, resumeVersion=(t["best"] or {}).get("version"))
            _finish(t, p, "队列作业已停止且未取回有效结果", "failed")
            _save(manager.wb, db)
            return
        if t["mode"] != "active":
            return
    result = _proof(manager, t, p, row)
    plots = None if p["mode"] == "real" and review is None else round_plots.queued(manager.root, row, p, result)
    with manager.locked() as db:
        t, p = db["tasks"][ident], db["optimizations"][ident]
        require(p["ticket"] == ticket and p["runId"] == run_id and p["state"] == "running"
                and t["mode"] == "active" and t["submission"]["intentId"] == ticket, "任务暂停或记录已变化")
        _unique_result(db, result)
        if p["mode"] == "real" and review is None:
            p.update(state="blocked", stage="等待工程师复核", detail="请复核端口、设置、收敛、插损和 Diff1 TDR，未回传 CSV 时用 --tdr-csv 补交",
                     awaitReview=result)
        else:
            _score(manager, db, t, p, result, review, plots)
        _save(manager.wb, db)


def tick(root, *, client=None, project_root=None):
    manager = via_queue.Manager(root, client=client, project_root=project_root)
    with manager.locked() as db:
        pending = []
        for i, p in db.get("optimizations", {}).items():
            if p["state"] not in ("requested", "running"):
                continue
            paused = db["tasks"][i]["mode"] != "active"
            job = db.get("queueJobs", {}).get(p["ticket"])
            if not paused or job and not job["closed"] and job["state"] != "WAITING":
                pending.append((i, p["runId"], p["ticket"] if paused else None))

    def advance(pair):
        ident, run_id, sync_only = pair
        with _exclusive(manager, run_id):
            try:
                if sync_only:
                    manager.advance(sync_only, dispatch=False)
                else:
                    _advance(manager, ident, run_id)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, ArithmeticError) as exc:
                # Keep the original ticket. Even if the POST returned no data, never create a new intent.
                with manager.locked() as db:
                    p = db["optimizations"][ident]
                    if p["runId"] == run_id and p["state"] in ("requested", "running"):
                        p.update(state="blocked", stage="待核实", detail="请核对配置、工程包、回执和原始结果，禁止重投",
                                 diagnostic=str(exc)[:300] if isinstance(exc, ValueError) else type(exc).__name__)
                        _save(manager.wb, db)
                return ident

    errors = []
    if pending:
        with ThreadPoolExecutor(max_workers=min(len(pending), 4)) as pool:
            errors = [key for key in pool.map(advance, pending) if key]
    result_storage.drain(manager)
    return errors

def retry(root, ident, run_id):
    """重新核对原意图。未知状态由队列层查询，不允许重投。"""
    manager = via_queue.Manager(root)
    with _exclusive(manager, run_id), manager.locked() as db:
        p = db["optimizations"][ident]
        require(p["runId"] == run_id and p["state"] == "blocked" and not p.get("awaitReview")
                and db["tasks"][ident]["mode"] == "active", "仅可恢复已核实的阻塞项")
        p.update(state="running", stage="核对原计划", detail="继续原意图")
        p.pop("diagnostic", None)
        _save(manager.wb, db)


def review_result(root, ident, run_id, review, *, tdr_csv=None):
    manager = via_queue.Manager(root)
    with _exclusive(manager, run_id):
        with manager.locked() as db:
            p, t = db["optimizations"][ident], db["tasks"][ident]
            require(p["runId"] == run_id and p["state"] == "blocked" and p.get("awaitReview")
                    and p["mode"] == "real" and t["mode"] == "active", "本案当前无待复核的真实结果")
            row = db["queueJobs"][p["ticket"]]
        result = _proof(manager, t, p, row)
        plots = round_plots.queued(manager.root, row, p, result, tdr_csv)
        with manager.locked() as db:
            p, t = db["optimizations"][ident], db["tasks"][ident]
            require(p["runId"] == run_id and p.get("awaitReview") == result and t["mode"] == "active",
                    "复核对象变化")
            p.update(state="running")
            _unique_result(db, result)
            _score(manager, db, t, p, result, review, plots)
            _save(manager.wb, db)
    result_storage.drain(manager)


def stop(root, ident, run_id, reason):
    manager = via_queue.Manager(root)
    with _exclusive(manager, run_id), manager.locked() as db:
        p, t = db["optimizations"][ident], db["tasks"][ident]
        require(p["runId"] == run_id and p["state"] not in FINAL and reason.strip(), "请核实计划和停止原因")
        row = db.get("queueJobs", {}).get(p["ticket"])
        require(not row or row["closed"], "尚有作业，请先核对远端并收尾或撤回未发出的意图")
        if t["intent"] or t["submission"]:
            require((t["intent"] or t["submission"])["intentId"] == p["ticket"], "任务归属已变化")
            workflow.close_attempt(t, "aborted", reason)
            t.update(trial=[], observation=None, resumeVersion=(t["best"] or {}).get("version"))
        workflow.log(t, "人工停止计划", reason)
        _finish(t, p, "工程师已停止本案", "failed")
        _save(manager.wb, db)


def details(root, ident):
    manager = via_queue.Manager(root)
    with manager.locked() as db:
        p = db["optimizations"][ident]
        return {**_brief(p, db["tasks"][ident]), "rounds": p["rounds"],
                "resultStorage": result_storage.view(db, ident),
                **{k: p.get(k) for k in ("ticket", "frozenHash", "ports", "items", "diagnostic", "awaitReview")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--project-root", type=Path)
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("status")
    commands.add_parser("watch")
    commands.add_parser("tick")
    for op in ("authorize", "details", "retry", "review", "stop"):
        sub = commands.add_parser(op)
        sub.add_argument("--id", required=True)
        if op == "authorize":
            sub.add_argument("--revision", type=int, required=True)
            sub.add_argument("--plan", type=Path, required=True)
            sub.add_argument("--authorize-solve", action="store_true")
            sub.add_argument("--purge-nonbest-staging", action="store_true",
                             help="本机已回收非最佳轮后，同时确认交付并清理该作业的 JobQueue 服务端暂存")
        elif op != "details":
            sub.add_argument("--run-id", required=True)
            if op == "review":
                sub.add_argument("--evidence", type=Path, required=True)
                sub.add_argument("--tdr-csv", type=Path, help="原作业未带 TDR 时，补交同一解的 Diff1 阶跃阻抗 CSV")
            elif op == "stop":
                sub.add_argument("--reason", required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.op == "authorize":
        authorize(root, args.id, args.revision, json.loads(args.plan.read_bytes()),
                  allow_real=args.authorize_solve, project_root=args.project_root,
                  purge_staging=args.purge_nonbest_staging)
    elif args.op == "review":
        review_result(root, args.id, args.run_id, json.loads(args.evidence.read_bytes()), tdr_csv=args.tdr_csv)
    elif args.op == "retry":
        retry(root, args.id, args.run_id)
    elif args.op == "stop":
        stop(root, args.id, args.run_id, args.reason)
    elif args.op in ("tick", "watch"):
        while True:
            errors = tick(root, project_root=args.project_root)
            if args.op == "tick":
                if errors:
                    sys.exit("请核对 " + ", ".join(errors))
                break
            if errors:
                print("待核对", errors, flush=True)
            time.sleep(2)
    result = details(root, args.id) if args.op == "details" else status(root)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("已停止本机轮询，未取消远端作业。")
    except (ValueError, OSError, TypeError, KeyError, RuntimeError) as exc:
        sys.exit(str(exc) if isinstance(exc, ValueError) else "请核对本机记录、计划和输入文件")
