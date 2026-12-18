"""Offline PyEDB workers. All coordinates exposed to the workbench are in mm."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import math
from pathlib import Path
import re
import shutil

from boards import trace_width


# A net name is only a preview hint. Match distinct ground tokens rather than
# arbitrary substrings (e.g. BACKGROUND, GND_SENSE or VSS_MON).
_GROUND = re.compile(
    r"(?:^|[_./-])(?:[ADPSR]?GND|[ADP]?VSSQ?)\d*(?:[_./-](?:\d+|A|D|P|ANA|DIG|PWR))?$", re.I
)


def is_ground_net(name: str) -> bool:
    return isinstance(name, str) and bool(_GROUND.search(name.strip()))


def _output(path: Path) -> Path:
    path = Path(path).resolve()
    path.mkdir(parents=True, exist_ok=True)
    if any(path.iterdir()):
        raise ValueError("原生操作需要独立的空输出目录，已有工程不会覆盖")
    return path


def _database(path: Path) -> Path:
    path = Path(path).resolve()
    definition = path / "edb.def"
    if path.suffix.lower() != ".aedb" or not definition.is_file() or not definition.stat().st_size:
        raise ValueError(f"未找到有效的 AEDB 数据库文件 {definition}")
    return path


@contextmanager
def _open(path: Path, *, readonly: bool):
    try:
        from pyedb import Edb
    except ImportError as exc:
        raise RuntimeError(f"请使用装有 PyEDB 0.80.2 的 Python 及本机 Ansys 2026 R1。{exc}") from exc
    try:
        db = Edb(edbpath=str(path), version="2026.1", grpc=False, isreadonly=readonly)
    except Exception as exc:
        raise RuntimeError(f"PyEDB 打开 {path.name} 失败，请检查本机 Ansys 2026 R1 和转换日志。{exc}") from exc
    if db is None:
        raise RuntimeError(f"PyEDB 无法打开 {path.name}")
    try:
        yield db
    finally:
        db.close()


def _mm(value) -> float:
    number = round(value.ToDouble() * 1000, 9)
    if not math.isfinite(number):
        raise ValueError("EDB 坐标无效")
    return number


def _pins(layout, preview=None):
    for pad in layout.PadstackInstances:
        if not pad.IsLayoutPin():
            if preview is not None:
                _preview_via(pad, preview)
            continue
        component = pad.GetComponent()
        if not component or component.IsNull():
            continue
        name, refdes = pad.GetName(), component.GetName()
        net = pad.GetNet().GetName()
        if not name or not refdes or not net:
            continue
        ok, point, _ = pad.GetPositionAndRotationValue()
        if not ok:
            raise ValueError(f"无法读取 {refdes}.{name} 的位置")
        transform = component.GetTransform()
        if transform is not None:
            point = transform.TransformPoint(point)
        yield net, dict(refdes=refdes, pin=name, x=_mm(point.X), y=_mm(point.Y),
                        layer=component.GetPlacementLayer().GetName())


def _preview_via(pad, preview, net=None):
    net = net or pad.GetNet().GetName()
    component = pad.GetComponent()
    if not net or (component is not None and not component.IsNull()):
        return
    vias = preview["vias"].setdefault(net, [])
    if len(vias) >= 256 and not is_ground_net(net):
        preview["previewTruncated"].add(net)
        return
    valid, start, stop = pad.GetLayerRange()
    if valid and start.GetName() == stop.GetName():
        return
    ok, point, _ = pad.GetPositionAndRotationValue()
    if not valid or not ok:
        if is_ground_net(net):
            preview["groundComplete"] = False
        return
    vias.append(dict(x=_mm(point.X), y=_mm(point.Y), start=start.GetName(), stop=stop.GetName()))


def _copper(layout, layers, preview=None):
    point_counts = {}
    for primitive in layout.Primitives:
        if primitive.IsVoid() or primitive.GetLayer().GetName() not in layers:
            continue
        net = primitive.GetNet().GetName()
        if preview is not None and net and hasattr(primitive, "GetCenterLine"):
            count = point_counts.get(net, 0)
            if count < 4096:
                points = []
                for point in primitive.GetCenterLine().Points:
                    if point.IsArc():
                        continue
                    if count >= 4096:
                        preview["previewTruncated"].add(net)
                        break
                    points.append([_mm(point.X), _mm(point.Y)])
                    count += 1
                point_counts[net] = count
                if len(points) > 1:
                    preview["paths"].setdefault(net, []).append(
                        dict(layer=primitive.GetLayer().GetName(), points=points)
                    )
            else:
                preview["previewTruncated"].add(net)
        polygon = primitive.GetPolygonData()
        if polygon is None or polygon.IsNull():
            continue
        box = polygon.GetBBox()
        yield net, (
            _mm(box.Item1.X), _mm(box.Item1.Y), _mm(box.Item2.X), _mm(box.Item2.Y)
        )


def _index(db, *, include_preview=True) -> dict:
    layout = db.layout.core
    design = db.active_cell.GetName()
    layers = list(db.stackup.signal_layers)
    nets = {net.GetName(): [] for net in layout.Nets if net.GetName()}
    if not design or not nets or not layers:
        raise ValueError("整板回读缺少活动设计、网络或导体层")
    xmin = ymin = math.inf
    xmax = ymax = -math.inf
    preview = dict(paths={}, vias={}, previewTruncated=set(), groundComplete=True) if include_preview else None
    for net, pin in _pins(layout, preview):
        nets[net].append(pin)
        xmin, ymin = min(xmin, pin["x"]), min(ymin, pin["y"])
        xmax, ymax = max(xmax, pin["x"]), max(ymax, pin["y"])
    if not any(nets.values()):
        raise ValueError("整板未读到已连接的器件引脚")
    for _, (x, y, xx, yy) in _copper(layout, set(layers), preview):
        xmin, ymin = min(xmin, x), min(ymin, y)
        xmax, ymax = max(xmax, xx), max(ymax, yy)
    if xmin >= xmax or ymin >= ymax:
        raise ValueError("整板几何范围无效")
    index = dict(design=design, layers=layers, nets=nets, bounds=[xmin, ymin, xmax, ymax], unit="mm")
    if preview:
        preview["previewTruncated"] = sorted(preview["previewTruncated"])
        index.update(preview)
    return index


def read_index(aedb: Path) -> dict:
    """Read an existing AEDB using the .NET backend in read-only mode."""
    with _open(_database(aedb), readonly=True) as db:
        return _index(db)


def read_ground_vias(aedb: Path) -> dict[str, list[dict]]:
    """Backfill old previews from ground nets only, without translating or saving."""
    preview = dict(vias={}, groundComplete=True)
    with _open(_database(aedb), readonly=True) as db:
        for net in db.layout.core.Nets:
            name = net.GetName()
            if is_ground_net(name):
                for pad in net.PadstackInstances:
                    if not pad.IsLayoutPin():
                        _preview_via(pad, preview, name)
    if not preview["groundComplete"]:
        raise ValueError("部分地孔的位置或层范围读取失败")
    return preview["vias"]


def import_board(source: Path, output_dir: Path) -> dict:
    """Translate an isolated copy, close, then reopen to build the index."""
    source = Path(source).resolve()
    suffix = source.suffix.lower()
    if suffix not in (".brd", ".mcm") or not source.is_file() or not source.stat().st_size:
        raise ValueError("需要非空的 BRD 或 MCM 文件")
    output = _output(output_dir)
    local = output / ("board" + suffix)
    shutil.copyfile(source, local)
    try:
        with _open(local, readonly=False) as db:
            aedb = _database(output / "board.aedb")
            if Path(db.edbpath).resolve() != aedb:
                raise RuntimeError("转换结果未落在本次导入目录")
    finally:
        local.unlink(missing_ok=True)
    return {"aedb": str(aedb), "index": read_index(aedb)}


def _bbox(target):
    required = ("p", "n", "refdes", "pPin", "nPin")
    if any(not isinstance(target.get(key), str) or not target[key].strip() for key in required):
        raise ValueError("缺少 P/N 网名、器件或明确引脚")
    if target["p"] == target["n"] or target["pPin"] == target["nPin"]:
        raise ValueError("P/N 需要两个不同的网络和引脚")
    box = target.get("bbox")
    if not isinstance(box, (tuple, list)) or len(box) != 4 or not all(
        type(v) in (int, float) and math.isfinite(v) for v in box
    ):
        raise ValueError("矩形裁剪范围应为四个有限毫米数")
    x, y, xx, yy = box
    if x >= xx or y >= yy:
        raise ValueError("矩形裁剪范围必须有正的宽度和高度")
    return list(box)


def _anchors(index, target, box):
    pins = []
    for side in ("p", "n"):
        net, ref, pin = target[side], target["refdes"], target[side + "Pin"]
        matches = [entry for entry in index["nets"].get(net, ())
                   if entry["refdes"] == ref and entry["pin"] == pin]
        if len(matches) != 1 or matches[0]["layer"] not in index["layers"]:
            raise ValueError(f"无法唯一确认 {net} 的器件引脚 {ref}.{pin} 和所在导体层")
        point = matches[0]
        if not (box[0] < point["x"] < box[2] and box[1] < point["y"] < box[3]):
            raise ValueError(f"请让裁剪框完整包含引脚中心 {ref}.{pin}")
        pins.append(point)
    return pins


def _net_copper(db, nets):
    layers = set(db.stackup.signal_layers)
    for net in db.layout.core.Nets:
        name = net.GetName()
        if name not in nets:
            continue
        for primitive in net.Primitives:
            layer = primitive.GetLayer().GetName()
            if layer in layers and not primitive.IsVoid() and not primitive.GetIsNegative():
                yield name, layer, primitive


def _clipped_parts(extent, primitive):
    # 与 PyEDB 的矩形 Cutout 使用相同的原生相交运算，弯折线的包围盒可能误入框。
    poly = primitive.GetPolygonData()
    relation = int(extent.GetIntersectionType(poly))
    if relation == 0:
        return []
    if relation == 2:
        return [poly]
    if relation not in (1, 3):
        raise RuntimeError("无法核对走线与裁剪框的相交范围")
    from pyedb.dotnet.database.general import convert_py_list_to_net_list as convert
    return [p for p in extent.Intersect(convert([extent]), convert([poly])) if not p.IsNull() and p.Area() > 0]


def _path_width(primitive):
    value = float(primitive.GetWidth()) * 1000
    if not math.isfinite(value) or value <= 0:
        raise ValueError("无法确认 Path 的原始线宽")
    return value


def _shape(poly):
    bounds = poly.GetBBox()
    return (_mm(bounds.Item1.X), _mm(bounds.Item1.Y), _mm(bounds.Item2.X), _mm(bounds.Item2.Y),
            float(poly.Area()) * 1e6)


def _coupled_paths(db, nets, box, match, width):
    from boards import check_section
    from pair_geometry import measure

    rows = measure(db, *nets, layer=match["layer"], bbox=box)
    keys = ("pPathIds", "nPathIds", "pitchMm", "widthMm", "lengthMm")
    selected = [row for row in rows if all(row[k] == match[k] for k in keys)]
    if width != round(match["finalWidthMm"], 12) or len(selected) != 1:
        raise ValueError("裁剪副本的耦合段、中心距或原宽与阻抗预览不一致，请重新测算")
    check_section(selected[0], rows, width)
    return {(net, match["layer"], ident) for net, field in zip(nets, ("pPathIds", "nPathIds"))
            for ident in match[field]}


def _sized_paths(db, nets, points, width, *, write, scope=None, centers=None):
    coordinates = [[f"{x}mm", f"{y}mm"] for x, y in points]
    extent = db.modeler.shape_to_polygon_data(db.modeler.Shape("polygon", points=coordinates))
    if not extent or extent.IsNull():
        raise RuntimeError("无法核对改线宽的裁剪范围")
    selected = {}
    for net, layer, path in _net_copper(db, nets):
        if path.GetPrimitiveType().ToString() != "Path":
            continue
        key = net, layer, int(path.GetId())
        if scope is not None and key not in scope:
            continue
        parts = _clipped_parts(extent, path)
        if not parts:
            continue
        if list(path.Voids):
            raise ValueError(f"{net} 的 {layer} 层 Path 含挖空，请人工核对后调整线宽")
        selected[key] = (path, _path_width(path), parts)
        if centers is not None:
            # 弧段在两端点之间保存有符号弧高，弧高记录的 Y 并非坐标。
            line = [("arc", _mm(pt.GetArcHeight())) if pt.IsArc() else (_mm(pt.X), _mm(pt.Y))
                    for pt in path.GetCenterLine().Points]
            if write:
                centers[key] = line
            elif centers.get(key) != line:
                raise RuntimeError(f"{net} 的 {layer} 层走线中心线发生变化，请重新核对")
    if scope is not None and selected.keys() != scope:
        raise ValueError("未找到全部已选耦合走线，已停止改宽")
    report = dict(targetMm=width, nets={})
    for net in nets:
        originals = [w for (name, _, _), (_, w, _) in selected.items() if name == net]
        if not originals:
            raise ValueError(f"{net} 在裁剪框内没有可调宽的导体层 Path，请核对范围。Polygon 铜皮和焊盘不会改宽")
        report["nets"][net] = dict(paths=len(originals), changed=sum(not math.isclose(w, width) for w in originals),
                                   originalMm=sorted({round(w, 9) for w in originals}))
    checked = {}
    for key, (path, old, parts) in selected.items():
        net, layer, ident = key
        if write and not math.isclose(old, width):
            if not path.SetWidth(db.edb_value(width / 1000)):
                raise RuntimeError(f"{net} 的 {layer} 层 Path {ident} 写入线宽失败")
            parts = _clipped_parts(extent, path)
        if not math.isclose(_path_width(path), width):
            raise RuntimeError(f"{net} 的 {layer} 层 Path {ident} 线宽回读不符，预期 {width:g} mm")
        if not parts:
            raise RuntimeError(f"{net} 的 {layer} 层 Path {ident} 改宽后离开裁剪范围，请核对切边")
        checked[key] = [_shape(p) for p in parts]
    return report, checked


def _verify_width(db, report, expected):
    # 裁剪后截断的 Path 通常成为 Polygon，不能只读幸存的 Path 或用图元 ID 判断。
    pieces = {}
    for (net, layer, _), parts in expected.items():
        pieces.setdefault((net, layer), []).extend(parts)
    for net, layer, primitive in _net_copper(db, report["nets"]):
        kind = primitive.GetPrimitiveType().ToString()
        if "choice" not in report and kind == "Path" and not math.isclose(_path_width(primitive), report["targetMm"]):
            raise RuntimeError(f"裁剪后 {net} 的 {layer} 层仍有线宽不符的 Path")
        pending = pieces.get((net, layer))
        if not pending or kind not in ("Path", "Polygon"):
            continue
        actual = _shape(primitive.GetPolygonData())
        for i, part in enumerate(pending):
            if all(math.isclose(a, b, abs_tol=1e-8) for a, b in zip(actual, part)):
                pending.pop(i)
                break
    for (net, layer), missing in pieces.items():
        if missing:
            raise RuntimeError(f"裁剪后 {net} 的 {layer} 层有 {len(missing)} 段调宽走线的面积或范围不符")


def _verify(db, target, box, before):
    after = _index(db, include_preview=False)
    if _anchors(after, target, box) != _anchors(before, target, box):
        raise RuntimeError("裁剪后器件引脚位置或层发生变化")
    if before["layers"] != after["layers"] or before["design"] != after["design"]:
        raise RuntimeError("裁剪后设计或导体层不一致")
    if set(before["nets"]) - set(after["nets"]):
        raise RuntimeError("整板网络表在裁剪后不完整")
    x, y, xx, yy = after["bounds"]
    # Tolerate numerical noise at boolean intersections (1 nm).
    if x < box[0]-1e-6 or y < box[1]-1e-6 or xx > box[2]+1e-6 or yy > box[3]+1e-6:
        raise RuntimeError("回读仍有越界的铜或引脚中心，不能确认矩形裁剪完成")
    counts = {}
    for net, (x, y, xx, yy) in _copper(db.layout.core, set(after["layers"])):
        if x < xx and y < yy:
            counts[net] = counts.get(net, 0) + 1
    p, n = target["p"], target["n"]
    if not counts.get(p) or not counts.get(n):
        raise RuntimeError("裁剪后 P/N 必须同时有实际铜图元，请复核扇出与裁剪范围")
    evidence = (
        f"PyEDB 已重开 {after['design']}，矩形 {box} mm，全网裁剪，"
        f"局部 {len(counts)} 网共 {sum(counts.values())} 个铜图元。"
        f"{target['refdes']} 的 {target['pPin']} ({p}) 和 {target['nPin']} ({n}) "
        f"位置与层一致，P/N 铜图元分别为 {counts[p]}、{counts[n]}。切边、扇出和回流在最终 AEDT 审模时核对。"
    )
    return {"verified": True, "evidence": evidence, "bounds": after["bounds"], "copperCounts": counts}


def cut_board(aedb: Path, output_dir: Path, target: dict) -> dict:
    """Clip an isolated copy of the entire layout and verify the persisted result."""
    aedb = _database(aedb)
    box = _bbox(target)
    requested = trace_width(target.get("traceWidthMm", ""))
    width = float(requested) if requested else None
    if Path(output_dir).resolve().is_relative_to(aedb):
        raise ValueError("禁止在整板 AEDB 内创建裁剪目录")
    local = _output(output_dir) / "cut.aedb"
    shutil.copytree(aedb, local)
    with ExitStack() as files:
        db = files.enter_context(_open(local, readonly=False))
        before = _index(db, include_preview=False)
        _anchors(before, target, box)
        x, y, xx, yy = box
        left, bottom, right, top = before["bounds"]
        if x < left or y < bottom or xx > right or yy > top:
            raise ValueError("裁剪范围超出整板边界")
        points = [[x, y], [xx, y], [xx, yy], [x, yy], [x, y]]
        if width is not None:
            if Path(db.edbpath).resolve() != local:
                raise RuntimeError("线宽调整仅允许在本次裁剪副本上操作")
            nets = (target["p"], target["n"])
            match = target.get("impedance")
            options = dict(scope=_coupled_paths(db, nets, box, match, width), centers={}) if match else {}
            report, expected = _sized_paths(db, nets, points, width, write=True, **options)
            if match:
                report.update({k: match[k] for k in ("choice", "layer", "pitchMm", "frequencyGHz",
                                                      "actualOhm", "targetOhm", "finalOhm", "stackupSha256")})
            if not db.save():
                raise RuntimeError("改线宽的裁剪副本保存失败")
            files.close()
            db = files.enter_context(_open(_database(local), readonly=False))
            if Path(db.edbpath).resolve() != local or db.active_cell.GetName() != before["design"]:
                raise RuntimeError("改线宽后重开的副本或设计不符")
            _, persisted = _sized_paths(db, nets, points, width, write=False, **options)
            if persisted.keys() != expected.keys():
                raise RuntimeError("改线宽后重开时目标走线发生变化")
        # PyEDB 0.80.2 clips every net when both lists are empty with a custom extent.
        extent = db.cutout(
            signal_nets=[], reference_nets=[], extent_type="Polygon", expansion_size=0.0,
            custom_extent=points, custom_extent_units="mm",
            use_pyaedt_cutout=True, number_of_threads=1, keep_voids=True,
        )
        if not extent or not db.save():
            raise RuntimeError("PyEDB 矩形裁剪或保存失败")
    with _open(_database(local), readonly=True) as db:
        verified = _verify(db, target, box, before)
        if width is not None:
            _verify_width(db, report, expected)
            verified["traceWidth"] = report
            changes = "、".join(f"{net} {row['changed']}/{row['paths']} 条" for net, row in report["nets"].items())
            if match:
                verified["evidence"] += (f" {match['layer']} 所选耦合走线中心距 {match['pitchMm']:g} mm，"
                                         f"重开核对中心线未动。{match['frequencyGHz']:g} GHz 截面计算 "
                                         f"{match['actualOhm']:.3f} → {match['finalOhm']:.3f} Ω。")
            verified["evidence"] += (f" 裁剪前框内 P/N 走线目标 {width:g} mm，实际修改 {changes}。"
                                     "重开已核对线宽，裁剪后已复核铜形范围和面积。")
    return {"aedb": str(local), **verified}
