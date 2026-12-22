"""从本机任务和本轮证据推导在流程图中的位置，不创建、推进或模拟求解任务。"""

STAGES = ("model", "review", "config", "baseline", "trial", "archive")
STEP_IDS = (
    ("cut", "stackup", "drill", "copper", "component", "trace", "setup"),
    ("approve",), ("import", "check", "confirm"), ("record",),
    ("direction", "preview", "readback", "measure", "decide"), ("finish",),
)


def board_progress(board):
    """还没有当前目标时，展示源板进度，不伪造建模任务。"""
    if not board:
        return None
    ready = board["status"] == "ready"
    if ready:
        status, title = "ready", "选择优化目标"
        detail = "从真实网络核对 P/N、器件端、引脚和裁剪框，或打开已有目标。"
    elif board["status"] == "failed":
        status, title = "blocked", "源板导入失败"
        detail = (board.get("error") or "未取得有效索引。") + " 请处理后重试导入。"
    else:
        status, title = "waiting", "源板转换与回读中"
        detail = "等待本机进程生成并核对整板索引，请勿重复导入。"
    steps = [dict(id="board.import", label="导入与回读", state="done" if ready else "current"),
             dict(id="board.target", label="选择优化目标", state="current" if ready else "pending")]
    node = dict(id="board", phase=-1, label="源板", state="current", steps=steps)
    return dict(current="board", currentStep=steps[int(ready)]["id"], status=status, round=None,
                headline=f"{board['name']} · {title}", detail=detail, nodes=[node], edges=[])


def _cut_position(task):
    cut = task.get("cut") or {}
    if cut.get("status") == "running":
        return "waiting", "裁剪与回读中", "等待本机进程回读独立副本，请勿重复派发。"
    if cut.get("status") == "failed":
        detail = cut.get("error") or "未取得有效裁剪结果。"
        return "blocked", "裁剪失败", detail + " 请核对源板与范围，修正后重试。"
    if cut.get("status") == "ready" and cut.get("verified") and cut.get("evidence"):
        return "waiting", "校验裁剪副本", "已完成原生回读，恢复工作并核实项目目录后自动进入叠层。"
    return "ready", "确认范围并裁剪", "请核对毫米坐标、共同平行段和回流范围，在工作台明确执行裁剪。"


def _config_position(task, config):
    if not config["ready"]:
        count = sum(len(items) for items in config.get("errors", {}).values())
        if config.get("preview"):
            return 0, "waiting", f"请核对 {count} 项提示，导入正式的 config.xml。"
        return 1, "blocked", f"XML 有 {count} 项待处理。请核对参数，保存后重新预检。"
    if task["stale"]:
        return 2, "waiting", "当前配置与已确认快照不同。请复核变更后再继续，历史判定保留。"
    return 2, "waiting", "预检通过，等待工程师确认配置快照。"


def _fmt_mil(value):
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def _norm_unit(value):
    if isinstance(value, str):
        key = value.strip().lower()
        if key == "mm":
            return "mm"
        if key in ("mil", "mils"):
            return "mil"
    return "mil"


def direction_context(task):
    """按当前作业和本轮回读显示方向，不把上次评分前的建议当作派发依据。"""
    phase = task["phase"]
    job = task.get("submission") or task.get("intent")
    trial = task.get("trial") or []
    active = phase == 4 and bool(job or trial)
    base = job.get("baseVersion") if job else task.get("resumeVersion")
    context = dict(active=active, baseVersion=base if phase == 4 else None,
                   version=job.get("version") if active and job else None, direction="")
    if active:
        context["direction"] = trial[0] if trial else ""
        change = (job or {}).get("adjustment") or task.get("adjustment") or {}
        label = {"antiPad": "Anti-pad 半径", "nfp": "NFP 直径"}.get(change.get("kind"))
        parts = change.get("perLayer") or [change]
        if change.get("kind") == "groundPatch":
            context["geometry"] = " / ".join(
                f"{p['layer']} · {change['groundNet']} 补铜 {p['lengthMil']:g} × {p['widthMil']:g} mil"
                for p in parts)
        if label and all(k in part for part in parts for k in ("layer", "beforeMil", "afterMil")):
            context["geometry"] = " / ".join(
                f"{part['layer']} · {label} {_fmt_mil(part['beforeMil'])} → {_fmt_mil(part['afterMil'])} "
                f"{_norm_unit(part.get('unit') if part.get('unit') is not None else change.get('unit', 'mil'))}"
                + (" · 加桥" if part.get("bridge") else "") for part in parts)
    elif phase != 5 and task.get("direction"):
        # 旧任务共用 direction 保存上轮建议和手动输入；仅展示本周期明确指定的方向。
        for event in reversed(task.get("history", [])):
            if event.get("cycleId", 1) != task.get("cycleId", 1):
                break
            title = event.get("title", "")
            if title == "调整方向":
                if event.get("detail") == task["direction"]:
                    context["direction"] = task["direction"]
                break
            if title.startswith(("第 ", "中断试调", "按新门限重评", "配置变更")):
                break
    return context


def _trial_position(task, trial):
    """提交时扣预算。旧版已取数记录也已扣过，两者都允许收尾。"""
    step = len(task["trial"])
    collected = step == len(trial) - 1
    pending = task.get("submission")
    charged = collected or bool(pending)
    used = task["used"]
    limit = task.get("frozenValues", {}).get("最大试调轮数")
    exhausted = limit is not None and used >= limit and not charged
    number = used if charged or exhausted else used + 1
    # A mock run has its own delivery ledger and never creates an engineering baseline.
    if not task.get("best") or not task.get("rounds"):
        return number, step, "waiting", "暂无正式评分基线。模拟计划请在任务总控查看，不可用于工程签收。"
    best = task["best"]["version"]
    if exhausted:
        return number, 0, "blocked", f"已用 {used} 轮，试调预算已用尽。请核对保留版 {best} 后归档或调整预算。"
    if collected and task["stale"]:
        return number, step, "waiting", f"配置已变更，本轮已取数。先按原快照 {task['frozen'][:8]} 登记，再复核新配置。"
    if collected:
        return number, step, "waiting", f"本轮已取数，请与保留版 {best} 比较并登记判定。"
    if step == 3:
        if task.get("intent"):
            return number, step, "waiting", _intent_detail(task)
        if not pending:
            if not task.get("adjustment"):
                return number, step, "blocked", "旧记录缺少结构化回读。先核对外部状态并中断未派发的旧方案，再登记完整证据。"
            return number, step, "waiting", "请先核实授权并登记派发意图。绑定外部提交编号时占一轮，补导出不重复计数。"
        note = f"配置已变更，按原快照 {task['frozen'][:8]} 收尾。" if task["stale"] else ""
        return number, step, "waiting", f"已登记 {pending['jobId']}，等待取数或记录中断。{note}"
    last = task["rounds"][-1]
    regrades = task.get("regrades") or []
    if (regrades and regrades[-1].get("cycleId", 1) == task.get("cycleId", 1)
            and regrades[-1].get("snapshot") == task["frozen"] and last["snapshot"] != task["frozen"]):
        detail = f"已按新门限重评，当前保留 {best}。请核对出发版。"
    elif last["number"] == 0:
        detail = f"基线 {last['version']} 已登记，请核对本轮出发版。"
    else:
        detail = f"第 {last['number']} 轮判定为「{last['decision']}」。当前保留版 {best}。"
    return number, step, "ready", detail


def _intent_detail(task):
    intent = task["intent"]
    warning = "当前 XML 已变化，尚未派发请先撤回计划，复核配置。" if task["stale"] else ""
    return (f"{intent['version']} 已登记派发意图，尚未绑定作业。断线先核实外部状态，切勿重复派发。"
            f"若已提交，按原快照 {intent['snapshot'][:8]} 绑定作业编号。确认未提交才可取消意图。{warning}")


def queue_position(task):
    """流程图和交接摘要共用的托管作业提示，不读队列或执行操作。"""
    job = task.get("intent") or task.get("submission")
    if not job or not job.get("queueManaged"):
        return None
    if task.get("intent"):
        return ("核对 JobQueue 回执",
                f"{job['version']} 的计划已由 JobQueue 托管。禁止手工绑定、撤回或重复派发。"
                "queueStatus 只读，via_queue.py sync 仅对账。工程师授权后 via_queue.py run 调度一次，via_queue.py run --watch 持续调度。")
    budget = "基线不占试调预算。" if task["phase"] == 3 else "试调已计一轮，不重复扣减。"
    detail = f"JobQueue 作业 {job['jobId']}。{budget}"
    terminal = job.get("queueTerminal")
    if terminal not in ("SUCCEEDED", "FAILED", "CANCELLED"):
        return ("等待 JobQueue 结果核验",
                detail + "queueStatus 只读，via_queue.py sync 仅对账。等待终态和结果核验，禁止重派、取数或中断。")
    if terminal != "SUCCEEDED" or job.get("queueMode") != "real":
        reason = {"FAILED": "作业失败", "CANCELLED": "作业已取消"}.get(terminal)
        reason = reason or ("已取回模拟结果" if job.get("queueMode") == "mock" else "引擎未核实")
        return "等待工程师记录中断", detail + reason + "，不能登记指标。仅由工程师在工作台人工记录中断（abort）。"
    action = "复核并登记基线" if task["phase"] == 3 else (
        "对比保留版并登记判定" if len(task["trial"]) == 4 else "复核并登记取数")
    return action, detail + f"真实结果已取回，请按原快照 {task['frozen'][:8]} {action}。"


def _nodes(labels, substeps, task, focus, step, imported):
    nodes = []
    archived = focus == 5
    if archived:
        # 可从任一步结束。只用当前审模周期的有效证据，不能把历史轮次当成已完成。
        complete = (imported or len(task["steps"]) == len(substeps[0]), task.get("signed"),
                    task["frozen"], task["best"], task["best"] and task["rounds"][-1]["number"] > 0)
    for phase, (key, label, names) in enumerate(zip(STAGES, labels, substeps)):
        if phase == focus:
            state = "current"
        elif phase == 1 and imported:
            state = "skipped"
        elif archived:
            state = "done" if complete[phase] else "skipped"
        else:
            state = "done" if phase < focus else "pending"
        steps = []
        for i, (sid, title) in enumerate(zip(STEP_IDS[phase], names)):
            sub = state
            if state == "current" and i != step:
                sub = "done" if i < step else "pending"
            if phase == 0 and imported:
                sub = "skipped"
            elif phase == 0 and archived and i < len(task["steps"]):
                sub = "done"
            steps.append(dict(id=f"{key}.{sid}", label=title, state=sub))
        nodes.append(dict(id=key, phase=phase, label=label, state=state, steps=steps))
    return nodes


def _edges(nodes, imported, stop):
    # 仅在当前路径叠加前向分支。返工与新一轮重定位当前节点，不增加指向前驱的环。
    jumps = {}
    if imported:
        jumps[0] = (2, "沿用签收版")
    if stop is not None and (stop < 4 or nodes[4]["state"] == "skipped"):
        jumps[stop] = (5, "提前归档")
    edges = []
    for start in range(5):
        end, label = jumps.get(start, (start + 1, ""))
        if nodes[start]["state"] == "skipped" and start not in jumps:
            continue
        edges.append({"from": STAGES[start], "to": STAGES[end],
                      "state": nodes[end]["state"], "label": label})
    return edges


def project(task, config, phases, modeling, trial, interruption=None):
    if not task:
        return None
    substeps = (modeling, ("审模通过或返工",), ("导入 XML", "核对参数", "确认配置"),
                ("登记基线",), trial, ("交付归档",))
    focus = task["phase"]
    if (task["stale"] and not task.get("submission") and not task.get("intent")
            and focus in (3, 4) and len(task["trial"]) != len(trial) - 1):
        focus = 2
    step = 0
    number = stop = None
    if focus == 0:
        step = len(task["steps"])
        status = "ready"
        detail = (
            "指定已裁剪的局部工程，或从项目首页导入源板。",
            "导入该板次的叠层 XML，核对层序、材料与出线层。",
            "填写信号和地孔的主钻刀径，选择背钻方向并填写刀径、目标层与残桩。",
            "选择局部电源铜皮的处理方式，核对参考网络和连通性。",
            "按实际接触结构选择 BGA 焊球或 Bump 凸点，补齐尺寸和参考地。",
            "核对差分阻抗、参考层与切边，指定走线端口处理方式。",
            "应用求解设置，核对 Setup、Sweep 和端口配对，Validate 后送审。"
        )[step]
        if step == 1 and (task.get("cut") or {}).get("autoVerified"):
            detail = "局部副本已自动回读。请导入叠层 XML，在任务的 modeling 目录建立工作副本。"
        if task.get("returned"):
            detail = f"{task['returned']} 已退回返工。请复核受影响的步骤，使用新版号送审。"
    elif focus == 1:
        status, detail = "waiting", f"请打开 {task['version']} 的 AEDT 工程，检查切边、扇出、回流及端口。点击「审模通过」或退回返工。"
    elif focus == 2:
        if task["trial"]:
            number = task["used"] + 1
            step, status = 1, "blocked"
            detail = (f"第 {number} 轮停在「{trial[len(task['trial'])]}」。"
                      "请恢复原配置继续，或先记录本轮中断，再确认新配置。")
        else:
            step, status, detail = _config_position(task, config)
    elif focus == 3:
        number = 0
        status = "waiting"
        if task.get("intent"):
            detail = _intent_detail(task)
        elif task.get("submission"):
            detail = (f"第 0 轮已登记 {task['submission']['jobId']}，按原快照 {task['frozen'][:8]} 取数或中断，"
                      "不占试调预算，请勿重复派发。")
        else:
            detail = "交给 Agent 自动跑第 0 轮、登记基线并优化至归档。第 0 轮不占试调预算。已有可信结果也可手动补录。"
    elif focus == 4:
        number, step, status, detail = _trial_position(task, trial)
    else:
        stop = task["history"][-1]["phase"]
        status, detail = "archived", f"从「{phases[stop]}」结束，记录已归档。"
    imported = bool(task.get("signed") and not task["steps"])
    nodes = _nodes(phases, substeps, task, focus, step, imported)
    current = nodes[focus]
    item = current["steps"][step]
    if focus == 3 and task.get("intent"):
        item.update(id="baseline.submit", label="核对并登记基线提交")
    if focus == 4 and step == 3:
        if task.get("submission"):
            item["label"] = "已提交，待取数"
        elif task.get("intent"):
            item.update(id="trial.submit", label="核对并登记外部提交")
        else:
            item.update(id="trial.prepare", label="登记派发意图" if status != "blocked" else "待补回读证据")
    if focus == 0 and step == 0 and task.get("boardId"):
        status, item["label"], detail = _cut_position(task)
    managed = queue_position(task)
    if managed:
        item["label"], detail = managed
    if focus in (3, 4) and (task.get("automation") or {}).get("state") == "running":
        if task.get("submission"):
            item["label"] = "自动核对作业与取数"
            detail = "Agent 跟踪原作业 " + task["submission"]["jobId"] + "，核实同一解后自动计分。请勿重复提交。"
        elif task.get("intent"):
            item["label"] = "自动核对与派发"
            detail = "Agent 将核对并推进本轮唯一作业。可暂停后续步骤或接手。"
        else:
            item["label"] = "自动试调"
            detail = "Agent 从 " + task["resumeVersion"] + " 的独立副本继续，达到目标或用尽预算后自动归档。"
    headline = f"{phases[focus]} · {item['label']}"
    if focus == 4:
        headline = "试调预算已用尽" if status == "blocked" and step == 0 else f"第 {number} 轮 · {item['label']}"
    elif focus == 5:
        headline = "交付归档 · 已归档"
    if task["mode"] in ("paused", "manual") and focus != 5:
        status = task["mode"]
        detail = ("工作已暂停。" if status == "paused" else "工程师已接手。") + "恢复后再继续。" + detail
    if interruption:
        item["label"] = "本机求解中断"
        headline = f"第 {number} 轮 · 本机求解中断"
        detail = interruption["reason"] + "。可先核对原单，或一键解除中断。"
    return dict(current=current["id"], currentStep=item["id"], status=status,
                headline=headline, detail=detail, round=number, nodes=nodes,
                edges=_edges(nodes, imported, stop), trialContext=direction_context(task))
