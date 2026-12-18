import test from "node:test";
import assert from "node:assert/strict";
import {setImmediate as tick} from "node:timers/promises";
import {registerTools} from "./index.js";

const [A,B,C,D] = [..."abcd"].map((ch,i)=>({id:ch.repeat(14),revision:i+1}));
const privatePath = "C:\\synthetic-private\\example.aedt";
const session = (id,parentSession)=>({id,session:{id,header:{parentSession,origin:parentSession?"subagent":"user"}}});
const ref = ({id,revision})=>({id,revision});
const send = value=>({status:200,body:Buffer.from(JSON.stringify(value))});

// 模拟三个独立的边界。重启只重建宿主，保留任务板和工作台的状态。
function fixture(t) {
  const rows = new Map([A,B,C,D].map(r=>[r.id,{...r,mode:"active",readyToBuild:true,
    owned:false,running:false,nativeValidated:false}]));
  const tasks=[], activations=[], calls=[], keys=new Map(), visible=[];
  const f = {rows,tasks,activations,calls,keys,peak:0};
  const teams = {
    isEnabled:()=>true,
    listTasks:()=>structuredClone(tasks),
    getTask:(_,id)=>structuredClone(tasks.find(task=>task.id===id)),
    async createTask(agent,{subject,description}) {
      assert.equal(agent,f.root);
      const task={id:"task-"+(tasks.length+1),subject,description,status:"pending",revision:1};
      tasks.push(task);
      return {...task};
    },
    async updateTask(agent,{taskId,expectedRevision,action,description}) {
      const task=tasks.find(x=>x.id===taskId);
      assert.equal(task.revision,expectedRevision);
      if(action==="claim"){
        assert.equal(task.status,"pending");
        task.ownerId=agent.id;
        task.status="in_progress";
      }else if(action==="complete"){
        assert.equal(task.status,"in_progress");
        assert.equal(task.ownerId,agent.id);
        task.status="completed";
      }else assert.equal(action,"edit");
      if(description!==undefined)task.description=description;
      task.revision++;
      return {...task};
    }
  };
  const subagents = {
    rootOf:()=>f.root, getProvider:name=>name==="spawn"?{}:undefined,
    capacityOf:()=>({running:0,limit:3}),resolveMaxDepth:()=>2,
    async startActivation({parent,childId,prompt}) {
      assert.equal(parent,f.root);
      assert.ok(childId && prompt);
      const child=session(childId,parent.id);
      child.ctx={tools:{restrict:policy=>{child.policy=policy}}};
      await f.onCreated({agent:child});
      const result=tick().then(async()=>{
        if(f.worker)await f.worker(child);
        else await f.run(child,"worker",{},f.workerSignal);
        return {stopReason:"completed"};
      });
      activations.push({child,prompt,result});
      return {childId,name:childId,result,dispose(){}};
    }
  };
  const local = {
    async summary(){
      calls.push({action:"summary"});
      return {id:B.id,revision:B.revision,modelInputs:{projectPath:privatePath}};
    },
    async call(path,data,signal) {
      signal?.throwIfAborted();
      assert.equal(path,"/api/action");
      const {action,cases,id,revision,caseId,claimKey,owner}=JSON.parse(data);
      calls.push({action,id});
      if(action==="teamStatus")return send({cases:cases.map(r=>rows.get(r.id))});
      const row=rows.get(id);
      if(action==="caseSummary"){
        return send({...row,caseId:id,ownsClaim:!!claimKey&&keys.get(id)===claimKey,
          modelInputHash:id[0].repeat(64),modelInputs:{projectPath:privatePath},
          nativePlan:{available:row.readyToBuild},model:row.nativeValidated?privatePath:"",
          dag:row.nativeValidated?{current:"review",currentStep:"review.approve"}:{current:"model"}});
      }
      assert.equal(caseId,id);
      if(revision!==row.revision){
        return {status:400,body:Buffer.from(JSON.stringify({error:"任务版本已变化"}))};
      }
      if(action==="caseClaim"){
        assert.ok(!row.owned && owner);
        assert.match(claimKey,/^[0-9a-f]{64}$/);
        keys.set(id,claimKey);
        row.owned=true;
      }else{
        assert.equal(action,"caseRelease");
        assert.ok(row.owned && keys.get(id)===claimKey);
        row.owned=false;
      }
      row.revision++;
      return send({caseId:id,revision:row.revision});
    },
    async build({id,caseId,claimKey,revision,modelInputHash}) {
      calls.push({action:"build",id});
      const row=rows.get(id);
      assert.equal(id,caseId);
      assert.equal(revision,row.revision);
      assert.equal(modelInputHash,id[0].repeat(64));
      assert.ok(row.owned && claimKey===keys.get(id));
      row.running=true;
      f.peak=Math.max(f.peak,[...rows.values()].filter(r=>r.running).length);
      f.onBuild?.();
      await tick(); // 让已启动的其他子会话也到达建模点。
      if(id===f.lost)throw new Error("回执丢失 "+privatePath);
      row.running=false;
      if(id===f.failed)return {ok:false,error:"Validate 失败 "+privatePath};
      if(id!==f.unconfirmed){
        row.revision++;
        row.nativeValidated=true;
        row.readyToBuild=false;
      }
      return {ok:true,id,revision:revision+1,model:privatePath,validated:true};
    }
  };
  f.services={agentTeams:teams,subagents};
  f.restart=()=>{
    f.root=session("root");
    const tools=new Map();
    registerTools({
      get:name=>f.services[name],
      on(name,callback){if(name==="agent/created")f.onCreated=callback},
      tools:{register:tool=>tools.set(tool.name,tool)}
    },local);
    f.run=async(agent,name,args={},signal)=>{
      const value=await tools.get("via_workbench_"+name).execute(args,{agent,signal});
      visible.push(value);
      return JSON.parse(value);
    };
    f.dispatch=(cases,signal)=>f.run(f.root,"team",{action:"dispatch",cases},signal);
    f.resume=cases=>f.run(f.root,"team",{action:"resume",cases});
    f.status=cases=>f.run(f.root,"team",{action:"status",cases});
  };
  f.restart();
  t.after(async()=>{
    await Promise.all(activations.map(a=>a.result));
    const shared=JSON.stringify([visible,tasks,activations.map(a=>a.prompt)]);
    assert.doesNotMatch(shared,/synthetic-private|projectPath|modelInputs|[a-f0-9]{64}/);
  });
  return f;
}

test("总控并发执行三个独立子会话，等待认领、建模、回读和释放后才汇总",async t=>{
  const f=fixture(t);
  const batch=[A,B,C];
  const result=await f.dispatch(batch);
  assert.equal(f.peak,3);
  assert.equal(new Set(f.activations.map(a=>a.child.id)).size,3);
  assert.equal(new Set(f.keys.values()).size,3);
  assert.equal(f.tasks.length,3);
  assert.ok(f.tasks.every(task=>task.status==="completed"));
  assert.deepEqual(f.tasks.map(x=>x.ownerId).sort(),f.activations.map(a=>a.child.id).sort());
  assert.deepEqual(result.cases.map(ref),batch.map(({id,revision})=>({id,revision:revision+3})));
  for(const row of result.cases){
    assert.equal(row.confirmed,true);
    assert.equal(row.nativeValidated,true);
    assert.equal(row.owned,false);
    const actions=f.calls.filter(r=>r.id===row.id).map(r=>r.action);
    assert.deepEqual(actions.filter(a=>a!=="caseSummary"),["caseClaim","build","caseRelease"]);
    const at=actions.indexOf("build");
    assert.ok(actions.slice(1,at).includes("caseSummary"));
    assert.ok(actions.slice(at+1,-1).includes("caseSummary"));
  }
  for(const {prompt,child} of f.activations){
    const text=JSON.stringify(prompt);
    assert.deepEqual(child.policy,{allow:["via_workbench_worker"]});
    assert.ok(text.includes(f.tasks.find(task=>task.ownerId===child.id).id));
    assert.ok(batch.filter(r=>text.includes(r.id)).length<=1);
  }
});

test("拒绝重复任务、非法版本、缺失服务及未开启的团队",async t=>{
  const f=fixture(t);
  for(const cases of [[],[A,A],[A,{...A,revision:2}],[A,B,C,D],[{...A,id:"short"}],
                     [{...A,revision:-1}],[{...A,revision:1.5}]]){
    await assert.rejects(f.dispatch(cases));
  }
  for(const name of ["subagents","agentTeams"]){
    const service=f.services[name];
    delete f.services[name];
    await assert.rejects(f.dispatch([A]));
    f.services[name]=service;
  }
  f.services.agentTeams.isEnabled=()=>false;
  await assert.rejects(f.dispatch([A]));
  f.services.agentTeams.isEnabled=()=>true;
  f.services.subagents.getProvider=()=>undefined;
  await assert.rejects(f.dispatch([A]));
  assert.equal(f.tasks.length,0);
  assert.equal(f.activations.length,0);
  assert.equal(f.keys.size,0);
});

test("仅启动可用容量内的子会话，剩余任务不占用名额",async t=>{
  const f=fixture(t);
  f.services.subagents.capacityOf=()=>({running:2,limit:3});
  const {cases}=await f.dispatch([A,B]);
  assert.equal(f.tasks.length,1);
  assert.equal(f.activations.length,1);
  assert.equal(cases[0].confirmed,true);
  assert.equal(cases[1].confirmed,false);
  assert.match(cases[1].message,/容量/);
  assert.deepEqual([...f.keys.keys()],[A.id]);
});

test("只有被分配的真实子会话可执行一次，禁止旧工具越权及重复执行",async t=>{
  const f=fixture(t);
  await assert.rejects(f.run(f.root,"worker"));
  await assert.rejects(f.run(session("unassigned","root"),"worker"));
  f.worker=async child=>{
    await assert.rejects(f.run(session(child.id,"different-root"),"worker"));
    await assert.rejects(f.run({...child,id:"wrong-id"},"worker"));
    const wrongOrigin=session(child.id,"root");
    wrongOrigin.session.header.origin="user";
    await assert.rejects(f.run(wrongOrigin,"worker"));
    await assert.rejects(f.run(child,"worker",{id:B.id}));
    await assert.rejects(f.run(child,"team",{action:"dispatch",cases:[B]}));
    await assert.rejects(f.run(child,"team",{action:"status",cases:[B]}));
    await assert.rejects(f.run(child,"cases",{action:"claim",...B,owner:"其他任务"}));
    await assert.rejects(f.run(child,"status",{id:B.id}));
    await assert.rejects(f.run(child,"status"));
    await assert.rejects(f.run(child,"build",{...B,modelInputHash:"b".repeat(64)}));
    await assert.rejects(f.run(child,"update",{event:JSON.stringify({...B,action:"note",detail:"越权"})}));
    const first=f.run(child,"worker");
    await assert.rejects(f.run(child,"worker"));
    await first;
    await assert.rejects(f.run(child,"worker"));
  };
  const result=await f.dispatch([A]);
  assert.equal(result.cases[0].nativeValidated,true);
  assert.deepEqual([...f.keys.keys()],[A.id]);
  assert.equal(f.calls.filter(r=>r.action==="build").length,1);
  assert.ok(!f.calls.some(r=>r.id===B.id||r.action==="summary"));
});

test("同一版本同时派发只创建一次任务、子会话和建模作业",async t=>{
  const f=fixture(t);
  const race=await Promise.allSettled([f.dispatch([A]),f.dispatch([A])]);
  assert.ok(race.some(r=>r.status==="fulfilled"&&r.value.cases[0].nativeValidated));
  assert.equal(f.tasks.length,1);
  assert.equal(f.activations.length,1);
  assert.equal(f.calls.filter(r=>r.action==="build").length,1);
});

test("跳过过期、未就绪、已有归属及在途案例",async t=>{
  const f=fixture(t);
  f.rows.get(A.id).revision++;
  f.rows.get(B.id).readyToBuild=false;
  f.rows.get(C.id).owned=true;
  f.rows.get(D.id).running=true;
  await f.dispatch([A,B,C]);
  await f.dispatch([D]);
  assert.equal(f.tasks.length,0);
  assert.equal(f.activations.length,0);
  assert.equal(f.keys.size,0);
});

test("派发后版本发生变化，旧指令不得建模，按明确的新版本续派",async t=>{
  const f=fixture(t);
  f.worker=async child=>{
    f.rows.get(A.id).revision++;
    await f.run(child,"worker");
  };
  const [stale]=(await f.dispatch([A])).cases;
  assert.equal(stale.confirmed,false);
  assert.equal(stale.revision,A.revision+1);
  assert.equal(f.keys.size,0);
  assert.ok(!f.calls.some(r=>r.action==="build"));
  f.restart();
  f.worker=undefined;
  const [current]=(await f.dispatch([ref(stale)])).cases;
  assert.equal(current.confirmed,true);
  assert.equal(f.activations.length,2);
  const [old]=(await f.status([A])).cases;
  assert.equal(old.nativeValidated,true);
  assert.equal(old.confirmed,false);
  assert.notEqual(old.taskId,current.taskId);
});

test("建模期间归属变化，原会话不得释放新负责人的任务",async t=>{
  const f=fixture(t);
  f.onBuild=()=>f.keys.set(A.id,"0".repeat(64));
  const [row]=(await f.dispatch([A])).cases;
  assert.equal(row.nativeValidated,true);
  assert.equal(row.owned,true);
  assert.equal(row.confirmed,false);
  assert.notEqual(f.tasks[0].status,"completed");
  assert.ok(!f.calls.some(r=>r.action==="caseRelease"));
});

test("重启后按本案状态跳过已完成任务，原批次可查询，允许增派新任务",async t=>{
  const f=fixture(t);
  await f.dispatch([A,B]);
  f.restart();
  const state=await f.status([A,B]);
  assert.equal(state.cases.length,2);
  assert.ok(state.cases.every(r=>r.confirmed && r.nativeValidated && !r.owned));
  await assert.rejects(f.run(f.activations[0].child,"status",{id:C.id}));
  await f.dispatch([A,B]);
  await f.dispatch([ref(f.rows.get(A.id)),ref(f.rows.get(B.id)),C]);
  assert.equal(f.tasks.length,3);
  assert.equal(f.activations.length,3);
  assert.deepEqual(f.calls.filter(r=>r.action==="build").map(r=>r.id).sort(),[A.id,B.id,C.id]);
});

test("单案异常和回执丢失保留归属，禁止自动重派，其他案例照常完成",async t=>{
  const f=fixture(t);
  f.failed=A.id;
  f.lost=B.id;
  const result=await f.dispatch([A,B,C]);
  assert.deepEqual(result.cases.map(r=>[r.nativeValidated,r.owned]),[[false,true],[false,true],[true,false]]);
  assert.equal(f.tasks.filter(r=>r.status==="completed").length,1);
  f.restart();
  await f.dispatch([A,B].map(r=>ref(f.rows.get(r.id))));
  assert.equal(f.activations.length,3);
  assert.equal(f.calls.filter(r=>r.action==="build").length,3);
});

test("子会话文字、任务板完成和缺失工作台登记的成功回执均不能证明建模成功",async t=>{
  const f=fixture(t);
  f.unconfirmed=A.id;
  const result=await f.dispatch([A]);
  assert.equal(result.cases[0].nativeValidated,false);
  assert.equal(f.rows.get(A.id).owned,true);
  assert.notEqual(f.tasks[0].status,"completed");
  f.tasks[0].status="completed";
  f.restart();
  const [row]=(await f.status([A])).cases;
  assert.equal(row.nativeValidated,false);
  assert.equal(row.confirmed,false);
});

test("启动失败后须由根会话明确续派，复用原任务并重新核对工作台",async t=>{
  const f=fixture(t);
  const {subagents}=f.services;
  const start=subagents.startActivation;
  subagents.startActivation=async()=>{throw new Error("模拟子会话队列已满")};
  const [first]=(await f.dispatch([A])).cases;
  assert.equal(first.confirmed,false);
  assert.equal(first.resumeAvailable,true);
  assert.equal(first.taskStatus,"pending");
  assert.equal(first.taskId,f.tasks[0].id);
  assert.equal(f.keys.size,0);
  subagents.startActivation=start;
  f.restart();
  assert.equal((await f.dispatch([A])).cases[0].resumeAvailable,true);
  await assert.rejects(f.run(session("child","root"),"team",{action:"resume",cases:[A]}));
  const row=f.rows.get(A.id);
  for(const patch of [{running:true},{owned:true},{readyToBuild:false},{revision:A.revision+1}]){
    const original={...row};
    Object.assign(row,patch);
    const [blocked]=(await f.resume([A])).cases;
    assert.equal(blocked.confirmed,false);
    assert.equal(blocked.resumeAvailable,false);
    Object.assign(row,original);
  }
  assert.equal(f.activations.length,0);
  assert.equal(f.keys.size,0);
  const [resumed]=(await f.resume([A])).cases;
  assert.equal(resumed.confirmed,true);
  assert.equal(resumed.resumeAvailable,false);
  assert.equal(resumed.taskId,first.taskId);
  assert.equal(f.tasks.length,1);
  assert.equal(f.activations.length,1);
  assert.equal(resumed.ownerId,f.activations[0].child.id);
  assert.ok(f.tasks[0].description.includes(resumed.ownerId));
  f.restart();
  assert.equal((await f.status([A])).cases[0].confirmed,true);
});

test("有原生回执且任务已完成，仍须核对绑定的完整子会话 ID",async t=>{
  const f=fixture(t);
  const [done]=(await f.dispatch([A])).cases;
  assert.equal(done.confirmed,true);
  const task=f.tasks[0];
  const assigned=f.activations[0].child.id;
  assert.equal(task.ownerId,assigned);
  task.ownerId=assigned.slice(0,-1)+(assigned.endsWith("0")?"1":"0");
  f.restart();
  const [other]=(await f.status([A])).cases;
  assert.equal(other.taskStatus,"completed");
  assert.equal(other.nativeValidated,true);
  assert.equal(other.owned,false);
  assert.equal(other.confirmed,false);
  assert.ok(task.description.includes(assigned));
});

test("仅返回子会话完成消息不得冒充工程回执，重启后禁止重复派发同一版本",async t=>{
  const f=fixture(t);
  f.worker=async()=>{}; // 子会话未调用工具，直接返回 stopReason=completed。
  const [row]=(await f.dispatch([A])).cases;
  assert.equal(row.confirmed,false);
  assert.equal(row.resumeAvailable,false);
  assert.equal(row.nativeValidated,false);
  f.restart();
  await f.dispatch([A]);
  await f.resume([A]);
  assert.equal(f.tasks.length,1);
  assert.equal(f.activations.length,1);
  assert.equal(f.keys.size,0);
});

test("已取消的派发不启动建模",async t=>{
  const f=fixture(t);
  await assert.rejects(f.dispatch([A],AbortSignal.abort()));
  assert.equal(f.activations.length,0);
  assert.equal(f.keys.size,0);
});

test("建模开始后取消聊天仍需回读工程并核对归属",async t=>{
  const f=fixture(t);
  const controller=new AbortController();
  f.workerSignal=controller.signal;
  f.onBuild=()=>controller.abort();
  const [row]=(await f.dispatch([A])).cases;
  assert.ok(controller.signal.aborted);
  assert.equal(row.confirmed,true);
  assert.equal(row.owned,false);
});
