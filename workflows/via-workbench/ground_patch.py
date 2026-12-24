"""出线参考地补铜。离线核对定位、相邻导体层和每块铜的尺寸与回读。"""
import math

from board_native import is_ground_net
from evidence import evidence, require
from layer_names import candidates, resolve


def enabled(values):
    # 未设置此可选项的旧任务沿用参考面调整开关，不改写冻结快照。
    return values.get("调整参考地补铜", values.get("调整 Anti-pad")) == "是"


def _number(value):
    return type(value) in (int, float) and -math.inf < value < math.inf


def _pair(value, label):
    require(isinstance(value, list) and len(value) == 2 and all(map(_number, value)), f"请核对{label}")
    return value.copy()


def _positive(body, key):
    x = body.get(key)
    require(_number(x) and x > 0, f"请核对补铜 {key}，须为有限正数")
    return x


def rectangle(part):
    """起止点为两端边中点，板级坐标 mm。沿走线方向构造矩形，返回 EDB 米坐标。"""
    x, y = part["startMm"]
    u, v = part["endMm"]
    scale = part["widthMil"] * .0254 / (2 * math.hypot(u - x, v - y))
    dx, dy = (y - v) * scale, (u - x) * scale
    return [[a / 1000, b / 1000] for a, b in
            ((x - dx, y - dy), (u - dx, v - dy), (u + dx, v + dy), (x + dx, y + dy))]


def _readback(body):
    require(body.get("netChanged") is True and body.get("validated") is True,
            "请先核实补铜的实铜净增加、保存重开回读及 Validate")
    return dict(netChanged=True, validated=True, readback=evidence(body, "readback", "补铜回读和校验依据"))


def validate(body, values, task=None, *, preview=False):
    """预演与原生操作共用定位和边界检查。只有正式登记需要保存后的实测值。"""
    require(enabled(values), "冻结配置未启用参考地补铜")
    require(body.get("kind") == "groundPatch" and body.get("cause") == "routeReferenceLoss",
            "仅当出线段高阻已定位到挖空使参考地变远时可补铜")
    window = _pair(body.get("routeWindowPs"), "出线段 Diff1 TDR 时间窗（ps）")
    peak = _positive(body, "routePeakOhm")
    upper = values["目标差分阻抗"] * (1 + values["TDR 允许偏差"])
    require(window[0] < window[1] and peak > values["目标差分阻抗"], "请核实出线窗与正偏差高峰")
    if peak <= upper:
        require(body.get("tdrFocus"), "带内补铜必须先选定出发版已定位的局部高峰")
    net = evidence(body, "groundNet", "实际参考地网络")
    route = evidence(body, "routeLayer", "出线层")
    layers = body.get("signalLayers")
    require(isinstance(layers, list) and len(layers) >= 2
            and all(isinstance(s, str) and s.strip() and s == s.strip() for s in layers)
            and len(set(s.casefold() for s in layers)) == len(layers) and route in layers,
            "请按当前出发版的实际顺序提供全部导体层及出线层原名")
    task = task or {}
    if task.get("route"):
        require(resolve(task["route"], layers, label="任务出线层") == route, "补铜与本任务出线层不符")
    require(is_ground_net(net) and net.casefold() not in {(task.get(k) or "").casefold() for k in ("p", "n")},
            "只能连接已核实的参考地网，不允许使用信号或电源网")
    parts = body.get("perLayer")
    require(isinstance(parts, list) and 1 <= len(parts) <= 2, "请在 perLayer 分别提供上侧或下侧的补铜数据")
    forbidden = {"beforeMil", "afterMil", "limitMil", "bridge", "padDiameterMil"}
    require(not (forbidden | {"layer", "startMm", "endMm", "widthMil", "gapMil", "addedAreaMil2",
                              "maxLengthMil", "maxWidthMil", "groundConnected"}).intersection(body),
            "补铜尺寸与净距按层登记，不混用开窗或 NFP 参数")
    result = dict(kind="groundPatch", cause="routeReferenceLoss", routeLayer=route, groundNet=net,
                  signalLayers=layers.copy(), routeWindowPs=window, routePeakOhm=peak, perLayer=[],
                  referenceEvidence=evidence(body, "referenceEvidence", "观察端、走线投影和参考地退让依据"))
    if body.get("tdrFocus"):
        result["tdrFocus"] = body["tdrFocus"]
    for part in parts:
        require(isinstance(part, dict) and not forbidden.intersection(part) and "perLayer" not in part
                and part.get("kind", "groundPatch") == "groundPatch" and part.get("groundNet", net) == net,
                "同轮只允许同一参考地网的局部补铜")
        layer = evidence(part, "layer", "补铜层")
        require(layer in layers and abs(layers.index(layer) - layers.index(route)) == 1
                and not candidates(route, [layer]) and not candidates(layer, [route]),
                "补铜只能在出线层上、下紧邻的导体层")
        require(all(not candidates(layer, [p["layer"]]) and not candidates(p["layer"], [layer])
                    for p in result["perLayer"]), "不可重复登记同一物理层")
        start = _pair(part.get("startMm"), "补铜起点（mm）")
        end = _pair(part.get("endMm"), "补铜终点（mm）")
        length = math.dist(start, end) / .0254
        width = _positive(part, "widthMil")
        max_length = _positive(part, "maxLengthMil")
        max_width = _positive(part, "maxWidthMil")
        require(0 < length <= max_length + 1e-9 and width <= max_width and 0 < length * width < math.inf,
                "补铜长宽须在该层局部可补区域的实测上限内")
        row = dict(layer=layer, startMm=start, endMm=end, lengthMil=length, widthMil=width,
                   maxLengthMil=max_length, maxWidthMil=max_width)
        if not preview:
            gap = _positive(part, "gapMil")
            area = _positive(part, "addedAreaMil2")
            require(gap >= values["最小铜间距"], f"{layer} 补铜后同层异网净距不足")
            require(part.get("groundConnected") is True and area < length * width,
                    f"{layer} 须有实铜净增加且与原参考地有实际搭接，禁止浮铜")
            row.update(_readback(part), gapMil=gap, addedAreaMil2=area, groundConnected=True)
        result["perLayer"].append(row)
    if not preview:
        result.update(_readback(body))
    return result
