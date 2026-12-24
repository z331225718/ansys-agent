import test from "node:test";
import assert from "node:assert/strict";
import {mkdir, mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {fileURLToPath} from "node:url";
import {setTimeout as sleep} from "node:timers/promises";
import {handler, registerTaskPrompt, registerTools, service, taskSessionStore} from "./index.js";

async function fixture(t, copies=1) {
  const root = fileURLToPath(new URL("../../../", import.meta.url));
  const scratch = await mkdtemp(join(tmpdir(), "via-workbench-"));
  const dataDir = join(scratch,"records");
  t.project = {project:"测试",projectPath:join(scratch,"project")};
  const hosts = Array.from({length:copies}, () =>
    service({root, dataDir, python:process.env.VIA_PYTHON || "python", port:0}));
  t.after(async () => {
    for (const local of hosts) local.close();
    for (const local of hosts) {
      for(let i=0;i<60 && local.running;i++) await sleep(50);
      assert.equal(local.running, false);
      await assert.rejects(local.start(), /插件已卸载/);
    }
    await rm(scratch, {recursive:true, force:true, maxRetries:4});
  });
  return copies===1 ? hosts[0] : hosts;
}

test("单案第 4 步复用已签收配置。启动仅登记一次意图，暂停后拒绝写入", async t => {
  const local=await fixture(t);
  const registry=new Map();
  registerTools({tools:{register(tool){registry.set(tool.name,tool)}}},local);
  const exec={agent:{},signal:AbortSignal.timeout(15000)};
  const read=async()=>JSON.parse(await registry.get("via_workbench_status").execute({},exec));
  const update=async event=>JSON.parse(await registry.get("via_workbench_update").execute({event:JSON.stringify(event)},exec));
  const post=async body=>{
    const res=await local.call("/api/action",Buffer.from(JSON.stringify(body)));
    assert.equal(res.status,200,res.body.toString());
    return JSON.parse(res.body);
  };
  const empty=await read();
  const dir=t.project.projectPath;
  await mkdir(join(dir,"sample.aedb"),{recursive:true});
  await writeFile(join(dir,"sample.aedt"),"test");
  await writeFile(join(dir,"sample.aedb","edb.def"),"synthetic");
  const created=await post({action:"new",...t.project,revision:empty.revision,name:"示例",interface:"BGA",
    refdes:"U1",p:"P",n:"N",route:"L7",pins:"A1,A2",reviewed:true,version:"T0",evidence:"合成签收",
    model:join(dir,"sample.aedt"),design:"Test"});
  const id=created.task.id;
  const xml=(await readFile(new URL("../../../.agents/skills/hfss-via-optimization/config.example.xml",import.meta.url),"utf8"))
    .replace('limitDb=""','limitDb="-17"').replace('minCopperGapMil=""','minCopperGapMil="4"').replace('maxDiameterMil=""','maxDiameterMil="15"');
  const upload=await post({action:"upload",id,revision:created.revision,filename:"config.xml",data:Buffer.from(xml).toString("base64")});
  const ready=await post({action:"freeze",id,revision:upload.revision,hash:upload.config.hash});
  const start={...JSON.parse(ready.baselinePlan.prompt.match(/\{"action":\s*"autoStart"[^\n]*?\}/)[0]),
    design:"Test",setup:"Setup1",sweep:"Sweep1"};
  await assert.rejects(update(start),/同一会话/);
  const before=await read();
  assert.equal(before.revision,start.revision);
  assert.equal(before.autoNext,undefined);
  const after=await update(start);
  assert.equal(after.used,0);
  assert.equal(after.autoNext.action,"dispatch");
  assert.equal(after.autoNext.intentId,after.intent.intentId);
  assert.equal(after.intent.number,0);
  await assert.rejects(update(start),/同一会话/);
  await post({action:"pause",id,revision:after.revision});
  assert.equal((await read()).autoNext.action,"stop");
  await assert.rejects(update({...start,revision:after.revision+1}),/暂停/);
});

async function panel(local,selection,body,viewRevision,expected=200){
  const req={method:body?"POST":"GET",url:"/api/hfss-via/ui/api/"+(body?"action":"state"),
    socket:{remoteAddress:"127.0.0.1"},headers:{host:"localhost","x-via-workbench":"1",
      "x-via-selection":selection,"content-type":"application/json"},
    async *[Symbol.asyncIterator](){yield Buffer.from(JSON.stringify(body))}};
  if(viewRevision!==undefined)req.headers["x-via-revision"]=String(viewRevision);
  const res={writeHead(status){this.status=status},end(raw){this.body=raw}};
  await handler(local)(req,res);
  assert.equal(res.status,expected,res.body.toString());
  return JSON.parse(res.body);
}

test("另一任务更新时可保存本案表单，同案过期表单不得覆盖",async t=>{
  const local=await fixture(t);
  await local.start();
  const data={action:"new",...t.project,name:"同名",interface:"BGA",refdes:"U1",p:"P",n:"N"};
  const a=await panel(local,"home",{...data,revision:0});
  assert.equal(a.task.directory, join(t.project.projectPath,"tasks",data.name));
  assert.match((await panel(local,"home",{...data,revision:a.revision},undefined,400)).error,/同名/);
  const b=await panel(local,"home",{...data,revision:a.revision,name:"第二端"});
  const view="task/"+a.task.id,version=a.cases[0].revision;
  const form={action:"note",id:a.task.id,detail:"输入中",revision:a.revision};
  const saved=await panel(local,view,form,version);
  assert.equal(saved.task.history.at(-1).detail,"输入中");
  const rejected=await panel(local,view,{...form,detail:"过期"},version,400);
  assert.match(rejected.error,/本任务已更新/);
  assert.equal((await panel(local,view)).task.history.at(-1).detail,"输入中");
  assert.equal((await local.summary()).id,b.task.id);
});

test("单案交接按任务登记，切页、新建、同名任务和两路并发不串写",async t=>{
  const local=await fixture(t);
  await local.start();
  const create=(revision,refdes)=>panel(local,"home",{action:"new",project:refdes,projectPath:t.project.projectPath+"-"+refdes,
    revision,name:"同名",interface:"BGA",refdes,p:"P",n:"N"});
  const a=await create(0,"U1"),b=await create(a.revision,"U2");
  const registry=new Map();
  registerTools({tools:{register(tool){registry.set(tool.name,tool)}}},local);
  const root=id=>({agent:{id,session:{id,header:{origin:"user"}}}});
  const left=root("a"),right=root("b");
  const call=async(exec,tool,args)=>JSON.parse(await registry.get("via_workbench_"+tool).execute(args,exec));
  const status=(exec,handoff)=>call(exec,"status",{handoff});
  const note=(exec,{id,revision},detail)=>call(exec,"update",{event:JSON.stringify({id,revision,action:"note",detail})});
  const first=await status(left,a.handoff),second=await status(right,b.handoff);
  assert.equal(first.revisionScope,"task");
  assert.equal(first.id,a.task.id);
  assert.equal((await status(root("a"))).id,a.task.id);
  assert.equal(second.id,b.task.id);
  assert.notEqual(first.revision,first.workspaceRevision);
  const c=await create(b.revision,"U3");
  await Promise.all([note(left,first,"来自 A"),note(right,second,"来自 B")]);
  for(const [src,exec,msg] of [[a,left,"来自 A"],[b,right,"来自 B"]]){
    const state=await panel(local,"task/"+src.task.id);
    assert.equal(state.task.id,src.task.id);
    assert.equal(state.task.history.at(-1).detail,msg);
    const own=await status(exec);
    assert.equal(own.id,src.task.id);
    assert.equal(own.revision,2);
    assert.equal((await local.summary()).id,c.task.id);
    assert.equal(state.cases.length,3);
  }
  assert.equal((await panel(local,"home")).task,null);
  const stale=await status(left);
  await panel(local,"task/"+stale.id,{id:stale.id,revision:stale.workspaceRevision,action:"pause"});
  await assert.rejects(note(left,stale,"旧写入"),/变化|暂停/);
  assert.equal((await status(left)).mode,"paused");
  assert.equal((await local.summary()).id,c.task.id);
  await assert.rejects(status(left,"bad-token"),/失效/);
  assert.equal((await status(left)).id,a.task.id);
  assert.equal((await status(right)).id,b.task.id);
  await assert.rejects(status(right,a.handoff),new RegExp("变化.*caseRevision="+(stale.revision+1)+".*modelInputHash="));
  assert.equal((await status(right)).id,b.task.id);
  assert.equal((await status(root("legacy"),"{}")).id,c.task.id);
  await assert.rejects(status(root("other"),a.handoff),/变化/);
  await assert.rejects(status(root("other")),/交接未确认/);
  await assert.rejects(status(root("other"),b.handoff.replace(b.task.id,c.task.id)),/失效/);
  await assert.rejects(status({agent:{id:"x",session:{id:"x",header:{origin:"subagent"}}}},c.handoff),/根会话/);
  assert.equal((await status(right,c.handoff)).id,c.task.id);
  assert.equal((await status(right)).id,c.task.id);
});

test("自动优化按交接版本登记，切去别案后仍只能核对原意图",async t=>{
  const local=await fixture(t);
  await local.start();
  const dir=t.project.projectPath;
  await mkdir(join(dir,"signed.aedb"),{recursive:true});
  await writeFile(join(dir,"signed.aedt"),"fixture");
  await writeFile(join(dir,"signed.aedb","edb.def"),"fixture");
  const create={action:"new",...t.project,interface:"BGA",refdes:"U1",p:"P",n:"N",name:"A"};
  const first=await panel(local,"home",{...create,revision:0,reviewed:true,version:"V0",evidence:"合成签收",
    design:"Test",model:join(dir,"signed.aedt")});
  const id=first.task.id,view="task/"+id;
  const xml=(await readFile(new URL("../../../.agents/skills/hfss-via-optimization/config.example.xml",import.meta.url),"utf8"))
    .replace('limitDb=""','limitDb="-17"').replace('minCopperGapMil=""','minCopperGapMil="4"').replace('maxDiameterMil=""','maxDiameterMil="15"');
  const uploaded=await panel(local,view,{action:"upload",id,revision:first.revision,filename:"config.xml",data:Buffer.from(xml).toString("base64")});
  const b=await panel(local,"home",{...create,revision:uploaded.revision,name:"B"});
  const ready=await panel(local,view,{action:"freeze",id,revision:b.revision,hash:uploaded.config.hash});
  const event={...JSON.parse(ready.baselinePlan.prompt.match(/\{"action":\s*"autoStart"[^\n]*?\}/)[0]),
    design:"Test",setup:"Setup1",sweep:"Sweep1"};
  assert.notEqual(event.revision,ready.revision);
  const registry=new Map(),exec={agent:{id:"root",session:{id:"root",header:{origin:"user"}}}};
  registerTools({tools:{register(tool){registry.set(tool.name,tool)}}},local);
  const call=async(name,params)=>JSON.parse(await registry.get("via_workbench_"+name).execute(params,exec));
  const before=await call("status",{handoff:ready.handoff});
  assert.equal(before.id,id);
  assert.equal(before.revision,event.revision);
  const c=await panel(local,"home",{...create,revision:ready.revision,name:"C"});
  const result=await call("update",{event:JSON.stringify(event)});
  assert.equal(result.autoNext.action,"dispatch");
  assert.equal(result.intent.number,0);
  assert.equal((await call("status",{})).autoNext.intentId,result.intent.intentId);
  assert.equal((await panel(local,view)).task.intent.intentId,result.intent.intentId);
  assert.equal((await local.summary()).id,c.task.id);
  assert.ok(!(await panel(local,"task/"+b.task.id)).task.intent);
  await assert.rejects(call("update",{event:JSON.stringify(event)}),/同一会话/);
});

test("two hosts cannot publish the same revision twice", async t => {
  const hosts = await fixture(t,2);
  await Promise.all(hosts.map(host=>host.start()));
  const body = Buffer.from(JSON.stringify({action:"new",...t.project,revision:0,name:"示例",interface:"BGA",refdes:"U1",p:"P",n:"N"}));
  const results = await Promise.all(hosts.map(host=>host.call("/api/action",body)));
  assert.deepEqual(results.map(r=>r.status).sort(),[200,400]);
  const [a,b] = await Promise.all(hosts.map(host=>host.summary()));
  assert.equal(a.revision,1);
  assert.equal(a.id,b.id);
});

test("two hosts share chunk offsets without publishing a partial board", async t => {
  const hosts = await fixture(t,2);
  const post = (host, fields) => host.call("/api/action",Buffer.from(JSON.stringify({revision:0,...fields})));
  await Promise.all(hosts.map(host=>host.start()));
  const chunk = Buffer.alloc(3*1024*1024, 65);
  const first = await post(hosts[0],{action:"boardBegin",...t.project,name:"V1",
    filename:"example.BRD",size:chunk.length+1});
  assert.equal(first.status,200);
  const {uploadId,revision} = JSON.parse(first.body);
  assert.equal(revision,0);
  const responses = await Promise.all(hosts.map(host=>post(host,
    {action:"boardChunk",uploadId,offset:0,data:chunk.toString("base64")})));
  assert.deepEqual(responses.map(r=>r.status).sort(),[200,400]);
  assert.deepEqual(JSON.parse(responses.find(r=>r.status===200).body),{offset:chunk.length,revision:0});
  const incomplete = await post(hosts[1],{action:"boardFinish",uploadId});
  assert.equal(incomplete.status,400);
  assert.match(JSON.parse(incomplete.body).error,/完整接收/);
  const state = JSON.parse((await hosts[0].call("/api/state")).body);
  assert.equal(state.revision,0);
  assert.deepEqual(state.boards,[]);
});

test("DSH tools share the active DAG and require a matching read in the same agent", async t => {
  const local = await fixture(t);
  const registry = new Map();
  registerTools({tools:{register(tool){registry.set(tool.name, tool)}}},local);
  const exec = {agent:{}, signal:AbortSignal.timeout(15000)};
  const read = async () => JSON.parse(await registry.get("via_workbench_status").execute({},exec));
  const update = async (s, action, x=exec) => JSON.parse(await registry.get("via_workbench_update")
    .execute({event:JSON.stringify({id:s.id, revision:s.revision, action, detail:"合成记录"})},x));
  const empty = await read();
  assert.equal(empty.tasks.length,0);
  const created = await local.call("/api/action", Buffer.from(JSON.stringify({
    action:"new",...t.project, revision:empty.revision, name:"示例", interface:"BGA", refdes:"U1", p:"P", n:"N"
  })));
  assert.equal(created.status,200,created.body.toString());
  const s = await read();
  assert.equal(s.dag.currentStep,"model.cut");
  assert.equal(s.modelInputs.setup.mode,"serdes112g");
  assert.ok(s.modelPlan.readyKeys.includes("setup"));
  await assert.rejects(update(s,"step",{agent:{}}),/先在同一会话/);
  for (const action of ["back","deleteTask","deleteBoard","deleteProject","editTarget","modelInputs","stackupUpload","modelImport","approve","pickProjectPath","boardReview","freeze","return","new","pause","resume","finish","select","upload","run","open",
                        "boardBegin","boardChunk","boardFinish","boardRetry","boardTarget","boardCut","boardBox"]) {
    await assert.rejects(update(s,action),/仅可登记/);
  }
  const n = await update(s,"note");
  assert.equal(n.revision,s.revision+1);
  await assert.rejects(update(s,"step"),/先在同一会话/);
  const after = await update(n,"step");
  assert.equal(after.dag.currentStep,"model.stackup");
  const ui = JSON.parse((await local.call("/api/state")).body);
  assert.equal(ui.dag.currentStep,after.dag.currentStep);
  const uploadStackup = layer=>local.call("/api/action",Buffer.from(JSON.stringify({
    action:"stackupUpload",id:after.id,revision:after.revision,filename:"layers.xml",
    data:Buffer.from(`<Stackup><Layers>${layer}</Layers></Stackup>`).toString('base64')
  })));
  const incomplete = await uploadStackup('<Layer Name="L2"/>');
  assert.equal(incomplete.status,400);
  assert.match(incomplete.body.toString(),/Type/);
  const attachment = await uploadStackup('<Layer Name="L2" Type="conductor"/>');
  assert.equal(attachment.status,200);
  const ready = await read();
  assert.equal(ready.modelInputs.stackup.file,"layers.xml");
  assert.ok(ready.modelPlan.readyKeys.includes("stackup"));
  assert.ok(!("xml" in ready.modelPlan));
  await assert.rejects(update(ready,"step"),/建模参数/);
  const version = await read();
  const moved = JSON.parse(await registry.get("via_workbench_update").execute({event:JSON.stringify({
    id:version.id,revision:version.revision,action:"step",detail:"合成叠层结果",
    modelInputHash:version.modelInputHash
  })}, exec));
  assert.equal(moved.dag.currentStep,"model.drill");
  const paused = await local.call("/api/action",Buffer.from(JSON.stringify({
    action:"pause",id:moved.id,revision:moved.revision
  })));
  assert.equal(paused.status,200,paused.body.toString());
  await assert.rejects(update(moved,"note"),/暂停/);
  await assert.rejects(update(await read(),"step"),/暂停/);
});

test("build requires an up-to-date read and does not duplicate a native run", async () => {
  const registry = new Map();
  const exec = {agent:{}}, other = {agent:{}};
  const args = {id:"123456789abcde",revision:4,modelInputHash:"a".repeat(64)};
  const ready = {...args,mode:"active",dag:{current:"model"},nativePlan:{available:true}};
  let current=ready, calls=0, started, complete;
  const running = new Promise(resolve=>{started=resolve});
  const release = new Promise(resolve=>{complete=resolve});
  registerTools({tools:{register(tool){registry.set(tool.name,tool)}}}, {
    async summary(){return current},
    async build(actual){
      assert.deepEqual(actual,args);
      calls++;
      started();
      await release;
      current={...ready,revision:10,model:"case.aedt",dag:{current:"review",currentStep:"review.approve"}};
      return {id:current.id,revision:10,ok:true,model:current.model,validated:true};
    }
  });
  const read = () => registry.get("via_workbench_status").execute({},exec);
  const build = (arg=args,session=exec) => registry.get("via_workbench_build").execute(arg,session);
  await assert.rejects(build(),/先在同一会话/);
  await read();
  await assert.rejects(build(args,other),/先在同一会话/);
  for(const patch of [{id:"other"},{revision:3},{modelInputHash:"bad"}]){
    await assert.rejects(build({...args,...patch}),/先在同一会话/);
  }
  for(const patch of [{id:"other"},{revision:5},{modelInputHash:"b".repeat(64)},{mode:"manual"},
                      {mode:"paused"},{dag:{current:"review"}},{nativePlan:{available:false}}]){
    current=ready;
    await read();
    current={...ready,...patch};
    await assert.rejects(build(),/已变化/);
  }
  await read();
  await assert.rejects(build(),/先在同一会话/);
  assert.equal(calls,0);
  current=ready;
  await read();
  const result=build();
  await running;
  await assert.rejects(build(args,other),/正在进行/);
  complete();
  const receipt=JSON.parse(await result);
  assert.equal(receipt.ok,true);
  assert.equal(receipt.state.currentStep,"review.approve");
  assert.equal(receipt.state.revision,10);
  assert.equal(receipt.warning,undefined);
  await assert.rejects(build(),/先在同一会话/);
  assert.equal(calls,1);
});

test("明确的失败直接返回，不再阻塞于工作台回读",async ()=>{
  const registry=new Map(),exec={agent:{}};
  const args={id:"123456789abcde",revision:4,modelInputHash:"a".repeat(64)};
  let reads=0;
  registerTools({tools:{register(tool){registry.set(tool.name,tool)}}},{
    async summary(){
      reads++;
      return {...args,mode:"active",dag:{current:"model"},nativePlan:{available:true}};
    },
    async build(){return {ok:false,error:"叠层导入失败"}}
  });
  await registry.get("via_workbench_status").execute({},exec);
  const result=JSON.parse(await registry.get("via_workbench_build").execute(args,exec));
  assert.equal(reads,2);
  assert.equal(result.error,"叠层导入失败");
  assert.match(result.warning,/via_workbench_status.*只读.*勿重复启动/);
  await assert.rejects(registry.get("via_workbench_build").execute(args,exec),/先在同一会话/);
});

async function stubBuilder(t,script){
  const root=await mkdtemp(join(tmpdir(),"via test "));
  const dir=join(root,"workflows","via-workbench");
  const local=service({root,python:process.env.VIA_PYTHON||"python",dataDir:root,port:0});
  t.after(async()=>{
    local.close();
    for(let i=0;i<60 && local.running;i++)await sleep(50);
    await rm(root,{recursive:true,force:true,maxRetries:4});
  });
  await mkdir(dir,{recursive:true});
  // These stubs never open an AEDT session, a real workbench or a socket.
  await writeFile(join(dir,"serve.py"),'import sys\nprint(\'{"service":"via-workbench","port":49617}\',flush=True)\nsys.stdin.read()\n');
  await writeFile(join(dir,"fast_model.py"),script);
  return {local,dir};
}

test("native subprocess uses the service port and only accepts the final matching receipt",async t=>{
  const {local}=await stubBuilder(t,[
    "import json, os, sys",
    "args=dict(zip(sys.argv[1::2], sys.argv[2::2]))",
    "assert args['--port']=='49617' and args['--hash']=='9'*64",
    "rev=int(args['--revision'])",
    "key=os.environ.get('VIA_CASE_CLAIM_KEY')",
    "assert (not key) if rev<6 else (key=='c'*64 and key not in ' '.join(sys.argv))",
    "result=dict(ok=True, model='case.aedt', validated=True, revision=rev+1, id=args['--id'])",
    "if rev==2: result.update(ok=False, error='原生校验失败')",
    "if rev==3: result['id']='other'",
    "if rev in (7,8): result.update(ok=False,error=key)",
    "print('log')",
    "payload=json.dumps(result,ensure_ascii=False)",
    "if rev==8: payload=payload.replace(key,r'\\u0063'*64)",
    "print('VIA_RESULT '+payload)",
    "if rev==4: print('trailing output')",
    "if rev in (2,5): sys.exit(1)"
  ].join("\n"));
  const run=revision=>local.build({id:"123456789abcde",modelInputHash:"9".repeat(64),revision,
    claimKey:revision>=6?"c".repeat(64):undefined});
  assert.equal((await run(1)).validated,true);
  assert.equal((await run(2)).error,"原生校验失败");
  assert.equal((await run(6)).validated,true);
  for(const rev of [3,4,5,7,8])await assert.rejects(run(rev),/建模回执/);
});

test("叠层阶段和崩溃有独立等待上限，失败回执无需等 Python 退出，后台进程不被杀掉",async t=>{
  const {local,dir}=await stubBuilder(t,`
import json, sys, time
from pathlib import Path
args=dict(zip(sys.argv[1::2],sys.argv[2::2]))
rev=int(args["--revision"])
def stage(phase, ident=args["--id"]):
    return "VIA_STAGE "+json.dumps(dict(id=ident,phase=phase))
def split(line):
    print(line[:6],end="",flush=True)
    time.sleep(.02)
    print(line[6:],flush=True)
split(stage(["", "preflight", "stackup", "crash", "crash"][rev]))
if rev==2:
    print(stage("active","b"*14))
    print(stage("stackup"))
if rev==3:
    print(stage("active"))
    print(stage("stackup"))
if rev==4:
    split("VIA_RESULT "+json.dumps(dict(ok=False,error="叠层导入中断"),ensure_ascii=False))
flag=Path(str(rev))
deadline=time.monotonic()+4
while not flag.exists() and time.monotonic()<deadline:
    time.sleep(.02)
flag.with_suffix(".done").write_text("released" if flag.exists() else "expired")
`);
  const timers=[],original=globalThis.setTimeout;
  t.mock.method(globalThis,"setTimeout",(fn,ms,...args)=>{
    if(ms===75000||ms===12000){timers.push(ms);ms=250}
    return original(fn,ms,...args);
  });
  for(const revision of [1,2,3,4]){
    const flag=join(dir,String(revision));
    try{
      const run=local.build({id:"123456789abcde",revision,modelInputHash:"9".repeat(64)});
      if(revision===4)assert.equal((await run).error,"叠层导入中断");
      else await assert.rejects(run,[null,/叠层预检.*75 秒.*只读.*勿重复启动/,
        /叠层导入.*75 秒.*只读.*勿重复启动/,/AEDT 意外退出.*12 秒.*只读.*勿重复启动/][revision]);
    }finally{
      await writeFile(flag,"stop");
      let state;
      for(let i=0;i<100&&!state;i++){
        await sleep(30);
        state=await readFile(flag+".done","utf8").catch(()=>"");
      }
      assert.equal(state,"released","必须先返回工具结果并让原生进程自行结束");
    }
  }
  assert.deepEqual(timers,[75000,75000,12000,12000]);
});

test("只处理本任务的完整阶段行，恢复普通阶段可长时间执行，崩溃后不得报成功",async t=>{
  const {local}=await stubBuilder(t,`
import json, sys, time
args=dict(zip(sys.argv[1::2],sys.argv[2::2]))
rev=int(args["--revision"])
def stage(phase, ident=args["--id"]):
    return "VIA_STAGE "+json.dumps(dict(id=ident,phase=phase))
success="VIA_RESULT "+json.dumps(dict(ok=True,id=args["--id"],revision=rev+1,validated=True,model="ok.aedt"))
if rev==1:
    print("\\n".join([stage("preflight"),stage("active"),stage("stackup"),stage("active")]))
    print(stage("crash","b"*14))
    print("x"*70000+stage("crash"))
    print("VIA_RESULT "+json.dumps(dict(ok=False,id="b"*14,error="other")))
    print("VIA_RESULT "+json.dumps(dict(ok=False,error="incomplete")),end="",flush=True)
    time.sleep(.04)
    print("invalid")
    time.sleep(.25)
elif rev==2:
    print(stage("crash"))
    print(stage("active"))
print(success,flush=True)
if rev==3:
    time.sleep(.1)
    sys.exit(9)
`);
  const original=globalThis.setTimeout;
  t.mock.method(globalThis,"setTimeout",(fn,ms,...args)=>
    original(fn,ms===75000||ms===12000?140:ms,...args));
  const run=revision=>local.build({id:"123456789abcde",revision,modelInputHash:"9".repeat(64)});
  assert.equal((await run(1)).validated,true);
  await assert.rejects(run(2),/AEDT 意外退出.*勿重复启动/);
  await assert.rejects(run(3),/退出码 9/);
});

test("建模进程退出后即使后代持有 stdout 也能返回异常或校验完整回执",async t=>{
  const {local,dir}=await stubBuilder(t,`
import json, os, subprocess, sys
args=dict(zip(sys.argv[1::2],sys.argv[2::2]))
rev=int(args["--revision"])
subprocess.Popen([sys.executable,"-B","-c", """
import sys, time
from pathlib import Path
flag=Path(sys.argv[1])
deadline=time.monotonic()+6
while not flag.exists() and time.monotonic()<deadline:
    time.sleep(0.03)
flag.with_suffix(".done").write_text("released" if flag.exists() else "expired")
""",str(rev)],stdin=subprocess.DEVNULL,stdout=sys.stdout,stderr=subprocess.DEVNULL)
if rev==1:
    print("not a receipt")
    os._exit(23)
print("VIA_RESULT "+json.dumps(dict(ok=True,id=args["--id"],revision=rev+1,validated=True,model="ok.aedt")))
`);
  for(const revision of [1,2]){
    const flag=join(dir,String(revision));
    try{
      const run=local.build({id:"123456789abcde",revision,modelInputHash:"9".repeat(64)});
      if(revision===1)await assert.rejects(run,/退出码 23.*via_workbench_status/);
      else assert.equal((await run).revision,revision+1);
    }finally{
      await writeFile(flag,"stop");
      let state;
      for(let i=0;i<100&&!state;i++){
        await sleep(30);
        state=await readFile(flag+".done","utf8").catch(()=>"");
      }
      assert.equal(state,"released","工具调用应先于后代关闭 stdout 返回");
    }
  }
});

function agents(local) {
  const registry = new Map();
  registerTools({tools:{register(tool){registry.set(tool.name,tool)}}},local);
  return (agent={})=>{
    const exec={agent};
    async function run(name,args){
      const text=await registry.get("via_workbench_"+name).execute(args,exec);
      assert.ok(!text.includes("claimKey"));
      return JSON.parse(text);
    }
    return {
      list:()=>run("cases",{action:"list"}),
      claim:({id,revision},owner="子会话")=>run("cases",{action:"claim",id,revision,owner}),
      release:({id,revision})=>run("cases",{action:"release",id,revision}),
      read:id=>run("status",{id}),
      build:({id,revision,modelInputHash})=>run("build",{id,revision,modelInputHash}),
      note:({id,revision},extra)=>run("update",{event:JSON.stringify({action:"note",id,revision,detail:"测试"+id,...extra})})
    };
  };
}

test("a root can recover a single-case handoff only by re-reading the active workspace",async ()=>{
  const args={id:"123456789abcde",revision:42,modelInputHash:"a".repeat(64)};
  const ready={...args,mode:"active",dag:{current:"model"},nativePlan:{available:true}};
  let current=ready, launches=0;
  const make=agents({
    async summary(){return current},
    async call(path,data){
      const msg=JSON.parse(data);
      assert.equal(msg.action,"caseSummary"); // A read must never claim.
      if(msg.id!==args.id)return {status:400,body:Buffer.from('{"error":"任务不存在"}')};
      assert.deepEqual(msg,{action:"caseSummary",id:args.id});
      const row={...ready,caseId:args.id,revision:1,workspaceRevision:42,ownsClaim:false};
      return {status:200,body:Buffer.from(JSON.stringify(row))};
    },
    async build(values){
      assert.deepEqual(values,args);
      launches++;
      current={...ready,revision:43,dag:{current:"review"},model:"mock.aedt"};
      return {id:current.id,revision:43,model:current.model,ok:true,validated:true};
    }
  });
  const root=make({id:"root",session:{id:"root",header:{origin:"user"}}});
  const task=await root.read(args.id);
  assert.equal(task.revision,1);
  assert.equal(task.workspaceRevision,42);
  assert.equal(task.revisionScope,"case");
  assert.equal(task.readOnly,true);
  assert.match(task.writeHint,/via_workbench_status\(\{\}\)/);
  assert.doesNotMatch(task.configHint,/via_workbench_build/);
  await assert.rejects(root.build(args),/via_workbench_status\(\{\}\)/);
  await assert.rejects(root.build(task),/认领/);
  await assert.rejects(root.note(task),/认领/);
  const active=await root.read();
  assert.equal(active.revision,42);
  assert.equal(active.revisionScope,"workspace");
  assert.ok(!active.readOnly);
  await assert.rejects(root.build(task),/同一会话/);
  await assert.rejects(root.read("b".repeat(14)),/任务不存在/);
  await assert.rejects(root.build(args),/同一会话/);
  for(const changed of [{id:"b".repeat(14)},{revision:43},{owner:"另一会话"},{modelInputHash:"c".repeat(64)}]){
    await root.read();
    current={...ready,...changed};
    await assert.rejects(root.build(args),/已变化/);
    current=ready;
  }
  assert.equal(launches,0);
  const result=await root.build(await root.read());
  assert.equal(result.ok,true);
  assert.equal(launches,1);
  await assert.rejects(root.build(args),/同一会话/);
});

test("a delayed workspace read cannot replace a newer read-only lookup even at equal revisions",async ()=>{
  const row={id:"123456789abcde",revision:1,modelInputHash:"a".repeat(64),
    mode:"active",dag:{current:"model"},nativePlan:{available:true}};
  let finish;
  const delayed=new Promise(resolve=>{finish=resolve});
  const root=agents({
    summary:()=>delayed,
    async call(path,data){
      assert.equal(JSON.parse(data).action,"caseSummary");
      const single={...row,caseId:row.id,workspaceRevision:1,ownsClaim:false};
      return {status:200,body:Buffer.from(JSON.stringify(single))};
    },
    async build(){assert.fail("未授权建模")}
  })({id:"root",session:{id:"root",header:{origin:"user"}}});
  const pending=root.read();
  const single=await root.read(row.id);
  finish(row);
  await assert.rejects(pending,/重新核对/);
  await assert.rejects(root.build(single),/认领/);
});

test("a manual child or a root that tried claiming cannot switch to a global write",async t=>{
  const local=await fixture(t),make=agents(local);
  const resp=await local.call("/api/action",Buffer.from(JSON.stringify({
    action:"new",...t.project,revision:0,name:"演练",interface:"BGA",refdes:"U1",p:"P",n:"N"
  })));
  assert.equal(resp.status,200);
  const {id}=JSON.parse(resp.body).task;
  const child=make({id:"child",session:{id:"child",header:{origin:"subagent",parentSession:"root"}}});
  await assert.rejects(child.note(await child.read()),/认领/);
  await child.read(id);
  await assert.rejects(child.note(await child.read()),/认领/);
  const root=make({id:"root",session:{id:"root",header:{origin:"user"}}});
  const target=await root.read(id);
  await assert.rejects(root.claim({...target,revision:target.revision+1}),/版本/);
  await assert.rejects(root.note(await root.read()),/认领/);
  await root.claim(target);
  await assert.rejects(root.note(await root.read()),/认领/);
  const owned=await root.read(id);
  assert.equal(owned.ownsClaim,true);
  assert.ok(!owned.readOnly);
  const note=await root.note(owned);
  await root.release(note);
  await assert.rejects(root.note(await root.read()),/认领/);
});

test("two hosts and three agents isolate writes, stale claims and legacy selection",async t=>{
  const [local,peer]=await fixture(t,2);
  const make=agents(local), root=make(), legacy=make(), left=make(), right=agents(peer)();
  async function post(body){
    const r=await local.call("/api/action",Buffer.from(JSON.stringify(body)));
    assert.equal(r.status,200,r.body.toString());
    return JSON.parse(r.body);
  }
  const ids=[];
  for(const i of [0,1,2]){
    const s=await post({action:"new",...t.project,revision:i,name:"任务 "+i,interface:"BGA",refdes:"U"+i,p:"P",n:"N"});
    ids.push(s.task.id);
  }
  const list=await root.list();
  assert.equal(list.cases.length,3);
  assert.ok(!JSON.stringify(list).includes("projectPath"));
  const [a,b,c]=ids.map(id=>list.cases.find(row=>row.id===id));
  await assert.rejects(root.note(await root.read(a.id)),/认领/);
  const race=await Promise.allSettled([left.claim(a),right.claim(a)]);
  assert.equal(race.filter(item=>item.status==="fulfilled").length,1);
  const [worker,other]=race[0].status==="fulfilled"?[left,right]:[right,left];
  await assert.rejects(worker.note({...a,revision:a.revision+1}),/同一会话/);
  await assert.rejects(worker.claim(b),/先释放/);
  await other.claim(b);
  const sa=await worker.read(a.id), sb=await other.read(b.id);
  assert.ok(sa.ownsClaim&&sb.ownsClaim);
  await assert.rejects(worker.note(sb),/同一会话/);
  await assert.rejects(worker.note(sa,{caseId:b.id}),/仅可登记/);
  await assert.rejects(worker.note(sa,{claimKey:"0".repeat(64)}),/仅可登记/);
  await assert.rejects(root.release(sa),/未认领/);
  assert.equal((await legacy.note(await legacy.read())).id,c.id);
  const [na,nb]=await Promise.all([worker.note(sa),other.note(sb)]);
  assert.equal(na.revision,sa.revision+1);
  assert.equal(nb.revision,sb.revision+1);
  assert.equal((await legacy.read()).id,c.id);
  await post({action:"select",id:a.id,revision:(await root.list()).revision});
  await assert.rejects(legacy.note(await legacy.read()));
  await assert.rejects(worker.note(await worker.read()),/认领/);
  const old=await worker.read(a.id);
  const paused=await post({action:"pause",caseId:a.id,id:a.id,revision:old.revision});
  const restored=await post({action:"resume",caseId:a.id,id:a.id,revision:paused.revision,detail:"已确认无在途作业"});
  await root.claim({id:a.id,revision:restored.revision}); // Deliberately reuse the owner's name.
  await assert.rejects(worker.note(old),/会话记录|归属/);
  await assert.rejects(worker.note(await worker.read(a.id)),/认领/);
  await assert.rejects(worker.claim(c),/版本/); // The legacy note advanced C alone.
  await worker.claim(await worker.read(c.id));
  const nc=await worker.note(await worker.read(c.id));
  await worker.release(nc);
  await assert.rejects(worker.note(await worker.read(c.id)),/认领/);
  await other.release(await other.note(nb));
  assert.equal((await legacy.read()).id,a.id);
  assert.equal((await root.list()).cases.filter(row=>row.owner).length,1);
  await root.release(await root.read(a.id));
  assert.ok((await root.list()).cases.every(row=>!row.owner));
});

test("a lost claim response can be reconciled only in the original session",async t=>{
  const local=await fixture(t);
  const response=await local.call("/api/action",Buffer.from(JSON.stringify({
    action:"new",...t.project,revision:0,name:"中断",interface:"BGA",refdes:"U1",p:"P",n:"N"
  })));
  assert.equal(response.status,200);
  const original=agents({
    async call(path,data,signal){
      const result=await local.call(path,data,signal);
      if(JSON.parse(data).action==="caseClaim")throw new Error("模拟回执丢失");
      return result;
    }
  })();
  const [row]=(await original.list()).cases;
  await assert.rejects(original.claim(row),/模拟回执丢失/);
  const restarted=agents(local)();
  const visible=await restarted.read(row.id);
  assert.equal(visible.ownsClaim,false);
  await assert.rejects(restarted.claim(visible),/已被认领/);
  const recovered=await original.read(row.id);
  assert.equal(recovered.ownsClaim,true);
  await original.release(recovered);
  await restarted.claim(await restarted.read(row.id));
  await restarted.release(await restarted.read(row.id));
});

test("parallel builds are locked per case and use the claiming agent's credential",async ()=>{
  const [a,b]=["a","b"].map(ch=>({id:ch.repeat(14),revision:1,modelInputHash:ch.repeat(64),
    mode:"active",dag:{current:"model"},nativePlan:{available:true}}));
  const rows=[a,b], keys=new Map();
  let complete,started;
  const barrier=new Promise(resolve=>{complete=resolve});
  const running=new Promise(resolve=>{started=resolve});
  const make=agents({
    async call(path,data){
      const {action,id,claimKey,caseId}=JSON.parse(data);
      const row=rows.find(r=>r.id===id);
      const send=value=>({status:200,body:Buffer.from(JSON.stringify(value))});
      if(action==="caseList")return send({cases:rows});
      if(action==="caseClaim"){
        assert.equal(caseId,id);
        assert.ok(/^[0-9a-f]{64}$/.test(claimKey));
        keys.set(id,claimKey);
        row.revision++;
        return send({caseId:id,revision:row.revision});
      }
      assert.equal(action,"caseSummary");
      return send({...row,caseId:id,ownsClaim:!!claimKey&&claimKey===keys.get(id)});
    },
    async build({id,caseId,claimKey}){
      assert.equal(id,caseId);
      assert.ok(claimKey&&claimKey===keys.get(id));
      if(id===a.id){
        started();
        await barrier;
        return {ok:false,error:"模拟原生失败"};
      }
      b.revision++;
      b.model="b.aedt";
      b.dag={current:"review"};
      return {ok:true,id,model:b.model,revision:b.revision,validated:true};
    }
  });
  const first=make(), second=make();
  await assert.rejects(first.build(await first.read(a.id)),/认领/);
  await assert.rejects(first.claim(a,"  "),/负责人/);
  const pending=first.claim(a);
  await assert.rejects(first.claim(b),/正在更改/);
  await pending;
  await second.claim(b);
  assert.equal(new Set(keys.values()).size,2);
  const sa=await first.read(a.id), sb=await second.read(b.id);
  const build=first.build(sa);
  await running;
  try{
    await assert.rejects(first.release(sa),/正在进行/);
    await assert.rejects(second.build(sa),/正在进行/);
    const done=await second.build(sb);
    assert.equal(done.warning,undefined);
    assert.equal(done.state.id,b.id);
  }finally{complete()}
  assert.equal((await build).ok,false);
  await assert.rejects(first.build(sa),/同一会话/);
});

test("DSH queue read is local, bounded to public fields and cannot authorize or abort", async () => {
  const registry=new Map(), exec={agent:{}}, actions=[];
  const state={id:"A",revision:2,mode:"active",submission:{queueManaged:true}};
  registerTools({tools:{register(tool){registry.set(tool.name,tool)}}},{
    async summary(){return state},
    async call(path,body){
      assert.equal(path,"/api/action");
      actions.push(JSON.parse(body));
      return {status:200,body:Buffer.from(JSON.stringify({limits:{build:2},used:{build:1},configured:true,
        entries:[{id:"A",kind:"build",state:"active",workerPid:1234,key:"private"}],
        jobs:[{id:"B",mode:"mock",state:"SUCCEEDED",jobId:32,detail:"verified",intentId:"private"}],
        server:"private",token:"private"}))};
    }
  });
  const queue=registry.get("via_workbench_queue");
  const summary=await queue.execute({},exec);
  assert.doesNotMatch(summary,/private|workerPid|intentId/);
  assert.equal(JSON.parse(summary).jobs[0].jobId,32);
  await assert.rejects(queue.execute({action:"run"},exec),/只读/);
  await registry.get("via_workbench_status").execute({},exec);
  await assert.rejects(registry.get("via_workbench_update").execute({
    event:JSON.stringify({id:"A",revision:2,action:"abort",detail:"requested"})},exec),/工程师/);
  assert.deepEqual(actions,[{action:"queueStatus"}]);
});

test("a successful update cannot acknowledge another selection or a concurrent revision", async () => {
  const registry = new Map();
  const exec = {agent:{}};
  let active = {id:"A", revision:3, mode:"active"};
  const writes = [];
  registerTools({tools:{register(tool){registry.set(tool.name,tool)}}}, {
    async summary(){return active},
    async call(path, data){
      assert.equal(path,"/api/action");
      writes.push(JSON.parse(data));
      const committed = {...active, revision:active.revision+1};
      active = writes.length === 1 ? {...committed, id:"B", revision:5}
        : writes.length === 2 ? {...committed, revision:7} : committed;
      return {status:200, body:Buffer.from(JSON.stringify(committed))};
    }
  });
  const read = async () => JSON.parse(await registry.get("via_workbench_status").execute({},exec));
  const update = ({id,revision}, fields={}) => registry.get("via_workbench_update").execute({
    event:JSON.stringify({id,revision,action:"note",detail:"合成证据",...fields})
  },exec);
  const a = await read();
  await assert.rejects(update(a, {action:"submit", intentId:"attempt-1", jobId:"J1", version:"R5"}), /原任务已登记.*via_workbench_status/);
  assert.deepEqual(writes,[{id:"A",revision:3,action:"submit",intentId:"attempt-1",jobId:"J1",version:"R5",detail:"合成证据"}]);
  await assert.rejects(update(active), /先在同一会话/);
  await assert.rejects(update(a), /先在同一会话/);
  await assert.rejects(update(await read()), /原任务已登记/);
  await assert.rejects(update(active), /先在同一会话/);
  assert.equal(JSON.parse(await update(await read())).revision,8);
  active = {...active,mode:"manual"};
  await assert.rejects(update(await read()), /接手/);
  assert.equal(writes.length,3);
});

test("loopback panel filters routes and embeds only same-origin UI", async t => {
  const local = await fixture(t);
  const serve = handler(local);
  async function send(path, method="GET", headers={}, remoteAddress="127.0.0.1", body={}) {
    const res={writeHead(status,values){this.status=status;this.headers=values}, end(body){this.body=body}};
    const req={method,headers:{host:"localhost:7890",...headers},socket:{remoteAddress},url:"/api/hfss-via"+path,
      async *[Symbol.asyncIterator](){yield Buffer.from(JSON.stringify(body))}};
    await serve(req,res);
    return res;
  }
  assert.equal((await send("/status","GET",{},"192.0.2.1")).status,403);
  assert.equal((await send("/status","GET",{host:"remote.test"})).status,403);
  assert.equal((await send("/status","GET",{origin:"http://localhost:8080"})).status,403);
  assert.equal((await send("/ui/api/action","POST")).status,403);
  assert.equal((await send("/ui/../../service.json")).status,404);
  assert.equal((await send("/start","POST")).status,404);
  assert.equal(local.running,false);
  assert.equal((await send("/start","POST",{"x-via-workbench":"1"})).status,200);
  const ui = await send("/ui/?agent=dsh");
  assert.equal(ui.status,200);
  assert.match(ui.headers["Content-Security-Policy"],/frame-ancestors 'self'/);
  assert.match(ui.body.toString(),/dag.js/);
  const missing = await send("/ui/api/final-report","GET",{"x-via-selection":"task/deleted"});
  assert.equal(missing.status,404);
  assert.match(JSON.parse(missing.body).error,/找不到这个任务/);
  const diagnostic = await send("/ui/api/version");
  assert.equal(diagnostic.status,200);
  assert.equal(diagnostic.headers["Cache-Control"],"no-store");
  const info = JSON.parse(diagnostic.body);
  assert.equal(info.hostVersion,info.running.version);
  assert.equal(info.hostFingerprint,info.disk.plugin);
  assert.equal(JSON.parse((await send("/status")).body).hostVersion,info.hostVersion);
  assert.ok(ui.body.toString().includes("app.js?v="+info.ui));
  const client = await readFile(new URL("./client.js",import.meta.url),"utf8");
  assert.ok(client.includes('const shellVersion = "'+info.hostVersion+'"'));
  assert.equal((await send("/ui/app.js?v="+info.ui)).status,200);
  assert.equal((await send("/ui/dag.css")).status,200);
  assert.equal((await send("/ui/boards.css")).status,200);
  const burstPaths = [
    "/ui/", "/ui/style.css", "/ui/geometry.css", "/ui/dag.css", "/ui/boards.css", "/ui/model-inputs.css",
    "/ui/queue-settings.css", "/ui/geometry.js", "/ui/dag.js", "/ui/boards.js", "/ui/model-inputs.js",
    "/ui/queue-settings.js", "/ui/report.js", "/ui/app.js", "/ui/api/state", "/ui/api/version"
  ];
  const burst = await Promise.all([...burstPaths, ...burstPaths].map(p => send(p)));
  assert.deepEqual(burst.map(r => r.status), Array(burstPaths.length * 2).fill(200));
  assert.equal((await send("/ui/model-inputs.js")).status,200);
  assert.equal((await send("/ui/model-inputs.css")).status,200);
  assert.equal((await send("/ui/boards.js")).status,200);
  assert.equal((await send("/ui/queue-settings.js")).status,200);
  assert.equal((await send("/ui/report.js")).status,200);
  assert.equal((await send("/ui/queue-settings.css")).status,200);
  assert.equal((await send("/ui/api/summary")).status,404);
  const headers = {host:"127.0.0.1:7890","x-via-workbench":"1","content-type":"application/json"};
  const settings=await send("/ui/api/action","POST",headers,"127.0.0.1",{action:"queueConfigRead"});
  assert.equal(settings.status,200);
  const panel=JSON.parse(settings.body);
  assert.equal(panel.tokenSaved,false);
  assert.equal(panel.runner.state,"stopped");
  assert.equal(panel.config.allowReal,false);
  assert.equal((await send("/ui/api/action","POST",headers,"127.0.0.1",{action:"queueConfigStart"})).status,400);
  assert.equal((await send("/ui/api/action","POST",{...headers,origin:"https://other.test"})).status,403);
  assert.equal((await send("/ui/api/action","OPTIONS",headers)).status,404);
  const forwarded = await send("/ui/api/action","POST",headers,"127.0.0.1",{
    action:"new",...t.project,revision:0,name:"桌面转发",interface:"BGA",refdes:"U1",p:"P",n:"N"
  });
  assert.equal(forwarded.status,200);
  assert.equal(JSON.parse(forwarded.body).dag.currentStep,"model.cut");
});

test("未绑定会话交接失败后禁止误读页面，随后建立的持久绑定立即生效",async()=>{
  const id="abcdef12345678",exec={agent:{id:"late",session:{id:"late",header:{origin:"user"}}}};
  let binding,status;
  registerTools({tools:{register(tool){if(tool.name==="via_workbench_status")status=tool.execute}}},{
    async summary(_,target){
      assert.equal(target,id);
      return {id,revision:6,caseRevision:6,workspaceRevision:9};
    }
  },{bindingForSession:()=>binding});
  await assert.rejects(status({handoff:"invalid"},exec),/失效/);
  await assert.rejects(status({},exec),/交接未确认/);
  binding={id,persistent:true};
  assert.equal(JSON.parse(await status({},exec)).id,id);
});

test("任务专属会话持久绑定：免 handoff 自动读写本任务并注入系统上下文，重启后保留", async t => {
  const local = await fixture(t);
  await local.start();
  const dataDir = await mkdtemp(join(tmpdir(), "via-sessions-"));
  t.after(() => rm(dataDir, {recursive: true, force: true, maxRetries: 4}));

  const store1 = taskSessionStore(dataDir);
  const create = (revision, refdes, name) => panel(local, "home", {
    action: "new", ...t.project, revision, name, interface: "连接器", refdes, p: "P_" + refdes, n: "N_" + refdes
  });
  const a = await create(0, "J1", "MEZZ_L9");
  const b = await create(a.revision, "J2", "MEZZ_L7");

  // 通过 HTTP 接口绑定任务 A 到专属会话 sess-a
  const handle = handler(local, store1);
  async function apiCall(path, method = "GET", headers = {}, body = null) {
    const raw = body ? Buffer.from(JSON.stringify(body)) : null;
    const req = {
      method, url: "/api/hfss-via" + path,
      socket: {remoteAddress: "127.0.0.1"},
      headers: {host: "127.0.0.1:7890", ...headers},
      async *[Symbol.asyncIterator]() { if (raw) yield raw; }
    };
    const res = {
      headers: {},
      writeHead(status, h) { this.status = status; this.headers = h || {}; },
      end(chunk = "") { this.body = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk); }
    };
    await handle(req, res);
    return {status: res.status, body: JSON.parse(res.body.toString())};
  }
  const postHeaders = {"x-via-workbench": "1", "content-type": "application/json"};
  assert.equal((await apiCall("/task-session", "POST", {}, {taskId: a.task.id, sessionId: "sess-a"})).status, 403);
  const bound = await apiCall("/task-session", "POST", postHeaders, {
    taskId: a.task.id, sessionId: "sess-a", title: "MEZZ_L9"
  });
  assert.equal(bound.status, 200);
  assert.equal(bound.body.sessionId, "sess-a");
  assert.equal((await apiCall("/task-session?taskId=" + a.task.id)).body.sessionId, "sess-a");
  assert.equal((await apiCall("/task-session?sessionId=sess-a")).body.taskId, a.task.id);

  // 模拟 DSH 重启，从磁盘重新加载持久化映射
  const store2 = taskSessionStore(dataDir);
  assert.equal(store2.getBySession("sess-a"), a.task.id);

  // 验证系统提示词上下文仅对已绑定会话注入
  let registeredCtx = null;
  registerTaskPrompt({
    systemPrompt: {context(cfg) { registeredCtx = cfg; return () => {}; }},
    effect(fn) { fn(); }
  }, store2);
  assert.ok(registeredCtx);
  assert.match(registeredCtx.text({session: {id: "sess-a"}}), new RegExp(a.task.id));
  assert.match(registeredCtx.text({session: {id: "sess-a"}}), /MEZZ_L9/);
  assert.equal(registeredCtx.text({session: {id: "other-sess"}}), "");

  // 验证已绑定会话免 handoff 直接读取和写入任务 A（即使当前工作台在任务 B 上）
  const registry = new Map();
  registerTools({tools: {register(tool) { registry.set(tool.name, tool); }}}, local, store2);
  const execA = {agent: {id: "sess-a", session: {id: "sess-a", header: {origin: "user"}}}};
  const call = async (exec, tool, args = {}) => JSON.parse(await registry.get("via_workbench_" + tool).execute(args, exec));

  for(const handoff of ["{}", "", "null", "  ", " { \n } ", null, undefined, " none ", {}, " NULL "]){
    const state=await call(execA,"status",{handoff});
    assert.equal(state.id,a.task.id);
    assert.equal(state.revisionScope,"task");
  }
  await assert.rejects(call(execA,"status",{handoff:"bad-token"}),/失效/);
  assert.equal((await call({agent:{...execA.agent}},"status")).id,a.task.id);
  const s1 = await call(execA, "status", {});
  assert.equal(s1.id, a.task.id);
  assert.equal(s1.revisionScope, "task");
  assert.equal(s1.readOnly, undefined);
  await assert.rejects(call(execA,"update",{event:JSON.stringify({
    id:s1.id,revision:s1.workspaceRevision,action:"note",detail:"工作区版本不可替代任务版本"
  })}),new RegExp("caseRevision="+s1.revision+".*modelInputHash="));

  // 即使显式传入本案 id，仍保持本案可写作用域
  const s1ById = await call(execA, "status", {id: a.task.id});
  assert.equal(s1ById.id, a.task.id);
  assert.equal(s1ById.readOnly, undefined);

  const afterNote = await call(execA, "update", {
    event: JSON.stringify({id: a.task.id, revision: s1ById.revision, action: "note", detail: "专属会话直写"})
  });
  assert.equal(afterNote.id, a.task.id);
  assert.equal(afterNote.revision, s1ById.revision + 1);

  // 查询另一个任务 B 仍严格只读，不会越权串写
  const sB = await call(execA, "status", {id: b.task.id});
  assert.equal(sB.id, b.task.id);
  assert.equal(sB.readOnly, true);
  await assert.rejects(
    call(execA, "update", {event: JSON.stringify({id: b.task.id, revision: sB.revision, action: "note", detail: "越权"})}),
    /只可查看/
  );
});

test("本案记忆保持读取绑定，工具拒绝代确认，面板代理隔离任务版本",async t=>{
  const local=await fixture(t);
  await local.start();
  const data={action:"new",...t.project,name:"示例",interface:"BGA",refdes:"U1",p:"P",n:"N"};
  const a=await panel(local,"home",{...data,revision:0});
  const registry=new Map(),exec={agent:{}};
  registerTools({tools:{register(tool){registry.set(tool.name,tool)}}},local);
  const status=async args=>JSON.parse(await registry.get("via_workbench_status").execute(args,exec));
  const memory=async body=>JSON.parse(await registry.get("via_workbench_memory").execute({event:JSON.stringify(body)},exec));
  const {id,caseRevision}=await status({});
  const q={action:"memoryQuery",id,caseRevision};
  const b=await panel(local,"home",{...data,name:"示例 U2",refdes:"U2",revision:a.revision});
  assert.deepEqual((await memory(q)).checks,["补证据"]);
  assert.equal((await local.summary()).id,b.task.id);
  await assert.rejects(memory({...q,id:b.task.id}),/原任务/);
  await assert.rejects(memory({...q,claimKey:"forged"}),/原任务/);
  await assert.rejects(memory({...q,action:"correctionCreate"}),/原任务/);
  assert.equal((await status({id})).readOnly,true);
  await assert.rejects(memory({...q,action:"memoryLock"}),/只可查看|仅可操作/);
  const send=async(body,expected)=>{
    const req={method:"POST",url:"/api/hfss-via/ui/api/memory",
      socket:{remoteAddress:"127.0.0.1"},headers:{host:"localhost","x-via-workbench":"1",
      "x-via-selection":"task/"+id,"content-type":"application/json"},
      async *[Symbol.asyncIterator](){yield Buffer.from(JSON.stringify(body))}};
    const res={writeHead(code){this.status=code},end(raw){this.body=JSON.parse(raw)}};
    await handler(local)(req,res);
    assert.equal(res.status,expected);
    return res.body;
  };
  assert.equal((await send(q,200)).task,undefined);
  await send({...q,caseRevision:caseRevision-1},409);
  for(const action of ["correctionCreate","correctionDisable","correctionRevoke"])
    await send({...q,action,confirmed:true},403);
});

test("面板候选、空态、纠偏表单与写后刷新",async()=>{
  const src=await readFile(new URL("../web/app.js",import.meta.url),"utf8");
  const code=src.slice(src.indexOf("function memoryResult("),src.indexOf("function click(op,button){",src.indexOf("function memoryResult(")));
  const {runInNewContext}=await import("node:vm");
  const calls=[],result={},form={dataset:{},querySelector:()=>result};
  let html,refresh=0,canConfirm=false;
  const scope={id:"sample",cycleId:2,roundStart:3};
  const ctx={t:scope,db:{cases:[{id:scope.id,revision:7}]},esc:x=>String(x).replaceAll("<","&lt;"),
    box:(_,body)=>{html=body},modal:{querySelector:()=>form,close(){}},notify:assert.fail,
    crypto:{randomUUID:()=>"unique"},request:()=>refresh++,
    FormData:class{constructor(){return Object.entries({query:'{"candidates":[]}',kind:"constraint",feature:"peak",role:"exit",check:"verifyReturn"})}},
    fetch:async(path,options)=>{
      assert.equal(path,"api/memory");
      const b=JSON.parse(options.body);calls.push(b);
      assert.equal(b.caseRevision,7);
      return {ok:true,json:async()=>b.action==="memoryQuery"?{ranked:["<candidate>"],duplicates:["prior"],
        matches:[{key:"x",reason:"worse",sampleId:"012345678901"}],checks:[]}:
        {scope,canConfirm,events:canConfirm?[{active:true,trigger:{feature:"peak",role:"exit"},correctionId:"c"}]:[]}};
    }};
  runInNewContext(code,ctx);
  await ctx.memoryDialog();
  assert.match(html,/当前只读/);
  assert.match(ctx.memoryResult({ranked:[],duplicates:[],matches:[],checks:[]}),/暂无合格/);
  const click=mem=>form.onclick({target:{closest:()=>({dataset:{mem,index:"0"}})}});
  await click("memoryQuery");
  assert.match(result.innerHTML,/&lt;candidate>.*重复 prior.*响应恶化/);
  canConfirm=true;
  for(const op of ["correctionCreate","correctionDisable","correctionRevoke"]){
    await ctx.memoryDialog();
    assert.match(html,/禁用.*撤销/);
    await click(op);
    assert.equal(calls.at(-1).action,op);
    assert.equal(calls.at(-1).confirmed,undefined);
    assert.deepEqual(calls.at(-1).scope,scope);
  }
  assert.equal(refresh,3);
});
