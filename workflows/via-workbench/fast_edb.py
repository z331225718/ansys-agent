"""已裁剪、已导入叠层的单设计 AEDB 副本。仅独占定义批改，共享定义用实例孔径。"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
import re
from xml.etree import ElementTree as ET


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


@contextmanager
def _open(aedb, version, readonly):
    path = Path(aedb).resolve()
    _check(path.suffix.lower() == ".aedb" and (path / "edb.def").is_file(), "缺少 AEDB 副本")
    _check(not path.with_suffix(".aedt.lock").exists(), "请先关闭对应的 AEDT 工程")
    from pyedb import Edb
    db = Edb(edbpath=str(path), version=version, grpc=False, isreadonly=readonly)
    try:
        _check(Path(db.edbpath).resolve() == path and list(db.cell_names) == [db.active_cell.GetName()],
               "PyEDB 打开的路径或设计不唯一")
        yield db
    finally:
        db.close()


def _number(group, key):
    val = float(group[key])
    _check(isfinite(val) and (val > 0 or (val == 0 and key == "stubMil")), f"{key} 数值无效")
    return val


def _layer(name, layers):
    # 导入叠层时常见 L07 → L7。不能用层号猜测 _GND 或其他后缀。
    def norm(s):
        return re.sub(r"^L0+(?=\d)", "L", s.upper())
    found = [v for v in layers if norm(v) == norm(name)]
    _check(len(found) == 1, f"叠层中无法唯一匹配 {name}")
    return found[0]


def preflight_stackup(aedb, xml, design, version):
    """只读打开经过摘要核实的副本。先关闭 EDB，再允许启动 AEDT。"""
    from model_inputs import parse_xml, stackup_counts

    root = parse_xml(xml.read_bytes())
    with _open(aedb, version, readonly=True) as db:
        _check(db.active_cell.GetName() == design, "预检的局部 AEDB 设计与裁剪记录不符")
        signals = list(db.stackup.signal_layers)
        _check(signals and all(isinstance(name, str) and name.strip() for name in signals)
               and len(signals) == len(set(signals)), "无法确认局部 AEDB 的导体层，请核对裁剪结果")
        # 原始 AEDB 可含额外的空气占位层。导入前按导体比较，导入后再核对完整物理层表。
        counts = stackup_counts(root, len(signals), source="裁剪 AEDB")
    return dict(aedbSignalCount=len(signals), xml=counts)


def _stackup(db, info):
    """使用导入后的层序和材料属性。Outline 之类的图形层不属于物理叠层。"""
    path = Path(info["path"])
    _check(path.is_file() and path.stat().st_size <= 4 * 1024 * 1024, "叠层 XML 缺失或过大")
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    _check(not info.get("sha256") or info["sha256"] == digest, "叠层 XML 摘要已变化")
    text = raw.decode("utf-8-sig")
    _check("\0" not in text and not re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I), "不支持叠层 XML 声明")
    root = ET.fromstring(text)
    for e in root.iter():
        e.tag = e.tag.removeprefix("{http://www.ansys.com/control}")
    xml = root if root.tag == "Stackup" else root.find("Stackup")
    _check(xml is not None and len(xml.findall("Layers")) == 1, "需要唯一的 XML 物理叠层")
    group = xml.find("Layers")
    unit = group.get("LengthUnit", "")
    physical = {"conductor": "signal", "signal": "signal", "dielectric": "dielectric"}
    layers = [e for e in group.findall("Layer") if e.get("Type", "").lower() in physical]
    native = db.stackup.layers
    _check(layers and len(layers) == len(native),
           f"物理层数不符，XML {len(layers)} 层，EDB {len(native)} 层")
    rows = []
    for e, (name, layer) in zip(layers, native.items()):
        kind = physical[e.get("Type").lower()]
        _check(name == e.get("Name") and layer.type == kind, f"层序或类型不符，预期 {e.get('Name')}，实际 {name}")
        _check(e.get("Material") and e.get("Material") == layer.material, f"{name} 层材料不符")
        fill = getattr(layer, "dielectric_fill", None)
        if e.get("FillMaterial"):
            _check(fill == e.get("FillMaterial"), f"{name} 填充材料不符")
        thickness = e.get("Thickness", "").strip()
        if re.fullmatch(r"[\d.+\-eE]+", thickness):
            thickness += unit
        _check(re.fullmatch(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?[a-zA-Zµμ]+", thickness),
               f"{name} 缺少有效厚度或长度单位")
        thickness_m = db.edb_value(thickness).ToDouble()
        _check(thickness_m > 0 and isclose(layer.thickness, thickness_m, abs_tol=1e-11),
               f"{name} 厚度不符，预期 {thickness}，实际 {layer.thickness * 1e6:g} µm")
        rows.append(dict(name=name, type=kind, material=layer.material, fill=fill, thickness_m=layer.thickness))

    fields = {"Permittivity": "permittivity", "Permeability": "permeability",
              "Conductivity": "conductivity", "DielectricLossTangent": "dielectric_loss_tangent",
              "MagneticLossTangent": "magnetic_loss_tangent"}
    materials = {}
    for native_name, material in db.materials.materials.items():
        materials.setdefault(native_name.casefold(), []).append(material)
    checked = {}
    for element in xml.findall("Materials/Material"):
        name = element.get("Name")
        # 仅消费本地索引，拒绝库中同名歧义和 XML 中大小写不同的重复声明。
        matches = materials.pop(name.casefold(), ()) if name else ()
        _check(len(matches) == 1, f"材料 {name} 缺失或存在重复声明")
        material = matches[0]
        props = {}
        for field in element:
            if field.tag not in fields:
                continue
            value = field.findtext("Double", field.text or "").strip()
            actual = float(getattr(material, fields[field.tag]))
            _check(value and isfinite(actual) and isclose(float(value), actual, rel_tol=1e-6, abs_tol=1e-12),
                   f"{name} 的 {field.tag} 回读不符，实际 {actual:g}")
            props[field.tag] = actual
        checked[name] = props
    total = sum(r["thickness_m"] for r in rows)
    signals = sum(r["type"] == "signal" for r in rows)
    return dict(stackup=f"已核对 {len(rows)} 个物理层（含 {signals} 层导体）、层序、材料和厚度，"
                        f"总厚 {total * 1e3:.6g} mm，材料参数核对 {sum(map(len, checked.values()))} 项",
                stackupReadback=dict(sha256=digest, layers=rows, materials=checked, thickness_m=total))


def _targets(instances, layers, signals, ref):
    _check(all((*signals, ref)) and len(set((*signals, ref))) == 3, "请确认 P、N 和参考地网络")
    by_net = {net: [] for net in (*signals, ref)}
    for key, via in instances.items():
        if via.is_pin or via.net_name not in by_net:
            continue
        a, b = sorted((layers.index(via.start_layer), layers.index(via.stop_layer)))
        if b - a >= 2:
            by_net[via.net_name].append((key, (a, b)))
    for net in signals:
        _check(len(by_net[net]) == 1, f"{net} 找到 {len(by_net[net])} 个跨层深孔，请核对孔位")
    pair = [by_net[net][0] for net in signals]
    span = pair[0][1]
    _check(span == pair[1][1], "P/N 深孔起止层不同")
    return [i for i, _ in pair], [i for i, s in by_net[ref] if s == span], span


def _plan(db, task):
    inputs = task["modelInputs"]
    drill, comp = inputs["drill"], inputs["component"]
    _check(inputs["copper"]["mode"] == "keep", "铜皮需检查或等效接地，请先核对目标铜区及连接")
    _check(comp.get("kind") in ("bga", "bump"), "请在第 5 步选择 BGA 焊球或 Bump 凸点")
    refdes, ref = task["refdes"], comp["reference"]
    signals = (task["p"], task["n"])
    c = db.components.instances.get(refdes)
    _check(c is not None, f"未找到目标器件 {refdes}")
    layers = list(db.stackup.signal_layers)
    _check(c.placement_layer in (layers[0], layers[-1]), "请复核器件放置面")
    pins = c.pins
    for net, pin in zip(signals, (task["pPin"], task["nPin"])):
        _check(pin in pins and pins[pin].net_name == net
               and sum(v.net_name == net for v in pins.values()) == 1,
               f"请复核 {refdes}.{pin} 与网络 {net} 的唯一对应关系")

    vias = db.padstacks.instances
    sig, gnd, span = _targets(vias, layers, signals, ref)
    _check(drill["signalMm"] != "na", "找到信号深孔，请指定主钻直径")
    _check(bool(gnd) == (drill["groundMm"] != "na"), f"{ref} 同跨层深孔数量与地孔径设置不符")
    sizes = dict.fromkeys(sig, _number(drill, "signalMm"))
    if gnd:
        sizes.update(dict.fromkeys(gnd, _number(drill, "groundMm")))
    defs = db.padstacks.definitions
    for i in sizes:
        d = defs[vias[i].padstack_definition]
        _check(str(d.hole_type) == "Circle" and d.hole_diameter > 0 and d.hole_plating_ratio > 0,
               f"{d.name} 需确认是否为圆形金属化机械深孔")
    side = drill["backdrill"]
    _check(side in ("top", "bottom", "none"), "背钻方向无效")
    route = task.get("route") or inputs.get("cut", {}).get("route")
    if route:
        route = _layer(route, layers)
        _check(span[0] <= layers.index(route) <= span[1], "出线层超出深孔范围")
    target = None
    if side != "none":
        target = _layer(drill["toLayer"], layers)
        _check((not route or target == route) and span[0] < layers.index(target) < span[1],
               "背钻截止层与出线层或孔段不符")
        _check((side == "bottom") == (c.placement_layer == layers[0]), "背钻方向与器件放置面冲突")
        _check(_number(drill, "toolMm") > sizes[sig[0]], "背钻刀径须大于信号主钻直径")
        _number(drill, "stubMil")
    for i in sig:
        for face in ("top", "bottom"):
            kind = str(vias[i].core.GetBackDrillType(face == "bottom"))
            _check(kind == "NoDrill" or (kind == "LayerDrill" and face == side),
                   f"{vias[i].net_name} 有冲突或按深度设置的背钻，请复核")
    d1 = _number(comp, "d1Um")
    dmid = _number(comp, "dmaxUm") if comp["kind"] == "bga" else d1
    _check(dmid >= d1, "Dmax 小于 D1")
    return dict(vias=vias, defs=defs, signal=sig, ground=gnd, sizes=sizes, target=target,
                dims=[d1, dmid, _number(comp, "heightUm")], shape="Spheroid" if comp["kind"] == "bga" else "Cylinder",
                chip_down=c.placement_layer == layers[0], component=c, drill=drill, refdes=refdes)


def _set_holes(plan):
    vias, sizes = plan["vias"], plan["sizes"]
    for name in {vias[i].padstack_definition for i in sizes}:
        d = plan["defs"][name]
        ids = [i for i in sizes if vias[i].padstack_definition == name]
        values = {sizes[i] for i in ids}
        if (set(d.padstack_instances) == set(ids) and len(values) == 1
                and not any(vias[i].get_hole_overrides()[0] for i in ids)):
            d.hole_diameter = f"{sizes[ids[0]]}mm"
        else:
            # 共用定义的其他实例（含邻对、引脚）及其原始孔径都不动。
            for i in ids:
                vias[i].set_hole_overrides(True, f"{sizes[i]}mm")
    d = plan["drill"]
    if plan["target"]:
        for i in plan["signal"]:
            fn = vias[i].set_backdrill_bottom if d["backdrill"] == "bottom" else vias[i].set_backdrill_top
            _check(fn(plan["target"], f"{d['toolMm']}mm", f"{d['stubMil']}mil"), "背钻写入失败")


def _set_ball(db, plan):
    # 克隆器件属性以保留原有端口参考尺寸和材料。未定义材料时引用 AEDT solder，
    # 不由 set_solder_ball(material_name=...) 创建具有任意默认电导率的新材料。
    component = plan["component"]
    c = component.edbcomponent
    # 优先用 PyEDB 的托管克隆，规避 EDB 2026.1 临时属性析构问题。
    clone = getattr(component, "_get_component_property_clone", None)
    prop = clone() if clone else c.GetComponentProperty().Clone()
    api = db.core.Definition
    _check(hasattr(prop, "GetSolderBallProperty") and hasattr(prop, "SetSolderBallProperty"),
           f"{plan['refdes']} 的原生器件属性不支持写入焊球，请复核源板")
    # 与 PyEDB set_solder_ball 一致，只有 IC 有芯片朝向。端口几何由第 5 步独立指定。
    if component.type == "IC":
        die = prop.GetDieProperty().Clone()
        die.SetType(api.DieType.FlipChip)
        die.SetOrientation(api.DieOrientation.ChipDown if plan["chip_down"] else api.DieOrientation.ChipUp)
        prop.SetDieProperty(die)
    ball = prop.GetSolderBallProperty().Clone()
    d1, mid, height = [db.edb_value(f"{n}um") for n in plan["dims"]]
    ball.SetDiameter(d1, mid)
    ball.SetHeight(height)
    ball.SetShape(getattr(api.SolderballShape, plan["shape"]))
    if not ball.GetMaterialName():
        ball.SetMaterialName("solder")
    _check(prop.SetSolderBallProperty(ball) is not False, "器件未接受焊球属性")
    _check(c.SetComponentProperty(prop) is not False, "写入焊球失败")


def _read_ball(plan):
    c = plan["component"]
    diameter, height = c.solder_ball_diameter, c.solder_ball_height
    _check(diameter and height is not None, f"{plan['refdes']} 焊球尺寸回读失败")
    ball = dict(componentType=c.type, shape=str(c.solder_ball_shape), material=c.solder_ball_material,
                dims_um=[round(float(v) * 1e6, 6) for v in (*diameter, height)])
    _check(ball["shape"].lower() == plan["shape"].lower() and ball["material"]
           and len(ball["dims_um"]) == len(plan["dims"])
           and all(isclose(a, b, abs_tol=1e-5) for a, b in zip(ball["dims_um"], plan["dims"])),
           f"器件焊球回读不符 {ball}")
    if c.type == "IC":
        die = c.edbcomponent.GetComponentProperty().GetDieProperty()
        ball.update(orientation=str(die.GetOrientation()), die=str(die.GetType()))
        _check(ball["die"] == "FlipChip" and ball["orientation"] == ("ChipDown" if plan["chip_down"] else "ChipUp"),
               f"芯片类型或朝向回读不符 {ball}")
    return ball


def _position(v):
    ok, pt, _ = v.core.GetPositionAndRotationValue()
    _check(ok, "孔位回读失败")
    return [round(val.ToDouble() * 1e3, 9) for val in (pt.X, pt.Y)]


def _preserved(db, plan):
    # EDB 保存后实例 ID 可能重排，按网名、位置、层和定义比较。
    rows = []
    for i, v in plan["vias"].items():
        d = plan["defs"][v.padstack_definition]
        keep = [v.net_name, *_position(v), v.start_layer, v.stop_layer, v.padstack_definition,
                v.is_pin, str(d.material), d.hole_plating_ratio]
        if i not in plan["sizes"]:
            on, diameter = v.get_hole_overrides()
            keep.extend([d.hole_diameter, on, diameter.ToDouble() if on else 0])
        if i not in plan["signal"]:
            keep.append(str(v.backdrill_parameters))
        rows.append(str(keep))
    return sorted(rows), sorted(db.nets.nets), sorted(db.materials.materials), _copper(db)


def _copper(db):
    return sorted((v.layer_name, v.net_name, v.type, len(v.voids)) for v in db.layout.primitives)


def _bundles(db):
    bundles = []
    attrs = ("horizontal_extent_factor", "vertical_extent_factor", "terminal_type", "deembed", "deembed_length")
    for p in db.ports.values():
        if type(p).__name__ != "BundleWavePort":
            continue
        terms = []
        for t in p.terminals:
            edges = list(t.core.GetEdges())
            _check(len(edges) == 1, f"端子 {t.name} 的选边不唯一")
            ok, prim, pt = edges[0].GetParameters()
            _check(ok, f"端子 {t.name} 选边回读失败")
            layer = t.core.GetReferenceLayer()
            terms.append(dict(name=t.name, net=prim.GetNet().GetName(), layer=prim.GetLayer().GetName(),
                              mid_mil=[v.ToDouble() / 25.4e-6 for v in (pt.X, pt.Y)],
                              reference_layer=layer.GetName() if layer and not layer.IsNull() else "",
                              hfss=t.core.GetProductSolverOption(db.core.ProductId.Designer, "HFSS")))
        bundles.append(dict(details={a: str(getattr(p, a)) for a in attrs}, terminals=terms))
    return bundles


def _read(db, plan):
    d, target = plan["drill"], plan["target"]
    holes = []
    for i, expected in plan["sizes"].items():
        v = plan["vias"][i]
        definition = plan["defs"][v.padstack_definition]
        override, val = v.get_hole_overrides()
        mm = round(1000 * (val.ToDouble() if override else definition.hole_diameter), 9)
        _check(isclose(mm, expected, abs_tol=1e-8), f"{v.net_name} 主钻回读 {mm} mm 与期望值不符")
        params = v.backdrill_parameters
        hole = dict(net=v.net_name, position_mm=_position(v), start=v.start_layer, stop=v.stop_layer,
                    definition=v.padstack_definition, override=override, diameter_mm=mm,
                    plating=definition.hole_plating_ratio, material=definition.material, backdrill=params)
        if i in plan["signal"]:
            side = "from_" + d["backdrill"]
            _check(set(params) == ({side} if target else set()), "背钻面回读不符")
            if target:
                back = params[side]
                hole["tool_mm"] = db.edb_value(back["diameter"]).ToDouble() * 1e3
                hole["stub_mil"] = db.edb_value(back["stub_length"]).ToDouble() / 25.4e-6
                _check(back["drill_to_layer"] == target
                       and isclose(hole["tool_mm"], float(d["toolMm"]), abs_tol=1e-8)
                       and isclose(hole["stub_mil"], float(d["stubMil"]), abs_tol=1e-8), "背钻回读不符")
        holes.append(hole)

    ball = _read_ball(plan)
    h = holes[0]
    drill = f"P/N 各 1 孔，主钻 {h['diameter_mm']:g} mm"
    if len(holes) > 2:
        drill += f"，{holes[2]['net']} 同跨层 {len(holes)-2} 孔 {holes[2]['diameter_mm']:g} mm"
    if target:
        face = "底" if "from_bottom" in h["backdrill"] else "顶"
        drill += f"，{face}钻至 {target}，刀径 {h['tool_mm']:g} mm，残桩设定 {h['stub_mil']:g} mil"
    else:
        drill += "，信号孔无背钻"
    dims = "/".join(f"{n:g}" for n in ball["dims_um"])
    component = f"{plan['refdes']} ({ball['componentType']}) {ball['shape']} 端径/中径/高 {dims} µm，{ball['material']}"
    if "orientation" in ball:
        component += f"，{ball['orientation']}"
    primitives = _copper(db)
    copper = f"保留 {len(primitives)} 个版图图元，{sum(v[3] for v in primitives)} 个 void，需复核浮铜和回流路径"
    return dict(design=db.active_cell.GetName(), drill=drill, component=component, copper=copper,
                holes=holes, ball=ball, bundles=_bundles(db))


def apply(aedb: Path, task: dict, version: str) -> dict:
    """只在上层准备好的工作副本写入，保存后重开复核，任一不符立即停止。"""
    with _open(aedb, version, False) as db:
        if task.get("stackupFile"):
            _stackup(db, task["stackupFile"])
        plan = _plan(db, task)
        before = _preserved(db, plan)
        component_type = plan["component"].type
        material = plan["component"].solder_ball_material or "solder"
        _set_ball(db, plan)
        _set_holes(plan)
        _check(db.save(), "PyEDB 保存失败")
    with _open(aedb, version, True) as db:
        plan = _plan(db, task)
        _check(plan["component"].type == component_type, f"{plan['refdes']} 器件分类回读发生变化")
        _check(before == _preserved(db, plan), "非目标孔、网络、材料或铜皮回读发生变化，请复核副本")
        result = _read(db, plan)
        _check(result["ball"]["material"] == material, "焊球材料回读不符")
        return result


def verify(aedb: Path, task: dict, version: str) -> dict:
    """AEDT 关闭后重新核对孔、焊球与求解设置并收集双端口证据。"""
    from fast_setup import verify_edb

    with _open(aedb, version, True) as db:
        result = _read(db, _plan(db, task))
        if task.get("stackupFile"):
            result.update(_stackup(db, task["stackupFile"]))
        result["setupReadback"] = verify_edb(db, task)
        return result
