"""只读确认当前 3D Layout 设计的指定扫频有真实 S 参数样本，不判定收敛。"""
from hashlib import sha256
import math
from numbers import Real
from pathlib import Path
import re
import tempfile

import opt_curves
import result_storage


_GHZ = {"hz": 1e-9, "khz": 1e-6, "mhz": 1e-3, "ghz": 1.0, "thz": 1e3}
_NETWORK = re.compile(r"(?:S|St|Sdd|Sdc|Scd|Scc)\(\s*([^(),]+?)\s*,\s*([^(),]+?)\s*\)", re.I)


def _categories(post, query):
    yield None
    fetch = getattr(post, "available_quantities_categories", None)
    if callable(fetch):
        for category in fetch(**query) or ():
            if re.match(r"^(S\b|St\b|Scattering)", category, re.I):
                yield category


def _quantities(post, solution):
    """有些版本默认只返回首个非空类别，必要时再查散射参数类别和差分上下文。"""
    query = dict(report_category="Standard", display_type="Rectangular Plot", solution=solution)
    seen = {False: set(), True: set()}
    for differential in (False, True):
        for category in _categories(post, query):
            quantities = post.available_report_quantities(
                **query, quantities_category=category, differential_pairs=differential)
            for expr in quantities or ():
                match = _NETWORK.fullmatch(expr.strip()) if isinstance(expr, str) else None
                if match and all(p.strip() for p in match.groups()):
                    paired = differential or any(re.fullmatch(r"Diff\d+", p, re.I) for p in match.groups())
                    # 每种上下文最多检查两个不同的量，避免对整张矩阵逐项发 RPC。
                    if len(seen[paired]) < 2 and expr.strip() not in seen[paired]:
                        seen[paired].add(expr.strip())
                        yield expr.strip(), paired
            if len(seen[differential]) >= 2:
                break


def _series(values):
    if values is None or isinstance(values, (str, bytes, dict)):
        raise ValueError("缺少数值序列")
    result = []
    for x in values:
        if isinstance(x, bool) or not isinstance(x, Real) or not math.isfinite(x):
            raise ValueError("样本中存在非数值或非有限值")
        result.append(float(x))
    return result


def _report(post, solution, expr, paired):
    # 1.11.0 只有未传 variations 才会自动带上设计的名义变量和主轴 All。
    data = post.get_solution_data(
        expressions=[expr], setup_sweep_name=solution, report_category="Standard",
        domain="Sweep", primary_sweep_variable="Freq",
        context="Differential Pairs" if paired else None)
    if data is None or data is False:
        raise ValueError(f"报告接口返回 {data}，无法确认该参数组合有解")
    if getattr(data, "number_of_variations", 1) != 1:
        raise ValueError("未取得唯一参数组合的结果")
    raw = getattr(data, "nominal_variation", None)
    if raw is not None:
        axes = list(raw.GetSweepNames())
        if axes != ["Freq"] or list(raw.GetDataExpressions()) != [expr]:
            raise ValueError(f"原生频率轴或表达式不符，实际轴 {axes}")
        units = raw.GetSweepUnits("Freq")
        x = raw.GetSweepValues("Freq", False)
        y = raw.GetRealDataValues(expr, False)
        imag = _series(raw.GetImagDataValues(expr, False))
    else:
        if data.primary_sweep != "Freq":
            raise ValueError(f"报告主轴为 {data.primary_sweep!r}，需要 Freq")
        units = data.units_sweeps.get("Freq")
        x, y = data.get_expression_data(expr, formula="real")
        imag = None
    scale = _GHZ.get(str(units).strip().lower())
    if scale is None:
        raise ValueError(f"Freq 单位缺失或不可识别 {units!r}")
    freq = [v * scale for v in _series(x)]
    if len(freq) < 2 or len(freq) != len(_series(y)) or (imag is not None and len(imag) != len(freq)):
        raise ValueError("S 参数样本不足或频点数量不匹配")
    if freq[0] < 0 or not math.isfinite(freq[-1]) or any(b <= a for a, b in zip(freq, freq[1:])):
        raise ValueError("Freq 必须非负、有限且严格递增")
    return dict(solution=solution, expression=expr, points=len(freq), startGHz=freq[0], stopGHz=freq[-1])


def _check_origin(path, app):
    """原生文件如明确标出工程、设计，必须与已核实的打开对象一致。"""
    with path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            if line.lstrip().startswith("#"):
                break
            match = re.fullmatch(r"\s*!\s*(file|project|design)\s*:\s*(.*?)\s*", line, re.I)
            if match:
                key, value = match[1].lower(), match[2]
                if ((key == "file" and Path(value) != Path(app.project_file))
                        or (key == "project" and value != Path(app.project_file).stem)
                        or (key == "design" and value != app.design_name)):
                    raise ValueError(f"临时 S4P 的 {key} 与原单不符")


def _touchstone(app, name, sweep, solution, errors):
    # export_touchstone 显式指定两段名称，默认取本设计名义变量。返回文件名不等于写出了数据。
    with tempfile.TemporaryDirectory(prefix="via-probe-") as tmp:
        path = Path(tmp).resolve() / "probe.s4p"
        try:
            output = app.export_touchstone(setup=name, sweep=sweep, output_file=str(path), renormalization=False)
        except Exception as exc:
            errors.append(f"导出 S4P 异常 {exc}")
            return None
        if not path.is_file():
            errors.append("未生成临时 S4P")
            return None
        if not output or Path(output) != path or path.resolve() != path:
            raise ValueError("临时 S4P 导出返回值或路径不符")
        stamp = result_storage.stamp(path)
        _check_origin(path, app)
        digest = sha256()
        count, first, last = 0, None, None
        with opt_curves.sweep(path, digest) as (_, matrices):
            for count, (last, _) in enumerate(matrices, 1):
                if count == 1:
                    first = last
        if count < 2 or result_storage.stamp(path) != stamp:
            raise ValueError("临时 S4P 样点不足或核验期间文件变化")
        return dict(solution=solution, expression="S4P", method="export_touchstone",
                    points=count, startGHz=first, stopGHz=last, sha256=digest.hexdigest())


def verify(app, name, sweep):
    """只认已核实设计的指定解。优先核验新导出的完整矩阵，其次检查名义变量下的报告样本。"""
    if any(not isinstance(v, str) or not v.strip() or ":" in v for v in (name, sweep)):
        raise ValueError("请分别指定 Setup 和 Sweep 的实际名称")
    solution = f"{name} : {sweep}"
    errors = []
    try:
        if callable(getattr(app, "export_touchstone", None)):
            result = _touchstone(app, name, sweep, solution, errors)
            if result:
                return result
        post = app.post
        found = False
        for expr, paired in _quantities(post, solution):
            found = True
            try:
                return _report(post, solution, expr, paired)
            except Exception as exc:
                errors.append(f"{expr} ({'差分' if paired else '单端'}) {exc}")
        if not found:
            errors.append("指定扫频没有可读的 S 参数表达式")
    except Exception as exc:
        errors.append(str(exc))
    # 仅供排障。名称存在不足以证明扫频数据可读。
    try:
        names = list(app.odesign.GetModule("SolveSetups").GetAllSolutionNames())
        errors.append(f"原生可见解 {names[:20]}")
    except Exception:
        errors.append("未取得原生解列表")
    detail = "；".join(errors)
    raise ValueError(f"{solution} 原生取数核验失败，保留已有解并核对原单，勿重投。{detail}")
