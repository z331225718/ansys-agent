"""在已打开的局部副本上创建并回读端口。保存、关闭、Validate 由调用方负责。"""
import csv
import math
from pathlib import Path
import re
import tempfile

from fast_edb import _layer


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


def _short_edge(poly, box):
    vertices = list(poly.GetPoints())
    # AEDT 把内侧焊盘处的弧高编码为额外点。只有实际顶点才占用边序号。
    arcs = set()
    corners = []
    for v in vertices:
        if v.IsArc():
            arcs.add((len(corners) - 1) % 4)
        else:
            corners.append(v)
    _check(len(corners) == 4 and len(vertices) <= 5, "出线轮廓复杂，请检查裁剪后的末端")
    vertices = corners
    points = [(float(v.GetX()) * 1000, float(v.GetY()) * 1000) for v in vertices]
    for x, y in points:
        _check(box[0] - _TOL <= x <= box[2] + _TOL and box[1] - _TOL <= y <= box[3] + _TOL,
               "走线坐标超出裁剪框，请核对工程、单位及裁剪范围")
    hits = []
    axes = []
    for i, a in enumerate(points):
        b = points[(i + 1) % 4]
        constant = [k for k in (0, 1) if abs(a[k] - b[k]) <= _TOL]
        _check(len(constant) == 1, "走线末端不是轴对齐矩形，无法自动选边")
        k = constant[0]
        axes.append(k)
        for side in (k, k + 2):
            if max(abs(a[k] - box[side]), abs(b[k] - box[side])) <= _TOL:
                hits.append((i, side))
    _check(all(axes[i] != axes[i - 1] for i in range(4)) and len(hits) == 1,
           "走线必须是矩形且仅有一条边与裁剪框重合")
    i, side = hits[0]
    _check(not arcs or arcs == {(i + 2) % 4}, '裁剪末端或两侧存在圆弧，请先规整端边')
    a, b = points[i], points[(i + 1) % 4]
    width = math.dist(a, b)
    _check(width + _TOL < math.dist(a, points[i - 1]), "裁剪框上的边不是唯一的外侧短边")
    return dict(index=i, side=("-X", "-Y", "+X", "+Y")[side], width_mm=width,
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
        _check(len(names) == 1, f"{net} 在 {layer} 找到 {len(names)} 个多边形，无法唯一确定出线端")
        edge = _short_edge(ed.GetPolygon(names[0]), box)
        result.append(dict(prim=names[0], net=net, layer=layer, **edge))
    a, b = result
    _check(a["side"] == b["side"] and math.dist(a["mid_mm"], b["mid_mm"]) >
           (a["width_mm"] + b["width_mm"]) / 2 + _TOL, "P/N 出线端不同侧或端边相交")
    return result


def _port_pairs(ed, ex, task, coax, nets):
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
    requested = _references(task)
    _check(requested.intersection(refs[0][:2]), f"Wave 参考与设置不符，实际为 {refs[0][:2]}")
    return [coax, wave], props


def _references(task):
    return set(re.split(r"[,，/\s]+", task["modelInputs"]["trace"]["reference"].strip())) - {""}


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


def _saved_refs(path, waves, props, task):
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
    requested = _references(task)
    networks = {net for _, net in sides[0]}
    _check(sides[0] == sides[1] and requested <= {s for ref in sides[0] for s in ref}
           and (not requested.intersection(networks) or networks <= requested),
           f"走线端保存的参考层或参考网络不匹配，实际为 {sides}")
    return result


def _run(app, task, create):
    layer, nets, coax, box, z = _target(task)
    design = app.odesign
    ed = design.SetActiveEditor("Layout")
    ex = design.GetModule("Excitations")
    layer = _layer(layer, list(ed.GetStackupLayerNames()))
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
    pairs, props = _port_pairs(ed, ex, task, coax, nets)
    if create:
        args = ["NAME:DiffPairs"]
        for i, (p, n) in enumerate(pairs, 1):
            args.extend(["Pair:=", ["Pos:=", p, "Neg:=", n, "On:=", True, "matched:=", False,
                                    "Dif:=", f"Diff{i}", "DfZ:=", [z, 0],
                                    "Com:=", f"Comm{i}", "CmZ:=", [z / 4, 0]]])
        ex.SetDiffPairs(args)
    rows = _read_pairs(ex, pairs, z)
    saved = {} if create else _saved_refs(app.project_file, pairs[1], props, task)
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
    layer = _layer(layer, [aedt["edges"][0]["layer"]])
    for name, net, edge in zip(aedt["waves"], nets, aedt["edges"]):
        t = next(t for t in ends if t["name"] == name)
        mid = [float(x) * 0.0254 for x in t["mid_mil"]]
        _check(t["net"] == edge["net"] == net and t["layer"] == edge["layer"] == layer
               and math.dist(mid, edge["mid_mm"]) <= _TOL, f"{name} 端口与预定外侧短边不一致")
    return dict(terminals=ends, layer=layer, side=aedt["edges"][0]["side"])
