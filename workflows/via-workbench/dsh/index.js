// DSH host. Only the installation manifest selects Python, the project and data directory.
import {createHash, randomBytes} from "node:crypto";
import {spawn} from "node:child_process";
import {readFileSync} from "node:fs";
import {request} from "node:http";
import {join} from "node:path";
import {createInterface} from "node:readline";

export const name = "via-workbench";
export const inject = [];
const API = "/api/hfss-via";
// Hash the copy in the running DSH profile, which can lag behind service.json's source tree.
const hostVersion = JSON.parse(readFileSync(new URL("./package.json",import.meta.url),"utf8")).version;
const digest = createHash("sha256");
for (const file of ["index.js","client.js","package.json"]) {
  digest.update(readFileSync(new URL("./"+file,import.meta.url),"utf8").replaceAll("\r\n","\n")).update("\0");
}
const hostFingerprint = digest.digest("hex").slice(0,12);
const assets = new Set(["/", "/index.html", "/style.css", "/app.js", "/dag.css", "/dag.js",
  "/model-inputs.js", "/model-inputs.css", "/geometry.js", "/geometry.css", "/boards.js", "/boards.css", "/api/template", "/api/state", "/api/version"]);
const actions = new Set(["note", "step", "prepare", "submit", "record", "abort"]);
const limit = 6 * 1024 * 1024;

function localRequest(port, path, data, signal) {
  return new Promise((resolve, reject) => {
    const headers = data ? {"content-type":"application/json", "content-length":data.length} : {};
    // 只给人操作的目录选择器延长等待，其他工作台请求仍快速超时。
    let timeout = 15000;
    if (data && data.length < 2048) {
      try {
        if (JSON.parse(data.toString()).action === "pickProjectPath") timeout = 310000;
      } catch { /* 由服务端返回参数错误 */ }
    }
    const req = request({host:"127.0.0.1", port, path, headers, method:data?"POST":"GET",
      signal, agent:false, timeout}, res => {
      const chunks = [];
      res.on("data", chunk => chunks.push(chunk));
      res.on("error",reject);
      res.on("end",()=> resolve({status:res.statusCode, headers:res.headers, body:Buffer.concat(chunks)}));
    });
    req.on("error", reject);
    req.on("timeout", ()=>req.destroy(new Error("工作台响应超时")));
    req.end(data);
  });
}

// A fixed entry point and service-owned interpreter/port keep tool arguments out of the shell.
function launchBuild(python,cwd,port,{id,revision,modelInputHash,claimKey}) {
  const args=["-B","-X","utf8","-u","fast_model.py","--port",String(port),
    "--id",id,"--hash",modelInputHash,"--revision",String(revision)];
  return new Promise((resolve,reject)=>{
    const env={...process.env};
    delete env.VIA_CASE_CLAIM_KEY;
    if(claimKey)env.VIA_CASE_CLAIM_KEY=claimKey;
    const child=spawn(python,args,{cwd,env,windowsHide:true,shell:false,stdio:["ignore","pipe","ignore"]});
    let tail="",expired=false;
    const timer=setTimeout(()=>{
      expired=true;
      child.kill(); // Only our Python child, never AEDT or other process trees.
      child.stdout.destroy();
    },15*60*1000);
    child.stdout.setEncoding("utf8");
    child.stdout.on("data",chunk=>{tail=(tail+chunk).slice(-65536)});
    child.stdout.once("error",()=>{tail=""});
    child.once("error",()=>{
      clearTimeout(timer);
      reject(new Error("快速建模进程启动或停止异常，请先核对本机任务，勿重复启动"));
    });
    child.once("close",code=>{
      clearTimeout(timer);
      if(expired)return reject(new Error("快速建模超过 15 分钟，已停止本次 Python 进程。请核对工作台与 AEDT，勿重复启动"));
      const last=tail.trimEnd().split("\n").at(-1);
      try{
        if(!last.startsWith("VIA_RESULT ")||(claimKey&&last.includes(claimKey)))throw new Error();
        const result=JSON.parse(last.slice("VIA_RESULT ".length));
        if(result?.ok===false && typeof result.error==="string")return resolve(result);
        if(code!==0||result?.ok!==true||result.validated!==true||result.id!==id||
          !Number.isSafeInteger(result.revision)||result.revision<=revision||
          typeof result.model!=="string"||!result.model.toLowerCase().endsWith(".aedt"))throw new Error();
        resolve(result);
      }catch{
        reject(new Error("未收到与目标匹配的快速建模回执，请先用 via_workbench_status 核对记录和工程，勿重复启动"));
      }
    });
  });
}

export function service(spec) {
  let child, opening, port, closed = false;
  const cwd = join(spec.root, "workflows", "via-workbench");
  function start() {
    if (closed) return Promise.reject(new Error("插件已卸载"));
    if (opening) return opening;
    const p = spawn(spec.python, ["-B","-X","utf8","-u","serve.py","--dsh","--root",spec.dataDir,
      "--port",String(spec.port), ...(spec.projectRoot ? ["--project-root",spec.projectRoot] : [])],
      {cwd, stdio:["pipe","pipe","pipe"], windowsHide:true, shell:false});
    child = p;
    let reason = "";
    p.stdin.on("error",()=>{});
    p.stderr.on("data",chunk=>{reason=(reason+chunk.toString()).slice(-700)});
    opening = new Promise((resolve,reject)=>{
      const timer = setTimeout(()=>{p.kill();reject(new Error("工作台启动超时"))},16000);
      function fail(error) {
        clearTimeout(timer);
        if (child===p) {child=null;opening=null;port=null}
        reject(error);
      }
      p.once("error",fail);
      p.once("exit",()=>fail(new Error(reason.trim() || "工作台进程已退出")));
      const line = createInterface({input:p.stdout});
      line.once("line", raw=>{
        try {
          const ready = JSON.parse(raw);
          if (ready.service!=="via-workbench" || !Number.isInteger(ready.port) || ready.port<=0 || closed)
            throw new Error("无法核实工作台端口");
          clearTimeout(timer);
          port=ready.port;
          resolve(port);
        } catch(e) {p.kill();fail(e)}
      });
    });
    return opening;
  }
  async function call(path, data, signal) {
    return localRequest(await start(),path,data,signal);
  }
  async function summary(signal) {
    const response=await call("/api/summary",undefined,signal);
    if (response.status!==200) throw new Error("读取工作台任务失败");
    return JSON.parse(response.body);
  }
  async function build(args){
    return launchBuild(spec.python,cwd,await start(),args);
  }
  return {start,call,summary,build,get running(){return Boolean(port)},close(){
    closed=true;
    child?.stdin.end(); // EOF shuts down this child even on host exit.
  }};
}

function reply(res,status,value) {
  res.writeHead(status,{"Content-Type":"application/json; charset=utf-8","Cache-Control":"no-store"});
  res.end(JSON.stringify(value));
}

export function handler(local) {
  return async (req,res)=>{
    try {
      const host = req.headers.host || "";
      const origin = req.headers.origin;
      const ip = req.socket.remoteAddress;
      if (!["::1","127.0.0.1","::ffff:127.0.0.1"].includes(ip)
        || !/^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$/i.test(host)
        || (origin && origin!=="http://"+host && origin!=="https://"+host)
        || req.headers["sec-fetch-site"]==="cross-site")
        return reply(res,403,{error:"只允许本机 DSH 同源访问"});
      const path=(req.url||"").split("?")[0];
      const post=req.method==="POST";
      if (path===API+"/status" && req.method==="GET") {
        const s=local.running ? await local.summary() : null;
        return reply(res,200,{running:local.running,hostVersion,summary:s && {dag:s.dag,stage:s.stage,revision:s.revision}});
      }
      if (path===API+"/start" && post && req.headers["x-via-workbench"]==="1") {
        const s=await local.summary();
        return reply(res,200,{running:true,hostVersion,summary:{dag:s.dag,stage:s.stage,revision:s.revision}});
      }
      const sub=path.startsWith(API+"/ui/")?path.slice((API+"/ui").length):"";
      let data;
      if (sub==="/api/action" && post) {
        // DSH Desktop validates dsh-app://app and strips Origin before forwarding.
        // A browser cannot send this custom header cross-origin without preflight.
        if (req.headers["x-via-workbench"]!=="1" ||
            !/^application\/json(?:;|$)/i.test(req.headers["content-type"]||""))
          return reply(res,403,{error:"请从本机过孔工作台提交"});
        const chunks=[];
        let size=0;
        for await (const part of req) {
          size+=part.length;
          if(size>limit)return reply(res,413,{error:"请求过大"});
          chunks.push(part);
        }
        data=Buffer.concat(chunks);
      } else if(req.method!=="GET" || !assets.has(sub)){
        return reply(res,404,{error:"未知的过孔工作台操作"});
      }
      if(!local.running)return reply(res,503,{error:"请重新打开过孔工作台"});
      const out=await local.call(sub,data);
      if(sub==="/api/version"&&out.status===200){
        return reply(res,200,{...JSON.parse(out.body),hostVersion,hostFingerprint});
      }
      const headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
        "Content-Security-Policy":"default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'self'"};
      for(const key of ["content-type","content-disposition"])if(out.headers[key])headers[key]=out.headers[key];
      res.writeHead(out.status,headers);
      res.end(out.body);
    } catch(e) {
      if(!res.headersSent) reply(res,503,{running:false,error:String(e.message)});
      else res.destroy();
    }
  };
}

const output = {schema:{type:"string"}, render:(_args,value)=>[{type:"text",text:value}]};

export function registerTools(ctx,local) {
  const seen = new WeakMap();
  const claims = new WeakMap(), scoped = new WeakSet(), changing = new WeakSet();
  const building = new Set();
  const caseId = {type:"string",pattern:"^[0-9a-f]{14}$"};
  function checkId(id) {
    if(typeof id!=="string"||!/^[0-9a-f]{14}$/.test(id))throw new Error("请提供完整的任务 ID");
  }
  async function post(body,signal) {
    const r=await local.call("/api/action",Buffer.from(JSON.stringify(body)),signal);
    const raw=r.body.toString();
    if(body.claimKey&&raw.includes(body.claimKey))throw new Error("工作台响应异常，请核对认领状态");
    const s=JSON.parse(raw);
    if(r.status!==200)throw new Error(s.error||"工作台操作失败");
    return s;
  }
  async function read(agent,id,signal) {
    if(id===undefined)return local.summary(signal);
    checkId(id);
    const claim=claims.get(agent);
    const key=claim?.id===id ? claim.claimKey : undefined;
    const s=await post({action:"caseSummary",id,claimKey:key},signal);
    if(s.caseId!==id||s.id!==id||!Number.isSafeInteger(s.revision)||s.revision<0)
      throw new Error("工作台返回的任务或版本不匹配");
    if(key && s.ownsClaim!==true && claims.get(agent)===claim){
      claims.delete(agent);
      seen.delete(agent);
    }
    return s;
  }
  function authorization(agent,prior) {
    if(changing.has(agent))throw new Error("正在更改任务归属，请稍后重新读取");
    if(!scoped.has(agent)&&!prior.caseId)return {};
    const claim=claims.get(agent);
    if(!claim||claim!==prior.claim||claim.id!==prior.caseId)
      throw new Error("请先用 via_workbench_cases 认领该任务，再用 via_workbench_status({id}) 重新读取");
    return {caseId:claim.id,claimKey:claim.claimKey};
  }
  function acknowledge(exec,s,statusRead=false) {
    const buildHash=statusRead&&!building.has(s.id)&&s.nativePlan?.available===true ? s.modelInputHash : undefined;
    if(exec.agent)seen.set(exec.agent,{id:s.id,revision:s.revision,buildHash,caseId:s.caseId,
      claim:s.ownsClaim===true ? claims.get(exec.agent) : undefined});
    return JSON.stringify(s);
  }
  ctx.tools.register({
    name:"via_workbench_cases",
    description:"总控用 list 查看任务简表。每个子 Agent 只认领分配给自己的一个 ID。claim 传 id、该行 revision 和负责人 owner，成功后用 via_workbench_status({id}) 重读才能写入。退出前核对作业和回执，用 release 传 id 和最新任务 revision 交还。冲突时重新列出并报告，禁止代其他会话登记。",
    parameters:{type:"object",properties:{action:{type:"string",enum:["list","claim","release"]},
      id:caseId,revision:{type:"integer",minimum:0},owner:{type:"string",minLength:1,maxLength:64}},
      required:["action"],additionalProperties:false},
    output,isConcurrencySafe:args=>args?.action==="list",
    async execute({action,id,revision,owner}, {agent,signal}) {
      if(action==="list")return JSON.stringify(await post({action:"caseList"},signal));
      if(!agent||!["claim","release"].includes(action))throw new Error("请在同一 Agent 会话认领或释放任务");
      checkId(id);
      if(!Number.isSafeInteger(revision)||revision<0)throw new Error("请提供任务版本");
      if(action==="claim"&&(typeof owner!=="string"||!owner.trim()||[...owner.trim()].length>64))
        throw new Error("负责人须为 1 至 64 个字符");
      if(changing.has(agent))throw new Error("正在更改任务归属，请勿重复操作");
      if(building.has(id))throw new Error("快速建模正在进行，请先核对回执");
      scoped.add(agent);
      changing.add(agent);
      seen.delete(agent);
      try{
        // Manual takeover may have invalidated a previous claim, even for the same owner name.
        const previous=claims.get(agent);
        if(previous){
          try{await read(agent,previous.id,signal)}
          catch(error){
            // The engineer may have removed the case after taking it back.
            const {cases}=await post({action:"caseList"},signal);
            if(cases.some(row=>row.id===previous.id))throw error;
            claims.delete(agent);
          }
        }
        let claim=claims.get(agent);
        signal?.throwIfAborted();
        if(action==="claim"){
          if(claim)throw new Error("当前 Agent 已认领任务 "+claim.id+"，请先释放");
          claim={id,owner:owner.trim(),claimKey:randomBytes(32).toString("hex")};
          // Keep the key if the reply is lost. The next read verifies whether the claim committed.
          claims.set(agent,claim);
        }else if(claim?.id!==id){
          throw new Error("当前 Agent 未认领该任务或已被接手，请重新列出任务");
        }
        const s=await post({action:action==="claim"?"caseClaim":"caseRelease",caseId:id,revision,...claim});
        if(s.caseId!==id||s.revision!==revision+1)throw new Error("任务归属回执异常，请重新核对任务");
        if(action==="release")claims.delete(agent);
        return JSON.stringify({action,id,revision:s.revision,owner:action==="claim"?claim.owner:null});
      }finally{
        seen.delete(agent);
        changing.delete(agent);
      }
    }
  });
  ctx.tools.register({
    name:"via_workbench_status",description:"多任务传 id 读取指定任务及其版本，写入前须在同一 Agent 认领再重读。旧单任务省略 id 时读取界面当前选择和全局版本。仅在用户要求跟进 HFSS 过孔工作台时读取源板、目标、裁剪状态、DAG、可比轮次、出发版、派发记录 intent、在途提交 submission 和配置。建模用 modelInputs、stackupFile 和 modelPlan，nativePlan.available 为真时可用 via_workbench_build 一次生成初始模型。config 仅供后续优化，已提交轮次按 frozenValues 收尾。不运行 AEDT。",
    parameters:{type:"object",properties:{id:caseId},additionalProperties:false},output,
    isConcurrencySafe:()=>true,
    async execute({id}={},exec){
      if(id!==undefined&&exec.agent)scoped.add(exec.agent);
      if(changing.has(exec.agent))throw new Error("正在更改任务归属，请稍后重新读取");
      return acknowledge(exec,await read(exec.agent,id,exec.signal),true);
    }
  });
  ctx.tools.register({
    name:"via_workbench_build",
    description:"仅在用户要求建立过孔初始模型时使用。多任务先认领，用 via_workbench_status({id}) 核对目标和 nativePlan.available，按读到的 id、revision、modelInputHash 调用一次。新任务默认内置 112G SerDes 设置，无需另要脚本或扫频参数。仅生成副本并 Validate，不求解，不代替审模。自动登记回读，结束后核对状态，异常时禁止重复启动。",
    parameters:{type:"object",properties:{
      id:{type:"string"},revision:{type:"integer",minimum:0},modelInputHash:{type:"string"}
    },required:["id","revision","modelInputHash"],additionalProperties:false},
    output,isConcurrencySafe:()=>false,
    async execute(args,exec){
      if(building.has(args?.id))throw new Error("快速建模正在进行，请勿重复启动");
      const prior=seen.get(exec.agent);
      if(!prior?.buildHash||prior.id!==args?.id||prior.revision!==args.revision||
        prior.buildHash!==args.modelInputHash||!Number.isSafeInteger(args.revision)||args.revision<0||
        !/^[0-9a-f]{14}$/.test(args.id)||!/^[0-9a-f]{64}$/.test(args.modelInputHash))
        throw new Error("请先在同一会话用 via_workbench_status 核对可建模的目标、版本和参数摘要");
      const auth=authorization(exec.agent,prior);
      building.add(prior.id);
      try{
        const current=await read(exec.agent,prior.caseId,exec.signal);
        if(seen.get(exec.agent)!==prior)throw new Error("会话记录已更新，请重新核对");
        seen.delete(exec.agent);
        if(current.id!==prior.id||current.revision!==prior.revision||current.modelInputHash!==prior.buildHash||
          (!prior.caseId&&current.owner)||current.mode!=="active"||current.dag?.current!=="model"||current.nativePlan?.available!==true)
          throw new Error("目标、版本、建模参数或就绪状态已变化，请重新读取 via_workbench_status");
        exec.signal?.throwIfAborted();
        // A cancelled chat must not interrupt native file writes after launch.
        const result=await local.build({id:prior.id,revision:prior.revision,modelInputHash:prior.buildHash,...auth});
        let after;
        try{after=await read(exec.agent,prior.caseId)}
        catch{return JSON.stringify({...result,warning:"工作台回读失败，请重新读取状态，勿重复启动"})}
        const state={id:after.id,revision:after.revision,mode:after.mode,currentStep:after.dag?.currentStep};
        if(result.ok&&(after.id!==result.id||after.revision!==result.revision||
           after.model!==result.model||after.dag?.current!=="review"))
          return JSON.stringify({...result,state,warning:"回执与当前任务状态不同，请核对原任务，勿重复启动"});
        return JSON.stringify({...result,state});
      }finally{building.delete(prior.id)}
    }
  });
  ctx.tools.register({
    name:"via_workbench_update",
    description:"在用户授权的过孔任务登记真实证据，不操作 AEDT。先用 via_workbench_status 核对。event 为 JSON 字符串，包含 id、revision、action。仅支持 note、step、prepare、submit、abort、record。建模 step 必须核对 modelPlan 当前步骤，带回当前 modelInputHash（如有）和真实回读 detail，提交设置后禁止自动求解。裁剪自动回读，模型副本保存在本任务 directory 下的 modeling 目录。第七步须提交 .aedt 文件位置及版本、Validate 证据。最后审模和配置确认由工程师完成。试调回读 step 除 detail 外要求 kind（antiPad 或 nfp）、layer、beforeMil、afterMil、limitMil、gapMil、netChanged、validated、readback。同半径跑道加桥用 bridge=true。授权后派发前先 prepare(version,detail)，核实外部状态，禁止重派。实际提交后用 submit(intentId,version,jobId,detail) 绑定回执。基线不扣预算。无派发回执时只有核实未发出才能 abort(notSubmitted=true,detail)。已有基线可直接 record。",
    parameters:{type:"object",properties:{event:{type:"string",description:"工作台事件 JSON 字符串，不能含命令。多任务手动 step 须附本次实际执行时的 stepId（dag.currentStep），送审工程须在本任务目录。"}},required:["event"],additionalProperties:false},
    output,isConcurrencySafe:()=>false,
    async execute(args,exec) {
      const event=JSON.parse(args.event);
      const prior=seen.get(exec.agent);
      if (!prior?.id || !actions.has(event?.action) || event.id!==prior.id || event.revision!==prior.revision ||
          "caseId" in event || "claimKey" in event)
        throw new Error("请先在同一会话读取当前任务，仅可登记 note、step、prepare、submit、abort 或 record");
      const auth=authorization(exec.agent,prior);
      const s=await read(exec.agent,prior.caseId,exec.signal);
      if(building.has(prior.id))throw new Error("快速建模正在进行，暂不可登记其他结果");
      if(seen.get(exec.agent)!==prior)throw new Error("会话记录已更新，请重新核对");
      seen.delete(exec.agent);
      if(s.id!==prior.id || s.revision!==prior.revision || (!prior.caseId&&s.owner) || s.mode!=="active" || s.dag?.status==="archived")
        throw new Error("任务已变化、暂停、接手或归档，请重新核对");
      await post({...event,...auth},exec.signal);
      // The global selection can change between the POST and this GET.
      let after;
      try {after=await read(exec.agent,prior.caseId,exec.signal)}
      catch {throw new Error("原任务已登记，但回读失败。请用 via_workbench_status 重新读取，勿重复登记")}
      if(after.id!==prior.id || after.revision!==prior.revision+1 || seen.has(exec.agent))
        throw new Error("原任务已登记，随后任务或记录发生变化。请用 via_workbench_status 重新读取，勿重复登记");
      return acknowledge(exec,after);
    }
  });
}

export function apply(ctx) {
  const spec=JSON.parse(readFileSync(new URL("./service.json",import.meta.url),"utf8"));
  const local=service(spec);
  ctx.effect(()=>()=>local.close(),"via-workbench: close owned service");
  ctx.inject(["webServer"],w=>{
    w.effect(()=>w.webServer.register({kind:"prefix",path:API,handler:handler(local)}),"via-workbench: local panel");
  });
  ctx.inject(["tools"],t=>{registerTools(t,local)});
}
