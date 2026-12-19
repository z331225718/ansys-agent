"""只读确认当前 3D Layout 设计的指定扫频有真实 S 参数样本，不判定收敛。"""
import math
from numbers import Real
import re


_GHZ = {"hz": 1e-9, "khz": 1e-6, "mhz": 1e-3, "ghz": 1.0, "thz": 1e3}
_NETWORK = re.compile(r"(?:S|St|Sdd|Sdc|Scd|Scc)\(\s*([^(),]+?)\s*,\s*([^(),]+?)\s*\)", re.I)


def _categories(post, query):
    yield None
    fetch = getattr(post, "available_quantities_categories", None)
    if callable(fetch):
        for category in fetch(**query) or ():
            if re.match(r"^(S\b|St\b|Scattering)", category, re.I):
                yield category


def _quantity(post, solution):
    """有些版本默认只返回首个非空类别，必要时再查散射参数类别和差分上下文。"""
    query = dict(report_category="Standard", display_type="Rectangular Plot", solution=solution)
    for differential in (False, True):
        for category in _categories(post, query):
            quantities = post.available_report_quantities(
                **query, quantities_category=category, differential_pairs=differential)
            for expr in quantities or ():
                match = _NETWORK.fullmatch(expr.strip()) if isinstance(expr, str) else None
                if match and all(p.strip() for p in match.groups()):
                    paired = differential or any(re.fullmatch(r"Diff\d+", p, re.I) for p in match.groups())
                    return expr.strip(), paired
    raise ValueError("指定扫频没有可读的 S 参数表达式")


def _series(values):
    if values is None or isinstance(values, (str, bytes, dict)):
        raise ValueError("缺少数值序列")
    result = []
    for x in values:
        if isinstance(x, bool) or not isinstance(x, Real) or not math.isfinite(x):
            raise ValueError("样本中存在非数值或非有限值")
        result.append(float(x))
    return result


def verify(app, name, sweep):
    """调用方先核实设计、Setup 和 Sweep。绝不退回默认解、其它设计或自适应结果。"""
    if any(not isinstance(v, str) or not v.strip() or ":" in v for v in (name, sweep)):
        raise ValueError("请分别指定 Setup 和 Sweep 的实际名称")
    solution = f"{name} : {sweep}"
    try:
        # PyAEDT 部分版本的 3D Layout 扫频对象把 Setup 当作应用，访问其 post 会失败。
        post = app.post
        expr, paired = _quantity(post, solution)
        data = post.get_solution_data(
            expressions=[expr], setup_sweep_name=solution, report_category="Standard",
            domain="Sweep", primary_sweep_variable="Freq", variations={"Freq": ["All"]},
            context="Differential Pairs" if paired else None)
        if data is None or data is False or data.primary_sweep != "Freq":
            raise ValueError("未返回可核对的 Freq 频率轴")
        if getattr(data, "number_of_variations", 1) != 1:
            raise ValueError("未取得唯一参数组合的结果")
        scale = _GHZ.get(str(data.units_sweeps.get("Freq", "")).strip().lower())
        if scale is None:
            raise ValueError("Freq 单位缺失或不可识别")
        x, y = data.get_expression_data(expr, formula="real")
        freq = [v * scale for v in _series(x)]
        values = _series(y)
        if len(freq) < 2 or len(freq) != len(values):
            raise ValueError("S 参数样本不足或频点数量不匹配")
        if freq[0] < 0 or not math.isfinite(freq[-1]) or any(b <= a for a, b in zip(freq, freq[1:])):
            raise ValueError("Freq 必须非负、有限且严格递增")
        return dict(solution=solution, expression=expr, points=len(freq), startGHz=freq[0], stopGHz=freq[-1])
    except Exception as exc:
        raise ValueError(f"{solution} 原生取数核验失败，保留已有解并核对原单，勿重投。{exc}") from exc
