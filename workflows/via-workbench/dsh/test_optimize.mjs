import test from "node:test";
import assert from "node:assert/strict";
import {setImmediate as tick} from "node:timers/promises";
import {Readable} from "node:stream";
import {handler,registerTools} from "./index.js";

const [A,B,C,D]=[..."abcd"].map((ch,i)=>({id:ch.repeat(14),revision:i+1}));
const session=(id,parentSession)=>({id,session:{id,header:{parentSession,origin:parentSession?"subagent":"user"}}});
const send=cases=>({status:200,body:Buffer.from(JSON.stringify({cases}))});
const confirmations=result=>result.cases.map(r=>r.confirmed);

function fixture(t) {
  const rows=new Map([A,B,C].map(r=>[r.id,{...r,runId:r.id[0].repeat(32),state:"ready",stage:"baseline",
    mode:"mock",detail:"",used:0,limit:2,best:"",rounds:[],ownerId:"",rootId:"",execution:"",settled:false,
    privatePath:"sensitive-file"}]));
  const tasks=[],children=[],starts=[],events=[],visible=[];
  const f={rows,tasks,children,starts,events,serviceReads:0};
  // Native Team and the local workbench survive a plugin restart independently.
  const agentTeams={
    isEnabled:()=>true,listTasks:()=>structuredClone(tasks),
    getTask:(_,id)=>structuredClone(tasks.find(q=>q.id===id)),
    async createTask(root,fields){
      assert.equal(root,f.root);
      const task={id:"task-"+(tasks.length+1),...fields,status:"pending",revision:1};
      tasks.push(task);
      return {...task};
    },
    async updateTask(agent,{taskId,expectedRevision,action}){
      const task=tasks.find(q=>q.id===taskId);
      assert.equal(task.revision,expectedRevision);
      if(action==="claim"){
        assert.equal(task.status,"pending");
        task.status="in_progress";
        task.ownerId=agent.id;
      }else{
        assert.equal(action,"complete");
        assert.equal(task.status,"in_progress");
        assert.equal(task.ownerId,agent.id);
        task.status="completed";
      }
      ++task.revision;
      return {...task};
    }
  };
  const subagents={
    rootOf:()=>f.root,getProvider:name=>name==="spawn"?{}:null,
    resolveMaxDepth:()=>2,capacityOf:()=>({limit:3,running:0}),
    async startActivation({parent,childId,prompt}){
      assert.equal(parent,f.root);
      const child=session(childId,parent.id);
      child.ctx={tools:{restrict:policy=>{child.policy=policy}}};
      f.created({agent:child});
      const result=tick().then(async()=>{
        if(f.worker)await f.worker(child);
        else await f.run(child,"opt_worker");
        return {stopReason:"completed"};
      });
      children.push({child,prompt,result});
      return {childId,result,dispose(){}};
    }
  };
  const local={
    async call(path,data,signal){
      signal?.throwIfAborted();
      assert.equal(path,"/api/action");
      const body=JSON.parse(data);
      if(body.action==="optimizeStatus"){
        const selected=body.ids.map(id=>rows.get(id)).filter(Boolean);
        for(const row of selected){
          if(row.state!=="requested"&&row.state!=="running")continue;
          if(f.progress){await f.progress(row);continue}
          events.push("finish "+row.id);
          Object.assign(row,{state:"completed",settled:true,used:1,best:"V1",rounds:[
            {version:"V1",jobId:"J"+row.id,main:1,high:2,decision:"accept",curveHash:"curve",projectHash:"project",
              storageState:"kept",privatePath:"sensitive-file"}]});
        }
        return send(selected.reverse());
      }
      assert.equal(body.action,"optimizeRun");
      const {id,revision,runId,rootId,ownerId,execution}=body;
      starts.push(body);
      const row=rows.get(id);
      assert.deepEqual(body,{action:"optimizeRun",id,revision:row.revision,runId:row.runId,rootId:f.root.id,ownerId,execution});
      assert.equal(row.state,"ready");
      assert.ok(revision&&runId&&ownerId);
      events.push("start "+id);
      Object.assign(row,{state:"requested",rootId,ownerId,execution});
      await tick();
      if(f.ack)return f.ack(row);
      return send([row]);
    }
  };
  f.services={agentTeams,subagents};
  f.restart=()=>{
    f.root=session("root");
    const tools=new Map();
    registerTools({
      get(name){++f.serviceReads;return f.services[name]},
      on(name,fn){if(name==="agent/created")f.created=fn},
      tools:{register:tool=>tools.set(tool.name,tool)}
    },local);
    f.run=async(agent,name,args={},signal)=>{
      const value=await tools.get("via_workbench_"+name).execute(args,{agent,signal});
      visible.push(value);
      return JSON.parse(value);
    };
    f.dispatch=(cases,mode="parallel",signal)=>f.run(f.root,"optimize",{action:"dispatch",mode,cases},signal);
    f.status=(cases,mode="parallel")=>f.run(f.root,"optimize",{action:"status",mode,cases});
  };
  f.restart();
  t.after(async()=>{
    await Promise.all(children.map(a=>a.result));
    assert.doesNotMatch(JSON.stringify([visible,tasks,children.map(a=>a.prompt)]),/sensitive-file|privatePath/);
  });
  return f;
}

test("并发创建独立 Team 任务，子会话实际启动各自计划并等待，重启后核对归属和回执",async t=>{
  const f=fixture(t);
  f.tasks.push({id:"build",subject:"HFSS Validate "+A.id+" / v1",status:"completed"});
  const result=await f.dispatch([A,B,C]);
  assert.deepEqual(confirmations(result),[true,true,true]);
  assert.deepEqual(result.cases.map(r=>r.id),[A.id,B.id,C.id]);
  assert.equal(f.children.length,3);
  assert.equal(f.tasks.length,4);
  assert.equal(new Set(f.starts.map(r=>r.ownerId)).size,3);
  assert.deepEqual(f.events.slice(0,3),[A,B,C].map(r=>"start "+r.id));
  for(const {child,prompt} of f.children){
    const task=f.tasks.find(q=>q.ownerId===child.id);
    assert.match(task.subject,/^HFSS Optimize /);
    assert.equal(task.status,"completed");
    assert.match(JSON.stringify(prompt),/via_workbench_opt_worker/);
    assert.deepEqual(child.policy,{allow:["via_workbench_opt_worker"]});
    const row=result.cases.find(r=>r.taskId===task.id);
    assert.equal(row.childId,child.id);
    assert.equal(row.ownerId,child.id);
    assert.equal(row.execution,"parallel");
    assert.equal(row.rounds[0].jobId,"J"+row.id);
    assert.equal(row.rounds[0].curveHash,"curve");
    assert.equal(row.rounds[0].storageState,"kept");
    assert.equal(row.rounds[0].projectHash,"project");
  }
  f.restart();
  assert.deepEqual(confirmations(await f.status([A,B,C])),[true,true,true]);
  f.created({agent:f.children[0].child});
  assert.deepEqual(f.children[0].child.policy,{allow:[]});
  await assert.rejects(f.run(f.children[0].child,"queue"));
  await f.dispatch([A,B,C]);
  assert.equal(f.starts.length,3);
  assert.equal(f.children.length,3);
  f.tasks[1].ownerId="reassigned";
  f.rows.get(B.id).runId="9".repeat(32);
  f.rows.get(C.id).settled=false;
  assert.deepEqual(confirmations(await f.status([A,B,C])),[false,false,false]);
});

test("优化子会话不可越权、伪造身份或重复执行，Validate 子工具不能领取优化",async t=>{
  const f=fixture(t);
  await assert.rejects(f.run(f.root,"opt_worker"));
  f.worker=async child=>{
    await assert.rejects(f.run(session(child.id,f.root.id),"opt_worker"));
    await assert.rejects(f.run(child,"opt_worker",{id:B.id}));
    await assert.rejects(f.run(child,"worker"));
    for(const name of ["status","cases","queue","update","build"])await assert.rejects(f.run(child,name),/子会话/);
    for(const mode of ["serial","parallel"]){
      await assert.rejects(f.run(child,"optimize",{action:"dispatch",mode,cases:[B]}),/根会话/);
    }
    await assert.rejects(f.run(child,"team",{action:"dispatch",cases:[B]}));
    const first=f.run(child,"opt_worker");
    await assert.rejects(f.run(child,"opt_worker"));
    await first;
    await assert.rejects(f.run(child,"opt_worker"));
  };
  assert.deepEqual(confirmations(await f.dispatch([A])),[true]);
  assert.deepEqual(f.starts.map(r=>r.id),[A.id]);
});

test("串行不访问 Team 或子会话，逐项等待，同一根会话重启后核对计划和回执",async t=>{
  const f=fixture(t);
  f.services={};
  const batch=[A,B,C];
  assert.deepEqual(confirmations(await f.dispatch(batch,"serial")),[true,true,true]);
  assert.deepEqual(f.events,batch.flatMap(r=>["start "+r.id,"finish "+r.id]));
  assert.ok(f.starts.every(r=>r.ownerId===f.root.id&&r.execution==="serial"));
  f.restart();
  assert.deepEqual(confirmations(await f.status(batch,"serial")),[true,true,true]);
  await f.dispatch(batch,"serial");
  f.rows.get(B.id).rootId="another";
  assert.deepEqual(confirmations(await f.status(batch,"serial")),[true,false,true]);
  assert.equal(f.starts.length,3);
  assert.equal(f.children.length,0);
  assert.equal(f.serviceReads,0);
});

test("并发容量不足整批未派发，明确提示串行，缺少服务也不自动切换",async t=>{
  const f=fixture(t);
  f.services.subagents.capacityOf=()=>({running:2,limit:3});
  const result=await f.dispatch([A,B]);
  assert.ok(result.cases.every(r=>!r.confirmed&&/容量不足.*serial/.test(r.message)));
  f.services.agentTeams.isEnabled=()=>false;
  await assert.rejects(f.dispatch([A]),/serial/);
  f.services={};
  await assert.rejects(f.dispatch([A]),/serial/);
  assert.equal(f.tasks.length+f.starts.length+f.children.length,0);
});

test("领取后 Team 改派或启动失败均不提交计划，也不自动重派",async t=>{
  const f=fixture(t);
  const team=f.services.agentTeams;
  const update=team.updateTask;
  team.updateTask=async(...args)=>{
    const ack=await update(...args);
    team.getTask=()=>({...ack,ownerId:"reassigned"});
    return ack;
  };
  assert.deepEqual(confirmations(await f.dispatch([A])),[false]);
  f.services.subagents.startActivation=async()=>{throw new Error("启动失败")};
  assert.deepEqual(confirmations(await f.dispatch([B])),[false]);
  f.restart();
  await f.dispatch([A,B]);
  assert.equal(f.tasks.length,2);
  assert.equal(f.starts.length,0);
});

test("无计划、已占用、版本过期或非法参数均不发起",async t=>{
  const f=fixture(t);
  for(const batch of [[],[A,A],[A,B,C,D],[{...A,revision:-1}],[{...B,ownerId:"root"}],[{...A,id:"short"}]])
    await assert.rejects(f.dispatch(batch));
  await assert.rejects(f.dispatch([A],"auto"));
  await assert.rejects(f.dispatch([A],"serial",AbortSignal.abort()));
  await assert.rejects(f.run(f.root,"optimize",{action:"dispatch",mode:"serial",cases:[A],ownerId:"root"}));
  f.rows.get(A.id).revision++;
  f.rows.get(B.id).ownerId="busy";
  const result=await f.dispatch([D,A,B]);
  assert.match(result.cases[0].message,/无预授权/);
  assert.match(result.cases[1].message,/版本冲突/);
  await f.dispatch([D,C],"serial");
  assert.equal(f.tasks.length+f.starts.length+f.children.length,0);
});

test("串行等待未决阻塞、回执冲突或丢失后停止，只有安全收尾才能继续",async t=>{
  for(const state of ["blocked","paused","completed","failed"]){
    const f=fixture(t);
    f.progress=row=>Object.assign(row,{state,settled:false});
    const result=await f.dispatch([A,B],"serial");
    assert.deepEqual(confirmations(result),[false,false]);
    assert.match(result.cases[1].message,/前案/);
    assert.equal(f.starts.length,1);
  }
  for(const lost of [false,true]){
    const f=fixture(t);
    f.ack=row=>{
      if(lost)throw new Error("sensitive-file");
      return send([{...row,ownerId:"other"}]);
    };
    f.progress=row=>Object.assign(row,{state:"blocked",settled:false});
    const result=await f.dispatch([A,B],"serial");
    assert.match(result.cases[0].message,/禁止重派/);
    await f.dispatch([A,B],"serial");
    assert.equal(f.starts.length,1);
  }
  const f=fixture(t);
  f.progress=row=>Object.assign(row,{state:row.id===A.id?"failed":"completed",settled:true});
  assert.deepEqual(confirmations(await f.dispatch([A,B],"serial")),[false,true]);
});

test("轮询 requested 和 running 到终态，超时不启动下一案",async t=>{
  const f=fixture(t);
  let n=0;
  f.progress=row=>Object.assign(row,++n===1?{state:"running"}:{state:"completed",settled:true});
  assert.deepEqual(confirmations(await f.dispatch([A],"serial")),[true]);
  assert.equal(n,2);
  const now=Date.now();
  t.mock.method(Date,"now",()=>now);
  f.progress=row=>{
    Date.now.mock.mockImplementation(()=>now+61*60*1000);
    row.state="running";
  };
  const result=await f.dispatch([B,C],"serial");
  assert.deepEqual(confirmations(result),[false,false]);
  assert.match(result.cases[0].message,/超时/);
  assert.match(result.cases[1].message,/前案/);
  assert.deepEqual(f.starts.map(r=>r.id),[A.id,B.id]);
});

test("并发同案竞争只启动一次，子会话空口报告和计划更换不能冒充成功",async t=>{
  const f=fixture(t);
  await Promise.all([f.dispatch([A]),f.dispatch([A])]);
  assert.equal(f.starts.length,1);
  assert.equal(f.tasks.length,1);
  f.worker=async()=>{};
  assert.deepEqual(confirmations(await f.dispatch([B])),[false]);
  f.worker=async child=>{
    f.rows.get(C.id).runId="8".repeat(32);
    await f.run(child,"opt_worker");
  };
  assert.deepEqual(confirmations(await f.dispatch([C])),[false]);
  f.restart();
  await f.dispatch([B,C]);
  assert.equal(f.children.length,3);
  assert.equal(f.starts.length,1);
});

test("并发分案故障隔离，Team 完成不能替代工作台回执",async t=>{
  const f=fixture(t);
  f.progress=row=>Object.assign(row,row.id===A.id?{state:"blocked",settled:false}:{state:"completed",settled:true});
  assert.deepEqual(confirmations(await f.dispatch([A,B])),[false,true]);
  f.tasks[0].status="completed";
  f.restart();
  assert.deepEqual(confirmations(await f.status([A,B])),[false,true]);
  assert.deepEqual(confirmations(await f.status([A,B],"serial")),[false,false]);
});

test("工作台代理拒绝伪造 DSH 优化归属",async()=>{
  const req=Readable.from([Buffer.from(JSON.stringify({action:"optimizeRun",...A,ownerId:"other"}))]);
  Object.assign(req,{method:"POST",url:"/api/hfss-via/ui/api/action",socket:{remoteAddress:"127.0.0.1"},
    headers:{host:"localhost","x-via-workbench":"1","content-type":"application/json"}});
  let status;
  await handler({running:true,call(){assert.fail("不应转发")}})(req,{writeHead(s){status=s},end(){}});
  assert.equal(status,403);
});
