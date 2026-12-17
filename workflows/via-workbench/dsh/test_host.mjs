import test from "node:test";
import assert from "node:assert/strict";
import {mkdir, mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {fileURLToPath} from "node:url";
import {setTimeout as sleep} from "node:timers/promises";
import {handler, registerTools, service} from "./index.js";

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
  for (const action of ["back","deleteTask","editTarget","modelInputs","stackupUpload","modelImport","approve","pickProjectPath","boardReview","freeze","return","new","pause","resume","finish","select","upload","run","open",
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
  const attachment = await local.call("/api/action",Buffer.from(JSON.stringify({
    action:"stackupUpload",id:after.id,revision:after.revision,filename:"layers.xml",
    data:Buffer.from('<Stackup><Layers><Layer Name="L2"/></Layers></Stackup>').toString('base64')
  })));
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

test("native subprocess uses the service port and only accepts the final matching receipt",async t=>{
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
  await writeFile(join(dir,"fast_model.py"),[
    "import json, sys",
    "args=dict(zip(sys.argv[1::2], sys.argv[2::2]))",
    "assert args['--port']=='49617' and args['--hash']=='9'*64",
    "rev=int(args['--revision'])",
    "result=dict(ok=True, model='case.aedt', validated=True, revision=rev+1, id=args['--id'])",
    "if rev==2: result.update(ok=False, error='原生校验失败')",
    "if rev==3: result['id']='other'",
    "print('log')",
    "print('VIA_RESULT '+json.dumps(result,ensure_ascii=False))",
    "if rev==4: print('trailing output')",
    "if rev in (2,5): sys.exit(1)"
  ].join("\n"));
  const run=revision=>local.build({id:"123456789abcde",modelInputHash:"9".repeat(64),revision});
  assert.equal((await run(1)).validated,true);
  assert.equal((await run(2)).error,"原生校验失败");
  for(const rev of [3,4,5])await assert.rejects(run(rev),/建模回执/);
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
  assert.equal((await send("/ui/model-inputs.js")).status,200);
  assert.equal((await send("/ui/model-inputs.css")).status,200);
  assert.equal((await send("/ui/boards.js")).status,200);
  assert.equal((await send("/ui/api/summary")).status,404);
  const headers = {host:"127.0.0.1:7890","x-via-workbench":"1","content-type":"application/json"};
  assert.equal((await send("/ui/api/action","POST",{...headers,origin:"https://other.test"})).status,403);
  assert.equal((await send("/ui/api/action","OPTIONS",headers)).status,404);
  const forwarded = await send("/ui/api/action","POST",headers,"127.0.0.1",{
    action:"new",...t.project,revision:0,name:"桌面转发",interface:"BGA",refdes:"U1",p:"P",n:"N"
  });
  assert.equal(forwarded.status,200);
  assert.equal(JSON.parse(forwarded.body).dag.currentStep,"model.cut");
});
