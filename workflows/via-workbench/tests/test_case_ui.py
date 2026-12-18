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
