"""从只读索引选择差分网络及一个器件端。所有坐标均为毫米。"""
from __future__ import annotations

from math import isfinite
import re

from evidence import evidence, require, text


def search(index, body):
    query = text(body, "q", "网名", optional=True).casefold()
    matches = [name for name in index["nets"] if query in name.casefold()]
    # 完整匹配优先，保证从建议回查时不会被前 80 项截断。
    matches.sort(key=lambda name: (name.casefold() != query, not name.casefold().startswith(query),
                                   name.casefold(), name))
    return dict(nets=matches[:80], total=len(matches))


# 仅识别末尾或明确的差分标记，避免将信号主名称中的 P/N 当作极性。
_MARK = re.compile(r"(?:^(?![PN]\d)|[_./\d-]|TX|RX|CLK|DATA|DQS|D)([PN])(?=$|[0-9\[<_./-])|([+-])$", re.I)


def polarity(name):
    matches = list(_MARK.finditer(name))
    if not matches:
        return None, None
    mark = matches[-1]
    token = (mark[1] or mark[2]).upper()
    offset = mark.start(1 if mark[1] else 2)
    return ("P" if token in ("P", "+") else "N"), (name[:offset] + "*" + name[offset + 1:]).casefold()


def pair(index, body):
    p = text(body, "p", "P 网络")
    n = text(body, "n", "N 网络")
    nets = index["nets"]
    require(p != n and p in nets and n in nets, "请从当前源板选取两条不同的真实网络")
    p_role, p_key = polarity(p)
    n_role, n_key = polarity(n)
    require(p_role != "N" and n_role != "P", "所选网络的 P/N 极性与网名冲突，请重新核对")
    if p_key and n_key:
        require(p_key == n_key, "网名指向不同差分对，请核对通道和极性")
    warnings = [] if p_key and n_key else ["网名无法确认配对，请核对差分通道和 P/N 极性。"]
    p_pins, n_pins = nets[p], nets[n]
    common = {pin["refdes"] for pin in p_pins} & {pin["refdes"] for pin in n_pins}
    require(common, "P/N 没有共同器件端，请核对网名和串联器件")
    vias = {net: index.get("vias", {}).get(net, []) for net in (p, n)}
    return dict(pPins=p_pins, nPins=n_pins, bounds=index["bounds"], warnings=warnings,
                paths={net: index.get("paths", {}).get(net, []) for net in (p, n)},
                vias={net: points[:256] for net, points in vias.items()},
                previewTruncated=[net for net, points in vias.items()
                                  if len(points) > 256 or net in index.get("previewTruncated", [])])


def anchor(pins, refdes, number):
    selected = [pin for pin in pins if pin["refdes"] == refdes and pin["pin"] == number]
    require(len(selected) == 1, "请明确选择同一器件上与 P/N 对应的唯一引脚")
    return selected[0]


def checked_box(bbox, bounds):
    require(isinstance(bbox, list) and len(bbox) == 4
            and all(type(v) is int or (type(v) is float and isfinite(v)) for v in bbox),
            "裁剪框需要四个有限的毫米坐标")
    xmin, ymin, xmax, ymax = bbox
    left, bottom, right, top = bounds
    require(left <= xmin < xmax <= right and bottom <= ymin < ymax <= top,
            "裁剪框越界或边界顺序不正确，请按源板毫米范围调整")
    return bbox


def trace_width(value):
    """毫米制正十进制数。空字符串保留原线宽，包括旧版未提供此字段的任务。"""
    require(isinstance(value, str) and len(value) <= 32, "请填写毫米线宽，或留空保留原宽")
    width = value.strip()
    if not width:
        return ""
    require(re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", width) and float(width) > 0,
            "目标线宽须为大于零的毫米数值，或留空保留原宽")
    whole, _, fraction = width.partition(".")
    return ((whole.lstrip("0") or "0") + "." + fraction.rstrip("0")).rstrip(".")


def check_section(row, groups, width):
    """EDB 以完整 Path 设宽。扇出与直段共用 Path 时额外核对其他平行段的净距。"""
    require(0 < width < row["pitchMm"], "综合线宽须小于中心距")
    if not row.get("sharedPaths"):
        return
    require(row.get("reachesEdge") and not row.get("branched"),
            "同一 Path 有多组耦合或分叉，请选唯一到达切边的主线、调整裁剪框或手动设定")
    p, n = set(row["pPathIds"]), set(row["nPathIds"])
    for other in groups:
        if other["layer"] != row["layer"]:
            continue
        apply_p = not p.isdisjoint(other["pPathIds"])
        apply_n = not n.isdisjoint(other["nPathIds"])
        if apply_p or apply_n:
            w1 = width if apply_p else other["pWidthMm"]
            w2 = width if apply_n else other["nWidthMm"]
            require(not other.get("branched") and other["pitchMm"] > (w1 + w2) / 2,
                    "共用 Path 存在分叉或改宽后其他耦合段净距不足，请人工核对")


def cut_target(task):
    """旧作业没有线宽字段。新作业只接受服务端已保存并确认的宽度。"""
    target = {k: task[k] for k in ("p", "n", "refdes", "pPin", "nPin", "interface", "bbox")}
    width = trace_width(task.get("traceWidthMm", ""))
    if width:
        target["traceWidthMm"] = width
    if task.get("impedance"):
        match = task["impedance"]
        require(width and float(width) == round(match["finalWidthMm"], 12)
                and match["stackupSha256"] == (task.get("stackupFile") or {}).get("sha256"),
                "已确认的线宽或叠层已变化，请重新测算")
        target["impedance"] = match
    return target


def selection(index, body):
    data = pair(index, body)
    ref = text(body, "refdes", "器件位号")
    p_num = text(body, "pPin", "P 引脚")
    n_num = text(body, "nPin", "N 引脚")
    require(p_num != n_num, "P/N 不能是同一个器件引脚")
    p = anchor(data["pPins"], ref, p_num)
    n = anchor(data["nPins"], ref, n_num)
    require(p.get("layer") in index["layers"] and p["layer"] == n.get("layer"),
            "所选引脚位于不同器件层，请核对 Bump 和 BGA 界面")
    interface = evidence(body, "interface", "器件界面")
    require(not re.search(r"[,，、;；/|+&]|bump.*bga|bga.*bump", interface, re.I),
            "请明确选择一个器件界面")
    bbox = checked_box(body.get("bbox"), data["bounds"])
    xmin, ymin, xmax, ymax = bbox

    def inside(pin):
        return xmin <= pin["x"] <= xmax and ymin <= pin["y"] <= ymax

    require(all(xmin < pin["x"] < xmax and ymin < pin["y"] < ymax for pin in (p, n)),
            "裁剪框必须完整包含所选 P/N 引脚中心，请给切边留出余量")
    p_refs = {x["refdes"] for x in data["pPins"] if x is not p and inside(x)}
    n_refs = {x["refdes"] for x in data["nPins"] if x is not n and inside(x)}
    require(not p_refs.intersection(n_refs), "裁剪框还包含另一对器件端引脚，请缩小范围并另建目标")
    other = [dict(pin, net=body[key].strip())
             for key, selected in (("p", p), ("n", n))
             for pin in data[key + "Pins"] if pin is not selected]
    return dict(pPin=p_num, nPin=n_num, bbox=bbox, anchorPins=[p, n], otherPins=other,
                traceWidthMm=trace_width(body.get("traceWidthMm", "")))


def check_binding(task, board):
    require(task.get("boardId") == board["id"] and board.get("status") == "ready"
            and board.get("sha256") and task.get("sourceSha256") == board["sha256"],
            "请核实当前目标所属的源板及版次")


def just_cut(task):
    cut = task.get("cut") or {}
    return len(task["steps"]) == 1 and cut.get("autoVerified") and task["model"] == cut.get("aedb")


def check_edit(task, board, index, body):
    check_binding(task, board)
    editing = body["action"] == "boardBox"
    recrop = editing and just_cut(task)
    require(task["mode"] == "active" and task["phase"] == 0 and (not task["steps"] or recrop),
            "请在当前目标的局部裁剪步骤操作，暂停或接手期间请先恢复工作")
    status = (task.get("cut") or {}).get("status")
    require(status in (None, "failed") or (status == "ready" and editing),
            "当前裁剪正在执行或已回读，请先核对结果")
    bbox = body.get("bbox") if editing else task["bbox"]
    width = trace_width(body.get("traceWidthMm", task.get("traceWidthMm", "")))
    changed = width != task.get("traceWidthMm", "") or (editing and body.get("_matchChanged"))
    require(editing or not changed, "请先保存目标线宽并重新确认裁剪")
    require(status != "ready" or bbox != task["bbox"] or changed, "裁剪框和线宽没有变化，已保留原回读结果")
    selected = selection(index, dict(task, bbox=bbox))
    require(selected["anchorPins"] == task["anchorPins"], "源板引脚已变化，请核对版次并重新选择")
    return bbox


def reset_cut(task):
    if task.get("cut"):
        task["cutHistory"].append(task["cut"])
        task["cut"] = None


def check_width(target, result):
    """有目标宽度时，原生作业须分别回读 P/N，不能沿用未调宽的旧裁剪。"""
    width = target.get("traceWidthMm", "")
    report = result.get("traceWidth")
    if not width:
        require(report is None, "原宽裁剪收到意外的改宽回读")
        return
    require(isinstance(report, dict) and type(report.get("targetMm")) in (int, float)
            and report["targetMm"] == float(width), "目标线宽与原生回读不匹配")
    rows = report.get("nets")
    match = target.get("impedance")
    if match:
        require(report.get("layer") == match["layer"] and report.get("pitchMm") == match["pitchMm"]
                and report.get("choice") == match["choice"], "裁剪回读与综合层、线段或中心距不符")
    require(isinstance(rows, dict) and set(rows) == {target["p"], target["n"]}, "缺少 P/N 两网的线宽回读")
    for net, row in rows.items():
        if match:
            ids = match["pPathIds" if net == target["p"] else "nPathIds"]
            require(isinstance(row, dict) and row.get("paths") == len(ids)
                    and row.get("originalMm") == [match["widthMm"]], "改宽图元数或原宽与综合依据不符")
        require(isinstance(row, dict) and type(row.get("paths")) is int and row["paths"] > 0
                and type(row.get("changed")) is int and 0 <= row["changed"] <= row["paths"]
                and isinstance(row.get("originalMm"), list) and row["originalMm"]
                and all(type(v) in (int, float) and isfinite(v) and v > 0 for v in row["originalMm"]),
                f"{net} 的走线宽度回读不完整")


def check_readback(task, board, request):
    """裁剪回读必须对应当前板次、同一次导入和选定的两只引脚。"""
    check_binding(task, board)
    cut = task["cut"]
    require(cut.get("verified") is True and isinstance(cut.get("evidence"), str)
            and cut["evidence"].strip() and cut.get("aedbSha256")
            and cut.get("boardId") == task["boardId"] and cut.get("bbox") == task["bbox"],
            "缺少当前裁剪区域的回读证据")
    target = cut_target(task)
    require(cut.get("traceWidthMm", "") == target.get("traceWidthMm", ""), "裁剪与当前目标线宽不符")
    check_width(target, cut)
    require(request.get("kind") == "cut" and request.get("target") == target
            and request.get("id") == board["id"] and request.get("sha256") == board["sha256"]
            and request.get("importId") == board["jobId"] and request.get("aedb") == board["aedb"]
            and request.get("aedbSha256") == board["aedbSha256"]
            and board.get("projectPath") == task.get("projectPath"),
            "裁剪作业与当前目标、引脚或源板版本不匹配")
