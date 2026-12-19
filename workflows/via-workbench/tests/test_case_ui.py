"""Run the shipped client with fake DOM and HTTP endpoints. No browser or host required."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node.js required for web client tests")
class CaseUiTests(unittest.TestCase):
    def check_client(self, script):
        result = subprocess.run(["node", "-"], cwd=ROOT, input=CLIENT_BASE + script,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_dispatch_and_control(self):
        self.check_client(CLIENT_CHECK)

    def test_rename_from_task_list_uses_row_id_and_keeps_system_name_searchable(self):
        self.check_client(r"""
Object.assign(b,{systemName:'TX1_P · U21',nameVersion:4});
const modal=element('#modal'),form=element('#form'),input={focus(){},select(){}};
let submit;
modal.addEventListener=(event,cb)=>{if(event==='submit')submit=cb};
form.elements={namedItem:()=>input};
form.dataset.op='renameTask';
context.FormData=class extends Map{constructor(){super([['name',input.value]])}};
const fetch=context.fetch;
context.fetch=async(path,options)=>{
  if(path!=='api/action')return fetch(path,options);
  const data=JSON.parse(options.body);
  requests.push(data);
  b.name=data.name||b.systemName;b.nameVersion++;
  return fetch('api/state')
};
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  const list=element('#case-list'),query=element('#case-query');
  const edit=()=>context.click('cases-rename',{closest:()=>({dataset:{case:b.id}})});
  context.click('cases-toggle');
  query.value=b.systemName;query.oninput();
  assert.doesNotMatch(list.innerHTML,/case-A/);
  assert.match(list.innerHTML,/case-B[^]*&lt;same&gt;[^]*改名[^]*系统名称[^]*TX1_P · U21/);
  const activeFetch=context.fetch,old=JSON.parse(JSON.stringify(state));
  let resume;
  context.fetch=()=>new Promise(resolve=>{resume=()=>resolve({ok:true,json:async()=>old})});
  const pending=context.watch();
  context.fetch=activeFetch;
  edit();
  assert.match(modal.innerHTML,/value="&lt;same&gt;"[^]*TX1_P · U21/);
  input.value='通道 <A>';
  await submit({preventDefault(){},target:form});
  assert.deepEqual(requests,[{action:'renameTask',id:b.id,nameVersion:4,name:input.value,revision:50}]);
  resume();await pending;
  assert.match(list.innerHTML,/通道 &lt;A&gt;[^]*TX1_P · U21/);
  edit();input.value='';
  await submit({preventDefault(){},target:form});
  assert.equal(requests[1].nameVersion,5);
  assert.match(list.innerHTML,/<strong>TX1_P · U21<\/strong>/);
  assert.doesNotMatch(list.innerHTML,/class="system-name"/);
  console.log('ok')
});
""")

    def test_current_task_draft_uses_workspace_status_even_when_case_version_differs(self):
        self.check_client(r"""
context.location.search='?agent=dsh&draft=1';
context.window.parent={};
context.window.addEventListener=()=>{};
context.boards.handoff=()=>'';
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(()=>{
  vm.runInNewContext(`
    t={id:'aabbccddee1122',phase:0,mode:'active',modelInputHash:'hash'};
    db={revision:42,cases:[{id:t.id,revision:1}],dag:{current:'model',currentStep:'model.stackup'},
        nativePlan:{available:true}};
    click('handoff');
  `,context);
  const draft=element('#modal').innerHTML.replaceAll('&quot;','"');
  assert.match(draft,/via_workbench_status\(\{\}\)/);
  assert.doesNotMatch(draft,/via_workbench_status\(\{id|via_workbench_cases/);
  assert.match(draft,/via_workbench_build.*"id":"aabbccddee1122","revision":42,"modelInputHash":"hash"/);
  console.log('ok')
});
""")

    def test_j13_connector_selects_port_and_hands_off_without_reclassification(self):
        self.check_client(r"""
context.location.search='?agent=dsh&draft=1';
context.window.parent={};
context.window.addEventListener=()=>{};
context.boards.handoff=()=>'J13 · 连接器';
for(const file of ['web/model-inputs.js','web/app.js'])
  vm.runInNewContext(fs.readFileSync(file,'utf8'),context);
setImmediate(()=>{
  const form=element('#mi-fields'),kind={value:'bga'};
  element('#mi-root [data-action="mi-next"]').setAttribute=()=>{};
  const inputs={kind,reference:{value:'GND'},d1Um:{value:'410'},dmaxUm:{value:'450'},heightUm:{value:'360'}};
  form.elements={namedItem:name=>inputs[name]};
  const max={dataset:{when:'kind:bga'}};
  form.querySelectorAll=()=>[max];
  const html=vm.runInNewContext(`
    t={id:'case-J',phase:0,steps:[1,2,3,4],checks:[],mode:'active',refdes:'J13',interface:'连接器',
       modelInputHash:'hash',modelInputs:{component:{kind:'bga',reference:'GND',d1Um:'410',dmaxUm:'450',heightUm:'360'}}};
    db={revision:5,dag:{current:'model',currentStep:'model.component'},modeling:[1,2,3,4,'器件端口',6,7],
        modelPlan:{readyKeys:['component'],issues:{}}};
    const content=modelInputs.render(true);
    modelInputs.bind();
    content
  `,context);
  assert.match(html,/目标器件[^]*J13 · 连接器/);
  assert.match(html,/端口形式[^]*value="bga" selected>BGA 焊球[^]*value="bump" .*?>Bump 凸点/);
  assert.doesNotMatch(html,/value="connector"|name="model"/);
  context.click('handoff');
  assert.match(element('#modal').innerHTML,/第 5 步按已选的 BGA 焊球建模，保留器件原类型/);
  element('#modal').close();
  const switchTo=value=>{kind.value=value;kind.oninput();form.oninput()};
  switchTo('bump');
  assert.equal(max.hidden,true);
  assert.equal(inputs.d1Um.value+inputs.heightUm.value,'');
  inputs.d1Um.value='61';
  switchTo('bga');
  assert.equal(max.hidden,false);
  assert.equal(inputs.d1Um.value,'410');
  assert.equal(inputs.reference.value,'GND');
  switchTo('bump');
  assert.equal(inputs.d1Um.value,'61');
  console.log('ok')
});
""")

    def test_optimization_copy(self):
        self.check_client("const embedded=false;\n" + OPT_CHECK)

    def test_optimization_draft(self):
        self.check_client("const embedded=true;\n" + OPT_CHECK)

    def test_single_case_automation_copy(self):
        self.check_client("const embedded=false;\n" + AUTO_CHECK)

    def test_single_case_automation_draft(self):
        self.check_client("const embedded=true;\n" + AUTO_CHECK)

    def test_release_local_interruption_without_handoff_or_resubmission(self):
        self.check_client(r"""
const job={intentId:'abc',jobId:'local-abc',autoBaseline:true};
const item={...job,receiptHash:'original',reason:'进程退出 <记录>'};
const current={...a,phase:3,signed:'V1',frozen:'config',steps:[],checks:[],rounds:[],history:[],
               used:0,trial:[],automation:{mode:'local'},submission:job};
Object.assign(state,{task:current,tasks:[current],config:{},baselinePlan:{
  automatic:true,available:true,kind:'collect',prompt:'仅核对原单，禁止派发'},
  dag:{current:'baseline',nodes:[{id:'baseline',phase:3},{id:'trial',phase:4,steps:[]}]}});
Object.assign(context.boards,{taskLabel:t=>t.name,origin:()=>'',bind(){}});
Object.assign(context.window,{viaDag:()=>'',renderViaGeometry(){}});
context.modelInputs={bind(){}};
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  const html=()=>element('#root').innerHTML, modal=element('#modal');
  const run=script=>vm.runInNewContext(script,context);
  const button={disabled:false},release=()=>context.click('release-interrupted',button);
  assert.doesNotMatch(html(),/一键解除中断/);
  state.localInterruption=item;
  await context.watch();  // Worker exit does not bump the workspace revision.
  assert.match(html(),/进程退出 &lt;记录&gt;[^]*保留原文件、配置和已用预算[^]*不会重新求解/);
  assert.match(html(),/一键解除中断[^]*交给 Agent 核对原单/);
  assert.doesNotMatch(html(),/自动流程沿用|先接手再恢复|data-action="(abort|record|submit)"/);
  context.click('auto-run');
  assert.match(modal.innerHTML,/仅核对原单，禁止派发/);
  assert.doesNotMatch(modal.innerHTML,/试调至归档|自动归档|--event|via_workbench_update/);
  modal.close();
  for(const mode of ['paused','manual']){
    run(`t.mode='${mode}';t.phase=4;db.dag.current='trial';t.trial=['a','b','c']`);
    const paused=run('frame()');
    assert.match(paused,/一键解除中断/);
    assert.doesNotMatch(paused,/恢复前只读|data-action="auto-run"/);
  }
  for(const change of ["t.submission.queueManaged=true","t.automation.mode='jobqueue'","t.submission.baselineQueue=true",
        "db.localInterruption.intentId='wrong'","db.localInterruption.jobId='wrong'",
        "db.localInterruption.receiptHash=''","db.owner='other'","t.intent={}","t.submission=null"]){
    run(change);
    assert.doesNotMatch(run('renderPage()'),/一键解除中断/);
    await release();
    await context.request();
  }
  context.offline=true;
  await context.watch();
  await release();
  context.offline=false;
  await context.watch();
  context.click('release-interrupted',{isConnected:false});
  assert.equal(requests.length,0);
  item.receiptHash='latest';
  await context.watch();
  const fetch=context.fetch;
  context.fetch=async(path,options)=>{
    if(path!=='api/action')return fetch(path,options);
    requests.push(JSON.parse(options.body));
    if(requests.length===1)return {ok:false,json:async()=>({error:'原单已变化'})};
    state.revision++;
    delete state.localInterruption;
    current.submission=null;
    state.baselinePlan={available:true,kind:'start',prompt:'新授权'};
    return fetch('api/state')
  };
  const first=release();
  assert.equal(button.disabled,true);
  await release();
  await first;
  assert.equal(requests.length,1);
  assert.equal(element('#toast').textContent,'原单已变化');
  assert.deepEqual(requests[0],{action:'releaseInterrupted',id:'case-A',revision:50,
      intentId:'abc',jobId:'local-abc',receiptHash:'latest'});
  assert.equal(button.disabled,false);
  await release();
  assert.equal(requests.length,2);
  assert.ok(!modal.open);
  assert.doesNotMatch(html(),/一键解除中断/);
  assert.match(html(),/交给 Agent 自动优化/);
  await release();
  assert.equal(requests.length,2);
  console.log('ok')
});
""")


CLIENT_BASE = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const elements=new Map();
function element(selector){
  if(selector==='#case-center'&&!element('#root').innerHTML.includes('id="case-center"'))return null;
  if(!elements.has(selector))elements.set(selector,{
    value:'',innerHTML:'',dataset:{},classList:{toggle(){},add(){}},addEventListener(){},
    close(){this.open=false},showModal(){this.open=true}
  });
  return elements.get(selector)
}
const task={name:'<same>',refdes:'U21',phase:0,stage:'初始建模',mode:'active',readyToBuild:true};
const a={...task,id:'case-A',revision:3,p:'TX0_P'},b={...task,id:'case-B',revision:8,p:'TX1_P'};
const state={revision:50,cases:[a,b,{...task,id:'case-C',revision:9,owner:'<worker>'}]};
const requests=[];
const context={
  document:{querySelector:element,querySelectorAll:()=>[],body:element('body'),addEventListener(){}},
  location:{search:''},window:{scrollTo(){}},URLSearchParams,boards:{home:()=>'',details:()=>''},
  setInterval(){},setTimeout(){},clearTimeout(){},
  async fetch(path,options){
    if(path==='api/action'){
      const body=JSON.parse(options.body);
      requests.push(body);
      return {ok:true,json:async()=>({caseId:body.caseId,revision:body.revision+1})}
    }
    assert.ok(['api/state','api/version'].includes(path));
    if(context.offline)throw Error('offline');
    return {ok:true,json:async()=>JSON.parse(JSON.stringify(state))}
  }
};
context.window.parent=context.window;
"""

AUTO_CHECK = r"""
const messages=[];
context.location.port='8770';
context.location.origin='http://127.0.0.1:8770';
context.boards.handoff=()=>'';context.boards.origin=()=>'';context.boards.taskLabel=t=>t.name;
context.window.viaDag=()=>'';
if(embedded){
  context.location.search='?agent=dsh&draft=1';
  context.window.parent={postMessage:(msg,origin)=>messages.push({msg,origin})};
  context.window.addEventListener=()=>{};
}
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(()=>{
  const run=script=>vm.runInNewContext(script,context);
  const page=()=>run('renderPage()'),modal=element('#modal'),click=context.click;
  const open=op=>{modal.close();click(op);assert.ok(modal.open);return modal.innerHTML};
  run(`
    t={id:'case-A',phase:3,mode:'active',name:'case-A',signed:'rev1',frozen:'config-A',
       frozenValues:{'最大试调轮数':5},rounds:[],steps:[],trial:[],checks:[],history:[],used:0};
    c={};
    db={task:t,tasks:[t],revision:50,dag:{current:'baseline',currentStep:'baseline.record',
        nodes:[{id:'baseline',phase:3},{id:'trial',phase:4,steps:[]}]},
        baselinePlan:{available:true,kind:'start',prompt:'本机授权正文',queuePrompt:'服务器授权正文',queueLabel:'<server>'}};
  `);
  run("t.phase=2");
  assert.doesNotMatch(run('afterFreezeOptions()'),/JobQueue/);
  run("db.autoQueueLabel='<queue>'");
  assert.match(run('afterFreezeOptions()'),/本机自动优化.*JobQueue 自动优化.*&lt;queue&gt;.*只保存配置/);
  run("t.phase=3");
  assert.equal(run('afterFreezeOptions()'),'');
  assert.match(page(),embedded?/交给 DSH 自动优化/:/交给 Agent 自动优化/);
  assert.match(page(),/第 0 轮.*不占试调预算.*自动归档/);
  assert.match(page(),/通过 JobQueue 自动优化[^]*&lt;server&gt;/);
  assert.match(page(),/手动处理[^]*登记已有基线[^]*准备新基线/);
  const readOnly=open('handoff');
  assert.match(readOnly,/只核对并报告/);
  assert.doesNotMatch(readOnly,/授权正文|via_workbench_update|--event/);
  const local=open('auto-run');
  assert.match(local,/rev1[^]*config-A[^]*发送后才授权[^]*hfss-via-optimization[^]*本机授权正文/);
  assert.doesNotMatch(local,/服务器授权正文|via_workbench_cases/);
  assert.equal(messages.length,0);
  const remote=open('auto-queue');
  assert.match(remote,/JobQueue 服务器 &lt;server&gt;[^]*服务器授权正文/);
  assert.doesNotMatch(remote,/本机授权正文/);
  if(embedded){
    assert.match(local,/via_workbench_status\(\{\}\).*via_workbench_update/);
    assert.match(remote,/追加到草稿/);
    element('#handoff').value=remote.match(/<textarea[^>]*>([^]*)<\/textarea>/)[1];
    const draftButton={disabled:false};
    click('draft',draftButton);
    click('draft',draftButton);
    assert.equal(messages.length,1);
    assert.equal(messages[0].origin,context.location.origin);
    assert.equal(messages[0].msg.type,'hfss-via-draft');
    assert.match(messages[0].msg.text,/服务器授权正文/);
  }else{
    assert.match(local,/python sync.py --port 8770.*--event/);
    assert.match(remote,/复制给 Agent/);
    assert.doesNotMatch(remote,/追加到草稿|via_workbench_update/);
  }
  run("db.baselinePlan.prompt='X'.repeat(8193)");
  const large=open('auto-run');
  assert.doesNotMatch(large,/data-action="draft"/);
  assert.ok(large.includes('X'.repeat(8193)));
  modal.close();
  run("db.baselinePlan.prompt='本机授权正文'");
  for(const block of ["db.owner='worker'", "db.optimizations=[{id:t.id,state:'paused'}]",
                      "db.optimizations=[{id:t.id,state:'completed',settled:false}]",
                      "t.mode='paused'", "t.mode='manual'", "db.baselinePlan.available=false",
                      "t.intent={intentId:'one'}", "t.submission={jobId:'existing'}", "t.stale=true"]){
    run(block);
    assert.doesNotMatch(page(),/data-action="(auto-run|auto-queue|prepare)"/,block);
    click('auto-run');click('auto-queue');assert.ok(!modal.open);
    run("db.owner='';db.optimizations=[];t.mode='active';db.baselinePlan.available=true;t.intent=t.submission=null;t.stale=false");
  }
  run("t.intent={intentId:'one',queueManaged:true};Object.assign(db.baselinePlan,{kind:'reconcile',prompt:'仅核对原单'})");
  assert.match(page(),/禁止重复提交或求解/);
  assert.doesNotMatch(page(),/data-action="(auto-queue|prepare|submit)"/);
  assert.match(open('auto-run'),/仅核对原单/);
  run("t.intent=null;t.submission={jobId:'existing'};Object.assign(db.baselinePlan,{kind:'collect',prompt:'补取原单证据'})");
  assert.match(open('auto-run'),/补取原单证据/);
  assert.match(page(),/登记基线结果/);
  run("db.baselinePlan.automatic=true");
  assert.doesNotMatch(page(),/data-action="(record|abort|prepare|submit)"/);
  assert.match(open('auto-run'),/补取原单证据/);
  run("db.baselinePlan.automatic=false");
  run("t.phase=4;t.submission=null;db.dag.current='trial';db.baselinePlan.kind='start'");
  assert.match(page(),/沿用已登记的基线[^]*自动优化/);
  run("t.trial=['direction','preview','readback'];db.baselinePlan.available=false");
  assert.match(page(),/手动处理[^]*登记派发计划/);
  assert.doesNotMatch(page(),/data-action="(auto-run|auto-queue)"/);
  run("t.trial=[];db.baselinePlan.available=true");
  run("Object.assign(db.baselinePlan,{automatic:true,kind:'continue',prompt:'恢复原计划'})");
  assert.match(page(),/继续优化/);
  assert.doesNotMatch(page(),/data-action="(auto-queue|finish|step)"/);
  assert.doesNotMatch(open('menu'),/data-action="(direction|return|finish|deleteTask)"/);
  run("c={ready:true,values:{},errors:{}}");
  assert.doesNotMatch(open('config'),/data-action="(upload|freeze)"/);
  assert.match(open('handoff'),/仅查看进度/);
  assert.match(open('auto-run'),/恢复原计划/);
  run("Object.assign(db.baselinePlan,{kind:'running',available:false,reason:'第 2 轮 <处理中>'})");
  const running=run('frame()');
  assert.match(running,/暂停[^]*接手[^]*第 2 轮 &lt;处理中&gt;/);
  assert.doesNotMatch(running,/data-action="(auto-run|auto-queue|prepare|step|record|finish|back)"/);
  assert.equal(requests.length,0);
  console.log('ok')
});
"""

CLIENT_CHECK = r"""
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  const click=context.click,modal=element('#modal'),list=element('#case-list'),query=element('#case-query');
  const dispatch=element('[data-action="cases-dispatch"]');
  const team=element('[data-action="cases-team"]');
  const item=id=>({closest:()=>({dataset:{case:id},classList:{toggle(){}}}),checked:true});
  const check=id=>list.onchange({target:item(id)});
  click('cases-toggle');
  assert.equal(dispatch.disabled,true);
  assert.equal(team.disabled,true);
  assert.match(list.innerHTML,/&lt;same&gt;/);
  assert.match(list.innerHTML,/&lt;worker&gt;/);
  check('case-C');
  assert.equal(dispatch.disabled,true);
  check('case-A');
  query.value='tx1_p';query.oninput();
  assert.doesNotMatch(list.innerHTML,/case-A/);
  check('case-B');
  assert.equal(team.disabled,false);
  const panel=element('#case-queue'),info=element('#queue-info'),overview=element('#queue-overview');
  assert.equal(panel.hidden,true); // v1.4 service
  state.queue={configured:false,limits:{build:2,solve:2,cores:8,memoryGB:24,licenses:2},
    used:{build:1,solve:0,cores:4,memoryGB:8,licenses:0},entries:[],jobs:[]};
  await context.watch();
  assert.equal(panel.hidden,false);
  assert.match(overview.innerHTML,/JobQueue 未配置/);
  assert.match(element('#queue-budget').innerHTML,/建模.*1 \/ 2.*求解.*0 \/ 2.*CPU.*4 \/ 8.*内存.*8 \/ 24.*许可.*0 \/ 2/);
  panel.open=true;
  state.queue.configured=true;
  state.queue.entries=[
    {id:'case-A',kind:'build',state:'active'},
    {id:'case-B',kind:'build',state:'waiting',reason:'CPU <4'},
    {id:'<unknown>',kind:'solve',state:'waiting',reason:'<img onerror="x">'}
  ];
  const job={id:'case-A',mode:'mock',version:'<rev>',intentId:'<intent>',state:'RECONCILING',
    jobId:12,detail:'<script>',fetched:false};
  state.queue.jobs=[job,{...job,id:'case-B',mode:'real',state:'DISPATCHING',jobId:null}];
  await context.watch(); // queue-only changes don't bump the case revision
  assert.equal(panel.open,true);
  assert.equal(query.value,'tx1_p');
  assert.match(element('#case-count').textContent,/已选 2 项/);
  assert.match(overview.innerHTML,/本机排队 2/);
  assert.match(info.innerHTML,/占用中.*case-A[^]*排队第 1 位.*case-B[^]*CPU &lt;4[^]*排队第 2 位.*&lt;unknown&gt;/);
  assert.match(info.innerHTML,/模拟 · mock.*仍占用名额.*#12.*case-A[^]*&lt;rev&gt;.*&lt;intent&gt;[^]*真实 · real.*派发中.*暂无作业号.*case-B/);
  assert.doesNotMatch(info.innerHTML,/<button|data-action|<img|<script>|<unknown>|<rev>|<intent>|<same>/);
  for(const [state,label] of [['WAITING','等待资源'],['UNKNOWN','失联待核对'],['QUEUED','已接收'],
      ['DISPATCHED','已分配'],['RUNNING','执行中'],['STAGE_OUT','结果回传中'],['WITHDRAWN','已撤回'],
      ['CANCELLED','已取消'],['<future>','&lt;future&gt;']]){
    job.state=state;
    await context.watch();
    assert.ok(info.innerHTML.includes(label));
  }
  job.state='SUCCEEDED';
  await context.watch();
  assert.match(info.innerHTML,/待取回/);
  job.fetched=true;
  job.closed=true;
  state.queue.jobs.push({...job,state:'FAILED',fetched:false});
  state.queue.error='<error>';
  await context.watch();
  assert.match(info.innerHTML,/&lt;error&gt;[^]*含最近结束的 2 项[^]*已取回/);
  assert.match(overview.innerHTML,/在途 1 项/);
  assert.doesNotMatch(overview.innerHTML,/待关注/);
  context.offline=true;
  await context.watch();
  assert.match(overview.innerHTML,/已断开/);
  context.offline=false;
  delete state.queue;
  await context.watch();
  assert.equal(panel.hidden,true);
  click('cases-team');
  const draft=modal.innerHTML.match(/<textarea id="handoff"[^>]*>([^]*?)<\/textarea>/)[1].replaceAll('&quot;','"');
  assert.doesNotMatch(draft,/case-C|same|TX0_P|TX1_P|U21|via_workbench_cases|via_workbench_build/);
  const targets=JSON.stringify([{id:'case-A',revision:3},{id:'case-B',revision:8}]);
  assert.deepEqual(draft.match(/via_workbench_team\(.*?\)/g),[
    `via_workbench_team({action:"dispatch",cases:${targets}})`,
    `via_workbench_team({action:"status",cases:${targets}})`
  ]);
  assert.match(draft,/Validate[^]*禁止求解、签收[^]*禁止重派/);
  assert.match(modal.innerHTML,/复制给 DSH/);
  assert.doesNotMatch(modal.innerHTML,/追加到草稿/);
  assert.deepEqual(requests,[]);
  modal.close();
  a.running=true;
  await context.watch(); // same global and case revisions
  assert.equal(query.value,'tx1_p');
  assert.match(list.innerHTML,/checked/);
  click('cases-dispatch');
  assert.match(modal.innerHTML,/case-B/);
  assert.match(modal.innerHTML,/revision.{1,12}8/);
  assert.doesNotMatch(modal.innerHTML,/case-A|case-C/);
  assert.match(modal.innerHTML,/via_workbench_cases.*claim[^]*via_workbench_status[^]*via_workbench_build[^]*release/);
  modal.close();
  b.revision++;state.revision++;
  await context.watch();
  assert.equal(dispatch.disabled,true);
  assert.equal(team.disabled,true);
  query.value='';query.oninput();
  state.cases.push(...['D','E','F'].map(id=>({...task,id:'case-'+id,revision:5})));
  await context.watch();
  for(const id of ['B','D','E'])check('case-'+id);
  assert.equal(team.disabled,false);
  check('case-F');
  assert.equal(team.disabled,true);
  assert.equal(dispatch.disabled,false);
  click('cases-team');
  assert.equal(modal.open,false);
  click('cases-dispatch');
  assert.match(modal.innerHTML,/case-B[^]*case-D[^]*case-E[^]*case-F/);
  modal.close();
  click('cases-clear');
  click('cases-filter',{dataset:{filter:'busy'}});
  assert.match(list.innerHTML,/建模中/);
  assert.doesNotMatch(list.innerHTML,/case-B/);
  click('cases-manual',item('case-A'));
  assert.match(modal.innerHTML,/textarea name="detail"[^>]*required/);
  const form=element('#form');
  form.dataset.op='manual';form.elements={detail:{required:true}};
  context.form=form;
  await vm.runInNewContext('caseDesk.submit(form,"核对作业")',context);
  assert.deepEqual(requests,[{action:'manual',id:'case-A',caseId:'case-A',revision:3,detail:'核对作业'}]);
  await click('cases-open',item('case-A'));
  assert.deepEqual(requests[1],{action:'select',id:'case-A',revision:51});
  const managed={queueManaged:true,queueMode:'real',version:'R1',intentId:'i1'};
  function actions(fields,trial=null){
    context.current={...task,phase:trial?4:3,trial:trial||[],rounds:[],checks:[],frozen:'abcdef',...fields};
    return vm.runInNewContext(`t=current;db.dag={current:t.phase===3?'baseline':'trial',nodes:[{id:'trial',steps:[]}]};renderPage()`,context)
  }
  assert.match(actions({intent:{}}),/data-action="submit"[^]*data-action="abort"/);
  assert.doesNotMatch(actions({intent:managed}),/data-action="(submit|abort|record|step|prepare)"/);
  assert.doesNotMatch(actions({submission:managed}),/data-action="(abort|record|step)"/);
  for(const queueTerminal of ['FAILED','CANCELLED','SUCCEEDED']){
    const html=actions({submission:{...managed,queueMode:'mock',queueTerminal}});
    assert.match(html,/JobQueue 托管 · 模拟[^]*data-action="abort"/);
    assert.doesNotMatch(html,/data-action="(record|step)"/);
  }
  const success={submission:{...managed,queueTerminal:'SUCCEEDED'}};
  assert.match(actions(success),/JobQueue 托管 · 真实[^]*data-action="record"/);
  assert.match(actions(success,[1,2,3]),/data-action="step"/);
  assert.match(actions(success,[1,2,3,4]),/data-action="record"/);
  console.log('ok')
});
"""

OPT_CHECK = r"""
const messages=[],opened=[];
context.document.querySelectorAll=selector=>selector==='#opt-list details[open]'?opened:[];
if(embedded){
  context.location={origin:'https://dsh.local',search:'?agent=dsh&draft=1'};
  context.window.addEventListener=()=>{};
  context.window.parent={postMessage:(data,origin)=>messages.push([data,origin])};
}
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  const click=context.click,modal=element('#modal'),list=element('#opt-list');
  const panel=element('#case-optimizations'),overview=element('#opt-overview'),count=element('#opt-count');
  const parallel=element('[data-action="opt-parallel"]'),serial=element('[data-action="opt-serial"]');
  const choose=(id,checked=true)=>{
    const target={checked,closest:()=>({dataset:{plan:id}})};
    list.onchange({target});
    return target.checked
  };
  click('cases-toggle');
  assert.equal(panel.hidden,true);
  state.optimizations=[];
  await context.watch();
  assert.equal(panel.hidden,false);
  assert.match(list.innerHTML,/optimizer.py authorize/);
  panel.open=true;
  const plan={mode:'mock',state:'ready',stage:'<stage>',detail:'<img>',used:0,limit:3,best:'',rounds:[]};
  const plans=state.optimizations=['A','B','C','D','E','F','G','H','I','J'].map((name,i)=>
    ({...plan,id:'case-'+name,revision:1+i,runId:'plan-'+name}));
  plans[1].mode='real';
  ['requested','running','completed','blocked','failed','paused'].forEach((s,i)=>plans[i+4].state=s);
  Object.assign(plans[6],{settled:true,execution:'parallel',ownerId:'<owner>',rootId:'<root>',used:1,best:'R2',
    rounds:[{version:'R2',jobId:11,main:-21,high:0,decision:'<keep>',curveHash:'<curve>',projectHash:'<project>'}]});
  await context.watch();
  assert.match(overview.innerHTML,/真实 · real.*待分派 1.*模拟 · mock.*待分派 3.*已请求 1.*执行中 1.*已完成 1.*待关注 3/);
  assert.match(list.innerHTML,/已完成[^]*保留版 R2[^]*子 Agent 并发[^]*&lt;root&gt;[^]*&lt;owner&gt;[^]*模拟记录[^]*#11.*-21 dB.*0 dB.*&lt;keep&gt;[^]*&lt;curve&gt;[^]*&lt;project&gt;/);
  assert.doesNotMatch(list.innerHTML,/<img|<stage>|<same>|<curve>|<keep>/);
  assert.equal((list.innerHTML.match(/disabled/g)||[]).length,6);
  for(const x of plans.slice(4))choose(x.id);
  assert.equal(parallel.disabled,true);
  assert.equal(serial.disabled,true);
  choose('case-B');choose('case-A');choose('case-C');
  assert.equal(choose('case-D'),false);
  assert.match(count.textContent,/3 \/ 3/);
  choose('case-C',false);
  assert.equal(parallel.disabled,false);
  assert.equal(element('[data-action="cases-team"]').disabled,true);
  const run=plans[5];
  opened.push({dataset:{run:JSON.stringify([run.id,run.revision,run.runId,run.mode])}});
  run.detail='新进度';
  await context.watch();
  assert.equal(panel.open,true);
  assert.match(list.innerHTML,/plan-F[^>]+ open>[^]*新进度/);
  assert.equal((list.innerHTML.match(/ checked/g)||[]).length,2);
  a.revision++;state.revision++;
  await context.watch();
  click('cases-clear');
  const targets=JSON.stringify([{id:'case-B',revision:2},{id:'case-A',revision:1}]);
  for(const mode of ['parallel','serial']){
    click('opt-'+mode);
    assert.match(modal.innerHTML,/1\. 真实 · real[^]*2\. 模拟 · mock[^]*复制给 DSH/);
    assert.equal(modal.innerHTML.includes('追加到草稿'),embedded);
    const draft=modal.innerHTML.match(/<textarea id="handoff"[^>]*>([^]*?)<\/textarea>/)[1].replaceAll('&quot;','"');
    assert.deepEqual(draft.match(/via_workbench_\w+\(.*?\)/g),[
      `via_workbench_optimize({action:"dispatch",mode:"${mode}",cases:${targets}})`
    ]);
    assert.match(draft,/仅调用一次[^]*禁止使用其他工具[^]*不得另行创建子会话、改派或重试[^]*逐案/);
    assert.doesNotMatch(draft,/case-C|same|stage|TX0_P/);
    if(embedded){
      element('#handoff').value=draft;
      click('draft');
      const [msg,origin]=messages.at(-1);
      assert.equal(msg.type,'hfss-via-draft');
      assert.equal(msg.text,draft);
      assert.equal(origin,context.location.origin);
    }
    modal.close();
  }
  plans[0].revision++;
  await context.watch();
  assert.match(count.textContent,/1 \/ 3/);
  context.offline=true;
  await context.watch();
  assert.equal(serial.disabled,true);
  click('opt-serial');
  assert.equal(modal.open,false);
  context.offline=false;
  await context.watch();
  assert.equal(serial.disabled,false);
  plans[1].state='requested';
  await context.watch();
  assert.equal(serial.disabled,true);
  choose('case-A');
  plans[0].mode='real';
  await context.watch();
  assert.equal(parallel.disabled,true);
  choose('case-A');
  click('opt-clear');
  assert.equal(serial.disabled,true);
  plans[6].settled=false;
  plans[0].ownerId='worker';
  await context.watch();
  assert.doesNotMatch(overview.innerHTML,/已完成/);
  assert.match(list.innerHTML,/待核对[^]*未结算/);
  choose('case-A');
  assert.equal(parallel.disabled,true);
  assert.deepEqual(requests,[]);
  console.log('ok')
});
"""
