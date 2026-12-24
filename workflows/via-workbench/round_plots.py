"""逐轮保留两幅图的轻量点列。只读原始证据，评分落盘后方可回收作业副本。"""
import base64
from contextlib import nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from evidence import require
from project_paths import task_directory
import opt_curves
import round_curves


def _digest(path):
    h = sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _checked(path, extension):
    require(path.suffix.lower() == extension and path.is_absolute() and path.resolve() == path
            and path.is_file() and path.stat().st_nlink == 1, "请提供本轮独立的 " + extension + " 曲线文件")
    return path


def _names(job, kind):
    return [s for s in job.get("outputHashes", {}) if (s.lower().endswith(".s4p") if kind == "s4p" else
               re.fullmatch(r"(?:diff1[_ -]?tdr|tdr[_ -]?diff1|tdrz\(diff1\)|tdr)\.csv",
                            Path(s).name, re.I))]


def sources(db, task):
    sub = (task or {}).get("submission") or {}
    job = db.get("queueJobs", {}).get(sub.get("intentId"))
    if not job or not job.get("fetched") or job["id"] != task["id"]:
        return {}
    return {k: bool(_names(job, k)) for k in ("s4p", "tdr")}


def _output(root, job, kind):
    if not job:
        return None, None
    from via_queue import _folder
    outputs = job["outputHashes"]
    matches = _names(job, kind)
    require(len(matches) <= 1, "作业有多份曲线，请核对唯一的 S4P 和 Diff1 TDR")
    if not matches:
        return None, None
    result = _folder(root, job["intentId"]) / "result"
    path = result / matches[0]
    require(path.resolve().is_relative_to(result), "结果文件越界")
    digest = outputs[matches[0]]
    require(isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest), "作业缺少有效的曲线摘要")
    return path, digest


class _Plots(dict):
    """Originals live only until registration, outside the public plot JSON."""


def _pair(s4p, tdr, ports, *, curve_hash=None, tdr_hash=None, source="native", origin="manual",
          measurement=None):
    require(isinstance(ports, list) and len(ports) == 4 and all(type(i) is int for i in ports)
            and sorted(ports) == [1, 2, 3, 4], "请按输入 P、输入 N、输出 P、输出 N 明确 S4P 端口编号")
    require(s4p is not None, "缺少本轮的单端四端口 .s4p 文件")
    require(tdr is not None, "缺少 Diff1 原生阶跃阻抗曲线，请补充 Diff1_TDR.csv 后再登记或复核")
    s4p, tdr = _checked(s4p, ".s4p"), _checked(tdr, ".csv")
    scores = None
    if measurement is not None:
        values, window = measurement
        scores = opt_curves.evaluate(s4p, values, ports=ports)
        require(curve_hash is None or curve_hash == scores["curveHash"], "S4P 摘要与本轮作业不一致")
        curve_hash = scores["curveHash"]
    else:
        curve_hash = curve_hash or _digest(s4p)
    tdr_hash = tdr_hash or _digest(tdr)
    freq = round_curves.frequency(s4p, ports, expected_hash=curve_hash)
    require(len(freq) >= 2, "S4P 至少需要两个频率点才能绘图")
    if measurement is not None:
        metrics, series = round_curves.measure_tdr(tdr, window, values.get("目标差分阻抗"))
        scores.update(metrics)
    else:
        series = round_curves.tdr(tdr)
    require(_digest(tdr) == tdr_hash, "Diff1 曲线已变化，请核对对应作业")
    plots = _Plots(frequency=freq, tdr=series, ports=ports.copy(), source=source, tdrOrigin=origin,
                 curveHash=curve_hash, tdrHash=tdr_hash)
    plots.originals = (_checked(s4p, ".s4p").read_bytes(), _checked(tdr, ".csv").read_bytes())
    require(all(sha256(data).hexdigest() == key for data, key in
                zip(plots.originals, (curve_hash, tdr_hash))), "曲线已变化")
    return scores, plots


def queued(root, row, plan, result, tdr_csv=None):
    s4p, curve_hash = _output(root, row, "s4p")
    tdr, tdr_hash = _output(root, row, "tdr")
    require(curve_hash == result["curveHash"] and row["intentId"] == result["intentId"]
            and plan["ticket"] == row["intentId"], "曲线与本轮评分不一致")
    if tdr_csv is not None:
        require(plan["mode"] == "real" and tdr is None, "不可替换原作业的 Diff1 TDR")
        tdr = Path(tdr_csv).absolute()
    _, plots = _pair(s4p, tdr, plan["ports"], curve_hash=curve_hash, tdr_hash=tdr_hash,
                     source="mock" if plan["mode"] == "mock" else "native",
                     origin="review" if tdr_csv is not None else "queue")
    return plots


def _attachment(data, temp, filename):
    require(isinstance(data, str) and 0 < len(data) <= 5600000, "曲线附件无效")
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        raise ValueError("曲线附件编码无效") from None
    path = temp / filename
    path.write_bytes(raw)
    return path


def _read_curves(wb, db, task, inputs, receipt, version, *, measurement=None):
    job = db.get("queueJobs", {}).get(receipt.get("intentId"))
    if measurement is not None:
        require(bool(job) == bool(receipt.get("queueManaged"))
                and receipt.get("queueMode", "real") == "real"
                and (not job or receipt.get("queueTerminal") == "SUCCEEDED"),
                "仅可测量本轮已完成的真实作业，请核对队列回执")
    if job:
        require(job["intentId"] == receipt["intentId"] and job["id"] == task["id"] and job["version"] == version
                and job["mode"] == "real" and job["state"] == "SUCCEEDED" and job["closed"]
                and job["fetched"] and str(job["jobId"]) == receipt.get("jobId")
                and receipt.get("queueReportHash")
                and job["outputHashes"].get("_jobqueue_run_summary.json") == receipt["queueReportHash"],
                "请核对本次作业的曲线归属")
    require(isinstance(inputs, dict), "请提供本轮 S4P 端口顺序和 Diff1 TDR 图线来源")
    s4p, curve_hash = _output(wb.root, job, "s4p")
    tdr, tdr_hash = _output(wb.root, job, "tdr")
    require(not (s4p and "s4p" in inputs or tdr and "tdr" in inputs), "作业已回传该曲线，请勿另行替换")
    with (nullcontext() if "folder" in inputs else tempfile.TemporaryDirectory(dir=wb.root)) as tmp:
        if "folder" in inputs:
            name = inputs["folder"]
            require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", name)
                    and not {"s4p", "tdr"}.intersection(inputs), "请核对任务内的曲线子目录名")
            folder = wb.locations(task)[0] / "measurements" / name
            s4p = s4p or folder / "channel.s4p"
            tdr = tdr or folder / "Diff1_TDR.csv"
        else:
            if "s4p" in inputs:
                s4p = _attachment(inputs["s4p"], Path(tmp), "channel.s4p")
            if "tdr" in inputs:
                tdr = _attachment(inputs["tdr"], Path(tmp), "Diff1_TDR.csv")
        scores, pair = _pair(s4p, tdr, inputs.get("ports"), curve_hash=curve_hash, tdr_hash=tdr_hash,
                             origin="queue" if tdr_hash else "manual", measurement=measurement)
    return scores, pair, job


def manual(wb, db, task, inputs):
    """页面上传或任务内固定子目录。拒绝从 HTTP 参数读取任意本机路径。"""
    r = task["rounds"][-1]
    _, pair, job = _read_curves(wb, db, task, inputs, r.get("submission") or {}, r["version"])
    save(wb.root, task, r, pair, job)
    return pair


def automatic(wb, db, task, inputs, window):
    """只测量当前提交，优先取队列回传，缺少的曲线仅从同一派发编号的固定目录补齐。"""
    receipt = task.get("submission") or {}
    require(receipt.get("intentId") and receipt.get("version") and receipt.get("jobId"),
            "请先核对本轮提交回执")
    require(isinstance(inputs, dict) and set(inputs) == {"ports", "folder"}
            and inputs["folder"] == receipt["intentId"], "请仅提供本轮派发编号对应的曲线子目录和端口顺序")
    scores, plots, _ = _read_curves(wb, db, task, inputs, receipt, receipt["version"],
                                    measurement=(task.get("frozenValues"), window))
    return scores, plots


def _path(root, digest):
    directory = root / "round-plots"
    require(re.fullmatch("[a-f0-9]{64}", digest) and directory.resolve() == directory, "曲线存档路径无效")
    return directory / (digest + ".json")


def _read(root, ident, key, digest):
    path = _checked(_path(root, digest), ".json")
    require(path.stat().st_size <= 256 * 1024, "曲线存档过大")
    data = path.read_bytes()
    require(sha256(data).hexdigest() == digest, "曲线存档摘要不符")
    saved = json.loads(data)
    require(saved["task"] == ident and saved["key"] == key and saved["plots"]["frequency"]
            and saved["plots"]["tdr"], "曲线存档归属不符")
    return saved["plots"]


def save(root, task, r, plots, job):
    key = (r.get("submission") or {}).get("intentId") or r.get("intentId") or uuid4().hex
    raw = json.dumps(dict(task=task["id"], key=key, plots=plots), allow_nan=False,
                     separators=(",", ":")).encode()
    digest = sha256(raw).hexdigest()
    path = _path(root, digest)
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    _read(root, task["id"], key, digest)
    r.update(plotKey=key, plotHash=digest)
    if job:
        require(job["intentId"] == key, "回执与图线不一致")
        job.update(plotHash=digest)


def verify(root, job):
    _read(root, job["id"], job["intentId"], job["plotHash"])


def reference_peaks(root, task, base, window=None):
    """只从出发版归档的原生 Diff1 取超上界的保留样点。全图极值不代表走线异常。"""
    values = task["frozenValues"]
    upper = values["目标差分阻抗"] * (1 + values["TDR 允许偏差"])
    require(base.get("plotKey") and base.get("plotHash"), "缺少出发版 Diff1 曲线，不能确认走线高阻")
    plots = _read(root, task["id"], base["plotKey"], base["plotHash"])
    require(plots.get("source") == "native", "补铜需核实出发版原生 Diff1 TDR")
    points = plots["tdr"]
    if window is not None:
        start, end = window
        require(points[0][0] <= start < end <= points[-1][0], "出线时间窗超出出发版 Diff1 曲线")
        points = [(ps, z) for ps, z in points if start <= ps <= end]
        require(len(points) >= 2, "出线时间窗内 Diff1 样点不足，请核对定位和分辨率")
    peaks = []
    in_high = False
    for ps, z in points:
        if z > upper:
            if not in_high:
                peaks.append([ps, z])
            elif z > peaks[-1][1]:
                peaks[-1] = [ps, z]
        in_high = z > upper
    return peaks


def _native_points(root, task, base):
    import io
    import memory_v1
    plots = _read(root, task["id"], base["plotKey"], base["plotHash"])
    require(plots["source"] == "native", "需核对原生 TDR")
    folder = task_directory(root, task)
    data = memory_v1.read_raw(folder, plots["tdrHash"])
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    yield from round_curves._tdr_rows(io.StringIO(data.decode(encoding)))


def restore_flatness(root, task):
    """旧任务只从有完整原件的出发版恢复峰谷，不从缩略图推算或追补上一轮归因。"""
    if task.get("phase") != 4 or not task.get("resumeVersion"):
        return
    import tdr_flatness
    base = tdr_flatness.source(task)
    if base.get("tdrFlatness") or not base.get("memorySample") or not base.get("verified"):
        return
    window = tdr_flatness.window_for({}, base)
    if not window:
        return
    try:
        v = task["frozenValues"]
        data = tdr_flatness.analyze(list(_native_points(root, task, base)), window,
                                    v["目标差分阻抗"], v["TDR 允许偏差"], base["version"])
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return
    if data:
        base["tdrFlatness"] = data


def confirm_reference_peak(root, task, base, plan):
    """按提案指定的出线窗重读原生样点，不能用全图峰值摘要代替局部核对。"""
    require(base and base.get("verified") is True, "请先核实补铜出发版及其原生 TDR")
    if base.get("tdrFlatness"):
        profile = base["tdrFlatness"]
        lo, hi = plan["routeWindowPs"]
        require(profile["windowPs"][0] <= lo < hi <= profile["windowPs"][1], "出线时间窗超出观察窗")
        points = [(x, z) for x, z in _native_points(root, task, base) if lo <= x <= hi]
        require(len(points) >= 2, "出线时间窗内 Diff1 样点不足")
        ps, peak = max(points, key=lambda p: p[1])
        require(peak > profile["targetOhm"], "出线窗内没有高阻峰")
        require(abs(plan["routePeakOhm"] - peak) <= .005, "出线高阻峰值与出发版 Diff1 曲线不符")
        upper = profile["targetOhm"] * (1 + task["frozenValues"]["TDR 允许偏差"])
        if peak <= upper or plan.get("tdrFocus"):
            require(any(f["key"] == plan.get("tdrFocus") and f["feature"] == "peak"
                        and lo <= f["timePs"] <= hi and abs(f["ohm"]-peak) <= .005
                        for f in profile["targets"]), "请选取出发版中与出线窗一致的局部高峰")
        plan.update(routePeakOhm=peak, routePeakPs=ps)
        return
    peaks = reference_peaks(root, task, base, plan["routeWindowPs"])
    require(peaks, "出发版的出线时间窗内没有超上界的高阻样点")
    ps, peak = max(peaks, key=lambda point: point[1])
    require(abs(plan["routePeakOhm"] - peak) <= .005, "出线高阻峰值与出发版 Diff1 曲线不符")
    plan.update(routePeakOhm=peak, routePeakPs=ps)


def view(root, task, plan):
    result = {}
    if task:
        for r in [*task["rounds"], *(plan or {}).get("rounds", [])]:
            key = r.get("plotKey")
            if not key or key in result:
                continue
            try:
                result[key] = _read(root, task["id"], key, r["plotHash"])
            except (KeyError, TypeError, OSError, ValueError, RuntimeError):
                # 缺失或损坏的档案不提供给绘图，也不能据此清理作业。
                continue
    return result
