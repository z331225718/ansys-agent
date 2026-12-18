"""从只读整板 EDB 导出可供阻抗计算和建模共用的 Ansys 物理叠层。"""
from __future__ import annotations

from math import isfinite
from pathlib import Path
from xml.etree import ElementTree as ET

from evidence import require
from model_inputs import parse_xml, stackup_counts


def _number(value, label):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label} 缺失或不是标量，请提供原始叠层 XML") from None
    require(isfinite(value) and value >= 0, f"{label} 无效，请提供原始叠层 XML")
    return value


def _material(parent, name, material, conductor):
    # EDB 的频变模型不能仅靠静态 Dk、Df 还原，不能静默退化为常数。
    try:
        model = material.dielectric_material_model
    except (RuntimeError, NotImplementedError) as exc:
        raise ValueError(f"无法读取 {name} 的介质模型，请提供原始叠层 XML") from exc
    require(model is None, f"{name} 有频变介质模型，请使用含完整模型的原始叠层 XML")
    node = ET.SubElement(parent, "Material", Name=name)
    for tag, attr in (("Permittivity", "permittivity"), ("Permeability", "permeability"),
                      ("Conductivity", "conductivity"), ("DielectricLossTangent", "dielectric_loss_tangent"),
                      ("MagneticLossTangent", "magnetic_loss_tangent")):
        value = _number(getattr(material, attr), f"{name} 的 {tag}")
        if tag == ("Conductivity" if conductor else "Permittivity"):
            require(value > 0, f"{name} 缺少有效的 {tag}，请提供原始叠层 XML")
        # PyEDB 读取未定义的可选属性时常返回 0，例如铜的介电常数和磁导率。
        if value or (not conductor and tag == "DielectricLossTangent"):
            ET.SubElement(ET.SubElement(node, tag), "Double").text = str(value)


def _roughness(node, layer):
    for face, side in (("top", ""), ("bottom", "Bottom"), ("side", "Side")):
        model = layer.get_roughness_model(face)
        label = f"{node.get('Name')} {face} 面粗糙度"
        if hasattr(model, "roughness"):
            height = _number(model.roughness, label)
            ET.SubElement(node, f"Groiss{side}SurfaceRoughness", Roughness=f"{height * 1e6:.15g}um")
        else:
            radius = _number(getattr(model, "nodule_radius", None), label)
            ratio = _number(getattr(model, "surface_ratio", None), label)
            require(radius and ratio, f"{label} 无效")
            ET.SubElement(node, f"Huray{side}SurfaceRoughness", NoduleRadius=f"{radius * 1e6:.15g}um",
                          HallHuraySurfaceRatio=str(ratio))


def export(db, output_path: Path) -> list[str]:
    """只读取已打开的 PyEDB。新建 XML，返回与整板索引一致的自顶向下导体名。"""
    path = Path(output_path)
    require(db.isreadonly, "请以只读方式打开整板 AEDB")
    require(not any(p.suffix.lower() == ".aedb" for p in path.resolve().parents),
            "请将叠层 XML 导出到 AEDB 目录外")
    stack = db.stackup
    require(stack.mode == "Laminate", "多区域或重叠叠层无法直接展开，请提供目标区域的叠层 XML")
    controls = ET.Element("c:Control", {"xmlns:c": "http://www.ansys.com/control", "schemaVersion": "1.0"})
    document = ET.SubElement(controls, "Stackup", schemaVersion="1.0")
    materials = ET.SubElement(document, "Materials")
    layers = ET.SubElement(document, "Layers", LengthUnit="mm")
    library = {}
    for key, obj in db.materials.materials.items():
        library.setdefault(key.casefold(), []).append(obj)
    used = {}

    def bind(name, conductor=False):
        key = (name or "").casefold()
        matches = library.get(key, ())
        require(key.strip() and len(matches) == 1, f"叠层材料 {name!r} 缺失或重名，请核对材料库")
        if key not in used:
            _material(materials, name, matches[0], conductor)
            used[key] = (name, conductor)
        canonical, role = used[key]
        require(role == conductor, f"{name} 同时用于导体和介质，请核对材料库")
        return canonical

    physical = list(stack.layers.items())
    signals = []
    for index, (name, layer) in enumerate(physical):
        require(layer.type in ("signal", "dielectric"), f"{name} 的物理层类型不受支持")
        conductor = layer.type == "signal"
        thickness = _number(layer.thickness, f"{name} 厚度")
        # 部分 BRD 导入结果在顶底添加零厚度空气占位。它们没有实体厚度，不能交给建模导入。
        if (not thickness and index in (0, len(physical) - 1) and not conductor
                and (layer.material or "").casefold() == "air"):
            continue
        require(thickness > 0, f"{name} 为零厚度物理层，请核对原始叠层")
        node = ET.SubElement(layers, "Layer", Name=name, Type="conductor" if conductor else "dielectric",
                             Thickness=f"{thickness * 1000:.15g}", Material=bind(layer.material, conductor))
        if conductor:
            signals.append(name)
            if layer.dielectric_fill:
                node.set("FillMaterial", bind(layer.dielectric_fill))
            if layer.roughness_enabled:
                _roughness(node, layer)
    require(signals == list(stack.signal_layers), "叠层导体顺序与整板索引不一致")
    data = ET.tostring(controls, encoding="utf-8", xml_declaration=True)
    require(len(data) <= 2 * 1024 * 1024, "生成的叠层 XML 超过阻抗计算器的 2 MiB 限制")
    counts = stackup_counts(parse_xml(data), len(signals))
    require(counts["dielectric"], "整板叠层缺少介质层")
    with path.open("xb") as stream:
        stream.write(data)
    return signals
