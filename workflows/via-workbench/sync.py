"""本机工作台的 Agent 入口，只同步工作记录，不执行模型操作。"""
import argparse
import http.client
import json
from pathlib import Path
import sys


def call(port, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        if body is None:
            conn.request("GET", "/api/state")
        else:
            raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            conn.request("POST", "/api/action", body=raw, headers={"Content-Type":"application/json"})
        response = conn.getresponse()
        state = json.loads(response.read())
        if response.status != 200:
            raise ValueError(state.get("error", "读取工作台失败"))
        return state
    finally:
        conn.close()


def summary(state):
    t=state["task"]
    info=dict(revision=state["revision"],tasks=state["tasks"])
    if t:
        info.update({k:t[k] for k in ("id","mode","refdes","interface","p","n","model","version","design","direction","directory","stale","used","observation")})
        phase=t["phase"]
        info.update(stage=state["phases"][phase], latest=t["history"][-3:],
                    config=state["config"] if phase>=2 else None,
                    best=t["best"]["version"] if t["best"] else None)
        dag = state.get("dag")
        if dag:
            info["dag"] = {key: dag[key] for key in
                           ("current", "currentStep", "status", "headline", "detail", "round")}
            node = next(n for n in dag["nodes"] if n["id"] == dag["current"])
            if node["phase"] != phase:
                info.update(recordedStage=info["stage"], stage=node["label"])
            if dag["status"] in ("waiting", "ready"):
                info["next"] = next(s["label"] for s in node["steps"] if s["id"] == dag["currentStep"])
        elif phase==0:
            info["next"]=state["modeling"][len(t["steps"])]
        elif phase==4:
            info["next"]=state["trialSteps"][len(t["trial"])]
    return info


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port",type=int,default=8770)
    p.add_argument("--full",action="store_true",help="读取含几何和历史的完整状态")
    p.add_argument("--event",type=Path,help="记录本次事件，必须携带上次读取的 revision 与 id")
    a=p.parse_args()
    try:
        require_action={"step","note","record","abort"}
        body=None
        if a.event:
            body=json.loads(a.event.read_bytes())
            if not isinstance(body,dict) or body.get("action") not in require_action:
                p.error("此入口仅可登记 step、note、record 和 abort，工程师在工作台确认审模与配置")
        state=call(a.port,body)
        print(json.dumps(state if a.full else summary(state),ensure_ascii=False,indent=2))
    except (ValueError, OSError, http.client.HTTPException) as e:
        p.error(f"请检查本机工作台状态与操作内容。{e}")


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
