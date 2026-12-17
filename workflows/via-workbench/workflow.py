"""工作台持久化。只记录给定的工程证据，不调用 AEDT。"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile
import uuid

import configs
from dag import project

PHASES = ["初始建模", "人工审模", "配置预检", "第 0 轮基线", "逐轮优化", "交付归档"]
MODELING = ["局部裁剪", "叠层与材料", "孔径与背钻", "局部电源铜皮", "器件端口", "走线端口", "求解设置"]
TRIAL = ["判断方向", "方案预览", "修改与回读", "求解与取数", "对比与决定"]


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def text(body, key, label, optional=False):
    s = body.get(key, "")
    require(isinstance(s, str) and len(s) <= 2000, f"请核对{label}，最长 2000 字")
    s = s.strip()
    require(optional or s, f"请填写{label}")
    return s


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(t, title, details):
    t["history"].append(dict(time=now(), title=title, detail=details, phase=t["phase"]))


def create(body, context=False):
    fields = {"name":"任务名称","refdes":"器件位号","interface":"器件界面","p":"P 网络",
              "n":"N 网络","model":"工程位置","version":"版本","design":"设计名","route":"出线层","pins":"引脚"}
    t = {k: text(body, k, label, k in ("route","design","pins","model","version")) for k,label in fields.items()}
    require(t["p"] != t["n"], "P 和 N 必须是两条不同的网络")
    t.update(id=uuid.uuid4().hex[:14], phase=0, mode="active", history=[], steps=[], rounds=[],
             trial=[], best=None, observation=None, frozen="", used=0, checks=[], layers=[], direction="")
    if context:
        for key in ("layers","checks","sha256"):
            if key in body:
                t[key] = body[key]
        t["local"] = True
    approved = context and body.get("verified") is True
    if approved or (not context and body.get("reviewed") is True):
        require(t["model"] and t["version"], "请指定已签收模型及版本")
        t.update(phase=2, signed=t["version"])
        log(t, "导入已审模型", "已核对本地签收记录和文件摘要" if approved else text(body, "evidence", "签收依据"))
    else:
        log(t, "建立任务", t["refdes"] + " · " + t["interface"] + " · 单个器件区域")
    return t


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check_source(task, model):
    for name, digest in task.get("sha256", {}).items():
        path = model.parent/name
        require(path.is_file() and sha(path)==digest, "签收模型文件有变化，请重新审模")


def metrics(body, v):
    data = {}
    for key, label in (("main","主段"), ("high","高段")):
        level, freq = body.get(key), body.get(key+"Freq")
        lo, hi = (v["起始频率"],v["分界频率"]) if key=="main" else (v["分界频率"],v["截止频率"])
        require(all(type(x) in (int, float) and math.isfinite(x) for x in (level, freq)), "请填写两段的最差值与频点")
        require(lo <= freq <= hi, label+"频点超出配置范围")
        target = v[label[0]+"频段门限"]
        passed = level <= target if v[label[0]+"频段比较符"]=="≤" else level < target
        data.update({key:level, key+"Freq":freq, key+"OK":passed})
    return data


def rank(r):
    if not r["mainOK"]:
        return (2,r["main"],r["high"])
    if not r["highOK"]:
        return (1,r["high"],r["main"])
    return (0,max(r["main"],r["high"]))


def record(t, body, c):
    v = c["values"]
    require(body.get("verified") is True, "需核实端口、收敛、频率覆盖及 TDR 工况")
    baseline = t["phase"] == 3
    if not baseline:
        require(len(t["trial"]) == 4, "请先记录试调的前四步")
    r = dict(number=0 if baseline else t["used"], snapshot=t["frozen"],
             change="已审基线" if baseline else t["trial"][2], evidence=text(body,"evidence","结果依据"),
             result=text(body,"result","结果与时域判断"), direction=text(body,"direction","下一步"),
             version=text(body,"version","可恢复版本"), steps=t["trial"], time=now(), **metrics(body,v))
    if not baseline:
        require(not any(x["snapshot"]==t["frozen"] and x["version"]==r["version"] for x in t["rounds"]), "试调版号与已有版本重复")
        require(r["version"] not in (t.get("signed"),t["best"]["version"]), "请勿复用签收版或保留版的版本号")
    previous = t["best"]
    if body.get("dip") is True:
        require(not baseline, "请先排查基线插损凹陷，再登记可比基线")
        r["decision"] = "暂缓采纳，检查插损凹陷、谐振与回流"
        t["observation"] = None
    elif baseline or rank(r)<rank(previous) or (rank(r)==rank(previous) and body.get("bandBetter") is True):
        r["decision"] = "保留基线" if baseline else "更新保留版"
        t["best"], t["observation"] = r, None
    else:
        wait = v["回退等待轮数"] if t["observation"] is None else t["observation"]-1
        wait = min(wait,v["最大试调轮数"]-t["used"])
        if body.get("flatter") is True and wait > 0:
            r["decision"] = f"保留 {previous['version']}，试调版最多再试 {wait} 轮"
            t["observation"] = wait
        else:
            r["decision"] = "回到 " + previous["version"]
            t["observation"] = None
    t["rounds"].append(r)
    t.update(phase=4, trial=[], direction=r["direction"])
    log(t, f"第 {r['number']} 轮 · "+r["decision"], r["result"])


class Workbench:
    def __init__(self, root: Path, context: Path | None = None):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.file = self.root / "workbench.json"
        if not self.file.exists():
            db = dict(revision=0, current=None, tasks={})
            if context:
                t = create(json.loads(Path(context).read_bytes()), context=True)
                db["tasks"][t["id"]] = t
                db["current"] = t["id"]
            self.write(db)

    def read(self):
        return json.loads(self.file.read_bytes())

    def write(self, db):
        with tempfile.NamedTemporaryFile(dir=self.root,delete=False) as f:
            f.write(json.dumps(db,ensure_ascii=False,indent=2,allow_nan=False).encode("utf-8"))
        Path(f.name).replace(self.file)

    def locations(self, t):
        return self.root / "tasks" / t["id"], Path(t["model"]) if t.get("local") and t["model"] else None

    def state(self):
        db = self.read()
        task = db["tasks"].get(db["current"])
        c = {}
        if task:
            folder, model = self.locations(task)
            c = configs.inspect_config(folder, model)
            task["directory"] = str(folder)
            task["stale"] = bool(task["frozen"] and (not c["ready"] or c["snapshot"] != task["frozen"]))
        return dict(revision=db["revision"], task=task, config=c, phases=PHASES, modeling=MODELING, trialSteps=TRIAL,
                    dag=project(task, c, PHASES, MODELING, TRIAL),
                    tasks=[{k:t[k] for k in ("id","name","phase","mode","version")} for t in db["tasks"].values()])

    def act(self, body):
        db = self.read()
        require(type(body) is dict and type(body.get("revision")) is int and db["revision"] == body.get("revision"), "记录已更新，请刷新后重试")
        op = body.get("action")
        if op == "new":
            t = create(body)
            db["tasks"][t["id"]] = t
            db["current"] = t["id"]
        elif op == "select":
            target = text(body,"id","任务")
            require(target in db["tasks"], "找不到这个任务")
            db["current"] = target
        else:
            require(db["current"] and body.get("id")==db["current"], "请重新选择任务")
            self.change(db["tasks"][db["current"]], body, op)
        db["revision"] += 1
        self.write(db)
        return self.state()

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
            detail = text(b,"detail","实际结果与证据")
            if i==6:
                require(b.get("validated") is True,"核实配对和 Validate 结果再提交审模")
                require(text(b,"version","送审版本") != t.get("returned"), "返工后请给出新的送审版本号")
                t.update(model=text(b,"model","模型位置"), version=text(b,"version","送审版本"))
            t["steps"].append(detail)
            log(t,MODELING[i],detail)
            if i==6:
                t["phase"]=1
        elif op == "approve" and phase==1:
            t.update(phase=2,signed=t["version"])
            log(t,"签收 "+t["version"],text(b,"detail","签收依据"))
        elif op == "return" and phase in (1,2,3,4):
            i = b.get("step")
            require(type(i) is int and 0<=i<7,"请选择返工步骤")
            log(t,"退回 "+MODELING[i],text(b,"detail","返工原因"))
            if t["trial"]:
                log(t,"中断当前试调"," / ".join(t["trial"]))
            t.update(phase=0, returned=t["version"], steps=(t["steps"] or ["沿用此前签收记录"]*7)[:i], frozen="",signed="",
                     best=None, trial=[],observation=None, layers=[],checks=[],sha256={},local=False)
        elif op=="upload" and phase>=2:
            require(not t["trial"],"先收尾本轮或记录中断，再替换配置")
            raw = base64.b64decode(text_filename_data(b),validate=True)
            c = configs.import_config(folder, text(b,"filename","配置文件名"),raw)
            log(t,"导入配置","预检通过" if c["ready"] else "待补充字段")
        elif op=="freeze" and phase>=2:
            require(not t["trial"],"先处理本轮未完成的步骤")
            config = configs.inspect_config(folder,model)
            require(config["ready"] and config["hash"] == b.get("hash"), "配置文件已变化或仍有缺项，请重新检查")
            check_source(t,model)
            c = configs.freeze_config(folder, model, expected_hash=b["hash"])
            require(c["ready"] and c["snapshot"] and c["hash"]==b.get("hash"),"配置文件有变化，请刷新")
            if t["frozen"] and t["frozen"] != c["snapshot"] and t.get("policy") != {k:x for k,x in c["values"].items() if k not in ("最大试调轮数","回退等待轮数")}:
                t.update(best=None,observation=None,phase=3)
                log(t,"配置变更","保留历史，按新配置重新核对基线和候选")
            t.update(frozen=c["snapshot"], frozenValues=c["values"], phase=max(3,t["phase"]),
                     policy={k:x for k,x in c["values"].items() if k not in ("最大试调轮数","回退等待轮数")})
            if t["observation"] is not None:
                t["observation"]=min(t["observation"],c["values"]["回退等待轮数"])
            log(t,"确认配置 "+t["frozen"][:8],"已记录当前配置文件，未启动求解")
        elif op=="abort" and phase==4 and t["trial"]:
            log(t,"中断试调"," / ".join(t["trial"])+" · "+text(b,"detail","原因"))
            t.update(trial=[],observation=None)
        elif op in ("record","step") and phase in (3,4):
            check_source(t,model)
            c=configs.inspect_config(folder,model)
            if op=="record" and phase==4 and len(t["trial"])==4:
                # 已经取数的轮次仍按当时的快照结算，下轮再复核新配置。
                c = {"values":t["frozenValues"]}
            else:
                require(c["ready"] and c["snapshot"]==t["frozen"],"配置有变化，请复核后继续")
            if op=="record":
                record(t,b,c)
            else:
                i=len(t["trial"])
                require(phase==4 and i<4,"请按当前阶段登记")
                require(t["used"] < c["values"]["最大试调轮数"],"试调预算已用尽")
                detail=text(b,"detail","步骤依据")
                t["trial"].append(detail)
                if i==3:
                    t["used"]+=1
                log(t,TRIAL[i],detail)
        elif op=="finish":
            require(not t["trial"], "先收尾本轮或记录中断")
            log(t,"结束并归档",text(b,"detail","结论或停止原因"))
            t["phase"]=5
        else:
            raise ValueError("当前阶段不支持这项操作")


def text_filename_data(b):
    raw=b.get("data")
    require(isinstance(raw,str) and len(raw) <= 5600000, "上传的配置文件过大或格式不正确")
    return raw


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    params=parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(Workbench(params.root).state(),ensure_ascii=False,indent=2))
