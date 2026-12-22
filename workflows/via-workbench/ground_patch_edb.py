"""在新候选副本补出线参考地。只做 PyEDB 几何预检、写入及重开回读，不派发、不代替 DRC 或 Validate。"""
from __future__ import annotations

import math
from pathlib import Path
import re
import shutil

import board_native
from evidence import require
import ground_patch
import round_plots

MIL = 25.4e-6


def _polygon(db, points):
    from pyedb.dotnet.database.geometry.polygon_data import PolygonData
    return PolygonData.create(db, points).core


def _area(polys):
    return sum(abs(poly.Area()) for poly in polys)


def _subtract(parts, cutters):
    for cutter in cutters:
        parts = [p for old in parts for p in old.Subtract(cutter)]
    return parts


def _copper(obj):
    require(not obj.is_negative, f"图元 {obj.id} 为负片，需先核实实际铜形")
    poly = obj.polygon_data.core
    require(poly and not poly.IsNull() and poly.IsClosed(), f"无法核实图元 {obj.id} 的铜形")
    return _subtract([poly], [void.polygon_data.core for void in obj.voids])


def _distance(a, b):
    if _area(a.Intersect(b)) > 0:
        return 0.
    ok, p, q = a.GetClosestPoints(b, None, None)
    require(ok, "EDB 未返回最近铜边")
    return p.Distance(q)


def _check_pads(db, layer, net, patch, gap):
    # 用跨层焊盘栈的全局包围盒保守预检，不能把包围盒距离当作最终 gapMil。
    layers = list(db.stackup.signal_layers)
    for via in db.padstacks.instances.values():
        if via.net_name == net:
            continue
        first, last = sorted((layers.index(via.start_layer), layers.index(via.stop_layer)))
        if first <= layers.index(layer) <= last:
            (x, y), (u, v) = via.bounding_box
            require(x < u and y < v, f"焊盘栈 {via.id} 缺少有效外形")
            box = _polygon(db, [(x, y), (u, y), (u, v), (x, v)])
            require(_distance(patch, box) >= gap,
                    f"{layer} 补铜进入焊盘栈 {via.id} 的保护范围，请核实实际外缘、隐式避空和净距")


def _inspect(db, task, plan, part, *, new_id=None):
    layer, net = part["layer"], plan["groundNet"]
    gap = task["frozenValues"]["最小铜间距"] * MIL
    patch = _polygon(db, ground_patch.rectangle(part))
    require(math.isclose(abs(patch.Area()), part["lengthMil"] * part["widthMil"] * MIL**2, rel_tol=1e-6),
            f"{layer} 补铜面积与尺寸不符")
    added, anchors, saved = [patch], [], None
    for obj in db.layout.filter_primitives(layer_name=layer, is_void=False):
        if new_id is not None and obj.id == new_id:
            saved = obj
            continue
        for copper in _copper(obj):
            if obj.net_name == net:
                if _area(patch.Intersect(copper)) > 0:
                    anchors.append(obj.id)
                    added = _subtract(added, [copper])
            else:
                require(_distance(patch, copper) >= gap, f"{layer} 补铜距异网图元 {obj.id} 不足")
    require(anchors, f"{layer} 未搭接原参考地实铜，禁止浮铜")
    area = _area(added)
    require(0 < area < abs(patch.Area()), f"{layer} 无有效新增铜或接地搭接")
    _check_pads(db, layer, net, patch, gap)
    # 只看新增实铜与出线段的重叠，避免把搭接端压在已有参考上的部分当作修复。
    hits = []
    for key in ("p", "n"):
        paths = db.layout.filter_primitives(layer_name=plan["routeLayer"], net_name=task[key],
                                            prim_type="path", is_void=False)
        require(paths, f"出线层未找到 {task[key]} 的走线")
        if any(_area(piece.Intersect(track)) > 0 for obj in paths for track in _copper(obj) for piece in added):
            hits.append(task[key])
    require(hits, f"{layer} 新增铜未覆盖目标走线投影")
    result = dict(layer=layer, addedAreaMil2=area / MIL**2, referenceIds=sorted(set(anchors)), coveredNets=hits)
    if new_id is not None:
        require(saved and saved.net_name == net and not saved.is_negative and not saved.voids,
                f"{layer} 重开后未找到目标地网的正铜")
        actual = saved.polygon_data.core
        require(_area(actual.Subtract(patch)) + _area(patch.Subtract(actual)) <= abs(patch.Area()) * 1e-6,
                f"{layer} 重开后补铜轮廓不符")
        require(set(anchors).intersection(saved.get_connected_object_id_set()), f"{layer} 重开后未连到原参考地")
        result.update(shapeId=new_id, groundConnected=True, netChanged=True)
    return result


def _check_design(db, path, task, plan):
    design = (task.get("automation") or {}).get("design") or task.get("design")
    require(Path(db.edbpath).resolve() == path and design and db.active_cell.GetName() == design,
            "请核对候选库路径及活动设计")
    layers = db.stackup.signal_layers
    require(list(layers) == plan["signalLayers"], "出发版实际导体层序不符")
    require(not any(layers[r["layer"]].is_negative for r in plan["perLayer"]), "负片层须先核实成品铜形")
    require(plan["groundNet"] in db.nets.nets, "原设计中没有该参考地网，禁止新建地网")


def candidate(task, proposal, *, apply=False, base_entry=None):
    """自动流程用 autoNext。手工流程单独指定已核实的出发工程。默认只读。"""
    step = task.get("autoNext")
    require(task["mode"] == "active" and not task.get("readOnly") and not task.get("stale")
            and not task.get("submission") and not task.get("intent"), "请复核任务授权、配置及在途作业")
    plan = ground_patch.validate(proposal, task["frozenValues"], task, preview=True)
    base = proposal.get("baseVersion")
    if step is not None:
        require(base_entry is None and step["action"] == "autoTrial" and step["baseVersion"] == base
                and step["remaining"] > 0 and step["groundPatch"]["available"] is True, "请复核本案出发版、TDR 和试调授权")
        source = Path(step["baseEntry"])
    else:
        require(base_entry and base and task.get("resumeVersion") == base and task.get("stage") == "逐轮优化"
                and task.get("signed") and not task.get("automation")
                and task["used"] < task["frozenValues"]["最大试调轮数"], "手工补铜需核对出发版、实际工程及预算")
        source = Path(base_entry)
        if base == task["signed"]:
            require(source == Path(task["model"]), "签收版路径不一致")
    require(task.get("resourceRoot") and base == task.get("resumeVersion"), "请从最新任务摘要获取出发版和曲线目录")
    record = next((r for r in reversed(task["rounds"]) if r["version"] == base), None)
    round_plots.confirm_reference_peak(Path(task["resourceRoot"]), task, record, plan)
    if record.get("entry"):
        require(source == Path(record["entry"]), "工程路径与出发版记录不一致")
    aedb = source.with_suffix(".aedb")
    require(source.is_absolute() and source.suffix.lower() == ".aedt" and source.is_file()
            and (aedb / "edb.def").is_file() and not Path(str(source) + ".lock").exists()
            and not (aedb / "edb.lock").exists(), "出发工程缺失或仍被占用")
    if apply:
        version = proposal.get("version")
        require(isinstance(version, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", version), "请使用独立候选版号")
        folder = Path(task["directory"]) / "candidates" / version
        require(folder.is_absolute() and folder.resolve() == folder and version.casefold() != base.casefold()
                and (step is None or folder.parent == Path(step["candidates"]))
                and not folder.is_relative_to(aedb), "请在本任务的 candidates 下建独立副本")
        folder.mkdir(parents=True, exist_ok=False)
        shutil.copyfile(source, folder / source.name)
        aedb = shutil.copytree(aedb, folder / aedb.name)
    with board_native._open(aedb, readonly=not apply) as db:
        _check_design(db, aedb, task, plan)
        parts = plan["perLayer"]
        preview = [_inspect(db, task, plan, p) for p in parts]
        if not apply:
            return dict(preview=preview)
        ids = []
        for part in parts:
            obj = db.modeler.create_polygon(points=ground_patch.rectangle(part), layer_name=part["layer"],
                                            net_name=plan["groundNet"])
            require(obj and obj.id, "EDB 创建参考地正铜失败")
            ids.append(obj.id)
        require(db.save(), "EDB 保存失败")
    with board_native._open(aedb, readonly=True) as db:
        _check_design(db, aedb, task, plan)
        for part, ident, before in zip(parts, ids, preview):
            measured = _inspect(db, task, plan, part, new_id=ident)
            require(math.isclose(measured["addedAreaMil2"], before["addedAreaMil2"], rel_tol=1e-6)
                    and measured["referenceIds"] == before["referenceIds"], "保存后新增铜或搭接对象变化")
            part.update(measured)
    return dict(plan, entry=str(folder / source.name), baseVersion=base, version=version,
                validated=False, pending="复核实际异网净距、隐式避空、回流与 DRC，关闭 AEDB 后重开 AEDT 并 Validate")
