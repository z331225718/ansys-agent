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

    def test_patch_fields_do_not_reuse_window_radius_or_bridge(self):
        self.check_client(r"""
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(()=>{
  const run=src=>vm.runInNewContext(src,context);
  run("t={route:'L7',frozenValues:{'调整 Anti-pad':'是','开窗形状':'跑道形'}}");
  assert.match(run('adjustmentFields()'),/走线参考地补铜/);
  run("t.frozenValues['调整参考地补铜']='否'");
  assert.doesNotMatch(run('adjustmentFields()'),/value="groundPatch"/);
  const fields={kind:'groundPatch',routeLayer:'L7',groundNet:'VSS',signalLayers:'L6， L7, L8',
    startPs:'40',endPs:'60',routePeakOhm:'98',referenceEvidence:'高阻投影',netChanged:true,validated:true};
  for(const i of [0,1]){
    for(const [key,value] of Object.entries({layer:'L'+(6+i*2),x1:'-.25',y1:'0',x2:'.2',y2:'0',
        widthMil:'11',gapMil:'4',maxLengthMil:'20',maxWidthMil:'12',addedAreaMil2:'60',
        readback:'已核实',groundConnected:'on'}))fields[i+key]=value;
  }
  assert.equal(context.patchFields(fields).perLayer.length,1);
  const event=JSON.parse(JSON.stringify(context.patchFields({...fields,bothSides:'on'})));
  assert.deepEqual(event.signalLayers,['L6','L7','L8']);
  assert.deepEqual(event.perLayer.map(p=>p.layer),['L6','L8']);
  assert.deepEqual(event.perLayer[1].startMm,[-.25,0]);
  assert.equal(event.perLayer[0].groundConnected,true);
  assert.equal(event.cause,'routeReferenceLoss');
  assert.ok(!('bridge' in event)&&!('beforeMil' in event));
  console.log('ok');
});
""")

    def test_selection_follows_navigation_and_not_a_late_poll(self):
        self.check_client(r"""
const history=context.window.history={state:{keep:1},replaceState(value){this.state=value}};
context.boards.taskLabel=x=>x.name;
const calls=[],revisions=[],events={},original=context.fetch;
context.document.addEventListener=(event,fn)=>{events[event]=fn};
const taskView=x=>({...state,tasks:[a,b],task:{...x,storageError:'offline'}});
let snapshot=taskView(a),pause=false,resume;
context.fetch=async(path,options)=>{
  if(path==='api/version')return original(path,options);
  const action=options.body?JSON.parse(options.body).action:'read';
  calls.push([action,options.headers['X-Via-Selection']]);
  revisions.push(options.headers['X-Via-Revision']);
  const current=snapshot;
  if(pause){pause=false;await new Promise(resolve=>{resume=resolve})}
  return {ok:true,json:async()=>current}
};
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  assert.equal(history.state.viaSelection,'task/case-A');
  pause=true;
  const previous=context.watch();
  snapshot=taskView(b);
  await context.request('select',{id:b.id});
  resume();await previous;
  assert.equal(history.state.viaSelection,'task/case-B');
  assert.equal(vm.runInNewContext('t.id',context),b.id);
  await context.watch();
  snapshot={...state,task:null,board:null};
  await context.request('boardHome');
  snapshot={...snapshot,board:{id:'brd1'}};
  await context.request('boardOpen',{boardId:'brd1'});
  await context.watch();
  snapshot=taskView(a);
  await context.request('new');
  assert.equal(history.state.keep,1);
  assert.deepEqual(calls,[
    ['read',undefined],['read','task/case-A'],['select','task/case-A'],['read','task/case-B'],
    ['boardHome','task/case-B'],['boardOpen','home'],['read','board/brd1'],['new','board/brd1']
  ]);
  assert.deepEqual(revisions,[undefined,undefined,'3',undefined,'8',undefined,undefined,undefined]);
  pause=true;
  const stale=context.watch();
  context.document.hidden=true;events.visibilitychange();
  context.document.hidden=false;events.visibilitychange();
  snapshot={...snapshot,revision:51};
  resume();await stale;await new Promise(setImmediate);
  assert.deepEqual(calls.slice(8),[['read','task/case-A'],['read','task/case-A']]);
  assert.equal(vm.runInNewContext('db.revision',context),51);
  await context.apiAction('note',{detail:'current'});
  await context.apiAction('note',{detail:'stale'},50);
  vm.runInNewContext('t=db.tasks[1]',context);
  await context.apiAction('note',{detail:'different view'});
  assert.deepEqual(revisions.slice(-3),['3',undefined,undefined]);
  snapshot={...state,revision:51,task:null,board:null};
  await context.watch();
  assert.equal(history.state.viaSelection,'home');
  console.log('ok')
});
""")

    def test_reopened_dsh_frame_reads_saved_location_without_session_identifier(self):
        self.check_client(r"""
const posted=[],fetch=context.fetch;
context.location.search='?agent=dsh';
context.window.frameElement={dataset:{viaSelection:'board/board-A'}};
context.window.parent={postMessage:data=>posted.push(data)};
context.window.history={state:{viaSelection:'task/unrelated'}};
state.board={id:'board-A'};
context.fetch=async(path,options)=>{
  if(path==='api/state')assert.equal(options.headers['X-Via-Selection'],'board/board-A');
  return fetch(path,options)
};
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(()=>{
  assert.equal(posted[0].type,'hfss-via-location');
  assert.equal(posted[0].selection,'board/board-A');
  assert.equal(context.window.history.state.viaSelection,'task/unrelated');
  console.log('ok')
});
""")

    def test_host_status_cannot_replace_the_frames_heading(self):
        self.check_client(r"""
const storage=new Map(),origin='https://dsh.local',frame={current:{contentWindow:{}}};
let target,component,listener,health,first,cursor,values;
const react={
  createElement:(type,props,...children)=>({type,props,children}),
  useRef:()=>frame,useReducer:()=>[0,()=>{}],
  useState:initial=>{const n=cursor++;return [values[n]??initial,x=>values[n]=typeof x==='function'?x(values[n]):x]},
  useEffect:fn=>{if(first)fn()}
};
const host={
  window:{
    __ModuleLoader__:{load:mod=>{target=mod}},
    sessionStorage:{getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value)},
    addEventListener:(name,fn)=>{listener=fn}
  },
  location:{origin},AbortController,setTimeout:fn=>{health=fn},
  fetch:async path=>{assert.doesNotMatch(path,/secret/);return {ok:true,json:async()=>({
    running:true,summary:{dag:{headline:'其他会话的任务'}}
  })}}
};
vm.runInNewContext(fs.readFileSync('dsh/client.js','utf8'),host);
target.factory(()=>react).apply({inject(){},slots:{
  inject:(name,fn)=>{if(name==='main')fn()},register:(_,fn)=>{component=fn}
}});
function render(sessionKey){cursor=0;return component({sessionKey})}
async function mount(key){
  values=[];first=true;render(key);first=false;
  await new Promise(setImmediate);
  const el=render(key).children.at(-1);
  assert.equal(el.type,'iframe');
  assert.doesNotMatch(el.props.src,/secret/);
  return el.props['data-via-selection']
}
setImmediate(async()=>{
  assert.equal(await mount('secret-A'),'');
  listener({source:frame.current.contentWindow,origin,data:{
    type:'hfss-via-location',selection:'task/case-A',headline:'本案 A',detail:'建模'
  }});
  await health();
  const label=key=>render(key).children[0].children[0].children[0];
  assert.equal(label('secret-A'),'本案 A');
  assert.equal(label('secret-B'),'本机工作台');
  assert.equal(await mount('secret-B'),'');
  assert.equal(await mount('secret-A'),'task/case-A');
  console.log('ok')
});
""")

    def test_first_read_timeout_can_open_desk_and_refresh_without_writes(self):
        self.check_client(r"""
const html=()=>element('#root').innerHTML;
const index=fs.readFileSync('web/index.html','utf8');
assert.match(index,/正在读取本机工作记录[^]*<a [^>]*href="">重新加载页面<\/a>/);
element('#root').innerHTML=index;
const fetch=context.fetch;
let expire,reads=0;
context.setTimeout=(fn,ms)=>{if(ms===15000)expire=fn};
context.fetch=async(path,options)=>{
  if(path!=='api/state')return fetch(path,options);
  reads++;
  const {signal}=options;
  // The response headers arrive, but the service stalls before sending JSON.
  return {ok:true,json:()=>new Promise((_,reject)=>{
    signal.addEventListener('abort',()=>reject(new Error('aborted')))
  })}
};
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  await context.watch();
  assert.equal(reads,1);
  expire();
  await new Promise(setImmediate);
  assert.match(html(),/role="alert"[^]*超时[^]*重新读取[^]*进入任务总控/);
  assert.doesNotMatch(html(),/正在读取本机工作记录/);
  context.fetch=fetch;
  await context.click('cases-recover');
  assert.match(html(),/id="case-center"/);
  assert.match(element('#case-list').innerHTML,/case-A[^]*case-B/);
  assert.deepEqual(requests,[]);
  console.log('ok')
});
""")

    def test_first_render_failure_can_bypass_task_or_retry_same_revision(self):
        self.check_client(r"""
const html=()=>element('#root').innerHTML;
context.boards.home=()=>{throw Error('损坏的任务 <A>')};
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  assert.match(html(),/页面显示失败[^]*损坏的任务 &lt;A&gt;[^]*进入任务总控/);
  context.click('cases-recover');
  assert.match(html(),/id="case-center"/);
  assert.match(element('#case-list').innerHTML,/case-B/);
  context.click('cases-toggle');
  assert.match(html(),/页面显示失败/);
  context.boards.home=()=>'<main>恢复成功</main>';
  await context.watch();
  assert.match(html(),/恢复成功/);
  assert.deepEqual(requests,[]);
  console.log('ok')
});
""")

    def test_watch_only_one_read_at_a_time_and_recovers_unchanged_revision(self):
        self.check_client(r"""
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  const fetch=context.fetch;
  let expire,reads=0;
  context.setTimeout=(fn,ms)=>{if(ms===15000)expire=fn};
  context.fetch=(path,options)=>new Promise((_,reject)=>{
    assert.equal(path,'api/state');
    reads++;
    options.signal.addEventListener('abort',()=>reject(new Error('aborted')))
  });
  const first=context.watch();
  await context.watch();
  assert.equal(reads,1);
  expire();
  await first;
  assert.equal(element('.local').textContent,'本机服务已断开');
  context.fetch=fetch;
  context.boards.home=()=>'<main>正常</main>';
  await context.watch();
  assert.match(element('#root').innerHTML,/正常/);
  assert.deepEqual(requests,[]);
  console.log('ok')
});
""")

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
context.window.parent={postMessage(){}};
context.window.addEventListener=()=>{};
context.boards.handoff=()=>'';
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  context.render=()=>true;
  vm.runInNewContext(`
    t={id:'aabbccddee1122',phase:0,mode:'active',modelInputHash:'hash'};
    db={revision:42,cases:[{id:t.id,revision:1}],dag:{current:'model',currentStep:'model.stackup'},
        nativePlan:{available:true}};
    db.task=t;
  `,context);
  const latest=vm.runInNewContext('db',context);
  context.fetch=async()=>({ok:true,json:async()=>latest});
  await context.click('handoff');
  const draft=element('#modal').innerHTML.replaceAll('&quot;','"');
  assert.match(draft,/via_workbench_status\(\{\}\)/);
  assert.doesNotMatch(draft,/via_workbench_status\(\{id|via_workbench_cases/);
  assert.match(draft,/via_workbench_build.*"id":"aabbccddee1122","revision":42,"modelInputHash":"hash"/);
  latest.cases[0].revision=5;
  latest.handoff='old-token';
  const fresh={...latest,revision:43,cases:[{id:latest.task.id,revision:6}],handoff:'draft-token'};
  context.fetch=async()=>({ok:true,json:async()=>fresh});
  await context.click('handoff');
  const bound=element('#modal').innerHTML.replaceAll('&quot;','"');
  assert.match(bound,/via_workbench_status\(\{"handoff":"draft-token"\}\)/);
  assert.match(bound,/revisionScope=task/);
  assert.match(bound,/via_workbench_build.*"id":"aabbccddee1122","revision":6,"modelInputHash":"hash"/);
  console.log('ok')
});
""")

    def test_j13_connector_selects_port_and_hands_off_without_reclassification(self):
        self.check_client(r"""
context.location.search='?agent=dsh&draft=1';
context.window.parent={postMessage(){}};
context.window.addEventListener=()=>{};
context.boards.handoff=()=>'J13 · 连接器';
for(const file of ['web/model-inputs.js','web/app.js'])
  vm.runInNewContext(fs.readFileSync(file,'utf8'),context);
setImmediate(async()=>{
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
  context.render=()=>true;
  const latest=vm.runInNewContext('db.task=t;db',context);
  context.fetch=async()=>({ok:true,json:async()=>latest});
  await context.click('handoff');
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

    def test_geometry_explanation_uses_functional_pad_without_new_input(self):
        self.check_client(r"""
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(()=>{
  const settings={values:{'最小铜间距':4,'Anti-pad 半径步长':1,'调整 NFP':'是','NFP 最大直径':15,'NFP 直径步长':.5}};
  context.settings=settings;
  vm.runInNewContext('t={phase:2};c=settings',context);
  context.click('values');
  const html=element('#modal').innerHTML;
  assert.match(html,/NFP 最小直径[^]*功能 Pad 外径[^]*15 mil[^]*每轮调整量[^]*自主选择/);
  assert.doesNotMatch(html,/半径步长|直径步长|0\.5 mil/);
  assert.match(html,/同一层不同网络[^]*6 \+ 4 = 10 mil/);
  assert.doesNotMatch(html,/minDiameterMil|name="padDiameterMil"|undefined/);
  console.log('ok')
});
""")

    def test_direction_banner_and_job_use_bound_version_not_previous_advice(self):
        self.check_client(r"""
Object.assign(context.boards,{taskLabel:t=>t.name,origin:()=>''});
context.window.viaDag=()=>'';
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(()=>{
  const run=script=>vm.runInNewContext(script,context);
  const render=()=>run('frame()');
  run(`
    const last={number:1,version:'T01',direction:'回退至旧基线',decision:'更新保留版'};
    t={id:'case-A',phase:4,mode:'active',name:'测试',signed:'V0',frozen:'原配置',
       frozenValues:{'最大试调轮数':5,'最小铜间距':4},steps:[],checks:[],history:[],
       trial:[],rounds:[last],best:last,resumeVersion:'T01',used:1,direction:last.direction};
    c={values:{'最小铜间距':99}};
    const ctx={active:false,baseVersion:'T01',direction:''};
    db={task:t,tasks:[t],dag:{current:'trial',trialContext:ctx,nodes:[{id:'trial',phase:4,steps:[]}]}};
  `);
  assert.match(render(),/下一步出发版[^]*T01/);
  assert.doesNotMatch(render(),/回退至旧基线|99 mil/);
  assert.match(render(),/最小铜间距[^]*4 mil/);
  context.click('decisions');
  assert.match(element('#modal').innerHTML,/登记时建议[^]*回退至旧基线/);
  element('#modal').close();
  run("ctx.direction='手工 <方向>'");
  assert.match(render(),/指定方向 · 手工 &lt;方向&gt;/);
  run("t.trial=['选择 L4'];Object.assign(ctx,{active:true,direction:t.trial[0]})");
  assert.match(render(),/本轮试调 · 从 T01 出发 · 选择 L4/);
  run(`
    t.trial.push('核对预览','保存回读');
    t.intent={intentId:'plan',version:'T02',baseVersion:'T01'};
    t.resumeVersion='其他版本';
    Object.assign(ctx,{version:'T02',geometry:'L4 <实测> · Anti-pad 半径 9 → 10 mil'});
  `);
  for(const submitted of [false,true]){
    if(submitted)run("t.submission={...t.intent,jobId:'job-2'};t.intent=null");
    const html=render();
    assert.match(html,/本轮试调 · T01 → T02 · L4 &lt;实测&gt; · Anti-pad 半径 9 → 10 mil/);
    assert.match(html,/本轮出发版[^]*T01[^]*本轮出发版[^]*T01/);
    assert.doesNotMatch(html,/回退至旧基线|其他版本|下一步出发版|<实测>/);
  }
  run("delete t.submission.baseVersion;ctx.baseVersion=null");
  assert.match(render(),/出发版未记录 → T02/);
  assert.doesNotMatch(render(),/本轮试调 · T01|其他版本/);
  assert.equal(requests.length,0);
  console.log('ok')
});
""")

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

    def test_config_warnings_watch_and_adjustment_dual_values(self):
        self.check_client(r"""
const baseCfg={filename:'config.xml',ready:true,hash:'h1',errors:{},warnings:[],values:{
  '起始频率':0,'分界频率':14,'截止频率':28,'主频段比较符':'≤','主频段门限':-12,
  '高频段比较符':'<','高频段门限':-6,'最大试调轮数':5,'最小铜间距':4,
  '调整 Anti-pad':'是','开窗形状':'跑道形','调整 NFP':'否'
}};
const legacyRound={number:0,cycleId:1,version:'base',main:-9,mainFreq:5,high:-7,highFreq:20,
  decision:'保留',reason:'ok',change:'baseline',result:'ok',evidence:'e',direction:'d',
  adjustment:{kind:'antiPad',layer:'L2',beforeMil:10,afterMil:10,limitMil:18,gapMil:6}};
const warnTask={...a,phase:2,mode:'active',cycleId:1,roundStart:0,trial:[],
  frozenValues:baseCfg.values,
  rounds:[
    legacyRound,
    {number:1,cycleId:1,version:'r1',main:-10,mainFreq:5,high:-8,highFreq:20,
     decision:'保留',reason:'ok',change:'test',result:'ok',evidence:'e',direction:'d',
     adjustment:{kind:'antiPad',layer:'L2',beforeMil:10,proposedMil:12.3,afterMil:12.5,
       limitMil:18.2,limitGridMil:18,gapMil:6,quantized:true,
       duplicateOf:{round:0,version:'base'},warnings:['<b>warn</b>']}},
    {number:2,cycleId:1,version:'r2',main:-11,mainFreq:5,high:-8,highFreq:20,
     decision:'保留',reason:'ok',change:'test',result:'ok',evidence:'e',direction:'d',
     adjustment:{kind:'antiPad',perLayer:[
       {layer:'L3',beforeMil:0.25,proposedMil:0.304,afterMil:0.3,limitMil:0.5,gapMil:0.1,unit:'mm'}
     ],warnings:['联合提示']}}
  ]};
let latest={...state,revision:10,tasks:[warnTask],task:warnTask,config:{...baseCfg,warnings:['非阻断提示 <x>'],configHint:'string-hint-not-object'}};
const origFetch=context.fetch;
context.fetch=async(path,opts)=>{
  if(path==='api/version')return origFetch(path,opts);
  return {ok:true,json:async()=>latest};
};
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  const cfgHtml=vm.runInNewContext('configPanel()',context);
  assert.match(cfgHtml,/class="config-warnings" role="note"/);
  assert.match(cfgHtml,/class="adj-warn"/);
  assert.match(cfgHtml,/预检通过/);
  assert.match(cfgHtml,/非阻断提示 &lt;x&gt;/);
  assert.doesNotMatch(cfgHtml,/<x>|string-hint-not-object/);
  const fieldsHtml=vm.runInNewContext('adjustmentFields()',context);
  assert.match(fieldsHtml,/name="proposedMil"/);
  assert.doesNotMatch(fieldsHtml,/name="quantize"/);
  assert.doesNotMatch(fieldsHtml,/可填写非网格目标值由后端对齐/);
  assert.match(fieldsHtml,/重开后尺寸必须填写已按 0\.5 mil/);
  // Verify afterMil input has exactly one step="0.5" attribute and no duplicate step="any"
  const afterInput=fieldsHtml.match(/<input[^>]*name="afterMil"[^>]*>/)?.[0]||'';
  assert.equal((afterInput.match(/\bstep=/g)||[]).length,1,afterInput);
  assert.match(afterInput,/step="0\.5"/);
  const beforeInput=fieldsHtml.match(/<input[^>]*name="beforeMil"[^>]*>/)?.[0]||'';
  assert.equal((beforeInput.match(/\bstep=/g)||[]).length,1,beforeInput);
  assert.match(beforeInput,/step="any"/);
  // decisions(): legacy round renders NO extra 尺寸演变 block; new rounds DO
  const decHtml=vm.runInNewContext('decisions()',context);
  const baseBlock=decHtml.match(/<details[^>]*>\s*<summary>[^<]*第 0 轮 · base<\/summary>[\s\S]*?<\/details>/)?.[0]||'';
  assert.ok(baseBlock,'legacy round block missing');
  assert.doesNotMatch(baseBlock,/尺寸演变|上限网格值|adj-warn/);
  assert.match(decHtml,/L2 · 原值 10 → 提议 12\.3 → 下发 12\.5 mil \(0\.5 mil 步进\)/);
  assert.match(decHtml,/上限网格值[\s\S]*?18 mil/);
  assert.match(decHtml,/&lt;b&gt;warn&lt;\/b&gt;/);
  assert.match(decHtml,/与第 0 轮（base）量化尺寸重复/);
  assert.match(decHtml,/L3 · 原值 0\.25 → 提议 0\.304 → 下发 0\.3 mm \(0\.01 mm 步进\)/);
  assert.match(decHtml,/联合提示/);
  // openPlots(): legacy round has NO .plot-adj block; new round WITH dual values/warnings DOES
  context.viaPlotKey=r=>r.plotKey||'';
  context.viaAntipadKey=r=>r.antipadKey||'';
  context.viaRoundPlots=()=>'<svg class="wave-stub"></svg>';
  context.viaAntipadFigure=()=>'<div class="antipad-stub"></div>';
  context.viaPlotStyle='';
  context.ANTIPAD_MODAL_STYLE='';
  await context.openPlots();
  const sel=element('#curve-round');
  sel.value='0';
  sel.onchange();
  assert.doesNotMatch(element('#antipad-view').innerHTML,/class="plot-adj"|尺寸演变/);
  sel.value='1';
  sel.onchange();
  assert.match(element('#antipad-view').innerHTML,/class="plot-adj"[\s\S]*?提议 12\.3 → 下发 12\.5/);
  sel.value='2';
  sel.onchange();
  assert.match(element('#antipad-view').innerHTML,/class="plot-adj"[\s\S]*?提议 0\.304 → 下发 0\.3 mm/);
  element('#modal').close();
  // watch() refreshes when config.warnings changes even if revision & hash match
  latest={...latest,config:{...baseCfg,warnings:['新出现的警告']}};
  await context.watch();
  assert.match(vm.runInNewContext('configPanel()',context),/新出现的警告/);
  console.log('ok');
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
  document:{querySelector:s=>['#mi-root','#diagram'].includes(s)?null:element(s),querySelectorAll:()=>[],body:element('body'),addEventListener(){}},
  location:{search:''},window:{scrollTo(){}},URLSearchParams,AbortController,
  boards:{home:()=>'',details:()=>'',headline:()=>'',next:()=>'',bind(){}},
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
  if(embedded)assert.equal(messages.shift()?.msg.type,'hfss-via-location');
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
