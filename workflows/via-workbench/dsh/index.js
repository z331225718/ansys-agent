// DSH host. Only the installation manifest selects Python, the project and data directory.
import {createHash, createHmac, randomBytes, randomUUID, timingSafeEqual} from "node:crypto";
import {spawn} from "node:child_process";
import {mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync} from "node:fs";
import {request} from "node:http";
import {join} from "node:path";
import {createInterface} from "node:readline";
import {setTimeout as delay} from "node:timers/promises";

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
  "/queue-settings.js", "/queue-settings.css", "/report.js",
  "/model-inputs.js", "/model-inputs.css", "/geometry.js", "/geometry.css", "/boards.js", "/boards.css", "/api/template", "/api/final-report", "/api/state", "/api/version"]);
const autoActions = new Set(["autoStart", "autoTrial", "autoRecord", "autoFinish"]);
const actions = new Set(["note", "step", "prepare", "submit", "record", "abort", ...autoActions]);
const limit = 6 * 1024 * 1024;
const transientReadErrors = new Set(["ECONNREFUSED", "ECONNRESET", "EPIPE"]);

function localRequest(port, path, data, signal,hostKey,{selection,target,viewRevision}={}) {
  return new Promise((resolve, reject) => {
    const headers = data ? {"content-type":"application/json", "content-length":data.length} : {};
    if((data||target)&&hostKey)headers["X-Via-Host"]=hostKey;
    if(target)headers["X-Via-Task"]=target;
    if(selection)headers["X-Via-Selection"]=selection;
    if(viewRevision!==undefined)headers["X-Via-Revision"]=viewRevision;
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
function launchBuild(python,cwd,port,{id,revision,modelInputHash,claimKey,caseRevision}) {
  const args=["-B","-X","utf8","-u","fast_model.py","--port",String(port),
    "--id",id,"--hash",modelInputHash,"--revision",String(revision)];
  return new Promise((resolve,reject)=>{
    const env={...process.env};
    delete env.VIA_JOBQUEUE_TOKEN;
    delete env.VIA_CASE_CLAIM_KEY;
    delete env.VIA_BUILD_CASE_REVISION;
    if(caseRevision!==undefined)env.VIA_BUILD_CASE_REVISION=String(caseRevision);
    if(claimKey)env.VIA_CASE_CLAIM_KEY=claimKey;
    const child=spawn(python,args,{cwd,env,windowsHide:true,shell:false,stdio:["ignore","pipe","ignore"]});
    let pending="",overflow=false,last,settled=false,drainTimer;
    let phase="active",stageTimer;
    const check="请用 via_workbench_status 只读核对任务、占位和原生进程，勿重复启动";
    function finish(error,result){
      if(settled)return;
      settled=true;
      clearTimeout(timer);
      clearTimeout(drainTimer);
      clearTimeout(stageTimer);
      // Keep draining inherited stdout. Never interrupt native project writes.
      child.stdout.off("data",collect);
      child.unref();
      if(!child.stdout.destroyed){
        child.stdout.resume();
        child.stdout.unref?.();
      }
      if(error)reject(error);
      else resolve(result);
    }
    const timer=setTimeout(()=>{
      finish(new Error("快速建模等待超过 20 分钟。"+check));
    },20*60*1000);
    function stage(next){
      // The supervisor has its own shorter deadlines. A crash cannot be reset by cleanup.
      if(phase==="crash"||next===phase||!["preflight","stackup","crash","active"].includes(next))return;
      phase=next;
      clearTimeout(stageTimer);
      if(phase==="active")return;
      const seconds=phase==="crash"?12:75;
      const label={preflight:"叠层预检",stackup:"叠层导入",crash:"AEDT 意外退出后收尾"}[phase];
      stageTimer=setTimeout(()=>finish(new Error(`${label}等待超过 ${seconds} 秒。${check}`)),seconds*1000);
    }
    function line(raw){
      if(!raw.trim())return;
      last=undefined;
      const progress=raw.startsWith("VIA_STAGE ");
      if(!progress&&!raw.startsWith("VIA_RESULT "))return;
      if(claimKey&&raw.includes(claimKey))return;
      let data;
      try{
        data=JSON.parse(raw.slice(raw.indexOf(" ")+1));
        if(claimKey&&JSON.stringify(data).includes(claimKey))return;
      }catch{return}
      if(progress){
        if(data?.id===id)stage(data.phase);
        return;
      }
      // A complete failure is terminal even if the Python interpreter hangs during shutdown.
      if(data?.ok===false&&typeof data.error==="string"&&(!("id" in data)||data.id===id))
        return finish(null,data);
      last=data;
    }
    function collect(chunk){
      // Retain only a bounded incomplete line. Never treat a suffix of a long log as a receipt.
      const parts=chunk.split("\n");
      for(let i=0;i<parts.length&&!settled;i++){
        if(!overflow){
          pending+=parts[i];
          if(pending.length>65536){overflow=true;pending=""}
        }
        if(i===parts.length-1)break;
        if(overflow)last=undefined;
        else line(pending);
        pending="";
        overflow=false;
      }
    }
    child.stdout.setEncoding("utf8");
    child.stdout.on("data",collect);
    child.stdout.once("error",()=>finish(new Error("快速建模回执通道中断。"+check)));
    child.once("error",()=>{
      finish(new Error("快速建模进程启动或停止异常，请先核对本机任务，勿重复启动"));
    });
    function receipt(code,signal){
      if(settled)return;
      if(phase==="crash")return finish(new Error("AEDT 意外退出，未收到失败详情。"+check));
      if(!overflow&&!pending.trim()&&code===0&&last?.ok===true&&last.validated===true&&last.id===id&&
         Number.isSafeInteger(last.revision)&&last.revision>revision&&
         typeof last.model==="string"&&last.model.toLowerCase().endsWith(".aedt"))return finish(null,last);
      const hex=(code>>>0)>255?` (0x${(code>>>0).toString(16).toUpperCase()})`:"";
      const reason=signal?`终止信号 ${signal}`:`退出码 ${code}${hex}`;
      finish(new Error(`建模进程已退出（${reason}），未收到与目标匹配的快速建模回执。请用 via_workbench_status 核对记录，检查任务目录 modeling 下的批次日志和原生进程，勿重复启动`));
    }
    // A descendant can hold the pipe open long after Python exits. Allow queued bytes to arrive.
    child.once("exit",(code,signal)=>{
      if(!settled)drainTimer=setTimeout(()=>receipt(code,signal),500);
    });
    child.once("close",receipt);
  });
}

export function service(spec) {
  let child, opening, port, hostKey, closed = false;
  const cwd = join(spec.root, "workflows", "via-workbench");
  function start() {
    if (closed) return Promise.reject(new Error("插件已卸载"));
    if (opening) return opening;
    const env={...process.env};
    delete env.VIA_JOBQUEUE_TOKEN;
    const p = spawn(spec.python, ["-B","-X","utf8","-u","serve.py","--dsh","--root",spec.dataDir,
      "--port",String(spec.port), ...(spec.projectRoot ? ["--project-root",spec.projectRoot] : [])],
      {cwd,env, stdio:["pipe","pipe","pipe"], windowsHide:true, shell:false});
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
          hostKey=ready.hostKey;
          resolve(port);
        } catch(e) {p.kill();fail(e)}
      });
    });
    return opening;
  }
  async function call(path, data, signal,scope) {
    // Only retry read-only GETs on transient loopback socket refusals/resets. Never replay POST writes.
    const maxAttempts = data ? 1 : 4;
    for (let attempt = 0; attempt < maxAttempts; attempt++) {
      try {
        return await localRequest(await start(),path,data,signal,hostKey,scope);
      } catch (error) {
        if (data || closed || !port || signal?.aborted || attempt + 1 >= maxAttempts ||
            !transientReadErrors.has(error?.code)) {
          throw error;
        }
        await delay(30 * (attempt + 1), undefined, {signal});
      }
    }
  }
  async function summary(signal,target) {
    const response=await call("/api/summary",undefined,signal,{target});
    if (response.status!==200) throw new Error(target?"读取原交接任务失败，请核对原任务，勿重派":"读取工作台任务失败");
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

// A draft identifies an exact task snapshot. Looking up an arbitrary ID still grants no writes.
const handoffKeys=new WeakMap();
function handoffFor(local,id,revision){
  if(!handoffKeys.has(local))handoffKeys.set(local,randomBytes(32));
  const ref=id+"."+revision;
  return ref+"."+createHmac("sha256",handoffKeys.get(local)).update(ref).digest("hex").slice(0,32);
}
function emptyHandoff(value){
  if(value==null)return true;
  if(typeof value==="string")return /^(?:null|none|\{\s*\})?$/i.test(value.trim());
  return typeof value==="object"&&Object.getPrototypeOf(value)===Object.prototype&&!Object.keys(value).length;
}
function versionHint(state){
  const revision=state.caseId?state.revision:state.caseRevision;
  return Number.isSafeInteger(revision)?'。当前 caseRevision='+revision+'，modelInputHash='+(state.modelInputHash||"未设置"):"";
}
function verifyHandoff(local,token){
  if(typeof token==="string"&&/^[0-9a-f]{14}\.\d{1,16}\.[0-9a-f]{32}$/.test(token)){
    const [id,version]=token.split(".");
    if(Number.isSafeInteger(+version)&&timingSafeEqual(Buffer.from(token),Buffer.from(handoffFor(local,id,version))))
      return {id,revision:+version,token};
  }
  throw new Error("任务交接已失效，请从原任务重新生成草稿，勿重复派发");
}

// Persistent 1:1 mapping between workbench tasks and dedicated DSH sessions.
const TASK_ID_RE = /^[0-9a-f]{14}$/;
const SESSION_ID_RE = /^[A-Za-z0-9._:-]{1,128}$/;

export function taskSessionStore(dataDir) {
  const file = dataDir ? join(dataDir, "task-sessions.json") : null;
  const bindings = new Map();
  let state = {version: 1, byTask: {}, bySession: {}};

  function load() {
    if (!file) return;
    try {
      const raw = JSON.parse(readFileSync(file, "utf8"));
      if (raw && typeof raw === "object" && raw.byTask && typeof raw.byTask === "object") {
        const byTask = {}, bySession = {};
        for (const [tid, row] of Object.entries(raw.byTask)) {
          const sid = row?.sessionId;
          if (!TASK_ID_RE.test(tid) || typeof sid !== "string" || !SESSION_ID_RE.test(sid)) continue;
          byTask[tid] = {
            sessionId: sid,
            title: typeof row.title === "string" ? row.title.slice(0, 200) : "",
            updatedAt: typeof row.updatedAt === "string" ? row.updatedAt : "",
          };
          bySession[sid] = tid;
        }
        state = {version: 1, byTask, bySession};
      }
    } catch { /* First run or missing file: start empty. */ }
  }

  function save() {
    if (!file) return;
    mkdirSync(dataDir, {recursive: true});
    const tmp = file + "." + randomBytes(6).toString("hex") + ".tmp";
    writeFileSync(tmp, JSON.stringify(state, null, 2), "utf8");
    try { renameSync(tmp, file); }
    catch (err) {
      try { unlinkSync(tmp); } catch { /* ignore */ }
      throw err;
    }
  }

  load();

  return {
    getByTask(taskId) {
      if (typeof taskId !== "string" || !TASK_ID_RE.test(taskId)) return null;
      return state.byTask[taskId] || null;
    },
    getBySession(sessionId) {
      if (typeof sessionId !== "string" || !SESSION_ID_RE.test(sessionId)) return null;
      return state.bySession[sessionId] || null;
    },
    bindingForSession(sessionId) {
      const taskId = this.getBySession(sessionId);
      if (!taskId) return undefined;
      let cached = bindings.get(sessionId);
      if (!cached || cached.id !== taskId) {
        cached = Object.freeze({id: taskId, persistent: true});
        bindings.set(sessionId, cached);
      }
      return cached;
    },
    bind(taskId, sessionId, title = "") {
      if (typeof taskId !== "string" || !TASK_ID_RE.test(taskId)) throw new Error("请提供有效的任务 ID");
      if (typeof sessionId !== "string" || !SESSION_ID_RE.test(sessionId)) throw new Error("请提供有效的 DSH 会话 ID");
      const prevForTask = state.byTask[taskId]?.sessionId;
      if (prevForTask && prevForTask !== sessionId) {
        delete state.bySession[prevForTask];
        bindings.delete(prevForTask);
      }
      const prevForSession = state.bySession[sessionId];
      if (prevForSession && prevForSession !== taskId) {
        delete state.byTask[prevForSession];
      }
      const cleanTitle = typeof title === "string" ? title.trim().slice(0, 200) : "";
      state.byTask[taskId] = {sessionId, title: cleanTitle, updatedAt: new Date().toISOString()};
      state.bySession[sessionId] = taskId;
      bindings.set(sessionId, Object.freeze({id: taskId, persistent: true}));
      save();
      return {taskId, ...state.byTask[taskId]};
    },
    unbindTask(taskId) {
      if (typeof taskId !== "string" || !TASK_ID_RE.test(taskId)) return false;
      const prev = state.byTask[taskId];
      if (!prev) return false;
      delete state.byTask[taskId];
      delete state.bySession[prev.sessionId];
      bindings.delete(prev.sessionId);
      save();
      return true;
    },
  };
}

export function handler(local, sessionStore) {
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
      const urlObj = new URL(req.url || "/", "http://127.0.0.1");
      const path = urlObj.pathname;
      const post=req.method==="POST";
      if (path===API+"/status" && req.method==="GET") {
        return reply(res,200,{running:local.running,hostVersion});
      }
      if (path===API+"/start" && post && req.headers["x-via-workbench"]==="1") {
        await local.start();
        return reply(res,200,{running:true,hostVersion});
      }
      if (path===API+"/task-session") {
        if (!sessionStore) return reply(res,200,{taskId:null,sessionId:null,available:false});
        if (req.method==="GET") {
          const tid = urlObj.searchParams.get("taskId");
          const sid = urlObj.searchParams.get("sessionId");
          if (tid) {
            const row = sessionStore.getByTask(tid);
            return reply(res,200,{taskId:tid,sessionId:row?.sessionId||null,title:row?.title||""});
          }
          if (sid) {
            const boundId = sessionStore.getBySession(sid);
            const row = boundId ? sessionStore.getByTask(boundId) : null;
            return reply(res,200,{taskId:boundId||null,sessionId:sid,title:row?.title||""});
          }
          return reply(res,400,{error:"请指定 taskId 或 sessionId"});
        }
        if (req.headers["x-via-workbench"]!=="1")
          return reply(res,403,{error:"请从本机过孔工作台操作任务会话绑定"});
        if (req.method==="DELETE") {
          const tid = urlObj.searchParams.get("taskId");
          sessionStore.unbindTask(tid);
          return reply(res,200,{ok:true});
        }
        if (post) {
          if (!/^application\/json(?:;|$)/i.test(req.headers["content-type"]||""))
            return reply(res,403,{error:"请使用 JSON 请求"});
          const chunks=[];
          let size=0;
          for await (const part of req) {
            size+=part.length;
            if(size>16384)return reply(res,413,{error:"请求过大"});
            chunks.push(part);
          }
          let body;
          try { body=JSON.parse(Buffer.concat(chunks).toString("utf8")); }
          catch { return reply(res,400,{error:"请提供有效的 JSON"}); }
          try {
            const bound = sessionStore.bind(body?.taskId, body?.sessionId, body?.title);
            return reply(res,200,{ok:true,...bound});
          } catch (err) {
            return reply(res,400,{error:err.message});
          }
        }
        return reply(res,405,{error:"不支持的请求方法"});
      }
      const sub=path.startsWith(API+"/ui/")?path.slice((API+"/ui").length):"";
      let data;
      if ((sub==="/api/action" || sub==="/api/memory") && post) {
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
        // Only host tools can supply DSH identities. The panel may query progress.
        let body;
        try {body=JSON.parse(data.toString("utf8"))}
        catch {return reply(res,400,{error:"请提供有效的 JSON 操作"})}
        if(sub==="/api/memory" && (body?.claimKey!==undefined || body?.caseId!==undefined))
          return reply(res,403,{error:"认领凭据仅由宿主绑定"});
        if(body?.action==="optimizeRun")
          return reply(res,403,{error:"优化须从 DSH 根会话分派，界面只能查看进度"});
      } else if(req.method!=="GET" || !assets.has(sub)){
        return reply(res,404,{error:"未知的过孔工作台操作"});
      }
      if(!local.running)return reply(res,503,{error:"请重新打开过孔工作台"});
      const selection=req.headers["x-via-selection"]||"current";
      const out=await local.call(sub,data,undefined,{selection,viewRevision:req.headers["x-via-revision"]});
      if((sub==="/api/state"||sub==="/api/action")&&out.status===200){
        const state=JSON.parse(out.body);
        const row=state.cases?.find(x=>x.id===state.task?.id);
        if(row&&state.task&&!state.owner&&Number.isSafeInteger(row.revision)){
          state.handoff=handoffFor(local,row.id,row.revision);
          return reply(res,200,state);
        }
      }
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

function isRootSession(agent) {
  const header=agent?.session?.header;
  return !!agent?.id && !!header && agent.session.id===agent.id && !header.parentSession && header.origin!=="subagent";
}

export function registerTools(ctx,local,sessionStore) {
  const operations = new Map();
  const isWorker = registerTeam(ctx, post, async (name,args,exec) =>
    JSON.parse(await operations.get("via_workbench_"+name)(args,exec)));
  // Team workers use the same case checks internally, never unrestricted model arguments.
  function register(tool) {
    operations.set(tool.name,tool.execute);
    ctx.tools.register({...tool,execute:async (args,exec)=>{
      if(isWorker(exec.agent))throw new Error("团队子会话仅可调用分配给本会话的专用工具");
      return tool.execute(args,exec);
    }});
  }
  const seen = new WeakMap();
  // DSH can reconstruct the agent object in the same conversation.
  const handoffs = new Map();
  // 未绑定会话交接失败后仍禁止误读当前页面。已有或后来建立的绑定始终优先。
  const unconfirmed=new Set();
  const boundTask=agent=>{
    if(!isRootSession(agent))return undefined;
    return handoffs.get(agent.id)??sessionStore?.bindingForSession(agent.id);
  };
  const claims = new WeakMap(), scoped = new WeakSet(), changing = new WeakSet();
  const building = new Set();
  const caseId = {type:"string",pattern:"^[0-9a-f]{14}$"};
  function checkId(id) {
    if(typeof id!=="string"||!/^[0-9a-f]{14}$/.test(id))throw new Error("请提供完整的任务 ID");
  }
  async function post(body,signal,target) {
    const r=await local.call("/api/action",Buffer.from(JSON.stringify(body)),signal,{target});
    const raw=r.body.toString();
    if(body.claimKey&&raw.includes(body.claimKey))throw new Error("工作台响应异常，请核对认领状态");
    const s=JSON.parse(raw);
    if(r.status!==200)throw new Error(s.error||"工作台操作失败");
    return s;
  }
  async function read(agent,id,signal,binding=boundTask(agent)) {
    if(id===undefined){
      if(!binding&&isRootSession(agent)&&unconfirmed.has(agent.id))throw new Error("原交接未确认，请重新核对原任务草稿，勿使用页面上的其他任务");
      const state=await local.summary(signal,binding?.id);
      if(binding&&(state.id!==binding.id||state.revision!==state.caseRevision||
          !Number.isSafeInteger(state.revision)||!Number.isSafeInteger(state.workspaceRevision)))
        throw new Error("原交接任务或版本不匹配，禁止切换到其他任务");
      return state;
    }
    checkId(id);
    const claim=claims.get(agent);
    const key=claim?.id===id ? claim.claimKey : undefined;
    const s=await post({action:"caseSummary",id,claimKey:key},signal);
    if(s.caseId!==id||s.id!==id||!Number.isSafeInteger(s.revision)||s.revision<0)
      throw new Error("工作台返回的任务或版本不匹配");
    if(key && s.ownsClaim!==true && claims.get(agent)===claim){
      claims.delete(agent);
      if(seen.get(agent)?.claim===claim)seen.delete(agent);
    }
    return s;
  }
  async function mismatchHint(exec,prior){
    if(!prior?.binding&&!prior?.caseId)return "";
    const latest=await read(exec.agent,prior.caseId,exec.signal,prior.binding);
    return versionHint(latest);
  }
  function readOnlyReason(agent,prior) {
    if(prior.owner&&!prior.claim)return "此任务已被认领，请由负责人按 ID 核对，勿重复分派。";
    if(!scoped.has(agent)){
      if(!prior.caseId)return "";
      return "按 ID 查询未认领任务只可查看。单案按工程师草稿交接后用 via_workbench_status({}) 重读原任务，核对顶层 id、revision 和 modelInputHash。勿混用 workspaceRevision 或自行认领。";
    }
    const claim=claims.get(agent);
    if(!claim||claim!==prior.claim||claim.id!==prior.caseId)
      return "此会话仅可操作本人已认领的任务。请核对分派授权和认领状态，再用 via_workbench_status({id}) 重新读取本案版本。";
    return "";
  }
  function authorization(agent,prior) {
    if(changing.has(agent))throw new Error("正在更改任务归属，请稍后重新读取");
    if(!prior.caseId&&prior.binding!==boundTask(agent))throw new Error("交接已变化，请重新读取原任务");
    const reason=readOnlyReason(agent,prior);
    if(reason)throw new Error(reason);
    return prior.caseId ? {caseId:prior.caseId,claimKey:prior.claim.claimKey} : {};
  }
  function acknowledge(exec,s,statusRead=false) {
    const buildHash=statusRead&&!building.has(s.id)&&s.nativePlan?.available===true ? s.modelInputHash : undefined;
    const binding=s.caseId?undefined:boundTask(exec.agent);
    const prior={id:s.id,revision:s.revision,buildHash,caseId:s.caseId,owner:s.owner,binding,
      caseRevision:s.caseRevision,workspaceRevision:s.workspaceRevision,
      claim:s.ownsClaim===true ? claims.get(exec.agent) : undefined};
    if(exec.agent)seen.set(exec.agent,prior);
    const reason=readOnlyReason(exec.agent,prior);
    const result={...s,revisionScope:s.caseId?"case":binding?"task":"workspace"};
    if(reason){
      result.readOnly=true;
      result.writeHint=reason;
      if(s.nativePlan?.available)result.configHint="建模条件已齐备。请先按 writeHint 核对读取范围和任务归属。";
    }
    return JSON.stringify(result);
  }
  register({
    name:"via_workbench_queue",
    description:"只读本机任务总控的建模和求解配额、等待原因、JobQueue 作业和最近对账状态。区分 mock 模拟与 real。无参数，不连接远端，不授权或启动任何求解，不能用作签收或取数依据。",
    parameters:{type:"object",properties:{},additionalProperties:false},output,
    isConcurrencySafe:()=>true,
    async execute(args,{signal}){
      if(Object.keys(args??{}).length)throw new Error("队列只读查询不接受参数");
      const {limits,used,entries,jobs,configured,error}=await post({action:"queueStatus"},signal);
      return JSON.stringify({limits,used,configured,error,
        entries:entries.map(({id,kind,state,reason,demand})=>({id,kind,state,reason,demand})),
        jobs:jobs.map(({id,version,mode,state,jobId,detail,fetched,updated,closed})=>
          ({id,version,mode,state,jobId,detail,fetched,updated,closed}))});
    }
  });
  register({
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
      handoffs.delete(agent.id);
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
  register({
    name:"via_workbench_status",description:"工作台交接已绑定时直接调用 via_workbench_status({})。仅未绑定且有令牌时首次按草稿传 handoff，之后用空对象持续读取原任务，不跟随页面。未交接的旧版空对象读取当前工作台。始终用顶层 id、revision，不换用 workspaceRevision。按 id 查询未认领任务只读。分派任务须同一 Agent 认领后按 id 重读，readOnly 为真时禁止写入。读取源板、裁剪、DAG、轮次、派发和配置。建模看 modelInputs、stackupFile、modelPlan 和 nativePlan。已提交轮次按 frozenValues 收尾。不运行 AEDT。",
    parameters:{type:"object",properties:{id:caseId,handoff:{type:["string","null"],description:'工作台点击“交接”已绑定时省略 handoff，严禁传 "{}" 或空串。仅未绑定时逐字使用单案草稿令牌，不与 id 混用。任务级 caseRevision 不同于工作区级 workspaceRevision。'}},additionalProperties:false},output,
    isConcurrencySafe:()=>true,
    async execute({id,handoff}={},exec){
      if(changing.has(exec.agent))throw new Error("正在更改任务归属，请稍后重新读取");
      // A case lookup alone never grants write access or claims a task. Only a
      // root that has not attempted a claim may read the active selection afresh.
      // Parallel reads may finish out of order. Only the latest request can
      // establish a snapshot, even if the two revision numbers happen to match.
      const pending={};
      if(exec.agent)seen.set(exec.agent,pending);
      const header=exec.agent?.session?.header;
      if(exec.agent && (header?.parentSession || header?.origin==="subagent" ||
         (id!==undefined&&!isRootSession(exec.agent))))scoped.add(exec.agent);
      let binding=boundTask(exec.agent);
      const supplied=!emptyHandoff(handoff);
      if(supplied){
        if(id!==undefined||!isRootSession(exec.agent)||scoped.has(exec.agent))
          throw new Error("单案交接仅限未参与认领的根会话，不能与分派任务混用");
        if(!binding)unconfirmed.add(exec.agent.id);
        binding=verifyHandoff(local,handoff);
      }
      // 已与任务持久绑定的专属会话即使传入本案 id，仍按本案可写作用域读取。
      const effectiveId=(id!==undefined&&binding?.persistent&&id===binding.id&&!scoped.has(exec.agent))?undefined:id;
      const state=await read(exec.agent,effectiveId,exec.signal,binding);
      if(exec.agent&&seen.get(exec.agent)!==pending)throw new Error("会话读取范围已更新，请重新核对任务");
      if(supplied){
        if(state.owner||state.revision!==binding.revision)
          throw new Error("交接任务已变化或被认领，请从原任务核对新版本，禁止重复派发"+versionHint(state));
        handoffs.set(exec.agent.id,binding);
        unconfirmed.delete(exec.agent.id);
      }
      return acknowledge(exec,state,true);
    }
  });
  register({
    name:"via_workbench_build",
    description:"仅在用户要求建立过孔初始模型时使用。单案先按交接草稿调用 via_workbench_status，分派任务认领后用 via_workbench_status({id})。核对目标和 nativePlan.available，readOnly 为真时停止。按刚读到的顶层 id、revision、modelInputHash 调用一次。仅生成副本并 Validate，不求解，不代替审模。自动登记回原任务，结束后核对状态，异常时禁止重复启动。",
    parameters:{type:"object",properties:{
      id:{type:"string"},revision:{type:"integer",minimum:0},modelInputHash:{type:"string"}
    },required:["id","revision","modelInputHash"],additionalProperties:false},
    output,isConcurrencySafe:()=>false,
    async execute(args,exec){
      if(building.has(args?.id))throw new Error("快速建模正在进行，请勿重复启动");
      const prior=seen.get(exec.agent);
      if(!prior?.buildHash||prior.id!==args?.id)
        throw new Error("请先在同一会话用 via_workbench_status 核对可建模的目标、版本和参数摘要");
      const auth=authorization(exec.agent,prior);
      if(prior.revision!==args.revision||
        prior.buildHash!==args.modelInputHash||!Number.isSafeInteger(args.revision)||args.revision<0||
        !/^[0-9a-f]{14}$/.test(args.id)||!/^[0-9a-f]{64}$/.test(args.modelInputHash))
        throw new Error("请先在同一会话重新核对 via_workbench_status 返回的顶层 revision 和 modelInputHash，勿替换为 workspaceRevision"+await mismatchHint(exec,prior));
      building.add(prior.id);
      try{
        const pinned=!prior.caseId&&Number.isSafeInteger(prior.caseRevision);
        const current=pinned?await read(exec.agent,prior.id,exec.signal):await read(exec.agent,prior.caseId,exec.signal);
        if(seen.get(exec.agent)!==prior)throw new Error("会话记录已更新，请重新核对");
        seen.delete(exec.agent);
        const workspaceRevision=prior.binding?prior.workspaceRevision:prior.revision;
        if(current.id!==prior.id||current.revision!==(pinned?prior.caseRevision:prior.revision)||
          (pinned&&!(current.workspaceRevision>=workspaceRevision))||current.modelInputHash!==prior.buildHash||
          (!prior.caseId&&current.owner)||current.mode!=="active"||current.dag?.current!=="model"||current.nativePlan?.available!==true)
          throw new Error("目标、版本、建模参数或就绪状态已变化，请重新读取 via_workbench_status"+versionHint(current));
        exec.signal?.throwIfAborted();
        // A cancelled chat must not interrupt native file writes after launch.
        const result=await local.build({id:prior.id,revision:workspaceRevision,modelInputHash:prior.buildHash,...auth,
          ...(pinned?{caseRevision:prior.caseRevision}:{})});
        if(result.ok===false)
          return JSON.stringify({...result,warning:"请用 via_workbench_status 只读核对原任务 "+prior.id+" 和建模占位，勿重复启动"});
        if(prior.binding){
          result.workspaceRevision=result.revision;
          result.revision=result.caseRevision;
        }
        let after;
        try{after=await read(exec.agent,pinned?prior.id:prior.caseId)}
        catch{return JSON.stringify({...result,warning:"工作台回读失败，请重新读取状态，勿重复启动"})}
        const state={id:after.id,revision:pinned&&!prior.binding?after.workspaceRevision:after.revision,
          mode:after.mode,currentStep:after.dag?.currentStep};
        if(result.ok&&(after.id!==result.id||after.revision!==(pinned?result.caseRevision:result.revision)||
           after.model!==result.model||after.dag?.current!=="review"))
          return JSON.stringify({...result,state,warning:"回执与当前任务状态不同，请核对原任务，勿重复启动"});
        return JSON.stringify({...result,state});
      }finally{building.delete(prior.id)}
    }
  });
  register({
    name:"via_workbench_memory",
    description:"先读 status，event 为包含 id、caseRevision、action 的 JSON 字符串。仅 memoryQuery、memoryLock、correctionList。锁后重读任务。纠偏须由用户在独立通道确认。",
    parameters:{type:"object",properties:{event:{type:"string"}},required:["event"],additionalProperties:false},
    output,isConcurrencySafe:()=>false,
    async execute(args,exec){
      const b=JSON.parse(args.event),prior=seen.get(exec.agent);
      if(!prior?.id||prior.id!==b?.id||!["memoryQuery","memoryLock","correctionList"].includes(b.action)
          ||"claimKey" in b||"caseId" in b||changing.has(exec.agent)
          ||!Number.isSafeInteger(b.caseRevision)||b.caseRevision!==(prior.caseId?prior.revision:prior.caseRevision))
        throw new Error("请重新读取原任务，仅允许本案查询、锁定或查看纠偏");
      if(b.action==="memoryLock")authorization(exec.agent,prior);
      if(prior.claim&&prior.claim!==claims.get(exec.agent))throw new Error("任务归属已变化");
      const data=Buffer.from(JSON.stringify({...b,claimKey:prior.claim?.claimKey}));
      const r=await local.call("/api/memory",data,exec.signal,{target:prior.id});
      const result=JSON.parse(r.body);
      if(r.status!==200)throw new Error(result.error||"记忆查询失败");
      if(b.action==="memoryLock"&&seen.get(exec.agent)===prior)seen.delete(exec.agent);
      return JSON.stringify(result);
    }
  });
  register({
    name:"via_workbench_update",
    description:"在用户授权的过孔任务登记真实证据，不操作 AEDT。先用 via_workbench_status 核对。event 为 JSON 字符串，包含 id、revision、action。常规登记支持 note、step、prepare、submit、abort、record。仅收到工程师发送的单案自动优化授权时，按草稿和 autoNext 使用 autoStart、autoTrial、autoRecord、autoFinish，先用空对象读状态，禁止另行提交。建模 step 必须核对 modelPlan 当前步骤，带回当前 modelInputHash（如有）和真实回读 detail，提交设置后禁止自动求解。裁剪自动回读，模型副本保存在本任务 directory 下的 modeling 目录。第七步须提交 .aedt 文件位置及版本、Validate 证据。最后审模和配置确认由工程师完成。试调回读 step 需 detail。先读 autoNext.tdrPlan 或 tdrPlan，按出发版优先核对带内外峰谷，改模前选定 targets 一项，用其 key 提交 tdrFocus。压峰不扩窗，抬谷不补地。复核 lastTrial 与整窗起伏，回损独立选版。出线窗高阻且实铜确认参考地变远时，按 Skill 以 kind=groundPatch、cause=routeReferenceLoss 登记相邻一层或两层的局部接地补铜。提供出线窗、峰值、参考地退让依据和逐层 perLayer 回读，禁止混用开窗尺寸。开窗或加盘用 kind（antiPad 或 nfp）、layer、beforeMil、afterMil、limitMil、gapMil、netChanged、validated、readback（新 NFP 必填 padDiameterMil）。unit 缺省按 \"mil\" 解释与校验（步进 0.5 mil）；若参数采用毫米（步进 0.01 mm），必须显式传入 unit=\"mm\"，切勿漏传（若漏传会默认按 mil 校验，可能使实际超限的 mm 数值被误当作 mil 放行并产生错误物理签名）。显式传入 unit=\"mm\" 时，同层全部 *Mil 数值字段（beforeMil/afterMil/proposedMil/limitMil/gapMil/padDiameterMil）均按 mm 解释。XML 冻结配置的上限与最小铜间距固定为 mil，运行时自动按 1 mil = 0.0254 mm 精确换算校验。下发尺寸先按工程步进量化（普通提议 ROUND_HALF_UP、安全上限/净限 ROUND_FLOOR、下界 ROUND_CEILING），afterMil 须与量化目标一致，可选传 proposedMil 留痕原始提议，实测 beforeMil/limitMil/gapMil 保留原精度，工作台记录 limitGridMil 与精确物理 mm 签名 geometrySignature 用于去重。同半径跑道加桥用 bridge=true。入口低阻优先 BGA/Bump 下方两层，其次走线 Pad 上下两邻层。两层联合开窗时，顶层 kind=antiPad、netChanged、validated、readback，单层几何字段移入 perLayer 的两个对象，每层另附两项标记和回读；perLayer 同单位时可在顶层传 unit 由缺省子层继承，混用 mil/mm 时必须省略顶层 unit 并逐层显式声明 unit（mm 子层必传 unit=\"mm\"，mil 子层运行时虽可缺省但调用约定要求显式声明以防歧义；顶层与子层 unit 冲突则拒绝）。授权后派发前先 prepare(version,detail)，核实外部状态，禁止重派。实际提交后用 submit(intentId,version,jobId,detail) 绑定回执。基线不扣预算。无派发回执时只有核实未发出才能 abort(notSubmitted=true,detail)。record 须提交 plotInputs，ports 按输入 P、输入 N、输出 P、输出 N 核实端口顺序。缺少队列回传的曲线请保存在本任务 directory/measurements/独立子目录下，文件名 channel.s4p、Diff1_TDR.csv（同一解原生阶跃 Time 与 TDRZ(Diff1) 两列带单位），plotInputs.folder 传该子目录名。缺图先补取，勿重投。",
    parameters:{type:"object",properties:{event:{type:"string",description:"工作台事件 JSON 字符串，不能含命令。多任务手动 step 须附本次实际执行时的 stepId（dag.currentStep），送审工程须在本任务目录。"}},required:["event"],additionalProperties:false},
    output,isConcurrencySafe:()=>false,
    async execute(args,exec) {
      const event=JSON.parse(args.event);
      const prior=seen.get(exec.agent);
      if (!prior?.id || !actions.has(event?.action) || event.id!==prior.id ||
          "caseId" in event || "claimKey" in event)
        throw new Error("请先在同一会话读取当前任务，仅可登记工作记录或已授权的单案自动优化事件");
      if(event.revision!==prior.revision)
        throw new Error("请先在同一会话重新读取任务版本"+await mismatchHint(exec,prior));
      if(autoActions.has(event.action)&&prior.caseId)throw new Error("自动优化只支持未认领的单案会话");
      const auth=authorization(exec.agent,prior);
      const s=await read(exec.agent,prior.caseId,exec.signal);
      if(event.action==="abort"&&s.submission?.queueManaged)
        throw new Error("JobQueue 托管任务须由工程师在工作台核对后中断");
      if(building.has(prior.id))throw new Error("快速建模正在进行，暂不可登记其他结果");
      if(seen.get(exec.agent)!==prior)throw new Error("会话记录已更新，请重新核对");
      seen.delete(exec.agent);
      if(s.id!==prior.id || s.revision!==prior.revision || (!prior.caseId&&s.owner) || s.mode!=="active" || s.dag?.status==="archived")
        throw new Error("任务已变化、暂停、接手或归档，请重新核对"+versionHint(s));
      await post({...event,...auth},exec.signal,prior.binding?.id);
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

const caseSelection={type:"array",minItems:1,maxItems:3,items:{type:"object",properties:{
  id:{type:"string",pattern:"^[0-9a-f]{14}$"},revision:{type:"integer",minimum:0}},
  required:["id","revision"],additionalProperties:false}};

// The Team board persists assignments. A live binding, never an ID supplied by
// the model, is the authority to use the worker tool for one specific case.
function registerTeam(ctx,post,invoke) {
  const active=new Map(), reserved=new Set(), workers=new Set();
  const services=()=>({team:ctx.get?.("agentTeams"), agents:ctx.get?.("subagents")});
  const prefix=id=>"HFSS Validate "+id+" / ";
  function isWorker(agent) {
    if(!agent?.id)return false;
    if(workers.has(agent.id))return true;
    if(agent.session?.header?.origin!=="subagent")return false;
    const {team}=services();
    return !!team?.isEnabled(agent) && team.listTasks(agent).some(q=>
      /^HFSS (Validate|Optimize) [0-9a-f]{14} \/ v\d+$/.test(q.subject) &&
      (q.ownerId===agent.id || q.description?.startsWith("指定子会话 "+agent.id+"\n")));
  }
  function check(cases) {
    if(!Array.isArray(cases)||!cases.length||cases.length>3||
      cases.some(c=>!c||typeof c.id!=="string"||!/^[0-9a-f]{14}$/.test(c.id)||
        !Number.isSafeInteger(c.revision)||c.revision<0||Object.keys(c).length!==2)||
      new Set(cases.map(c=>c.id)).size!==cases.length)
      throw new Error("请明确提供 1 至 3 个不同的任务 ID 和本案版本");
    return cases.map(({id,revision})=>({id,revision}));
  }
  async function snapshot(cases,signal) {
    const r=await post({action:"teamStatus",cases},signal);
    if(r.cases?.length!==cases.length)throw new Error("工作台未返回全部任务");
    return cases.map(({id},i)=>{
      const row=r.cases[i];
      if(row?.id!==id||!Number.isSafeInteger(row.revision)||
        !["owned","readyToBuild","running","nativeValidated"].every(k=>typeof row[k]==="boolean"))
        throw new Error("任务回读不一致，请核对工作台");
      const {revision,owned,readyToBuild,running,mode,nativeValidated}=row;
      return {id,revision,owned,readyToBuild,running,mode,nativeValidated};
    });
  }
  const done=row=>row.nativeValidated && !row.owned && !row.running && row.mode==="active";
  const worker={
    name:"via_workbench_worker",
    description:"仅限工作台总控直接指派的子会话，使用空参数调用一次。自动领取唯一指定的 Team 任务和本机副本，建模到 Validate，核对并交还。严禁重试。",
    parameters:{type:"object",properties:{},additionalProperties:false},
    output,isConcurrencySafe:()=>false,
    async execute(args,exec){
      const {agent,signal}=exec, job=active.get(agent?.id);
      const {team,agents}=services();
      if(!job||job.optimize||job.started||Object.keys(args??{}).length||agent.session?.id!==agent.id||
         agent.session.header?.origin!=="subagent"||agent.session.header?.parentSession!==job.root.id||
         agents.rootOf(agent)!==job.root||!team.isEnabled(agent))
        throw new Error("需要总控分配的原始子会话，每项只能执行一次");
      job.started=true;
      const {id,revision}=job.item;
      try {
        signal?.throwIfAborted();
        job.stage="领取 Team 任务";
        const task=await team.updateTask(agent,{taskId:job.task.id,expectedRevision:job.task.revision,
          action:"claim"},signal);
        if(task.ownerId!==agent.id||task.status!=="in_progress")throw new Error();
        job.stage="认领工作台任务";
        const claim=await invoke("cases",{action:"claim",id,revision,owner:"DSH "+task.id+" "+agent.id.slice(0,8)},exec);
        job.stage="核对输入";
        const state=await invoke("status",{id},exec);
        if(!state.ownsClaim||state.revision!==claim.revision||!state.nativePlan?.available)throw new Error();
        job.stage="原生建模与回读";
        const result=await invoke("build",{id,revision:claim.revision,modelInputHash:state.modelInputHash},exec);
        if(!result.ok||result.warning||result.id!==id||result.revision!==revision+2)throw new Error();
        // Once a native write has started, finish reconciling it even on chat cancellation.
        job.stage="交还任务";
        await invoke("cases",{action:"release",id,revision:result.revision},{agent});
        job.stage="核对原生证据";
        const [row]=await snapshot([job.item]);
        if(!done(row)||row.revision!==revision+3)throw new Error();
        job.stage="登记 Team 完成";
        const finished=await team.updateTask(agent,{taskId:task.id,expectedRevision:task.revision,action:"complete"});
        if(finished.status!=="completed"||finished.ownerId!==agent.id)throw new Error();
        job.stage="已交还，待人工审模";
        job.confirmed=true;
      } catch {
        // No speculative release. A lost receipt can mean the native process is still writing.
        job.stage+="未确认，请人工核对，禁止重派";
      }
      return JSON.stringify({id,taskId:job.task.id,confirmed:!!job.confirmed,message:job.stage});
    }
  };
  ctx.tools.register(worker);
  const masks=new Map();
  ctx.on?.("agent/created",({agent})=>{
    const job=active.get(agent.id);
    if(job&&agent.session.header.parentSession===job.root.id&&!job.child){
      if(!agent.ctx?.tools?.restrict)throw new Error("当前 DSH 无法限制子会话工具，请使用手动分派");
      masks.set(agent,agent.ctx.tools.restrict({allow:[job.optimize?"via_workbench_opt_worker":worker.name]}));
      job.child=agent;
    } else if(!masks.has(agent)&&isWorker(agent)&&agent.ctx?.tools?.restrict){
      // Restoring a child session must not restore its right to start work.
      masks.set(agent,agent.ctx.tools.restrict({allow:[]}));
    }
  },{global:true});
  ctx.on?.("agent/disposed",({agent})=>{
    const dispose=masks.get(agent);
    masks.delete(agent);
    dispose?.();
  },{global:true});
  ctx.effect?.(()=>()=>{for(const dispose of masks.values())dispose?.();masks.clear()});

  // Keep the intended owner in the persistent board even across DSH restarts.
  const assignment=id=>"指定子会话 "+id+"\n只领取指定副本并建模至 Validate，交还后等待人工审模。禁止求解、签收或重复执行。";
  const pendingStart="启动未确认，核实无认领和原生作业后，须由工程师明确要求续派。";
  const resumable=q=>q?.status==="pending"&&!q.ownerId&&q.description===pendingStart;
  async function launch(item,root,signal,team,agents,previous,optimize=false) {
    const childId=randomUUID(), job={root,item,optimize,stage:"创建 Team 任务"};
    try {
      signal?.throwIfAborted();
      const description=optimize?optAssignment(childId,item):assignment(childId);
      const subject=optimize?optSubject(item):prefix(item.id)+"v"+item.revision;
      job.task=previous
        ? await team.updateTask(root,{taskId:previous.id,expectedRevision:previous.revision,action:"edit",description},signal)
        : await team.createTask(root,{subject,description},signal);
      job.stage="启动子会话";
      active.set(childId,job);
      workers.add(childId);
      const instruction=optimize
        ? "优化子智能体。立即且仅调用一次 via_workbench_opt_worker({})。插件已绑定唯一预授权计划，启动后等待回执。"
        : "建模子智能体。立即且仅调用一次 via_workbench_worker({})。插件已绑定目标，自动领取、建模至 Validate 并交还。";
      const a=await agents.startActivation({provider:"spawn",parent:root,childId,
        label:(optimize?"HFSS Optimize ":"HFSS ")+item.id,prompt:[{type:"text",text:"你是任务 "+job.task.id+" 的 HFSS "+instruction+"不要调用其他工具，不要重试。用一句中文汇报其回执。"}],
        maxDepth:agents.resolveMaxDepth(undefined),signal,delivery:"caller"});
      try {
        if(a.childId!==childId)throw new Error();
        if(!job.started)job.stage="等待子会话调用工具";
        const result=await a.result;
        job.stop=result.stopReason;
      } finally {a.dispose()}
    } catch {job.stop="error"}
    finally {
      active.delete(childId);
      reserved.delete(item.id);
    }
    if(!optimize&&!job.confirmed&&job.task) {
      try {
        const q=team.getTask(root,job.task.id);
        if(q.status!=="completed"&&q.description===assignment(childId)&&(!q.ownerId||q.ownerId===childId))
          await team.updateTask(root,{taskId:q.id,expectedRevision:q.revision,action:"edit",
            description:!job.started&&job.stage==="启动子会话" ? pendingStart :
              "待核对 · "+job.stage+"。先查工作台和原生进程，禁止自动重派。"});
      } catch { /* keep the original task if the board was changed or disconnected */ }
    }
    return {childId,stop:job.stop,confirmed:!!job.confirmed,message:job.stage};
  }
  ctx.tools.register({
    name:"via_workbench_team",
    description:"仅供 DSH 根会话。用户选定 1 至 3 项后，开启智能体团队协作，用 dispatch 一次创建原生 Team 任务，分别启动独立子会话建模到 Validate 并等待。随后用原 cases 和 status 逐项查证。仅在 resumeAvailable 为真且工程师已核实未启动、明确要求续派时用 resume。禁止自动重派。确认原生回读和交还才可报待审模，禁止签收或求解。",
    parameters:{type:"object",properties:{action:{type:"string",enum:["dispatch","status","resume"]},
      cases:caseSelection},
      required:["action","cases"],additionalProperties:false},
    output,isConcurrencySafe:args=>args?.action==="status",
    async execute(args,{agent,signal}){
      const {agents,team}=services();
      const cases=check(args?.cases);
      if(!["dispatch","status","resume"].includes(args?.action)||!agent?.id||agent.session?.id!==agent.id||
        agent.session.header?.parentSession||!agents?.rootOf||agents.rootOf(agent)!==agent)
        throw new Error("请从支持原生子智能体的 DSH 根会话执行团队任务");
      if(!team?.isEnabled?.(agent)||typeof team.listTasks!=="function")
        throw new Error("请在该 DSH 根会话打开「智能体团队协作」并确认 Team 任务板可用");
      signal?.throwIfAborted();
      const taskFor=({id,revision})=>team.listTasks(agent).find(q=>q.subject===prefix(id)+"v"+revision);
      const results=new Map();
      if(args.action!=="status"){
        if(!agents.getProvider?.("spawn")||
          !["capacityOf","resolveMaxDepth","startActivation"].every(k=>typeof agents[k]==="function")||
          !["createTask","getTask","updateTask"].every(k=>typeof team[k]==="function"))
          throw new Error("当前 DSH 没有完整的独立子会话和 Team 服务，请使用手动分派");
        const rows=await snapshot(cases,signal);
        const {running,limit}=agents.capacityOf(agent);
        let slots=limit-running;
        const launches=[];
        for(const [i,item] of cases.entries()){
          const row=rows[i], prev=taskFor(item);
          let message;
          if(done(row))message="原生回执已登记，跳过";
          else if(row.revision!==item.revision)message="版本变化，请重新核对";
          else if(!row.readyToBuild||row.owned||row.running||row.mode!=="active")message="未就绪或尚未交还";
          else if(args.action==="resume"&&!resumable(prev))message="没有可续派的未启动任务";
          else if(reserved.has(item.id)||(prev&&args.action!=="resume"))
            message="该版本已分派，请先核对";
          else if(!(slots>0))message="子会话容量不足，未分派";
          if(message){results.set(item.id,{message});continue}
          --slots;
          reserved.add(item.id);
          launches.push(launch(item,agent,signal,team,agents,prev).then(r=>results.set(item.id,r)));
        }
        await Promise.all(launches);
      }
      const rows=await snapshot(cases,signal);
      return JSON.stringify({cases:rows.map((row,i)=>{
        const task=taskFor(cases[i]), run=results.get(row.id);
        return {...row,taskId:task?.id,taskStatus:task?.status,ownerId:task?.ownerId,
          resumeAvailable:resumable(task)&&!reserved.has(row.id)&&row.revision===cases[i].revision&&
            row.readyToBuild&&!row.owned&&!row.running&&row.mode==="active",
          ...run,confirmed:done(row)&&task?.status==="completed"&&!!task.ownerId&&
            task.description===assignment(task.ownerId)&&(!run?.childId||run.confirmed&&run.childId===task.ownerId)&&
            cases[i].revision+3===row.revision};
      })});
    }
  });
  registerOptimization(ctx,post,{active,reserved,services,check,launch});
  return isWorker;
}

const optSubject=({id,revision})=>"HFSS Optimize "+id+" / v"+revision;
const optAssignment=(child,{runId})=>"指定子会话 "+child+"\n仅执行已授权优化计划 "+runId+" 一次，禁止改派或重试。";
const terminal=row=>row.settled===true&&["completed","blocked","failed","paused"].includes(row.state);
const optReady=row=>row.state==="ready"&&!row.ownerId&&!row.rootId&&!row.execution;
const samePlan=(row,item)=>row.id===item.id&&row.revision===item.revision&&
  !!row.runId&&row.runId===item.runId&&row.mode===item.mode;
const matchesOwner=(row,rootId,ownerId,execution)=>!!ownerId&&row.rootId===rootId&&
  row.ownerId===ownerId&&row.execution===execution;

// Only expose the optimization summary. A missing ID means there is no authorized plan.
function optRows(response,items) {
  const rows=new Map();
  if(!Array.isArray(response?.cases))throw new Error("缺少优化回执");
  for(const row of response.cases){
    const {id,revision,runId,mode,state,stage,detail,used,limit,best,rounds,ownerId,rootId,execution,settled}=row;
    if(!items.some(r=>r.id===id)||rows.has(id)||!Number.isSafeInteger(revision)||
       typeof runId!=="string"||!/^[a-f0-9]{32}$/.test(runId)||!["mock","real"].includes(mode)||
       !["ready","requested","running","completed","blocked","failed","paused"].includes(state)||
       typeof settled!=="boolean"||!Array.isArray(rounds))
      throw new Error("优化回执不一致，请核对计划和在途作业，禁止重派");
    rows.set(id,{id,revision,runId,mode,state,stage,detail,used,limit,best,ownerId,rootId,execution,settled,
      rounds:rounds.map(({version,jobId,main,high,decision,curveHash,projectHash,storageState})=>
        ({version,jobId,main,high,decision,curveHash,projectHash,
          storageState:["kept","pending","protected","removed"].includes(storageState)?storageState:undefined}))});
  }
  return items.map(item=>rows.get(item.id)??{id:item.id,revision:item.revision,state:"unplanned",settled:false});
}

function registerOptimization(ctx,post,{active,reserved,services,check,launch}) {
  const attempted=new Set();
  async function snapshot(items,signal) {
    return optRows(await post({action:"optimizeStatus",ids:items.map(r=>r.id)},signal),items);
  }
  // Only this call writes. After an ambiguous POST, subsequent checks are always read-only.
  async function run(item,root,owner,execution,signal,stillAssigned) {
    const [current]=await snapshot([item],signal);
    if(!samePlan(current,item)||!optReady(current)||attempted.has(item.runId)||(stillAssigned&&!stillAssigned()))
      throw new Error("计划、版本或归属已变化，禁止重派");
    signal?.throwIfAborted();
    attempted.add(item.runId);
    const {id,revision,runId}=item;
    const response=await post({action:"optimizeRun",id,revision,runId,ownerId:owner.id,rootId:root.id,execution},signal);
    const [ack]=optRows(response,[item]);
    const bound=row=>samePlan(row,item)&&matchesOwner(row,root.id,owner.id,execution);
    if(!bound(ack))throw new Error("优化启动回执冲突");
    const until=Date.now()+60*60*1000;
    for(;;){
      const [row]=await snapshot([item],signal);
      if(!bound(row))throw new Error("优化计划或归属已变化");
      if(!["requested","running"].includes(row.state)&&
         !(row.mode==="real"&&row.state==="blocked"&&row.stage==="等待工程师复核"))return row;
      if(Date.now()>=until)return row;
      await delay(3000,undefined,{signal});
    }
  }
  const pending="回执未确认，请用 status 核对计划、归属和队列，禁止重派";
  const outcome=row=>["requested","running"].includes(row.state)?"等待超时，"+pending:
    !terminal(row)?pending:row.state==="completed"?"优化已完成":"优化已停止，请核对停止原因";
  ctx.tools.register({
    name:"via_workbench_opt_worker",
    description:"仅限总控指定的优化子会话，空参数调用一次。领取唯一 Team 任务，启动其预授权计划并等待工作台回执，禁止重试。",
    parameters:{type:"object",properties:{},additionalProperties:false},output,isConcurrencySafe:()=>false,
    async execute(args,{agent,signal}){
      const job=active.get(agent?.id);
      if(!job?.optimize||job.child!==agent||job.started||!args||Array.isArray(args)||typeof args!=="object"||
        Object.keys(args).length||agent.session?.id!==agent.id||agent.session.header?.origin!=="subagent"||
        agent.session.header.parentSession!==job.root.id)
        throw new Error("须由原始优化子会话空参数调用一次");
      const {team,agents}=services();
      const {item,root}=job;
      if(agents.rootOf(agent)!==root||!team.isEnabled(agent))throw new Error("优化团队归属不匹配");
      job.started=true;
      const assigned=q=>q.id===job.task.id&&q.ownerId===agent.id&&q.subject===optSubject(item)&&
        q.description===optAssignment(agent.id,item);
      try {
        signal?.throwIfAborted();
        job.stage="领取优化任务";
        const task=await team.updateTask(agent,{taskId:job.task.id,expectedRevision:job.task.revision,action:"claim"},signal);
        if(!assigned(task)||task.status!=="in_progress")throw new Error();
        job.stage="启动并等待优化";
        const row=await run(item,root,agent,"parallel",signal,()=>{
          const latest=team.getTask(root,task.id);
          return assigned(latest)&&latest.status==="in_progress"&&latest.revision===task.revision;
        });
        job.stage=outcome(row);
        if(terminal(row)&&row.state==="completed"){
          const finished=await team.updateTask(agent,{taskId:task.id,expectedRevision:task.revision,action:"complete"});
          if(!assigned(finished)||finished.status!=="completed")throw new Error();
          job.confirmed=true;
        }
      } catch {job.stage=pending}
      return JSON.stringify({id:item.id,taskId:job.task.id,confirmed:!!job.confirmed,message:job.stage});
    }
  });

  let serialActive=false;
  async function serial(rows,cases,root,signal,results) {
    if(serialActive)throw new Error("已有串行批次在等待回执，请先核对进度");
    serialActive=true;
    let stopped=false;
    try {
      for(const [i,item] of rows.entries()){
        const {id}=item;
        if(stopped){results.set(id,{message:"前案未确认安全结束，本案未启动"});continue}
        if(item.revision!==cases[i].revision||reserved.has(id)||!optReady(item)){
          stopped=!(item.revision===cases[i].revision&&terminal(item)&&matchesOwner(item,root.id,root.id,"serial"));
          continue;
        }
        reserved.add(id);
        try {
          const row=await run(item,root,root,"serial",signal);
          stopped=!terminal(row);
          results.set(id,{message:outcome(row),confirmed:!stopped&&row.state==="completed"});
        } catch {
          stopped=true;
          results.set(id,{message:pending,confirmed:false});
        } finally {reserved.delete(id)}
      }
    } finally {serialActive=false}
  }

  const tasksFor=(team,root,item)=>team.listTasks(root).filter(q=>q.subject===optSubject(item));
  async function parallel(rows,cases,root,signal,results,team,agents) {
    if(!agents.getProvider?.("spawn")||
      !["capacityOf","resolveMaxDepth","startActivation"].every(k=>typeof agents[k]==="function")||
      !["createTask","getTask","updateTask"].every(k=>typeof team[k]==="function"))
      throw new Error("缺少 DSH 原生子会话或 Team 服务，未派发。可明确改用 serial 串行");
    const ready=rows.filter((item,i)=>item.revision===cases[i].revision&&optReady(item)&&
      !reserved.has(item.id)&&!attempted.has(item.runId)&&!tasksFor(team,root,item).length);
    const {running,limit}=agents.capacityOf(root);
    if(!(limit-running>=ready.length)){
      for(const {id} of ready)results.set(id,{message:"子会话容量不足，本批未分派。可明确改用 serial 串行"});
      return;
    }
    await Promise.all(ready.map(async item=>{
      reserved.add(item.id);
      const result=await launch(item,root,signal,team,agents,undefined,true);
      if(!result.confirmed&&result.stop==="error")result.message=pending;
      results.set(item.id,result);
    }));
  }

  ctx.tools.register({
    name:"via_workbench_optimize",
    description:"仅限 DSH 根会话。按用户指定的 1 至 3 个 ID、计划起始版本和模式 dispatch 一次，启动本机预授权优化并等待。parallel 使用原生 Team 独立子会话，serial 由根会话依次执行。用原参数和 status 核对每项 confirmed、预算、轮次和停止原因。mock 只作演练。禁止自动改模式或重派。",
    parameters:{type:"object",properties:{action:{type:"string",enum:["dispatch","status"]},
      mode:{type:"string",enum:["parallel","serial"]},cases:caseSelection},
      required:["action","mode","cases"],additionalProperties:false},
    output,isConcurrencySafe:args=>args?.action==="status",
    async execute(args,{agent,signal}){
      const cases=check(args?.cases);
      const {action,mode}=args;
      if(!["dispatch","status"].includes(action)||!["serial","parallel"].includes(mode)||Object.keys(args).length!==3)
        throw new Error("请指定 dispatch 或 status 及 parallel 或 serial，不能传入其他参数");
      if(!isRootSession(agent))
        throw new Error("仅 DSH 根会话可分派或核对优化任务");
      const {agents,team}=mode==="parallel"?services():{};
      if(mode==="parallel"&&(agents?.rootOf?.(agent)!==agent||!team?.isEnabled?.(agent)||typeof team.listTasks!=="function"))
        throw new Error("请从 DSH 根会话开启原生团队协作，或明确选择 serial 串行");
      signal?.throwIfAborted();
      const results=new Map(), initial=await snapshot(cases,signal);
      let rows=initial;
      if(action==="dispatch"){
        signal?.throwIfAborted();
        if(mode==="serial")await serial(initial,cases,agent,signal,results);
        else await parallel(initial,cases,agent,signal,results,team,agents);
        rows=await snapshot(cases,signal);
      }
      return JSON.stringify({mode,cases:rows.map((row,i)=>{
        const run=results.get(row.id);
        const tasks=team?tasksFor(team,agent,cases[i]):[];
        const task=tasks[0];
        const owner=team?task?.ownerId:agent.id;
        const assigned=!team||tasks.length===1&&task.description===optAssignment(owner,row)&&
          (!run?.childId||run.childId===owner);
        const bound=assigned&&matchesOwner(row,agent.id,owner,mode);
        const current=row.revision===cases[i].revision&&samePlan(row,initial[i]);
        const confirmed=current&&bound&&terminal(row)&&row.state==="completed"&&
          (!team||task?.status==="completed")&&(!run||run.confirmed===true);
        let message=run?.message;
        if(row.state==="unplanned")message="无预授权优化计划，未启动";
        else if(!current)message="计划或起始版本冲突，请核对工作台";
        else if(!confirmed&&(!optReady(row)||task)&&!bound)message="分工或优化归属冲突，禁止重派，请核对回执";
        else if(!message&&!confirmed&&bound&&terminal(row)&&row.state!=="completed")message=outcome(row);
        else if(!confirmed&&bound&&team&&row.state==="completed"&&row.settled&&task?.status!=="completed")
          message="本机已收尾，原 Team 任务尚未确认。请在原团队核对，不可重派";
        else if(!message&&!confirmed&&(reserved.has(row.id)||attempted.has(row.runId)||task))message=pending;
        return {...row,taskId:task?.id,taskStatus:task?.status,...run,message,confirmed};
      })});
    }
  });
}

export function registerTaskPrompt(ctx, sessionStore) {
  if (!sessionStore || typeof ctx.systemPrompt?.context !== "function") return;
  ctx.effect(() => ctx.systemPrompt.context({
    name: "via-workbench:task-binding",
    order: 250,
    interpolate: false,
    required: true,
    text(assembleCtx) {
      const sid = assembleCtx?.session?.id;
      const tid = sid ? sessionStore.getBySession(sid) : null;
      if (!tid) return "";
      const meta = sessionStore.getByTask(tid);
      const label = meta?.title ? `「${meta.title}」` : "";
      return [
        `当前对话已与本机过孔优化任务${label}（taskId: ${tid}）自动绑定。`,
        "已通过工作台交接绑定，省略 handoff，严禁传 \"{}\" 或空串。任务级 caseRevision 与工作区级 workspaceRevision 不可混用。直接调用 via_workbench_status({}) 即可查看该任务的最新模型、叠层、配置、轮次与作业状态，并直接协助工程师操作本任务。",
        "禁止修改或切换到其他任务；建模阶段请遵循 hfss-via-opt-initial-modeling，配置与优化阶段请遵循 hfss-via-optimization。",
      ].join("");
    },
  }), "via-workbench: task-session system context");
}

export function apply(ctx) {
  const spec=JSON.parse(readFileSync(new URL("./service.json",import.meta.url),"utf8"));
  const local=service(spec);
  const sessionStore=taskSessionStore(spec.dataDir);
  ctx.effect(()=>()=>local.close(),"via-workbench: close owned service");
  ctx.inject(["webServer"],w=>{
    w.effect(()=>w.webServer.register({kind:"prefix",path:API,handler:handler(local,sessionStore)}),"via-workbench: local panel");
  });
  ctx.inject(["tools"],t=>{registerTools(t,local,sessionStore)});
  ctx.inject(["systemPrompt"],sp=>{registerTaskPrompt(sp,sessionStore)});
}
