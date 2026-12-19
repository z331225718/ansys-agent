"""按裁剪框筛选地孔。旧版缺少完整坐标时，只在独立进程中补读整板。"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import heapq
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic

import board_jobs as jobs
from board_native import is_ground_net, read_ground_vias
from boards import checked_box
from evidence import require
from project_paths import storage_root

MARGIN = 0.5  # mm
LIMIT = 1500
_reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ground-preview")
_cache = OrderedDict()


def _read(job, aedb, digest):
    # PyEDB 可能向标准输出打印日志。结果只经独立临时目录传递，不改写旧索引。
    with tempfile.TemporaryDirectory(prefix="via-ground-") as scratch:
        subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve())],
                       input=json.dumps([str(job), str(aedb), digest]).encode(), cwd=scratch,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = json.loads((Path(scratch) / "vias.json").read_bytes())
        require("vias" in result, "整板 AEDB 摘要已变化")
        return result["vias"]


def _supplement(root, board):
    # 工作台在记录锁内查询缓存，不在锁内等待原生进程。切换板次时最多一个补读在运行。
    folder = jobs._board(storage_root(root, board), board["id"])
    job = jobs._local(folder, jobs._id(board["jobId"]))
    aedb = jobs._aedb(job, board["aedb"])
    stat = (aedb / "edb.def").stat()
    digest = board["aedbSha256"]
    key = aedb, digest, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    future, retry = _cache.get(key, (None, 0))
    if future is None or (retry and monotonic() >= retry):
        if any(not task.done() for task, _ in _cache.values()):
            return None
        _cache[key] = (_reader.submit(_read, job, aedb, digest), 0)
        _cache.move_to_end(key)
        if len(_cache) > 3:
            _cache.popitem(last=False)
        return None
    _cache.move_to_end(key)
    if not future.done():
        return None
    if future.exception():
        if not retry:
            _cache[key] = (future, monotonic() + 30)
        raise ValueError("地孔补读失败") from future.exception()
    return future.result()


def _nearby(vias, box):
    left, bottom, right, top = box
    # 与原生索引的毫米精度对齐，避免 0.8 - 0.5 将恰好在外缘的 0.3 判到范围外。
    x0, y0 = round(left - MARGIN, 9), round(bottom - MARGIN, 9)
    x1, y1 = round(right + MARGIN, 9), round(top + MARGIN, 9)
    hits = [(net, v) for net, points in vias.items() if is_ground_net(net) for v in points
            if x0 <= v["x"] <= x1 and y0 <= v["y"] <= y1]
    total = len(hits)
    if total > LIMIT:
        # 过密时优先保留最接近裁剪线的孔，避免按整板遍历顺序丢失压线孔。
        def distance(hit):
            x, y = hit[1]["x"], hit[1]["y"]
            return abs(max(left - x, bottom - y, x - right, y - top))

        hits = heapq.nsmallest(LIMIT, hits, key=distance)
    points = [dict(net=net, x=v["x"], y=v["y"], start=v["start"], stop=v["stop"]) for net, v in hits]
    return dict(groundVias=points, groundTotal=total)


def _nearby_pins(nets, box):
    """裁剪框外扩半毫米内的 GND 引脚（含 BGA 焊球、Bump 凸点等器件焊盘）。"""
    left, bottom, right, top = box
    x0, y0 = round(left - MARGIN, 9), round(bottom - MARGIN, 9)
    x1, y1 = round(right + MARGIN, 9), round(top + MARGIN, 9)
    hits = []
    for net, pins in (nets or {}).items():
        if not is_ground_net(net) or not isinstance(pins, list):
            continue
        for pin in pins:
            if (not isinstance(pin, dict) or not isinstance(pin.get("refdes"), str)
                    or not isinstance(pin.get("pin"), str)):
                continue
            x, y = pin.get("x"), pin.get("y")
            if (type(x) not in (int, float) or type(y) not in (int, float)
                    or not x0 <= x <= x1 or not y0 <= y <= y1):
                continue
            hits.append((net, pin))
    total = len(hits)
    if total > LIMIT:
        def distance(hit):
            x, y = hit[1]["x"], hit[1]["y"]
            return abs(max(left - x, bottom - y, x - right, y - top))

        hits = heapq.nsmallest(LIMIT, hits, key=distance)
    points = [dict(net=net, x=pin["x"], y=pin["y"], refdes=pin["refdes"], pin=pin["pin"],
                   layer=pin.get("layer") or "") for net, pin in hits]
    return dict(groundPins=points, groundPinTotal=total)


def _needs_read(index):
    if "vias" not in index:
        return True
    if "groundComplete" in index:
        return False  # 新版的 previewTruncated 也可能仅表示中心线截断。
    return (any(is_ground_net(name) for name in index.get("previewTruncated", []))
            or any(len(points) >= 256 and is_ground_net(name) for name, points in index["vias"].items()))


def preview(root, board, index, body):
    box = checked_box(body.get("bbox"), index["bounds"])
    vias = index.get("vias", {})
    pins = _nearby_pins(index.get("nets", {}), box)
    state, note = "ready", ""
    if not any(map(is_ground_net, index["nets"])) and not any(map(is_ground_net, vias)):
        return dict(groundState="partial", groundVias=[], groundTotal=0,
                    groundMessage="未识别到常见的 GND 或 VSS 地网名，请核对原版图。", **pins)
    if index.get("groundComplete") is False:
        state, note = "partial", "部分地孔位置或跨层不明，显示结果可能不全。"
    elif _needs_read(index):
        try:
            extra = _supplement(root, board)
            if extra is None:
                state, note = "loading", "正在从整板补读地孔，当前结果可能不全。"
            else:
                vias = extra
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError):
            state, note = "partial", "地孔补读失败。请核对整板 AEDB、PyEDB 和 EDB 许可，30 秒后重新打开预览重试。"
    return dict(groundState=state, groundMessage=note, **pins, **_nearby(vias, box))


if __name__ == "__main__":
    output = Path.cwd() / "vias.json"
    job_path, database, expected = json.load(sys.stdin)
    folder = Path(job_path)
    whole = jobs._aedb(folder, database)
    jobs.prepare_native_runtime(folder.parents[2])
    definition = whole / "edb.def"
    answer = {}
    if jobs._sha(definition) == expected:
        ground = read_ground_vias(whole)
        if jobs._sha(definition) == expected:
            answer = {"vias": ground}
    with output.open("x", encoding="utf-8") as stream:
        json.dump(answer, stream, ensure_ascii=False, allow_nan=False)
