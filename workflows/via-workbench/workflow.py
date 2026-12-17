"""工作台记录与任务切换。原生导入和裁剪由独立进程执行。"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
import hashlib
import json
import re
from pathlib import Path
import sys
import tempfile
import uuid

import board_jobs
import boards
import configs
from dag import board_progress, project
from evidence import evidence, require, text
from scoring import record, regrade

PHASES = ["初始建模", "人工审模", "配置预检", "第 0 轮基线", "逐轮优化", "交付归档"]
MODELING = ["局部裁剪", "叠层与材料", "孔径与背钻", "局部电源铜皮", "器件端口", "走线端口", "求解设置"]
TRIAL = ["判断方向", "方案预览", "修改与回读", "求解与取数", "对比与决定"]


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(t, title, details):
    t["history"].append(dict(time=now(), title=title, detail=details, phase=t["phase"]))


def create(body, context=False):
    fields = {"name":"任务名称","refdes":"器件位号","interface":"器件界面","p":"P 网络",
              "n":"N 网络","model":"工程位置","version":"版本","design":"设计名","route":"出线层","pins":"引脚"}
    t = {k: text(body, k, label, k in ("route","design","pins","model","version")) for k,label in fields.items()}
    require(t["p"] != t["n"], "P 和 N 必须是两条不同的网络")
    require(not re.search(r"[\s,，、;；/|+&]", t["refdes"]), "每个任务请只填写一个器件位号")
    for k in ("refdes", "p", "n", "interface"):
        evidence(t, k, fields[k])
    require(all(not re.search(r"[,，、;；\r\n]", t[k]) for k in ("p", "n")), "每个极性请只填写一个网络")
    t.update(id=uuid.uuid4().hex[:14], phase=0, mode="active", history=[], steps=[], rounds=[],
             trial=[], best=None, observation=None, frozen="", used=0, submission=None, attempts=[], regrades=[], roundStart=0, resumeVersion=None,
             checks=[], layers=[], direction="")
    approved = context and body.get("verified") is True
    if approved:
        for key in ("layers","checks","sha256"):
            if key in body:
                t[key] = body[key]
        t["local"] = True
    if approved or (not context and body.get("reviewed") is True):
        require(t["model"] and t["version"], "请指定已签收模型及版本")
        t.update(phase=2, signed=t["version"])
        evidence(t, "model", "签收工程位置")
        evidence(t, "version", "签收版本")
        if approved:
            check_source(t, Path(t["model"]))
        t["verification"] = "digest" if approved else "manual"
        log(t, "导入已审模型", "已核对本地签收记录和文件摘要" if approved else evidence(body, "evidence", "签收依据"))
    else:
        log(t, "建立任务", t["refdes"] + " · " + t["interface"] + " · 单个器件区域")
    return t


def create_target(board, index, body):
    selected = boards.selection(index, body)
    # 目标的网名和引脚已匹配索引，不能同时传入用户自填的工程位置和签收信息。
    fields = {k: body.get(k, "") for k in ("name", "p", "n", "refdes", "interface", "route")}
    task = create(dict(fields, design=index["design"], pins=f"{selected['pPin']} / {selected['nPin']}"))
    task.update(boardId=board["id"], project=board["project"], sourceFilename=board["filename"],
                sourceSha256=board["sha256"], cut=None, cutHistory=[], **selected)
    return task


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check_source(task, model):
    digests = task.get("sha256")
    if not digests and not task.get("local"):
        return
    require(model and isinstance(digests, dict) and digests, "本地签收记录缺少文件摘要，请重新核实。")
    root = model.resolve().parent
    checked = set()
    for name, digest in digests.items():
        path = (root / name).resolve()
        require(path.is_relative_to(root) and path.is_file() and sha(path) == digest,
                "签收模型文件有变化，请重新审模")
        checked.add(path)
    require(model.resolve() in checked, "缺少签收工程本身的校验摘要")


def project_model(value, project_root):
    """Only explicitly trusted, local project directories participate in discovery."""
    if not value or not project_root:
        return None
    candidate = Path(value)
    if (not candidate.is_absolute() or value.startswith(("//", "\\\\")) or
            ".." in candidate.parts or not candidate.is_relative_to(project_root)):
        return None
    try:
        if not candidate.name or candidate.name == ".":
            return None
        target = candidate.resolve()
        if target.is_relative_to(project_root) and target.is_file():
            return target
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def migrate_task(t):
    """Derive missing continuation state without inventing a submission or changing history."""
    if "roundStart" not in t:
        start = len(t["rounds"])
        if t["best"]:
            start = next((i for i in range(start - 1, -1, -1) if t["rounds"][i]["number"] == 0), start)
        t["roundStart"] = start
    if "resumeVersion" not in t:
        t["resumeVersion"] = (t["rounds"][-1]["version"] if t["observation"] and t["rounds"]
                              else (t["best"] or {}).get("version"))
    t.setdefault("attempts", [])
    t.setdefault("submission", None)
    t.setdefault("regrades", [])


def submit(t, body):
    require(len(t["trial"]) == 3 and not t["submission"], "请在修改回读后登记一次外部提交")
    require(t["used"] < t["frozenValues"]["最大试调轮数"], "试调预算已用尽")
    job = evidence(body, "jobId", "本任务唯一的外部提交编号")
    version = evidence(body, "version", "候选版号")
    detail = evidence(body, "detail", "外部提交依据")
    require(not any(a["jobId"] == job for a in t["attempts"]), "该提交已记账，请勿重复提交")
    require(version not in (t.get("signed"), t["best"]["version"])
            and not any(x["version"] == version for x in t["rounds"][t["roundStart"]:]),
            "请保留签收版和已评估版本，给候选使用独立版号")
    t["used"] += 1
    t["submission"] = dict(jobId=job, version=version, baseVersion=t["resumeVersion"],
                           detail=detail, number=t["used"], time=now(), snapshot=t["frozen"])
    t["attempts"].append(dict(t["submission"], status="submitted", steps=list(t["trial"])))
    log(t, f"第 {t['used']} 轮 · 登记提交 {job}", f"{version} · {detail}")


def close_attempt(t, status, detail):
    if t.get("submission"):
        t["attempts"][-1].update(status=status, closedAt=now(), outcome=detail)
        t["submission"] = None


def confirm(t, c):
    values = c["values"]
    policy = {k: x for k, x in values.items() if k not in ("最大试调轮数", "回退等待轮数")}
    if t["frozen"] and t["frozen"] != c["snapshot"]:
        old = t.get("policy") or {}
        changes = {k for k in old.keys() | policy.keys() if old.get(k) != policy.get(k)}
        if changes and t["phase"] == 4 and t["best"] and changes <= {
                "主频段门限", "主频段比较符", "高频段门限", "高频段比较符"}:
            regrade(t, c)
        elif changes:
            t.update(best=None, observation=None, phase=3, resumeVersion=None, roundStart=len(t["rounds"]))
            log(t, "配置变更", "保留历史，按新配置重新核实范围、几何与基线，已有可比证据可复用。")
    t.update(frozen=c["snapshot"], frozenValues=values, phase=max(3, t["phase"]), policy=policy)
    if t["observation"] is not None:
        left = min(t["observation"], values["回退等待轮数"], values["最大试调轮数"] - t["used"])
        if left <= 0:
            t.update(observation=None, resumeVersion=t["best"]["version"])
        else:
            t["observation"] = left
    log(t, "确认配置 " + t["frozen"][:8], "已记录当前配置文件，未启动求解")


class Workbench:
    def __init__(self, root: Path, context: Path | None = None, *, project_root: Path | None = None):
        self.project_root = project_root.resolve() if project_root else None
        require(not self.project_root or (self.project_root.is_dir() and self.project_root.parent != self.project_root),
                "请选择具体的可信工程目录")
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.file = self.root / "workbench.json"
        if not self.file.exists():
            db = dict(revision=0, current=None, tasks={}, boards={}, boardId=None)
            if context:
                t = create(json.loads(Path(context).read_bytes()), context=True)
                db["tasks"][t["id"]] = t
                db["current"] = t["id"]
            self.write(db)

    def read(self):
        db = json.loads(self.file.read_bytes())
        db.setdefault("boards", {})
        db.setdefault("boardId", None)
        for task in db["tasks"].values():
            migrate_task(task)
        return db

    def refreshed(self):
        db = self.read()
        if board_jobs.refresh(self.root, db):
            db["revision"] += 1
            self.write(db)
        return db

    def write(self, db):
        with tempfile.NamedTemporaryFile(dir=self.root,delete=False) as f:
            f.write(json.dumps(db,ensure_ascii=False,indent=2,allow_nan=False).encode("utf-8"))
        Path(f.name).replace(self.file)

    def locations(self, t):
        model = (Path(t["model"]) if t.get("local") and t["model"]
                 else project_model(t.get("model"), self.project_root) if t.get("signed") else None)
        return self.root / "tasks" / t["id"], model

    def state(self):
        db = self.refreshed()
        task = db["tasks"].get(db["current"])
        board = db["boards"].get(db["boardId"])
        c = {}
        if task:
            folder, model = self.locations(task)
            c = configs.inspect_config(folder, model)
            task["directory"] = str(folder)
            task["projectConfigAllowed"] = model is not None
            task["stale"] = bool(task["frozen"] and (not c["ready"] or c["snapshot"] != task["frozen"]))
        return dict(revision=db["revision"], task=task, config=c, phases=PHASES, modeling=MODELING, trialSteps=TRIAL,
                    dag=project(task, c, PHASES, MODELING, TRIAL) if task else board_progress(board),
                    board=board, boards=list(db["boards"].values()),
                    tasks=[{k:t.get(k) for k in ("id","name","phase","mode","version","boardId",
                                                 "p","n","refdes","interface")}
                           for t in db["tasks"].values()])

    def act(self, body):
        db = self.refreshed()
        require(type(body) is dict and type(body.get("revision")) is int and db["revision"] == body.get("revision"), "记录已更新，请刷新后重试")
        op = body.get("action")
        if op in ("boardOpen", "boardHome"):
            board_id = None
            if op == "boardOpen":
                board_id = text(body, "boardId", "源板")
                require(board_id in db["boards"], "找不到这版源板")
            db.update(boardId=board_id, current=None)
        elif op in ("boardBegin", "boardChunk", "boardFinish", "boardRetry", "boardCut"):
            if op == "boardCut":
                self.edit_region(db, body)
            result = board_jobs.action(self.root, db, body)
            if result is not None:
                return result
        elif op == "boardBox":
            self.edit_region(db, body)
        elif op in ("boardSearch", "boardPins", "boardTarget"):
            board = self.selected_board(db, body)
            require(board["status"] == "ready", "请等待源板导入和索引回读成功")
            index = board_jobs.load_index(self.root, board)
            if op != "boardTarget":
                query = boards.search if op == "boardSearch" else boards.pair
                return dict(revision=db["revision"], **query(index, body))
            t = create_target(board, index, body)
            db["tasks"][t["id"]] = t
            db["current"] = t["id"]
        elif op == "new":
            t = create(body)
            db["tasks"][t["id"]] = t
            db.update(current=t["id"], boardId=None)
        elif op == "select":
            target = text(body,"id","任务")
            require(target in db["tasks"], "找不到这个任务")
            db["current"] = target
            db["boardId"] = db["tasks"][target].get("boardId")
        else:
            require(db["current"] and body.get("id")==db["current"], "请重新选择任务")
            task = db["tasks"][db["current"]]
            if task.get("boardId"):
                require(task["boardId"] == db["boardId"] == body.get("boardId", db["boardId"]),
                        "任务和源板不一致，请重新选择任务")
                if op == "step" and task["phase"] == 0 and not task["steps"]:
                    boards.check_binding(task, self.selected_board(db, task))
            self.change(task, body, op)
        db["revision"] += 1
        self.write(db)
        return self.state()

    @staticmethod
    def selected_board(db, body):
        board_id = text(body, "boardId", "源板")
        require(board_id == db["boardId"] and board_id in db["boards"], "请重新选择当前源板")
        return db["boards"][board_id]

    def edit_region(self, db, body):
        board = self.selected_board(db, body)
        task = db["tasks"].get(db["current"])
        require(task and body.get("id") == task["id"], "请重新选择当前目标")
        index = board_jobs.load_index(self.root, board)
        bbox = boards.check_edit(task, board, index, body)
        if body["action"] == "boardBox":
            boards.reset_cut(task)
            task["bbox"] = bbox
            log(task, "调整裁剪框", f"{bbox} mm")

    def change(self,t,b,op):
        phase = t["phase"]
        folder, model = self.locations(t)
        require(phase != 5, "任务已归档，可导出历史记录")
        if op == "note":
            log(t,"工作备注",text(b,"detail","备注"))
            return
        if op in ("pause","manual","resume"):
            require((op=="resume") == (t["mode"]!="active"), "当前状态不支持此操作")
            detail = text(b, "detail", "交接或复核说明", t["mode"]!="manual")
            t["mode"] = {"pause":"paused","manual":"manual","resume":"active"}[op]
            log(t, {"pause":"暂停后续","manual":"工程师接手","resume":"恢复工作"}[op],detail or PHASES[phase])
            return
        require(t["mode"]=="active","暂停或接手期间请先恢复工作")
        if op == "direction":
            t["direction"] = text(b,"detail","调整方向")
            log(t,"调整方向",t["direction"])
        elif op == "step" and phase==0:
            i = len(t["steps"])
            detail = evidence(b,"detail","实际结果与证据")
            if i == 0 and t.get("boardId"):
                t["model"] = boards.accepted_model(folder, t, sha)
            if i==6:
                require(b.get("validated") is True,"核实配对和 Validate 结果再提交审模")
                require(evidence(b,"version","送审版本") != t.get("returned"), "返工后请给出新的送审版本号")
                t.update(model=evidence(b,"model","模型位置"), version=b["version"].strip(),
                         verification="manual", local=False, sha256={})
            t["steps"].append(detail)
            log(t,MODELING[i],detail)
            if i==6:
                t["phase"]=1
        elif op == "approve" and phase==1:
            t.update(phase=2,signed=t["version"])
            log(t,"签收 "+t["version"],evidence(b,"detail","签收依据"))
        elif op == "return" and phase in (1,2,3,4):
            require(not t["submission"] and len(t["trial"]) != 4, "请先收尾已提交试调或登记中断，再退回建模")
            i = b.get("step")
            require(type(i) is int and 0<=i<7,"请选择返工步骤")
            log(t,"退回 "+MODELING[i],text(b,"detail","返工原因"))
            if i == 0 and t.get("boardId"):
                boards.reset_cut(t)
                t["model"] = ""
            if t["trial"]:
                log(t,"中断当前试调"," / ".join(t["trial"]))
            t.update(phase=0, returned=t["version"], steps=(t["steps"] or ["沿用此前签收记录"]*7)[:i], frozen="",signed="",
                     best=None, trial=[],observation=None, layers=[],checks=[],sha256={},local=False,
                     roundStart=len(t["rounds"]), resumeVersion=None, frozenValues={}, policy={}, verification=None)
        elif op=="upload" and phase>=2:
            require(not t["trial"],"先收尾本轮或记录中断，再替换配置")
            raw = base64.b64decode(text_filename_data(b),validate=True)
            c = configs.import_config(folder, text(b,"filename","配置文件名"), raw, model=model)
            log(t,"导入配置","预检通过" if c["ready"] else "待补充字段")
        elif op=="freeze" and phase>=2:
            require(not t["trial"],"先处理本轮未完成的步骤")
            config = configs.inspect_config(folder,model)
            require(config["ready"] and config["hash"] == b.get("hash"), "配置文件已变化或仍有缺项，请重新检查")
            check_source(t,model)
            c = configs.freeze_config(folder, model, expected_hash=b["hash"])
            require(c["ready"] and c["snapshot"] and c["hash"]==b.get("hash"),"配置文件有变化，请刷新")
            confirm(t, c)
        elif op == "abort" and phase == 4 and t["trial"]:
            reason = evidence(b, "detail", "中断原因")
            log(t, "中断试调", " / ".join(t["trial"]) + " · " + reason)
            close_attempt(t, "aborted", reason)
            t.update(trial=[], observation=None, resumeVersion=t["best"]["version"])
        elif op in ("record", "step", "submit") and phase in (3, 4):
            check_source(t, model)
            # 已提交和旧版已取数的轮次保留原快照。变更从下一轮起生效。
            if phase == 4 and (t["submission"] or len(t["trial"]) == 4):
                c = {"values": t["frozenValues"], "snapshot": t["frozen"]}
            else:
                c = configs.inspect_config(folder, model)
                require(c["ready"] and c["snapshot"] == t["frozen"], "配置有变化，请复核后继续")
            if op == "record":
                evidence(b, "result", "结果与时域判断")
                record(t, b, c)
                close_attempt(t, "recorded", t["rounds"][-1]["decision"])
            elif op == "submit":
                require(phase == 4, "请先登记可信的第 0 轮基线")
                submit(t, b)
            else:
                i = len(t["trial"])
                require(phase == 4 and i < 4, "请按当前阶段登记")
                if i == 3:
                    require(t["submission"], "请先登记外部提交及作业编号，再登记取数")
                else:
                    require(t["used"] < c["values"]["最大试调轮数"], "试调预算已用尽")
                detail = evidence(b, "detail", "步骤依据")
                t["trial"].append(detail)
                if i == 3:
                    t["attempts"][-1].update(status="collected", collection=detail)
                log(t, TRIAL[i], detail)
        elif op=="finish":
            require(not t["trial"], "先收尾本轮或记录中断")
            require((t.get("cut") or {}).get("status") != "running", "请等裁剪回读完成后再归档")
            log(t,"结束并归档",text(b,"detail","结论或停止原因"))
            t["phase"]=5
        else:
            raise ValueError("当前阶段不支持这项操作")


def text_filename_data(b):
    raw=b.get("data")
    require(isinstance(raw,str) and len(raw) <= 5600000, "上传的配置文件过大或格式不正确")
    return raw


if __name__=="__main__":
    # 读取状态可能接收后台完成的结果，命令行与两种服务宿主共用同一记录锁。
    from serve import record_lock

    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    params=parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    with record_lock(params.root.resolve()):
        state = Workbench(params.root).state()
    print(json.dumps(state,ensure_ascii=False,indent=2))
