"""单案 Agent 的第 4–6 步。工具只推进有真实回执的轮次，派发与状态分开。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys
import uuid

import configs
import ground_patch
from evidence import evidence, require
import opt_curves
import queue_config
import memory_v1
import tdr_flatness
from project_paths import task_folder_name
import round_plots
import scoring

ACTIONS = ("autoStart", "autoTrial", "autoRecord", "autoFinish")
GEOMETRY_RULE = (
    "从本轮出发版的 tdrPlan 先找最突出的可定位峰谷，即使都在容差内也要压峰抬谷。"
    "先核实观察端和实铜。固定一处目标，保护相邻峰谷，核对峰谷差、整窗起伏与偏移。"
    "回损决定保留版，不能据此认定动作有效。上轮未命中、无明显改善、过补或插损凹陷时停止同向加量并重定位。"
    "启用 Anti-pad 时，若同窗 TDR 确认 BGA/Bump 入口低阻，首选从器件面向板内紧邻的两层联合开窗。"
    "根据低谷偏差、邻峰和实测响应选步长。邻峰已高时小步验证，避免过补。"
    "明显低谷且无邻峰风险时可开到允许上限，最远到最近 GND 过孔铜外缘，保留地孔焊盘、回流和必要铜桥，另核异网净距。"
    "受限时可在允许的工程范围内小幅挪动 GND 孔，记录前后位置并复核各层连通、回流及 DRC。"
    "其次检查走线 Pad 正上、正下相邻层，配置允许时做略大于 Pad 半径的跑道。"
    "近端低阻未解决，不为零点几 dB 反复挖远层。转向时说明近层限制或新定位证据。"
    "出线高阻先核对 Diff1 方向、出线窗和 P/N 投影。仅确认上下邻层挖空使走线参考地变远，"
    "且配置允许时，优先在失去参考的一侧或两侧各补一小块接回原地网的正铜 Shape（groundPatch）。"
    "不填满孔周避空，不改走线。孔身高阻另评 NFP，定位不清时不补铜。")
REFLECTION_RULE = ("回损按带符号的 dB 值比较，通常为负，越小越好。每段最差值取最大值。"
                   "本轮最差值减对照值，负差为改善，正差为变差，零为持平。"
                   "例如 -7.1 到 -7.8 dB 改善 0.7 dB。达标另判。此规则不用于 SDD21。")
BINDING = ("cycleId", "roundStart", "signed", "frozen", "frozenHash")


def digest(entry):
    import workflow
    db = entry.with_suffix(".aedb") / "edb.def"
    require(entry.is_absolute() and entry.suffix.lower() == ".aedt"
            and all(p.resolve() == p and p.is_file() and p.stat().st_nlink == 1 and p.stat().st_size
                    for p in (entry, db)), "请使用独立、完整且无链接的 .aedt 与配对 .aedb/edb.def")
    require(not Path(str(entry) + ".lock").exists() and not (db.parent / "edb.lock").exists(),
            "工程仍有锁，请核实原进程，勿强行清锁或重复求解")
    return {p.relative_to(entry.parent).as_posix(): workflow.sha(p) for p in (entry, db)}


def active(t):
    return (t.get("automation") or {}).get("state") in ("running", "paused")


def _queue_hash(queue):
    return hashlib.sha256(json.dumps(queue, sort_keys=True).encode()).hexdigest()


def _real_queue(root):
    try:
        q = queue_config.settings(root)
    except (ValueError, OSError):
        return None
    return q if q["allowReal"] else None


def queue_label(root):
    q = _real_queue(root)
    return q["server"] + " / " + q["queue"] if q else ""


def _binding(t):
    return {k: t[k] for k in BINDING}


def _source(t):
    version = t.get("resumeVersion") or t["signed"]
    r = next((x for x in reversed(scoring.current_rounds(t)) if x["version"] == version), {})
    return version, t["model"] if version == t["signed"] else r.get("entry"), r


def _ready(t):
    require(t["mode"] == "active" and t["phase"] in (3, 4) and t.get("signed")
            and t.get("frozen") and t.get("frozenHash") and t.get("frozenValues"),
            "请先签收工程并确认优化配置")
    require(not (t["intent"] or t["submission"] or t["trial"]), "请先核对原作业或收尾当前试调，禁止重复启动")
    require(t["phase"] == 3 or t["best"] and t.get("resumeVersion"), "缺少本周期的保留版或出发版")


def _prompt(t, revision, queue=None):
    run = t.get("automation") or {}
    if active(t):
        start = f"仅续办原自动流程 {run['runId']}，从 autoNext 核对原作业，严禁重新 autoStart 或重投。"
        queue = run.get("queue")
    else:
        event = dict(action="autoStart", id=t["id"], revision=revision, **_binding(t),
                     execution="jobqueue" if queue else "local")
        if queue:
            event.update(queueHash=_queue_hash(queue))
        start = ("核实签收工程实际设计、设置与扫频后，补齐 design、setup、sweep 三个字符串并登记 "
                 + json.dumps(event, ensure_ascii=False) + "。若首读版本与草稿不一致，停止并核对。")
    where = "仅用已配置的 JobQueue " + queue["server"] + " 队列 " + queue["queue"] if queue else "仅用本机 PyAEDT"
    return (f"我授权第 4 至 6 步连续自动优化，{where}。签收版 {t['signed']}，配置 {t['frozen']}，"
            f"已用 {t['used']} / {t['frozenValues']['最大试调轮数']} 轮。只在本案独立副本操作，不改签收版。"
            + start + "\n"
            "在当前会话持续按 autoNext 执行至归档，不要求逐轮确认。没有基线就先跑第 0 轮，不占预算。"
            f"{GEOMETRY_RULE}"
            "试调时可只读参考本项目同板同器件其它出线层的归档最佳版，按 Skill 核实对应孔距与用途后选候选，不修改或派发其它任务。"
            "已登记的基线不要重跑。每次写入、改模及派发前复查状态。用 autoNext.argv 参数数组运行本轮脚本，"
            "按状态决定是否追加 --dispatch。派发独立执行，返回后结束这次命令，不在同一工具调用里循环等待。"
            "随后分次查询原单，不要盲重试。按真实证据核实收敛、端口、"
            "扫频和 Diff1 原生 TDR，按 plotSources 从同一解只读补取缺少的曲线，不保存求解副本。按回损和 TDR 逐轮选方向、回读实铜并 Validate。"
            f"{REFLECTION_RULE}每次登记后重新读取 autoNext，按 best、resumeVersion 核对保留版和出发版。"
            "达到目标或用尽预算由工作台自动归档。结束汇报最佳版、双图与残余风险。"
            "暂停、接手、任务/授权/配置变化、异常或无可信结果时保留现场，说明原因，禁止代签、清锁、重复提交或虚构数据。")


def plan(wb, db, t, owner):
    running = active(t)
    try:
        previous = db.get("optimizations", {}).get(t["id"], {})
        require(not owner and previous.get("state") in (None, "completed", "failed")
                and previous.get("settled", True), "本案已有负责人或总控计划")
        require(t["mode"] == "active" and not t.get("storageError") and not t.get("stale"),
                "已暂停、接手或配置发生变化，先核对状态和原作业")
        if running:
            kind = "collect" if t["submission"] else "reconcile" if t["intent"] else "continue"
            return dict(available=True, automatic=True, kind=kind, prompt=_prompt(t, db["revision"]),
                        reason="自动优化已启动。原会话中断时才需要续办。")
        _ready(t)
    except ValueError as e:
        return dict(available=False, automatic=running, kind="blocked", reason=str(e), prompt="")
    p = dict(available=True, automatic=False, kind="start", prompt=_prompt(t, db["revision"]), reason="")
    queue = _real_queue(wb.root)
    if queue:
        p.update(queuePrompt=_prompt(t, db["revision"], queue), queueLabel=queue["server"] + " / " + queue["queue"])
    return p


def _model_ref(t, source, row):
    """只核对记录中的相对位置。访问前仍须在本机复核目录、链接、锁和双文件摘要。"""
    sub = row.get("submission") or {}
    if (not row.get("entry") or source.get("projectPath") != t.get("projectPath")
            or sub.get("entry") != row["entry"] or sub.get("entryHash") != row.get("entryHash")):
        return {}
    folder = Path(t["directory"]).parent / task_folder_name(source)
    entry = Path(row["entry"])
    if row["number"]:
        parent = folder / "candidates" / row["version"]
    else:
        batch = re.fullmatch(r"Build-([0-9a-f]{12})", source["signed"])
        if not batch or str(entry) != source["model"]:
            return {}
        parent = folder / "modeling" / batch[1]
    if entry.parent != parent or not re.fullmatch(r"[\w-]{1,80}\.aedt", entry.name, re.I):
        return {}
    hashes = row.get("entryHash") or {}
    if set(hashes) != {entry.name, entry.stem + ".aedb/edb.def"} or not all(
            re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes.values()):
        return {}
    return dict(taskFolder=folder.name, modelRef=entry.relative_to(folder).as_posix(), entryHash=hashes.copy())


def _best_reference(t, source):
    """按实际出发版向前追溯，丢弃回退分支，同层同类只取最近一次回读。"""
    import workflow
    best = source["best"]
    if (best["cycleId"] != source["cycleId"] or best.get("verified") is not True or best.get("dip")
            or not re.fullmatch(r"[\w-]{1,64}", best["version"])
            or not all(type(best[k]) is bool for k in ("mainOK", "highOK"))):
        return
    version, changes, winner = best["version"], {}, None
    for row in reversed(scoring.current_rounds(source)):
        if row["version"] != version:
            continue
        sub = row.get("submission") or {}
        if (row.get("verified") is not True or row.get("dip") or sub.get("queueMode", "real") != "real"
                or sub.get("queueManaged") and sub.get("queueTerminal") != "SUCCEEDED"
                or not re.fullmatch(r"[0-9a-f]{64}", row["plotHash"])):
            return
        if winner is None:
            if any(row[k] != best[k] for k in ("number", "plotHash", "cycleId")):
                return
            winner = row
        if sub and (sub["cycleId"] != source["cycleId"] or sub["roundStart"] != source["roundStart"]
                or sub["version"] != version or sub["baseVersion"] != row["baseVersion"]):
            return
        if row["number"] == 0:
            if version != source["signed"]:
                return
            break
        a = workflow.adjustment(sub["adjustment"], source["frozenValues"], legacy=True)
        # 补铜位置绑定本案走线投影和实铜开口，不能把长宽当孔径跨出线层复用。
        if a["kind"] == "groundPatch":
            version = row["baseVersion"]
            continue
        for part in a.get("perLayer", [a]):
            if not re.fullmatch(r"[\w][\w.+()-]{0,79}", part["layer"]):
                return
            entry = {k: part[k] for k in ("layer", "kind", "afterMil", "bridge", "proposedMil", "unit") if k in part}
            changes.setdefault((part["layer"].casefold(), part["kind"]), entry)
        version = row["baseVersion"]
    else:
        return  # 当前审模周期内没有完整的出发版链
    model = _model_ref(t, source, winner)
    if changes or model:
        return dict(id=source["id"], version=best["version"], route=source["route"],
                    mainOK=best["mainOK"], highOK=best["highOK"], adjustments=list(changes.values()), **model)


def _references(t, tasks):
    keys = ("boardId", "sourceSha256", "project", "refdes", "interface")
    if not t.get("route") or not all(t.get(k) for k in keys):
        return []
    def component(task):
        return task.get("modelInputs", {}).get("component", {}).get("kind")

    def layer(name):
        return re.sub(r"^l0+(?=\d)", "l", name.casefold())

    refs = []
    for ident, source in tasks.items():
        if (ident == t["id"] or source.get("id") != ident or not re.fullmatch(r"[0-9a-f]{14}", ident)
                or source.get("phase") != 5 or not source.get("signed") or not source.get("best")
                or source.get("intent") or source.get("submission")
                or any(source.get(k) != t[k] for k in keys)):
            continue
        try:
            route = source["route"]
            if not re.fullmatch(r"[\w][\w.+()-]{0,79}", route) or layer(route) == layer(t["route"]):
                continue
            if component(t) and component(source) and component(t) != component(source):
                continue
            ref = _best_reference(t, source)
            if ref:
                refs.append(ref)
        except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
            continue  # 旧记录不完整或不可信时，照常优化本案。
    return refs


def _patch_hint(wb, t, base):
    if not ground_patch.enabled(t["frozenValues"]):
        return dict(available=False, reason="冻结配置未启用参考地补铜")
    if (memory_v1.active(t) or {}).get("plannedHash"):
        return dict(available=False, reason="本轮已锁定开窗或 NFP，不能改成补铜")
    try:
        peaks = round_plots.reference_peaks(wb.root, t, base)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return dict(available=False, reason="缺少可信出发版 Diff1，先核实曲线")
    flat = base.get("tdrFlatness")
    if flat:
        peaks = [[f["timePs"], f["ohm"]] for f in flat["targets"] if f["feature"] == "peak"]
    if not peaks:
        return dict(available=False, reason="出发版观察窗中未定位到局部高峰")
    return dict(available=True, peaksPsOhm=sorted(peaks, key=lambda p: -p[1])[:8],
                detail="峰值仅供定位。带内高峰也可试调，须提交 tdrFocus 并确认缺铜、回流和局部峰值。"
                       "kind=groundPatch，cause=routeReferenceLoss，提供 routeWindowPs、routePeakOhm、referenceEvidence、"
                       "routeLayer、signalLayers、groundNet。perLayer 分别记录上、下侧实际改动，一轮一至两层。")


def next_action(wb, t, tasks=None):
    run = t["automation"]
    if run["state"] == "archived":
        return dict(action="done", detail="优化已归档，汇报最佳版、指标和未达标项。")
    if t["mode"] != "active" or run["state"] != "running" or t.get("storageError") or t.get("stale"):
        return dict(action="stop", detail="停止自动操作，保留在途作业，核对状态。")
    p = t["intent"] or t["submission"]
    if not p:
        version, entry, base = _source(t)
        refs = _references(t, tasks or {})
        return dict(action="autoTrial", memoryHints=memory_v1.hints(t), tdrPlan=tdr_flatness.plan(t),
                    autoRunId=run["runId"], baseVersion=version, baseEntry=entry,
                    references=refs, referenceHint=(
                        "同板归档版仅供参考。P/N 深孔中心距、物理层和用途待核实，不能用引脚距或走线间距代替。"
                        "modelRef 相对来源任务目录 taskFolder。先核实路径无链接、无锁和双文件摘要，仅从只读副本核实。"
                        "不匹配或证据不足则跳过，继续本案。" if refs else ""),
                    groundPatch=_patch_hint(wb, t, base), candidates=str(Path(t["directory"]) / "candidates"),
                    remaining=t["frozenValues"]["最大试调轮数"] - t["used"],
                    detail="以本次 baseVersion 和 baseEntry 为准，历史建议不决定出发版。复制独立候选到 candidates/<新版号>/，仅在新副本按配置验证一个假设并回读 Validate。"
                           f"{GEOMETRY_RULE}"
                           "结合分段回损、同窗 Diff1 TDR、前轮响应和本层几何余量，自主选择 Anti-pad 半径、NFP 直径或局部补铜长宽。开窗和 NFP 目标值按 0.5 mil（若参数单位为 mm 则按 0.01 mm）工程步进 half_up 对齐，安全上限按 ROUND_FLOOR 向内对齐、下界（如 NFP padDiameterMil）按 ROUND_CEILING 向内对齐，工作台同时保留 proposedMil 原始提议值与量化后 afterMil。说明调整量和依据。"
                           "gapMil 为改后同层异网铜边最小净距。NFP 由你从目标工程读取功能 Pad 外径 padDiameterMil，作为初值和下限，不让用户填。"
                           "有 tdrPlan.targets 时，改模前选定其中一项，按优先顺序定位，跳过更突出目标时说明原因。"
                           "若 lastTrial.canExtrapolate=false，不能按上轮回损收益同向加量。没有目标时先核实原件和整体偏移，不猜编号。"
                           "autoTrial 带 tdrFocus=该项 key，不能为压峰扩窗。另带 autoRunId,baseVersion,version,entry(绝对路径),direction,preview,detail,"
                           "kind,netChanged=true,validated=true,readback。补铜另见 groundPatch，开窗或加盘传 "
                           "kind(antiPad/nfp),layer,bridge,beforeMil,afterMil,limitMil,gapMil。两层联合开窗算一轮，顶层保留 kind=antiPad、实铜与验证标记及总回读，"
                           "把 layer 至 gapMil 移到 perLayer 两个对象内，每层另带 netChanged=true,validated=true,readback。"
                           "无可行几何时用 autoFinish 带 autoRunId,reason=limit,evidence,detail。")
    remote = run["mode"] == "jobqueue"
    script = "via_queue.py" if remote else "local_solve.py"
    argv = [sys.executable, str(Path(__file__).with_name(script).resolve()), "--root", str(wb.root)]
    if wb.project_root:
        argv.extend(["--project-root", str(wb.project_root)])
    if remote:
        argv.append("baseline")
    argv.extend(["--id", t["id"], "--intent", p["intentId"]])
    return dict(action="check" if t["submission"] else "dispatch", argv=argv, autoRunId=run["runId"],
                intentId=p["intentId"], jobId=p.get("jobId"),
                measurements=str(Path(t["directory"]) / "measurements" / p["intentId"]),
                detail="先原样运行 argv 对账。仅 PREPARED 或 WAITING 且仍在授权范围内才追加 --dispatch。"
                       "本机 FAILED 时按授权只核验原单。canRecover=true 才可追加一次 --recover，"
                       "canReprobe=true 才可追加一次 --reprobe 复核旧版 Freq 错误。二者互斥，后续只查原单。"
                       "派发、核验或复核单独执行，不能在同一命令中循环等待。运行中每隔 15–60 秒独立查原单。"
                       "本机进程已退出且页面提示中断时，告知工程师可用「一键解除中断」，不要代为解除。"
                       "回读最新状态，仅 SUCCEEDED（队列须 fetched）后从同一解核对收敛和曲线。"
                       "在 measurements 补齐 channel.s4p、Diff1_TDR.csv，登记 autoRecord 带 autoRunId,intentId,jobId,"
                       "verified=true,converged=true,dip(插损凹陷布尔),evidence,result,direction,"
                       "plotInputs={folder:本次intentId,ports:[输入P,输入N,输出P,输出N的编号]},tdrWindowPs=[起,止]。"
                       "有实测依据可传 tdrNoiseOhm 和 tdrResolutionPs，勿猜噪声或分辨率。"
                       "工作台自动计算指标并存双图。result 写实测现象，direction 写调参建议，不预判保留或回退。"
                       "回损越负越好，登记后核对 reflectionChange、decision 和 best。失败、状态不明、缺数据均禁止重投。")


def _prepare(t, version, entry, detail):
    import workflow
    run = t["automation"]
    entry_hash = digest(entry)
    workflow.prepare(t, dict(version=version, detail=detail), native_entry=entry)
    p = t["intent"]
    p.update(autoRunId=run["runId"], autoBaseline=True, entry=str(entry), entryHash=entry_hash,
             baselineDesign=run["design"], baselineSetup=run["setup"], baselineSweep=run["sweep"])
    if run["mode"] == "jobqueue":
        p["baselineQueue"] = run["queue"]
    t["attempts"][-1].update(p)


def _archive(t, reason):
    import workflow
    best = t["best"]
    require(best and not (t["trial"] or t["submission"] or t["intent"]), "需有可恢复保留版且没有在途作业")
    failed = [label for label, key in (("主频段", "mainOK"), ("高频段", "highOK")) if not best[key]]
    risk = "、".join(failed) + "未达标" if failed else "两段回损达标"
    report = dict(version=best["version"], entry=best.get("entry") or (t["model"] if not best["number"] else ""),
                  used=t["used"], reason=reason, result=risk, evidence=best["evidence"], time=workflow.now())
    workflow.log(t, "结束并归档", f"{reason} · 最佳版 {best['version']} · {risk} · 试调 {t['used']} 轮")
    t["automation"].update(state="archived", archive=report)
    t.update(phase=5, resumeVersion=best["version"], observation=None)


def _decide(t):
    best = t["best"]
    if best["mainOK"] and best["highOK"]:
        _archive(t, "达到两段回损目标")
    elif t["used"] >= t["frozenValues"]["最大试调轮数"]:
        _archive(t, "试调预算已用尽")


def _start(wb, t, b):
    import workflow
    _ready(t)
    require(not active(t) and all(b.get(k) == v for k, v in _binding(t).items()), "授权已变化或自动流程已启动")
    mode = b.get("execution")
    require(mode in ("local", "jobqueue"), "请指定本机或 JobQueue")
    queue = None
    if mode == "jobqueue":
        queue = queue_config.settings(wb.root)
        require(queue["allowReal"] and b.get("queueHash") == _queue_hash(queue), "真实队列未授权或设置已变化")
    run = dict(**_binding(t), runId=uuid.uuid4().hex, state="running", mode=mode, queue=queue,
               started=workflow.now(), design=evidence(b, "design", "设计"), setup=evidence(b, "setup", "设置"),
               sweep=evidence(b, "sweep", "扫频"), signedHash=digest(Path(t["model"])))
    require(not t.get("design") or run["design"] == t["design"], "请核实签收设计名称")
    t["automation"] = run
    workflow.log(t, "启动单案自动优化", f"{mode} · {t['signed']} · {t['frozen']} · {run['runId']}")
    if t["phase"] == 3:
        _prepare(t, t["signed"], Path(t["model"]), "授权从签收版本自动求解第 0 轮并优化至归档")
    else:
        _decide(t)
        if t["phase"] == 4:
            require(_source(t)[1], "出发版缺少可恢复的工程路径，请先核实该版")


def _trial(t, b, folder, root):
    lock = memory_v1.check_lock(t, b)
    import workflow
    _ready(t)
    version = evidence(b, "version", "候选版号")
    base, source, row = _source(t)
    require(t["phase"] == 4 and b.get("baseVersion") == base and source, "请从当前出发版建立候选")
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", version)
            and not any(a["version"].casefold() == version.casefold() for a in t["attempts"]),
            "请使用独立的新候选版号，仅限字母、数字、下划线和短横线")
    entry = Path(evidence(b, "entry", "候选工程"))
    require(entry.parent == folder / "candidates" / version and entry.resolve() == entry,
            "候选必须在任务的 candidates/新版号 子目录中")
    before = digest(Path(source))
    require(before == (row.get("entryHash") or t["automation"]["signedHash"]), "出发工程已变化")
    require(digest(entry)[entry.stem + ".aedb/edb.def"] != before[Path(source).stem + ".aedb/edb.def"],
            "候选 EDB 与出发版相同，请先核实实铜变化")
    if b.get("kind") == "nfp":
        require("padDiameterMil" in b, "请从出发工程回读对应信号孔功能 Pad 外径，随本次 NFP 证据返回 padDiameterMil（mil）")
    t["adjustment"] = workflow.adjustment(b, t["frozenValues"], task=t, root=root)
    tdr_flatness.bind(t, b, t["adjustment"], locked=(lock or {}).get("target"), automatic=True)
    workflow._annotate_duplicate(t, t["adjustment"])
    t["trial"] = [evidence(b, key, title) for key, title in zip(("direction", "preview", "detail"), workflow.TRIAL)]
    for title, detail in zip(workflow.TRIAL, t["trial"]):
        workflow.log(t, title, detail)
    _prepare(t, version, entry, "自动优化已核实实铜与 Validate，授权本轮单次求解")


def _record(wb, db, t, b):
    memory_v1.check_lock(t, b)
    import workflow
    p = t["submission"]
    run = t["automation"]
    require(p and p["autoRunId"] == run["runId"] and all(b.get(k) == p[k] for k in ("intentId", "jobId"))
            and p["snapshot"] == t["frozen"] and p["cycleId"] == t["cycleId"], "请核对本次提交回执和作业编号")
    require(b.get("converged") is True and b.get("verified") is True and type(b.get("dip")) is bool,
            "请核实收敛、插损凹陷、端口与观测工况")
    require(digest(Path(p["entry"])) == p["entryHash"], "派发的原始工程已变化")
    job = db.get("queueJobs", {}).get(p["intentId"])
    extra = {}
    if run["mode"] == "jobqueue":
        require(job and job.get("fetched") and p.get("queueMode") == "real" and p.get("queueTerminal") == "SUCCEEDED"
                and job["autoRunId"] == run["runId"] and str(job["jobId"]) == p["jobId"], "真实队列作业尚未成功取回")
    else:
        import local_solve
        require(not job, "本机作业与队列记录冲突")
        extra["solveEntry"] = str(local_solve.completed(wb, t))
    m, plots = round_plots.automatic(wb, db, t, b.get("plotInputs"), b.get("tdrWindowPs"))
    if t["phase"] == 4:
        base = _source(t)[2]
        require(p["baseVersion"] == t["resumeVersion"] and len(t["trial"]) == 3 and base, "出发版或试调进度已变化")
        for old in scoring.current_rounds(t):
            if old.get("matrixHash"):
                # 重新评级后只允许门限不同，频点、端口和参考阻抗仍须与原版一致。
                limits = ("主频段门限", "主频段比较符", "高频段门限", "高频段比较符")
                criteria = {**old["criteria"], **{k: m["criteria"][k] for k in limits}}
                opt_curves.compare(dict(old, criteria=criteria), m)
                require(old["tdrWindow"] == m["tdrWindow"], "请使用相同的 TDR 观察窗")
        m["flatter"] = (type(base.get("tdrRipple")) in (float, int) and m["tdrRipple"] < base["tdrRipple"])
        t["trial"].append(evidence(b, "evidence", "收敛与取数依据"))
        workflow.log(t, workflow.TRIAL[3], t["trial"][-1])
    data = {k: b.get(k) for k in ("verified", "dip", "evidence", "result", "direction")}
    scoring.record(t, dict(data, version=p["version"], **m), dict(values=t["frozenValues"]))
    r = t["rounds"][-1]
    import antipad_plots
    antipad_plots.record(wb.root, t, r)
    r.update(m, autoRunId=run["runId"], execution=run["mode"], entry=p["entry"], entryHash=p["entryHash"],
             tdrWindowPs=b["tdrWindowPs"], **extra)
    workflow.close_attempt(t, "recorded", r["decision"])
    round_plots.save(wb.root, t, r, plots, job)
    import memory_host
    memory_host.before_record(t, plots)
    memory_v1.register(wb, t, plots, b, "auto")
    _decide(t)


def advance(wb, db, t, b):
    import workflow
    require(t["mode"] == "active" and t["phase"] in (3, 4), "流程已暂停、接手或结束")
    require(db.get("optimizations", {}).get(t["id"], {}).get("settled", True), "本案总控计划尚未收尾")
    folder, trusted = wb.locations(t)
    c = configs.inspect_config(folder, trusted)
    require(c["ready"] and c["snapshot"] == t["frozen"] and c["hash"] == t["frozenHash"]
            and c["values"] == t["frozenValues"], "配置已变化，先核实原作业和配置，勿重投")
    workflow.check_source(t, Path(t["model"]))
    op = b["action"]
    if op == "autoStart":
        return _start(wb, t, b)
    run = t.get("automation") or {}
    require(run.get("state") == "running" and run["runId"] == b.get("autoRunId")
            and all(run[k] == v for k, v in _binding(t).items()), "自动优化授权已变化，请核对本案状态")
    require(digest(Path(t["model"])) == run["signedHash"], "签收工程已变化")
    if op == "autoRecord":
        return _record(wb, db, t, b)
    if op == "autoTrial":
        round_plots.restore_flatness(wb.root, t)
        if run["mode"] == "jobqueue":
            require(queue_config.settings(wb.root) == run["queue"], "队列设置已变化，请先核对")
        return _trial(t, b, folder, wb.root)
    require(op == "autoFinish" and t["phase"] == 4 and b.get("reason") == "limit", "只有无可行候选时可提前停止")
    _archive(t, "已达可行调整边界 · " + evidence(b, "detail", "停止原因") + " · " + evidence(b, "evidence", "实测限制依据"))
