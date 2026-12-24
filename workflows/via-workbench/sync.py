"""本机工作台的 Agent 入口，只同步工作记录，不执行模型操作。"""
import argparse
import http.client
import json
from pathlib import Path
import sys

from dag import queue_position
from agent_run import ACTIONS, REFLECTION_RULE
from scoring import current_rounds


def call(port, body=None, *, memory=False):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        if body is None:
            conn.request("GET", "/api/state")
        else:
            raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            headers = {"Content-Type":"application/json"}
            if memory:
                headers["X-Via-Workbench"] = "1"
            conn.request("POST", "/api/memory" if memory else "/api/action", body=raw, headers=headers)
        response = conn.getresponse()
        state = json.loads(response.read())
        if response.status != 200:
            raise ValueError(state.get("error", "读取工作台失败"))
        return state
    finally:
        conn.close()


def _comparison(t):
    """只交接本次审模和工况下可比较的记录，保留原判定和最近重评的区别。"""
    cycle = t.get("cycleId", 1)
    rounds = [r for r in current_rounds(t) if r.get("cycleId", 1) == cycle] if t["best"] else []
    last = rounds[-1] if rounds and rounds[-1]["number"] else None
    best = t["best"]["version"] if t["best"] else None
    last_trial = last["version"] if last else None
    resume = t.get("resumeVersion") if best else None
    if not resume:
        resume = last_trial if t["observation"] and last else best
    # 回退再试时，实际出发版可能既不是上一轮，也不是当前保留版。
    versions = {best, resume, *(r["version"] for r in rounds[-2:])}
    if last:
        versions.update((last.get("baseVersion"), last.get("comparedVersion")))
    if t.get("submission"):
        versions.add(t["submission"].get("baseVersion"))
    selected = [r for r in rounds if r["version"] in versions]
    regrade = None
    if t.get("regrades"):
        previous = t["regrades"][-1]
        # 重评失败时可能没有可用的保留版，仍需交接当前配置的证据缺口。
        if (previous.get("cycleId", 1) == cycle
                and previous.get("roundStart", 0) == t.get("roundStart", 0)
                and previous["snapshot"] in (t["frozen"], (t["best"] or {}).get("gradedSnapshot"))):
            regrade = {**previous, "results": [r for r in previous["results"] if r["version"] in versions]}
    return dict(best=best, lastTrial=last_trial, resumeVersion=resume,
                rounds=selected, lastRegrade=regrade)


def _config_hint(t, config):
    if config.get("preview"):
        if t.get("projectConfigAllowed"):
            return "当前仅预览示例。请核对任务目录和已授权的工程同目录中的 config.xml，或在网页导入已有文件。"
        return ("当前仅预览示例。工作台未获工程目录访问权限。助手仅在另获授权后检查工程同目录的 "
                "config.xml，也可请工程师在网页导入已有文件，核实后再补缺项。")
    if not config.get("ready"):
        return "请先核对当前 XML 的预检错误。"
    hint = "当前 XML 已通过预检，配置确认由工程师完成。"
    warnings = [str(w).strip() for w in (config.get("warnings") or []) if str(w).strip()]
    if warnings:
        hint += " 非阻断提示：" + "；".join(warnings)
    return hint


def summary(state):
    t = state["task"]
    info = dict(revision=state["revision"], tasks=[])
    for key in ("caseId", "workspaceRevision", "ownsClaim", "owner"):
        if key in state:
            info[key] = state[key]
    dag = state.get("dag")
    if dag:
        info["dag"] = {key: dag[key] for key in
                       ("current", "currentStep", "status", "headline", "detail", "round")}
    board = state.get("board")
    if board:
        info["board"] = {k: board.get(k) for k in (
            "id", "project", "projectPath", "name", "filename", "size", "sha256", "status", "error",
            "aedb", "design", "netCount", "pinCount", "bounds")}
    if not t:
        if board and dag:
            info.update(stage="源板", next=dag["detail"])
        elif state.get("boards"):
            info.update(stage="项目首页", next="请选择一个源板或已有任务后再登记。")
        return info
    if not state.get("caseId"):
        row = next((r for r in state.get("cases", []) if r["id"] == t["id"]), None)
        if row:
            info["caseRevision"] = row["revision"]
    if t.get("boardId"):
        info.update({k: t.get(k) for k in (
            "boardId", "sourceFilename", "sourceSha256", "pPin", "nPin", "anchorPins", "bbox", "cut")})
        info["unit"] = "mm"
    phase = t["phase"]
    info["tasks"] = [{k: t[k] for k in ("id", "name", "phase", "mode", "version")}]
    info.update({k: t.get(k) for k in (
        "id", "name", "taskFolder", "project", "projectPath", "storageError", "mode", "refdes", "interface", "p", "n", "pins", "route",
        "model", "version", "design", "signed", "verification", "returned", "steps", "checks", "trial", "traceWidthMm",
        "direction", "cycleId", "intent", "adjustment", "frozenHash", "directory", "stale", "used", "observation", "submission", "frozen", "frozenValues"
    )})
    if t.get("impedance"):
        info["impedance"] = {k: v for k, v in t["impedance"].items() if not k.endswith("PathIds")}
    if phase == 0 and state.get("nativePlan"):
        info["nativePlan"] = state["nativePlan"]
    if state.get("modelPlan"):
        info.update({k: t.get(k) for k in ("modelInputs", "modelInputsSha256", "stackupFile", "modelInputHash")})
        info["modelPlan"] = {k: state["modelPlan"][k] for k in
                             ("ready", "readyKeys", "nextKey", "issues", "xmlPath", "boardSignalCount", "stackupCounts")
                             if k in state["modelPlan"]}
    info.update(_comparison(t))
    if phase == 4 and state.get("resourceRoot"):
        info["resourceRoot"] = state["resourceRoot"]
    if state.get("tdrPlan") and not state.get("autoNext"):
        info["tdrPlan"] = state["tdrPlan"]
    if dag and dag.get("trialContext"):
        context = dag["trialContext"]
        info["direction"] = context["direction"]
        if phase == 4:
            info["trialContext"] = context
    if phase in (3, 4, 5):
        info["reflectionRule"] = REFLECTION_RULE
    def same_cycle(entry):
        return entry.get("cycleId", 1) == t.get("cycleId", 1)

    active_history = [entry for entry in t["history"] if same_cycle(entry)]
    info.update(stage=state["phases"][phase], latest=active_history[-3:],
                layerNames=[layer["name"] for layer in t.get("layers", []) if isinstance(layer, dict) and "name" in layer],
                lastAttempt=next((x for x in reversed(t.get("attempts", [])) if same_cycle(x)
                                  and x.get("roundStart", 0) == t.get("roundStart", 0)), None),
                projectConfigAllowed=bool(t.get("projectConfigAllowed")), config=state["config"],
                configHint=_config_hint(t, state["config"]))
    if phase == 0 and state.get("modelPlan"):
        info["configHint"] = ("建模只看 modelInputs、stackupFile 和 modelPlan，按当前步骤补齐缺项。"
                              "第 5 步按 component.kind 选择 BGA 焊球或 Bump 凸点，保留器件原类型，勿从位号或目标界面推断。"
                              "建模 step 需附真实回读和当前 modelInputHash（如有）。Validate 后等待审模，禁止求解。")
        if t.get("modelInputs", {}).get("setup", {}).get("mode") == "serdes112g":
            info["configHint"] += ("端口配对后调用 fast_setup.apply 应用内置 112G SerDes 预设，无需索要设置。"
                                   "已有设置冲突时停止，不覆盖。保存重开后核对设置。")
    if t.get("signed"):
        info["signoff"] = next((entry for entry in reversed(active_history)
                               if entry["title"].startswith(("签收 ", "导入已审模型"))), None)
        if t.get("verification") == "reviewed":
            info["reviewNote"] = "已签收工程师手改后的模型。后续使用签收版。原建模回读与 Validate 仅对应生成版。"
    managed = queue_position(t)
    if managed:
        info["configHint"] = managed[1]
    elif t.get("intent"):
        info["configHint"] = "待核实外部派发。先查实际作业，禁止重复提交。按原快照绑定作业编号或确认未派发后中断。"
    elif t.get("submission") and phase == 3:
        info["configHint"] = "基线已提交，不占试调预算。核实外部作业后按原快照登记，勿重复提交。"
    elif t.get("submission") or len(t["trial"]) == 4:
        info["configHint"] = "本轮已经计入预算，按提交时的 frozen 和 frozenValues 收尾，不要重复提交。" + info["configHint"]
    if dag:
        node = next(n for n in dag["nodes"] if n["id"] == dag["current"])
        if node["phase"] != phase:
            info.update(recordedStage=info["stage"], stage=node["label"])
        if dag["status"] in ("waiting", "ready"):
            info["next"] = next(s["label"] for s in node["steps"] if s["id"] == dag["currentStep"])
        if dag["currentStep"] == "model.cut" and t.get("boardId") and t["mode"] == "active":
            info["next"] = dag["detail"]
    elif managed:
        if t["mode"] == "active":
            info["next"] = managed[0]
    elif phase == 0:
        info["next"] = state["modeling"][len(t["steps"])]
    elif phase == 4:
        info["next"] = state["trialSteps"][len(t["trial"])]
    if t.get("storageError"):
        info["next"] = "请恢复项目目录后刷新，暂停模型操作。"
    if info.get("nativePlan", {}).get("interrupted"):
        info["configHint"] = "快速建模中断。请先用 build_diagnostics.py 核对现场，禁止自动清锁、重复启动或逐步登记。"
    elif info.get("nativePlan", {}).get("running"):
        info["configHint"] = "快速建模进行中，请等待回执，禁止重复启动或逐步登记。"
    elif info.get("nativePlan", {}).get("available"):
        info["configHint"] = "使用 via_workbench_build 一次完成建模、回读及 Validate，随后等待人工审模。禁止求解。"
    if phase in (3, 4, 5) and not state.get("caseId"):
        info["roundStart"] = t.get("roundStart", 0)
        info["setup"] = t.get("modelInputs", {}).get("setup")
        if state.get("autoNext") and t.get("automation", {}).get("state") != "interrupted":
            info.update(automation=t["automation"], autoNext=state["autoNext"], plotSources=state["plotSources"],
                        next=state["autoNext"]["detail"], configHint="单案自动流程仅按本次授权和原冻结配置继续。")
        if state.get("localInterruption"):
            info.update(next=state["dag"]["detail"], configHint="工程师可在工作台一键解除中断。不要代为接手、清锁或重投。")
    return info


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port",type=int,default=8770)
    p.add_argument("--full",action="store_true",help="读取含几何和历史的完整状态")
    p.add_argument("--event",type=Path,help="记录本次事件，必须携带上次读取的 revision 与 id")
    p.add_argument("--memory", type=Path, help="本案候选查询、锁定或纠偏列表，使用 caseRevision")
    a=p.parse_args()
    try:
        require_action=("step","note","prepare","submit","record","abort", *ACTIONS)
        body=None
        if a.memory:
            body=json.loads(a.memory.read_bytes())
            if (a.event or not isinstance(body,dict) or "claimKey" in body or
                    body.get("action") not in ("memoryQuery","memoryLock","correctionList")):
                p.error("请单独提交允许的记忆操作")
            print(json.dumps(call(a.port,body,memory=True),ensure_ascii=False,indent=2))
            return
        if a.event:
            body=json.loads(a.event.read_bytes())
            if not isinstance(body,dict) or body.get("action") not in require_action:
                p.error("仅支持工作记录和已授权单案自动优化，审模与配置确认由工程师完成")
            current = call(a.port)
            task = current["task"]
            if (not task or body.get("id") != task["id"] or body.get("revision") != current["revision"]
                    or task["mode"] != "active" or task["phase"] == 5):
                p.error("任务已变化、暂停、接手或归档，请重新读取后再登记")
            if body["action"] == "abort" and (task.get("submission") or {}).get("queueManaged"):
                p.error("请由工程师在工作台人工记录托管作业中断")
        state=call(a.port,body)
        print(json.dumps(state if a.full else summary(state),ensure_ascii=False,indent=2))
    except (ValueError, OSError, http.client.HTTPException) as e:
        p.error(f"请检查本机工作台状态与操作内容。{e}")


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
