"""在已打开的局部副本上创建并回读端口。保存、关闭、Validate 由调用方负责。"""
import csv
import math
from pathlib import Path
import re
import tempfile

from layer_names import candidates, resolve


# 裁剪框按毫米保留 6 位小数。GetPolygon 坐标始终为米，和显示单位无关。
_TOL = 0.00001


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _target(task):
    inputs = task["modelInputs"]
    trace = inputs["trace"]
    _check(trace["mode"] == "existing" and trace.get("trim") in ("auto", "keep"),
           "仅自动处理保留原线宽且端边已经规整的走线，请先检查走线端设置")
    layer = task.get("route") or inputs.get("cut", {}).get("route") or inputs.get("drill", {}).get("toLayer")
    _check(layer, "请填写出线层或背钻截止层")
    nets = [task["p"], task["n"]]
    pins = [task["pPin"], task["nPin"]]
    ref = task["refdes"]
    _check(all([ref, *pins, *nets]) and pins[0] != pins[1] and nets[0] != nets[1],
           "无法唯一确定目标器件的 P/N 引脚及网络")
    coax = [f"{ref}.{pin}.{net}" for pin, net in zip(pins, nets)]
    box = [float(x) for x in task.get("bbox", [])]
    _check(len(box) == 4 and all(map(math.isfinite, box)) and box[0] < box[2] and box[1] < box[3],
           "需要任务的毫米裁剪框来定位外侧端边")
    z = float(trace["impedanceOhm"])
    _check(math.isfinite(z) and z > 0, "差分阻抗必须为正数")
    _check(inputs["component"].get("reference") and trace.get("reference"), "请填写器件端和走线端参考")
    return layer, nets, coax, box, z


_SIDES = ("-X", "-Y", "+X", "+Y")
_RECUT = "请将裁剪边移到 P/N 共同的等宽平行直段，并垂直于走线切出"


def _contour(poly, box):
    # 保留 GetPoints 的起点和绕向。弧高标记属于前一个顶点出发的边，
    # 不占用原生边号。开头的标记要等真实顶点总数确定后才能归到闭合边。
    points, markers = [], []
    for v in poly.GetPoints():
        if v.IsArc():
            markers.append(len(points) - 1)
            continue
        x, y = float(v.GetX()) * 1000, float(v.GetY()) * 1000
        _check(box[0] - _TOL <= x <= box[2] + _TOL and box[1] - _TOL <= y <= box[3] + _TOL,
               "走线坐标超出裁剪框，请核对工程、单位及裁剪范围")
        points.append((x, y))
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()  # 显式闭合，已有边号不变
    n = len(points)
    _check(n >= 2, "出线轮廓缺少有效顶点，无法核对原生边号")
    arcs = {i % n for i in markers}
    _check(len(arcs) == len(markers) and all(i < n for i in markers), "圆弧标记异常，无法核对原生边号")
    return points, arcs


def _straight_depth(points, arcs, start, step, side):
    """从端边的一端向板内沿侧壁量直段。共线分段可累加，但不能改动端边编号。"""
    axis = side % 2
    inward = 1 if side < 2 else -1
    origin = points[start]
    depth = 0.0
    i = start
    for _ in range(len(points)):
        j = (i + step) % len(points)
        edge = i if step == 1 else j
        if edge in arcs:
            return depth, "圆弧"
        point = points[j]
        distance = inward * (point[axis] - origin[axis])
        if abs(point[1 - axis] - origin[1 - axis]) > _TOL or distance <= depth:
            break
        depth = distance
        i = j
    return depth, "转折、斜切或线宽变化"


def _short_edge(poly, box, *, allow_internal=False):
    points, arcs = _contour(poly, box)
    n = len(points)
    contacts = [(side, i) for side, limit in enumerate(box)
                for i, p in enumerate(points) if abs(p[side % 2] - limit) <= _TOL]
    if not contacts and allow_internal:
        return None
    _check(contacts, "轮廓未到达裁剪框，请核对出线层和裁剪范围")
    sides = sorted({s for s, _ in contacts})
    _check(len(sides) == 1, f"轮廓同时接触裁剪框的 {'、'.join(_SIDES[s] for s in sides)} 侧。{_RECUT}")
    side = sides[0]
    label = _SIDES[side]
    # 单个顶点相切、分裂端边、同侧多出口均不能靠最短边或拼接后的虚拟边猜测。
    _check(len(contacts) == 2, f"{label} 侧有 {len(contacts)} 个接触顶点，无法确定一条完整短边。"
           f"请检查相切、端边分段或多个出口。{_RECUT}")
    (_, i), (_, j) = contacts
    if (j + 1) % n == i:
        i, j = j, i
    _check(n >= 3 and (i + 1) % n == j, f"{label} 侧接触点不构成唯一短边。{_RECUT}")
    _check(i not in arcs, f"{label} 侧端边为圆弧。{_RECUT}")
    a, b = points[i], points[j]
    width = math.dist(a, b)
    _check(width > _TOL and abs(a[side % 2] - b[side % 2]) <= _TOL,
           f"{label} 侧端边过短或未贴合切面。{_RECUT}")
    # 局部两侧都须垂直于切面。保留短边判据，远端拐弯和焊盘形状不参与选边。
    depth, stop = min(_straight_depth(points, arcs, i, -1, side),
                      _straight_depth(points, arcs, j, 1, side))
    _check(depth > width + _TOL,
           f"{label} 侧短边宽 {width:g} mm，向内 {depth:g} mm 即遇{stop}，直段须长于线宽。{_RECUT}")
    return dict(index=i, side=label, width_mm=width, straight_mm=depth, vertices=n,
                mid_mm=[(v + w) / 2 for v, w in zip(a, b)])


def _edges(ed, task, layer, nets, box):
    ref = task["refdes"]
    _check(f"ComponentName={ref}" in ed.GetComponentInfo(ref), f"找不到目标器件 {ref}")
    _check(ed.GetActiveUnits() in ("mil", "mm", "um", "m", "in"), "无法确认 Layout 显示单位")
    candidates = {net: [] for net in nets}
    for name in set(ed.FindObjects("Type", "poly")).intersection(ed.FindObjects("Layer", layer)):
        net = ed.GetPropertyValue("BaseElementTab", name, "Net")
        if net in candidates:
            candidates[net].append(name)
    result = []
    for net, names in candidates.items():
        hits = []
        for name in sorted(names):
            try:
                edge = _short_edge(ed.GetPolygon(name), box, allow_internal=True)
            except ValueError as exc:
                raise ValueError(f"{net} · {layer} · {name}，{exc}") from exc
            if edge is not None:
                hits.append(dict(prim=name, net=net, layer=layer, **edge))
        _check(hits, f"{net} 在 {layer} 找到 {len(names)} 个多边形，均未到达裁剪边，请核对出线层和裁剪范围")
        _check(len(hits) == 1, f"{net} 在 {layer} 有 {len(hits)} 个多边形到达裁剪边，出口不唯一。{_RECUT}")
        # 切边也可能来自导入时已有的 Polygon。不可把网内其他 Path 的改宽当作端口宽度。
        requested = (task.get("cut") or {}).get("traceWidthMm")
        if requested:
            actual = hits[0]["width_mm"]
            _check(abs(actual - float(requested)) <= _TOL,
                   f"{net} 在 {layer} 的切口宽 {actual:g} mm，与目标线宽 {requested} mm 不符。"
                   "请核对切口是否位于原有 Polygon 铜皮或变宽处，调整裁剪位置")
        result.append(hits[0])
    a, b = result
    _check(a["side"] == b["side"],
           f"{layer} 层 P/N 出线端不同侧（{a['net']} {a['side']}，{b['net']} {b['side']}）。{_RECUT}")
    along = 1 if a["side"].endswith("X") else 0
    _check(abs(a["mid_mm"][along] - b["mid_mm"][along]) > (a["width_mm"] + b["width_mm"]) / 2 + _TOL,
           f"{layer} 层 {a['side']} 侧 P/N 端边相交或间距不足，请核对网络和裁剪范围")
    return result


def _port_pairs(ed, ex, task, coax, nets, requested):
    names = list(ex.GetAllPortsList())
    _check(len(names) == 4 and set(coax).issubset(names), f"端口与目标器件或引脚不符，实际为 {names}")
    remaining = set(names) - set(coax)
    wave = []
    for net in nets:
        found = [n for n in remaining if n.endswith(":" + net)]
        _check(len(found) == 1, f"无法唯一匹配 {net} 的 Wave 端口")
        wave.append(found[0])
    _check(set(wave) == remaining and len({n[:-(len(net) + 1)] for n, net in zip(wave, nets)}) == 1,
           "P/N 必须属于同一个波端口")
    ground = task["modelInputs"]["component"]["reference"]
    props = {}
    for name in names:
        # 直接回读原生属性。重写 HFSS Type 会改变自动识别的参考面。
        p = props[name] = {key: str(ed.GetPropertyValue("EM Design", "Excitations:" + name, key))
                           for key in ("Boundary Type", "HFSS Type", "Orientation",
                                       "Reference Net" if name in coax else "Reference")}
        _check(p["Boundary Type"] == "Port", f"{name} 不是 Port")
        if name in coax:
            _check(p["HFSS Type"] == "Gap(coax)" and p["Orientation"] == "Horizontal"
                   and p["Reference Net"] == ground, f"{name} 的器件端类型、方向或参考地错误，实际为 {p}")
        else:
            _check(p["HFSS Type"] == "Wave" and p["Orientation"] == "Vertical",
                   f"{name} 不是垂直 Wave 端口")
    refs = [props[name]["Reference"].split(":", 2) for name in wave]
    _check(len(refs[0]) == 3 and refs[0][:2] == refs[1][:2] and all(refs[0]),
           "Wave 端口的 P/N 参考层或参考网络缺失、不一致")
    _check(refs[0][0] in requested.values() or refs[0][1] in requested,
           f"Wave 参考与设置不符，实际为 {refs[0][:2]}")
    return [coax, wave], props


def _references(task, layers):
    # 同一输入允许填层名或网络。只用原词核对网络，避免展开后的层名误命中同名网络。
    requested = {}
    ground = task["modelInputs"]["component"]["reference"]
    text = task["modelInputs"]["trace"]["reference"].strip()
    entries = [text] if text == ground or candidates(text, layers) else re.split(r"[,，/]", text)
    for entry in entries:
        # 先识别带空格的完整层名，再兼容空格分隔的多项旧输入。
        entry = entry.strip()
        tokens = [entry] if entry == ground or candidates(entry, layers) else entry.split()
        for token in tokens:
            requested[token] = None if token == ground else resolve(token, layers, label="走线端参考层", required=False)
    _check(requested, "请填写走线端参考层或参考网络")
    return requested


def _read_pairs(ex, pairs, z):
    with tempfile.TemporaryDirectory(prefix="via-pairs-") as tmp:
        path = Path(tmp) / "pairs.csv"
        ex.SaveDiffPairsToFile(str(path))
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = [r for r in csv.reader(f) if r]
    _check(len(rows) == 2 and all(len(r) == 8 for r in rows), f"差分对回读格式异常，实际为 {rows}")
    for i, pair in enumerate(pairs, 1):
        match = [r for r in rows if r[:2] == pair]
        _check(len(match) == 1, f"差分对丢失或极性错误，预期 {pair}")
        r = match[0]
        _check(r[2:5] == ["1", "0", f"Diff{i}"] and r[6] == f"Comm{i}"
               and math.isclose(float(r[5]), z, rel_tol=1e-6) and math.isclose(float(r[7]), z / 4, rel_tol=1e-6),
               f"差分对启用状态、命名或阻抗错误，实际为 {r}")
    return rows


def _saved_refs(path, waves, props, requested):
    # AEDT 的 Reference 属性只显示一个面，保存的 LayoutObject 记录包含完整 ZReferences。
    result = {}
    for name in waves:
        _check("'" not in name, "走线端名称含引号，无法可靠解析参考面")
    active = None
    with Path(path).open(encoding="utf-8", errors="replace") as project:
        for line in project:
            line = line.strip()
            if line.startswith("LayoutObject="):
                active = next((name for name in waves if line == f"LayoutObject='{name}'"), None)
            elif active and line == f"$end '{active}'":
                active = None
            elif active and line.startswith("ZReferences("):
                refs = re.findall(r"R\('([^']+)',\s*'([^']+)',\s*'([^']+)'", line)
                _check(active not in result and refs and len(refs) == line.count("R("),
                       f"{active} 保存的参考面缺失或重复")
                _check(props[active]["Reference"] in [":".join(r) for r in refs],
                       f"{active} 保存的参考面与实时回读不一致")
                result[active] = [list(r) for r in refs]
    _check(set(result) == set(waves), "未能在已保存的工程中定位两个 Wave 端口的 ZReferences")
    sides = [{(r[0], r[1]) for r in result[name]} for name in waves]
    layers = {layer for layer, _ in sides[0]}
    networks = {net for _, net in sides[0]}
    _check(sides[0] == sides[1] and all(layer in layers or raw in networks for raw, layer in requested.items())
           and (networks.isdisjoint(requested) or networks <= requested.keys()),
           f"走线端保存的参考层或参考网络不匹配，实际为 {sides}")
    return result


def _run(app, task, create):
    layer, nets, coax, box, z = _target(task)
    design = app.odesign
    ed = design.SetActiveEditor("Layout")
    ex = design.GetModule("Excitations")
    layers = list(ed.GetStackupLayerNames())
    layer = resolve(layer, layers, label="出线层")
    requested = _references(task, layers)
    if create:
        _check(not list(ex.GetAllPortsList()), "副本存在已有端口，请先核实，未覆盖现有端口")
    edges = _edges(ed, task, layer, nets, box)
    if create:
        ed.CreatePortsOnComponentsByNet(["NAME:Components", task["refdes"]], ["NAME:Nets", *nets],
                                       "Port", "0", "0", "0")
        actual = list(ex.GetAllPortsList())
        _check(sorted(actual) == sorted(coax), f"器件端引脚或网络不匹配，实际为 {actual}")
        args = ["NAME:Contents"]
        for e in edges:
            args.extend(["edge:=", ["et:=", "pe", "prim:=", e["prim"], "edge:=", e["index"]]])
        ed.CreateEdgePort(args + ["external:=", True, "btype:=", 0])
    pairs, props = _port_pairs(ed, ex, task, coax, nets, requested)
    if create:
        args = ["NAME:DiffPairs"]
        for i, (p, n) in enumerate(pairs, 1):
            args.extend(["Pair:=", ["Pos:=", p, "Neg:=", n, "On:=", True, "matched:=", False,
                                    "Dif:=", f"Diff{i}", "DfZ:=", [z, 0],
                                    "Com:=", f"Comm{i}", "CmZ:=", [z / 4, 0]]])
        ex.SetDiffPairs(args)
    rows = _read_pairs(ex, pairs, z)
    saved = {} if create else _saved_refs(app.project_file, pairs[1], props, requested)
    refs = (", ".join(f"{r[0]}:{r[1]}" for r in saved[pairs[1][0]]) if saved
            else props[pairs[1][0]]["Reference"])
    return dict(component=f"{task['refdes']} 引脚 {task['pPin']}/{task['nPin']} 的两个 Gap(coax) 端口已核对，"
                          f"参考地 {props[coax[0]]['Reference Net']}，Diff1 {z:g} Ω",
                trace=f"{layer} {edges[0]['side']} 侧双短边，Wave 端口参考 {refs}，"
                      f"Diff2 {z:g} Ω，已核对 P/N 极性和共模阻抗 {z / 4:g} Ω",
                edges=edges, ports=props, pairs=rows, waves=pairs[1], z_references=saved)


def apply(app, task):
    """用当前裁剪框生成端口。出错时由调用方丢弃尚未保存的副本。"""
    return _run(app, task, True)


def verify(app, task):
    """专用副本保存并重开后执行，不修改工程。"""
    return _run(app, task, False)


def verify_bundle(aedt, edb, task):
    """AEDT 关闭后，逐个比对 EDB 实际端口中点与裁剪框所选短边。"""
    layer, nets, _, _, _ = _target(task)
    bundles = edb["bundles"]
    _check(len(bundles) == 1 and bundles[0]["details"]["terminal_type"] == "BundleTerminal",
           "EDB 未找到唯一的双边波端口")
    ends = bundles[0]["terminals"]
    _check(len(ends) == len(aedt["edges"]) == len(aedt["waves"]) == 2
           and {t["name"] for t in ends} == set(aedt["waves"]),
           "EDB 与 AEDT 波端口名称不一致")
    layer = resolve(layer, [aedt["edges"][0]["layer"]], label="出线层")
    for name, net, edge in zip(aedt["waves"], nets, aedt["edges"]):
        t = next(t for t in ends if t["name"] == name)
        mid = [float(x) * 0.0254 for x in t["mid_mil"]]
        _check(t["net"] == edge["net"] == net and t["layer"] == edge["layer"] == layer
               and math.dist(mid, edge["mid_mm"]) <= _TOL, f"{name} 端口与预定外侧短边不一致")
    return dict(terminals=ends, layer=layer, side=aedt["edges"][0]["side"])
