"""裁剪前只读预览。工作台持锁时仅排队和查缓存，PyEDB 在独立进程中运行。"""
from __future__ import annotations

import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

import board_jobs as jobs
import boards
from evidence import require
import layer_names
import model_inputs
import pair_geometry
from project_paths import storage_root

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pair-preview")
_reads, _sections, _results, _uploads, _tokens = (OrderedDict() for _ in range(5))


def _remember(cache, key, value, limit):
    cache[key] = value
    cache.move_to_end(key)
    if len(cache) > limit:
        cache.popitem(last=False)
    return value


def _poll(cache, key, run, args, limit):
    future = cache.get(key)
    if future is None:
        if any(not f.done() for f in cache.values()):
            return None
        _remember(cache, key, _pool.submit(run, *args), limit)
        return None
    cache.move_to_end(key)
    if not future.done():
        return None
    if future.exception():
        del cache[key]
    return future.result()


def _scan(job, database, digest, p, n):
    import board_native
    import stackup_source

    folder = Path(job)
    jobs.prepare_native_runtime(folder.parents[2])
    whole = jobs._aedb(folder, database)
    definition = whole / "edb.def"
    require(jobs._sha(definition) == digest, "整板 AEDB 摘要已变化，请重新导入")
    xml = Path.cwd() / "source.xml"
    with board_native._open(whole, readonly=True) as db:
        lines = pair_geometry.extract(db, p, n)
        layers = list(db.stackup.signal_layers)
        try:
            require(stackup_source.export(db, xml) == layers, "原板导体层顺序不一致")
            source, detail = xml.read_text(encoding="utf-8-sig"), ""
        except Exception as exc:
            source, detail = "", f"无法读取原板叠层，请另选 XML。{str(exc)[:240]}"
    require(jobs._sha(definition) == digest, "整板 AEDB 读取期间发生变化")
    return dict(lines=lines, layers=layers, source=source, detail=detail)


def _read(*args):
    with tempfile.TemporaryDirectory(prefix="via-pair-") as scratch:
        try:
            subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve())],
                           input=json.dumps(args).encode(), cwd=scratch, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=180, check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.SubprocessError as exc:
            raise ValueError("整板读取失败或超时，请检查 PyEDB 和 EDB 许可") from exc
        result = json.loads((Path(scratch) / "pair.json").read_text(encoding="utf-8"))
        require("error" not in result, result.get("error", "整板读取失败"))
        return result


def _identity(root, board):
    return (str(root), board["id"], board["jobId"], board["aedbSha256"])


def _aligned(raw, layers):
    import impedance_match

    model_inputs.stackup_counts(model_inputs.parse_xml(raw), len(layers))
    names = impedance_match.conductors(raw.decode("utf-8-sig"))
    normalized = [name.casefold() for name in names]
    require(len(set(normalized)) == len(names) == len(layers), "叠层导体层数或名称不匹配")
    for i, layer in enumerate(layers):
        require(layer.casefold() not in normalized or normalized[i] == layer.casefold(),
                f"叠层 {layer} 与源板导体顺序不一致，请核对 XML")
    return names


def upload(root, board, index, body):
    name, raw, _ = model_inputs._upload(body)
    _aligned(raw, index["layers"])
    key = secrets.token_hex(16)
    _remember(_uploads, key, (_identity(root, board), name, raw), 8)
    return dict(stackupKey=key, stackupName=name)


def _attachment(root, board, index, body, task, folder):
    key = body.get("stackupKey")
    if key:
        require(isinstance(key, str) and key in _uploads and _uploads[key][0] == _identity(root, board),
                "叠层预览已失效，请重新选择 XML")
        return _uploads[key][1:]
    if task and task.get("stackupFile"):
        info = task["stackupFile"]
        model_inputs._check_stackup(task, folder, info["name"], len(index["layers"]))
        raw = model_inputs._read(Path(info["path"]))
        require(sha256(raw).hexdigest() == info["sha256"], "叠层附件已变化，请重新测算")
        return info["name"], raw
    return None


def _scope(root, board, body, attachment):
    return (_identity(root, board), body["p"].strip(), body["n"].strip(), tuple(body["bbox"]),
            (attachment[0], sha256(attachment[1]).hexdigest()) if attachment else None)


def _positive(value, name):
    require(type(value) in (int, float) and 0 < value < 1e12 and isfinite(value), f"{name}须为有限正数")
    return value


def preview(root, board, index, body, task=None, folder=None):
    import impedance_match

    boards.pair(index, body)
    boards.checked_box(body.get("bbox"), index["bounds"])
    freq = _positive(body.get("frequencyGHz", 10), "频率")
    target = body.get("targetOhm")
    overview = body.get("overview") is True
    require(not overview or (target is None and body["bbox"] == index["bounds"]), "整对概览仅支持源板测量")
    if target is not None:
        _positive(target, "差分目标阻抗")
    attachment = _attachment(root, board, index, body, task, folder)
    scope = _scope(root, board, body, attachment)
    job = jobs._local(jobs._board(storage_root(root, board), board["id"]), jobs._id(board["jobId"]))
    database = jobs._aedb(job, board["aedb"])
    stat = (database / "edb.def").stat()
    args = (str(job), str(database), board["aedbSha256"], *scope[1:3])
    key = (args, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    scan = _poll(_reads, key, _read, args, 4)
    if scan is None:
        return dict(pending=True, detail="正在读取 P/N 走线与源板叠层…")
    require(scan["layers"] == index["layers"], "源板与索引导体层不一致，请重新导入")
    layer = layer_names.resolve(body.get("layer", ""), index["layers"], label="出线层", required=False)
    groups = _poll(_sections, (key, scope[3]), pair_geometry.sections, (scan["lines"], *scope[1:4]), 12)
    if groups is None:
        return dict(pending=True, detail="正在识别平行段与走线层…")
    options, candidates = [], []
    for group in groups:
        ident = (group["layer"], group["pPathIds"], group["nPathIds"], group["pitchMm"])
        choice = sha256(json.dumps(ident).encode()).hexdigest()[:20]
        row = dict(group, choice=choice)
        options.append({k: v for k, v in row.items() if not k.endswith("PathIds")})
        if (not layer or row["layer"] == layer) and (
                not body.get("choice") or choice == body["choice"]):
            candidates.append(row)
    answer = dict(choices=options, match=None, resolvedLayer=layer)
    if not options:
        return dict(answer, detail="框内未识别到平行耦合的 P/N Path，请调整裁剪范围或手填线宽。")
    if overview:
        candidates = candidates[:1]
    elif len(candidates) > 1 and not body.get("choice"):
        edges = [r for r in candidates if r.get("reachesEdge")]
        if len(edges) == 1:
            candidates = edges
    if len(candidates) != 1:
        return dict(answer, detail="请选择框内要仿真的出线层与耦合线段。" if len(options) > 1
                    else "所选层或线段已变化，请重新核对出线层和裁剪框。")
    row = candidates[0]
    if not row["widthMm"]:
        return dict(answer, detail=f"P/N 线宽不同（{row['pWidthMm']} / {row['nWidthMm']} mm），请手动设定。")
    if not attachment and not scan["source"]:
        return dict(answer, detail=scan["detail"])
    name, raw = attachment or ("source-stackup.xml", scan["source"].encode())
    xml_layer = _aligned(raw, index["layers"])[index["layers"].index(row["layer"])]
    digest = sha256(raw).hexdigest()
    params = (xml_layer, row["widthMm"], row["pitchMm"], target, freq)
    try:
        result = _poll(_results, (digest, params), impedance_match.calculate,
                       (raw.decode("utf-8-sig"), *params), 64)
    except ValueError as exc:
        return dict(answer, detail=str(exc))
    if result is None:
        return dict(answer, pending=True, detail="正在按固定中心距计算差分阻抗…")
    match = dict(row, xmlLayer=xml_layer, stackupName=name if attachment else "", stackupSha256=digest,
                 actualOhm=result["zdiffOhm"], targetOhm=target, finalOhm=result["verifiedOhm"],
                 finalWidthMm=result["suggestedWidthMm"], frequencyGHz=freq,
                 topReference=result["topReference"], bottomReference=result["bottomReference"],
                 ansysVersion=result["ansysVersion"])
    public = {k: v for k, v in match.items() if not k.endswith("PathIds")}
    if row.get("sharedPaths"):
        answer["detail"] = "此段与其他间距段共用 Path，改宽作用于整条 Path。复算阻抗只代表所选截面。"
    if target is not None:
        try:
            boards.check_section(row, groups, match["finalWidthMm"])
        except ValueError as exc:
            return dict(answer, detail=str(exc))
        require(0 < match["finalWidthMm"] < row["pitchMm"] and abs(match["finalOhm"] - target) <= 0.1,
                "综合线宽或复算结果不合格，未应用")
        public["token"] = secrets.token_hex(16)
        _remember(_tokens, public["token"], (scope, match, (name, raw)), 24)
    return dict(answer, match=public)


def resolve(root, board, index, body, task=None, folder=None):
    """只接受本机复算的线宽与图元，不信任浏览器提交的测量结果。"""
    fields = dict(body)
    token = fields.get("impedanceToken")
    if task and task.get("impedance"):
        require("impedanceToken" in fields, "请重新确认阻抗设定或切换手动线宽")
        require(token or "traceWidthMm" in fields, "取消自动综合时请明确填写线宽或留空保留原宽")
    if not token and not fields.get("stackupKey"):
        return fields, None, None
    attachment = _attachment(root, board, index, fields, task, folder)
    if not token:
        return fields, None, attachment
    require(isinstance(token, str) and token in _tokens, "阻抗预览已过期，请重新测算")
    scope, match, saved = _tokens[token]
    if task and body["action"] == "boardBox":
        fields.update(p=task["p"], n=task["n"])
    boards.pair(index, fields)
    boards.checked_box(fields.get("bbox"), index["bounds"])
    require(scope == _scope(root, board, fields, attachment), "板次、差分对、裁剪框或叠层已变化，请重新测算")
    if fields.get("route"):
        require(layer_names.resolve(fields["route"], index["layers"], label="出线层") == match["layer"],
                "出线层与阻抗预览不一致，请重新测算")
    require(not fields.get("traceWidthMm"), "自动综合与手填线宽不能同时使用")
    fields["traceWidthMm"] = f"{match['finalWidthMm']:.12f}"
    return fields, match, saved


def bind(task, folder, index, match, attachment):
    if attachment:
        name, raw = attachment
        current = task.get("stackupFile") or {}
        if current.get("name") != name or current.get("sha256") != sha256(raw).hexdigest():
            body = dict(action="stackupUpload", filename=name, data=base64.b64encode(raw).decode(),
                        replaceExpected=task.get("modelInputs", {}).get("stackup", {}).get("file"))
            model_inputs.apply(task, folder, body, len(index["layers"]), index=index)
    if match:
        task["impedance"] = match
        task["route"] = match["layer"]
    else:
        task.pop("impedance", None)


if __name__ == "__main__":
    output = Path.cwd() / "pair.json"
    try:
        result = _scan(*json.load(sys.stdin))
    except Exception as exc:
        result = dict(error=f"读取整板失败，请核对原板与 EDB 许可。{str(exc)[:300]}")
    output.write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
