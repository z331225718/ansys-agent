"""PCB SerDes 的 HFSS 3D Layout 设置。复用调用方会话，不保存、不求解。

serdes112g 直接复用 AEDT 2026.1 录制的四组原生参数，固定 Setup1 / Sweep1。
custom 约定 1 个频点为单频，2 个为宽带上下限，更多为多频。
现有工程用 existing 只读。AEDT 重开后部分版本只提供扫频和网格，
因此另在调用方的 PyEDB 只读阶段用 verify_edb 核对实际频点与收敛条件。
"""
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
import re


SERDES_112G = dict(mode="serdes112g", setupName="Setup1", sweepName="Sweep1",
                   startGHz="0", stopGHz="67", stepMHz="50", adaptiveGHz="5,67")
_ADAPT = {"kSingle": "SingleFrequencyDataList", "kBroadband": "BroadbandFrequencyDataList",
          "kMultiFrequencies": "MultiFrequencyDataList"}
_SWEEP = dict(AdvDCExtrapolation=False, AutoSMatOnlySolve=True, EnforcePassivity=True,
              MaxSolutions=2500, PassivityTolerance=0.0001, SAbsError=0.001,
              UseQ3DForDC=False, ZoPercentError=1)


def _config(task):
    data = task["modelInputs"].get("setup", {})
    preset = not data or data.get("mode") == "serdes112g"
    if preset:
        for key, value in data.items():
            if str(value).strip() and str(value).strip() != SERDES_112G.get(key):
                raise ValueError(f"112G 预设不能修改 {key}，请切换到自定义设置")
        data = SERDES_112G
    name, sweep = (str(data.get(k) or "").strip() for k in ("setupName", "sweepName"))
    if not name or not sweep or data.get("mode") not in ("existing", "custom", "serdes112g"):
        raise ValueError("请指定 Setup、Sweep 名称及 serdes112g、existing 或 custom 模式")
    if data["mode"] == "existing":
        return name, sweep, None
    try:
        start, stop, step = (Decimal(str(data[k])) for k in ("startGHz", "stopGHz", "stepMHz"))
        freq = [Decimal(x) for x in str(data["adaptiveGHz"]).split(",")]
    except (KeyError, InvalidOperation) as exc:
        raise ValueError("请填写扫频起止 GHz、步长 MHz 及逗号分隔的自适应 GHz") from exc
    if not all(math.isfinite(n) for n in [start, stop, step, *freq]) or not (0 <= start < stop and step > 0):
        raise ValueError("扫频要求 0 ≤ 起点 < 截止，步长为正，所有频率须为有限值")
    if min(freq) <= 0 or sorted(set(freq)) != freq:
        raise ValueError("自适应频率须为严格递增的正数")
    intervals = (stop - start) * 1000 / step
    if intervals != int(intervals):
        raise ValueError("扫频范围不能被步长整除，请修改截止频率或步长")
    mode = ("kSingle", "kBroadband", "kMultiFrequencies")[min(len(freq), 3) - 1]
    return name, sweep, dict(start=float(start), stop=float(stop), count=int(intervals) + 1,
                             step=float(step), mode=mode, preset=preset, freq=[float(v) for v in freq])


def _props(spec):
    rows = [dict(AdaptiveFrequency=f"{int(v) if v.is_integer() else v}GHz", MaxDelta="0.02", MaxPasses=20)
            for v in spec["freq"]]
    mode = spec["mode"]
    adaptive = dict(AdaptType=mode, DoAdaptive=True, MaxRefinePerPass=30,
                    MinConvergedPasses=1, MinPasses=1, SaveFields=False)
    adaptive[_ADAPT[mode]] = dict(AdaptiveFrequencyData=rows[0] if len(rows) == 1 else rows)
    return dict(AutoSetup=False, DefeatureRatio=1e-6, PercentRefinementPerPass=30,
                RemoveFloatingGeometry=False, SmallVoidArea="0um2", Style25DVia="Mesh",
                UseDefeature=True, ViaMaterial="copper", ViaMeshPlating=False, ViaNumSides=12,
                AdaptiveSettings=adaptive,
                CurveApproximation=dict(ArcAngle="10deg", MaxPoints=12, StartAzimuth="0deg", UseError=False),
                AdvancedSettings=dict(CausalMaterials=True, EnableDesignIntersectionCheck=True,
                                      GapPortCalibration=True, MeshingMethod="Auto",
                                      UseAlternativeMeshMethodsAsFallBack=True))


def _options(label, **values):
    return ["NAME:" + label, *(v for k, value in values.items() for v in (k + ":=", value))]


def _apply_serdes(app):
    """仅向当前绑定的空白设计写入录制参数。保留 Add 里有序的重复键。"""
    args = json.loads(Path(__file__).with_name("serdes_112g.json").read_text(encoding="utf-8"))
    design = app.odesign
    module = design.GetModule("SolveSetups")
    before = module.GetSetups()
    if before is None or before is False:
        raise RuntimeError("AEDT 未返回已有 Setup 列表，未写入 112G 预设")
    if before:
        raise ValueError("设计中已有 Setup，112G 预设不会改写原设置。请改用已有设置或提供空白副本")
    if design.DesignOptions(*args["DesignOptions"]) is False:
        raise RuntimeError("AEDT DesignOptions 写入失败")
    if design.EditHfssExtents(*args["EditHfssExtents"]) is False:
        raise RuntimeError("AEDT EditHfssExtents 写入失败")
    if module.Add(*args["Add"]) is False or list(module.GetSetups() or []) != ["Setup1"]:
        raise RuntimeError("AEDT 未按 112G 预设建立 Setup1")
    if module.AddSweep(*args["AddSweep"]) is False or list(module.GetSweeps("Setup1") or []) != ["Sweep1"]:
        raise RuntimeError("AEDT 未按 112G 预设建立 Sweep1")
    # PyAEDT 的 Setup3DLayout.props 和 sweeps 取自已保存的工程，重开后再执行 verify。
    return dict(setup="已建立 112G SerDes 的 Setup1 / Sweep1，待重开回读")


def apply(app, task):
    """112G 预设只写空白设计。自定义模式已有同名配置时只核对。"""
    name, sweep_name, spec = _config(task)
    if spec and spec["preset"]:
        return _apply_serdes(app)
    names = app.setup_names
    if not spec or name in names:
        return verify(app, task)
    if any(n.casefold() == name.casefold() for n in names):
        raise ValueError("已有仅大小写不同的 Setup，请核对名称")
    extents = _options("HfssExportInfo", Version=2, ExtentType="BboxExtent", DielExtentType="BboxExtent",
                       UseRadBound=True, OpenRegionType="Radiation", HonorUserDiel=True, Include3D=False,
                       TruncAtGnd=False, SyncZExt=True, DielExt=["Ext:=", "0.005", "Dim:=", False],
                       **{k: ["Ext:=", "3mm", "Dim:=", True] for k in ("AirHorExt", "AirPosZExt", "AirNegZExt")})
    options = _options("options", MeshingMethod="PhiPlus", CausalMaterials=True, ExportAfterSolve=False,
                       EnableDesignIntersectionCheck=True, UseAdvancedDCExtrap=False,
                       BroadbandFreqOption="AutoMaxFreq", UseAlternativeMeshMethodsAsFallBack=True)
    if not names and (app.odesign.EditHfssExtents(extents) is False or app.odesign.DesignOptions(options, 0) is False):
        raise RuntimeError("AEDT 写入空气盒或网格设置失败")
    setup = app.create_setup(name=name, props=_props(spec))
    if not setup or setup.name != name:
        raise RuntimeError(f"AEDT 未按指定名称建立 Setup {name}")
    sweep = app.create_linear_count_sweep(
        name, "GHz", spec["start"], spec["stop"], spec["count"], name=sweep_name,
        sweep_type="Interpolating", use_q3d_for_dc=False,
        interpolation_max_solutions=_SWEEP["MaxSolutions"], save_fields=False,
    )
    if not sweep or sweep.name != sweep_name:
        raise RuntimeError(f"AEDT 未按指定名称建立 Sweep {sweep_name}")
    sweep.props.update(_SWEEP)
    if not sweep.update():
        raise RuntimeError(f"AEDT 更新 Sweep {sweep_name} 失败")
    return verify(app, task)


def _ghz(value):
    # PyEDB 的 .NET Frequencies 可返回带单位字符串，也可返回以 Hz 表示的数字。
    match = re.fullmatch(r"([0-9.eE+-]+)\s*([kmg]?hz)?", str(value).strip().lower())
    if not match:
        raise ValueError(f"无法读取频率 {value!r}")
    return float(match[1]) * {"ghz": 1, "mhz": 1e-3, "khz": 1e-6, "hz": 1e-9}[match[2] or "hz"]


def _check_adaptive(spec, mode, rows):
    freq = [_ghz(f) for f, delta, passes in rows]
    if (mode != spec["mode"] or len(freq) != len(spec["freq"])
            or any(not math.isclose(a, b) for a, b in zip(freq, spec["freq"]))
            or any(float(delta) != 0.02 or int(passes) != 20 for _, delta, passes in rows)):
        raise RuntimeError(f"自适应回读不符，实际为 {mode} {rows}，预期 {spec['mode']} {spec['freq']} GHz、ΔS 0.02、20 次")
    return freq


def _matches_sweep(data, spec):
    parts = data.split()
    if len(parts) != 4:
        return False
    kind, start, stop, interval = parts
    try:
        if not (math.isclose(_ghz(start), spec["start"]) and math.isclose(_ghz(stop), spec["stop"])):
            return False
        if kind == "LINC":
            return int(interval) == spec["count"]
        return kind == "LIN" and math.isclose(_ghz(interval) * 1000, spec["step"])
    except ValueError:
        return False


def _verify_serdes(design, props, sw):
    """验证重开后的设计级网格、介质与空气盒，以及录制的关键求解选项。"""
    bounds = design.get("Layout", {}).get("HfssExportInfo", {})
    checks = (
        (design.get("AdvancedSettings", {}), dict(MeshingMethod="PhiPlus", CausalMaterials=True,
                                                  ExportAfterSolve=False)),
        (bounds, dict(ExtentType="BboxExtent", DielExtentType="BboxExtent", UseRadBound=True,
                      OpenRegionType="Radiation", SyncZExt=True)),
        (props.get("AdvancedSettings", {}), dict(GapPortCalibration=True, SolverType="Direct Solver")),
        (sw, dict(GenerateSurfaceCurrent=False, UseComputeDC=False, InterpUseSMatrix=True)),
    )
    for group, fields in checks:
        for key, expected in fields.items():
            if group.get(key) != expected:
                raise RuntimeError(f"112G 预设 {key} 回读为 {group.get(key)!r}，预期 {expected!r}")
    # PyAEDT 读取 .aedt 后将尺寸表示为 ["Ext='0.1mm'", "Dim=true"]。
    for key, mm in (("DielExt", 0.1), ("AirHorExt", 3), ("AirPosZExt", 3), ("AirNegZExt", 3)):
        value = bounds.get(key, [])
        if not isinstance(value, (list, tuple)) or len(value) != 2 or value[1] != "Dim=true":
            raise RuntimeError(f"112G 预设 {key} 不是绝对尺寸，实际为 {value!r}")
        match = re.fullmatch(r"Ext='([0-9.eE+-]+)(mm|um|m)'", value[0])
        if not match or not math.isclose(float(match[1]) * {"mm": 1, "um": 0.001, "m": 1000}[match[2]], mm):
            raise RuntimeError(f"112G 预设 {key} 回读为 {value!r}，预期 {mm} mm")


def verify(app, task):
    """读取当前会话中的原生 Setup 和 Sweep 对象，支持保存后重开。"""
    name, sweep_name, spec = _config(task)
    setup = next((s for s in app.setups if s.name == name), None)
    if setup is None or name not in app.setup_names:
        raise RuntimeError(f"未找到 Setup {name}")
    sweep = next((s for s in setup.sweeps if s.name == sweep_name), None)
    if sweep is None:
        raise RuntimeError(f"{name} 下未找到 Sweep {sweep_name}")
    props, sw = setup.props, sweep.props
    if props.get("SolveSetupType", "HFSS") != "HFSS":
        raise RuntimeError(f"{name} 并非 HFSS 求解设置")
    data = str(sw.get("Sweeps", {}).get("Data") or "").strip()
    if not data or any(str(p.get("Properties", {}).get("Enable", True)).lower() == "false" for p in (props, sw)):
        raise RuntimeError(f"{name} / {sweep_name} 已禁用或未读到扫频数据")
    summary = f"已回读 {setup.name} / {sweep.name}，{sw.get('FreqSweepType', '扫频')} {data}"
    result = dict(setup=summary)
    if spec:
        if not _matches_sweep(data, spec):
            raise RuntimeError(f"扫频范围或点数与配置不符，实际为 {data}")
        for key, value in dict(_SWEEP, FreqSweepType="kInterpolating").items():
            if sw.get(key) != value:
                raise RuntimeError(f"{sweep_name} 的 {key} 回读为 {sw.get(key)!r}，预期 {value!r}")
        if spec["preset"]:
            _verify_serdes(app.design_properties, props, sw)
            result["setup"] += "，112G SerDes 预设，PhiPlus，介质 0.1 mm，空气盒 3 mm"
        curve = props.get("CurveApproximation", {})
        if props.get("ViaNumSides") != 12 or curve.get("ArcAngle") != "10deg" or curve.get("MaxPoints") != 12:
            raise RuntimeError(f"{name} 的过孔边数或圆弧网格回读不符")
        ad = props.get("AdaptiveSettings")
        if props.get("DoAdaptive") is False or (ad and ad.get("DoAdaptive") is False):
            raise RuntimeError(f"{name} 的自适应求解已关闭")
        if ad:
            mode = ad.get("AdaptType")
            rows = ad.get(_ADAPT.get(mode), {}).get("AdaptiveFrequencyData", [])
            if isinstance(rows, dict):
                rows = [rows]
            result["adaptiveGHz"] = _check_adaptive(spec, mode, [
                (r["AdaptiveFrequency"], r["MaxDelta"], r["MaxPasses"]) for r in rows])
    return result


def _stored_broadband(db, name):
    """核实 .NET 2026.1 反序列化时额外返回的两条默认记录确实没有写入磁盘。

    GetSimSetupInfo、ToString 和 ToXML 都会带上这两条记录。只读比对同名
    SimSetup 的持久化文本。若格式未知或记录不唯一，停止并保留原工程。
    """
    raw = (Path(db.edbpath) / "edb.def").read_bytes()
    prefix = rb"SimSetup\(id=\d+,\s*n='" + re.escape(name.encode("utf-8")) + rb"',\s*t=0,\s*v='"
    records = re.findall(prefix + rb"(\$begin \\'SimSetupInfo\\'.*?\$end \\'SimSetupInfo\\')", raw, re.S)
    if len(records) != 1:
        raise RuntimeError(f"无法唯一核对 edb.def 中 {name} 的宽带设置")
    record = records[0].replace(b"\\", b"")
    blocks = re.findall(rb"\$begin 'BroadbandFrequencyDataList'(.*?)\$end 'BroadbandFrequencyDataList'", record, re.S)
    if len(blocks) != 1 or record.count(b"AdaptType='kBroadband'") != 1:
        raise RuntimeError(f"edb.def 中 {name} 的宽带模式或频点列表不明确")
    rows = re.findall(rb"AdaptiveFrequency='([^']+)'\s+MaxDelta='([^']+)'\s+MaxPasses=(\d+)", blocks[0])
    if len(rows) != 2 or blocks[0].count(b"$begin 'AdaptiveFrequencyData'") != 2:
        raise RuntimeError(f"edb.def 中 {name} 的实际宽带频点数量或格式不符")
    return [(f.decode("ascii"), float(d), int(p)) for f, d, p in rows]


def verify_edb(db, task):
    """在已有 PyEDB .NET 会话核对保存的频率表和当前模式的 AdaptiveFrequencyDataList。"""
    name, sweep_name, spec = _config(task)
    setup = db.setups.get(name)
    sweep = setup.sweeps.get(sweep_name) if setup is not None else None
    if sweep is None:
        raise RuntimeError(f"EDB 未找到 {name} / {sweep_name}")
    values = [_ghz(v) for v in sweep._edb_object.Frequencies]
    if not values:
        raise RuntimeError("EDB 未读到实际扫频点")
    result = dict(setup=f"已回读 {name} / {sweep_name}，{values[0]:g}–{values[-1]:g} GHz，共 {len(values)} 点",
                  startGHz=values[0], stopGHz=values[-1], count=len(values))
    if spec:
        if len(values) != spec["count"] or any(
                not math.isclose(f, spec["start"] + i * spec["step"] / 1000, abs_tol=1e-12)
                for i, f in enumerate(values)):
            raise RuntimeError(f"EDB 实际扫频点与指定范围或步长不符，{result['setup']}")
        ad = setup.adaptive_settings
        if not ad.do_adaptive:
            raise RuntimeError(f"EDB 中 {name} 的自适应求解已关闭")
        rows = [(str(r.adaptive_frequency), float(r.max_delta), int(r.max_passes))
                for r in ad.adaptive_frequency_data_list]
        if str(ad.adapt_type) == "kBroadband" and len(rows) == 4 and rows[:2] == [("10e9", 0.02, 10)] * 2:
            stored = _stored_broadband(db, name)
            if stored != rows[2:]:
                raise RuntimeError(f"edb.def 中 {name} 的实际宽带频点与 .NET 回读不一致")
            result["adaptiveReadback"] = "已核对 edb.def，仅 .NET 读取时附加两条 10e9 默认记录"
            rows = stored
        result["adaptiveGHz"] = _check_adaptive(spec, str(ad.adapt_type), rows)
        result["setup"] += f"，{ad.adapt_type} 自适应 {result['adaptiveGHz']} GHz，ΔS 0.02，最多 20 次"
    return result
