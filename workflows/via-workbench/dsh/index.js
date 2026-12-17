// DSH host. Only the installation manifest selects Python, the project and data directory.
import {spawn} from "node:child_process";
import {readFileSync} from "node:fs";
import {request} from "node:http";
import {join} from "node:path";
import {createInterface} from "node:readline";

export const name = "via-workbench";
export const inject = [];
const API = "/api/hfss-via";
const assets = new Set(["/", "/index.html", "/style.css", "/app.js", "/dag.css", "/dag.js",
  "/model-inputs.js", "/model-inputs.css", "/geometry.js", "/geometry.css", "/boards.js", "/boards.css", "/api/template", "/api/state"]);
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

export function service(spec) {
  let child, opening, port, closed = false;
  function start() {
    if (closed) return Promise.reject(new Error("插件已卸载"));
    if (opening) return opening;
    const cwd = join(spec.root, "workflows", "via-workbench");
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
  return {start,call,summary,get running(){return Boolean(port)},close(){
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
        return reply(res,200,{running:local.running,summary:s && {dag:s.dag,stage:s.stage,revision:s.revision}});
      }
      if (path===API+"/start" && post && req.headers["x-via-workbench"]==="1") {
        const s=await local.summary();
        return reply(res,200,{running:true,summary:{dag:s.dag,stage:s.stage,revision:s.revision}});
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
  function acknowledge(exec,s) {
    if(exec.agent)seen.set(exec.agent,{id:s.id,revision:s.revision});
    return JSON.stringify(s);
  }
  ctx.tools.register({
    name:"via_workbench_status",description:"仅在用户要求跟进 HFSS 过孔工作台时读取当前源板、目标、裁剪状态、DAG、可比轮次、出发版、派发记录 intent、在途提交 submission 和配置。建模用 modelInputs、stackupFile 和 modelPlan，config 仅供后续优化，已提交轮次按 frozenValues 收尾。不运行 AEDT。",
    parameters:{type:"object",properties:{},additionalProperties:false},output,
    isConcurrencySafe:()=>true,
    async execute(_args,exec){return acknowledge(exec,await local.summary(exec.signal))}
  });
  ctx.tools.register({
    name:"via_workbench_update",
    description:"在用户授权的过孔任务登记真实证据，不操作 AEDT。先用 via_workbench_status 核对。event 为 JSON 字符串，包含 id、revision、action。仅支持 note、step、prepare、submit、abort、record。建模 step 必须核对 modelPlan 当前步骤，带回当前 modelInputHash（如有）和真实回读 detail，提交设置后禁止自动求解。裁剪自动回读，模型副本保存在本任务 directory 下的 modeling 目录。第七步须提交 .aedt 文件位置及版本、Validate 证据。最后审模和配置确认由工程师完成。试调回读 step 除 detail 外要求 kind（antiPad 或 nfp）、layer、beforeMil、afterMil、limitMil、gapMil、netChanged、validated、readback。同半径跑道加桥用 bridge=true。授权后派发前先 prepare(version,detail)，核实外部状态，禁止重派。实际提交后用 submit(intentId,version,jobId,detail) 绑定回执。基线不扣预算。无派发回执时只有核实未发出才能 abort(notSubmitted=true,detail)。已有基线可直接 record。",
    parameters:{type:"object",properties:{event:{type:"string",description:"工作台事件 JSON 字符串，不能含命令。"}},required:["event"],additionalProperties:false},
    output,isConcurrencySafe:()=>false,
    async execute(args,exec) {
      const event=JSON.parse(args.event);
      const prior=seen.get(exec.agent);
      if (!prior?.id || !actions.has(event?.action) || event.id!==prior.id || event.revision!==prior.revision)
        throw new Error("请先在同一会话读取当前任务，仅可登记 note、step、prepare、submit、abort 或 record");
      const s=await local.summary(exec.signal);
      if(seen.get(exec.agent)!==prior)throw new Error("会话记录已更新，请重新核对");
      seen.delete(exec.agent);
      if(s.id!==prior.id || s.revision!==prior.revision || s.mode!=="active" || s.dag?.status==="archived")
        throw new Error("任务已变化、暂停、接手或归档，请重新核对");
      const r=await local.call("/api/action",Buffer.from(JSON.stringify(event)),exec.signal);
      if(r.status!==200)throw new Error(JSON.parse(r.body).error);
      // The global selection can change between the POST and this GET.
      let after;
      try {after=await local.summary(exec.signal)}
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
