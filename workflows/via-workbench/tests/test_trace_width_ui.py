"""用隔离 DOM 检查裁剪前的单位换算、改宽提交和两网回读。"""
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(ROOT / "tests"), *sys.path]):
    from test_case_ui import CLIENT_BASE


@unittest.skipUnless(shutil.which("node"), "Node.js required for web client tests")
class TraceWidthUiTests(unittest.TestCase):
    def check_client(self, test):
        result = subprocess.run(["node", "-"], cwd=ROOT, input=CLIENT_BASE + WIDTH_CLIENT + test,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_width_before_cut(self):
        self.check_client(WIDTH_CHECK)

    def test_measure_and_synthesize_with_stale_guard(self):
        self.check_client(IMPEDANCE_CHECK)

    def test_layer_candidates_and_multiple_references(self):
        self.check_client(LAYER_CHECK)


WIDTH_CLIENT = r"""
context.document.querySelector=s=>['#root .source-plot','#mi-root','#diagram'].includes(s)?null:element(s);
context.FormData=class {constructor(form){return form.entries}};
delete context.boards;
const ui=vm.runInNewContext(['boards','model-inputs','app'].map(name=>
  fs.readFileSync('web/'+name+'.js','utf8')).join('\n')+'\nboards',context);
const bbox=[2,2,8,8],inputs=bbox.map(valueAsNumber=>({valueAsNumber}));
const pins=['A1','A2'].map((pin,i)=>({refdes:'U1',pin,x:4,y:4+i,layer:'TOP'}));
const form=element('#form'),modal=element('#modal'),hint=element('.source-width output');
const field=k=>element('field-'+k);
form.elements={namedItem:key=>key.startsWith('edge')?inputs[Number(key.slice(4))]:field(key)};
form.querySelector=element;
form.isConnected=true;
element('#board-query').focus=()=>{};
element('#nets').querySelectorAll=()=>[];
for(const selector of ['#preview-box','#form .source-plot']){
  Object.assign(element(selector),{isConnected:true,querySelector:element,
    querySelectorAll:s=>s==='.source-coords input'?inputs:[]});
}
const board={id:'brd',bounds:[0,0,20,20],status:'ready'};
context.record={...a,boardId:board.id,bbox,anchorPins:pins,rounds:[],steps:[],
  p:'TX_P',n:'TX_N',pPin:'A1',nPin:'A2',refdes:'U1',interface:'BGA',traceWidthMm:'0.0889'};
context.board=board;
"""

WIDTH_CHECK = r"""
setImmediate(async()=>{
  vm.runInNewContext('t=record; db={board,revision:50};',context);
  let warning;
  context.notify=message=>{warning=message};
  context.request=(action,body)=>requests.push({action,...body});
  context.apiAction=async()=>({revision:50,nets:[],total:0,bounds:board.bounds,pPins:[pins[0]],nPins:[pins[1]]});
  const input=element('.source-width input'),unit=element('.source-width select');
  function widthControls(html){
    assert.match(html,/目标差分阻抗[^]*name="targetOhm" value=""/);
    assert.match(html,/name="frequencyGHz" value="10"/);
    assert.match(html,/手动指定单根线宽/);
    assert.equal(requests.length,0);
  }
  unit.value='mm';
  ui.click('boards-edit-target');
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(element('#pins').innerHTML,/name="traceWidthMm" value="0\.0889"/);
  assert.match(element('#pins').innerHTML,/name="traceWidthUnit"[^]*mil/);
  widthControls(element('#pins').innerHTML);
  input.value='3.5';input.oninput();
  unit.value='mil';unit.onchange();
  assert.match(hint.textContent,/0\.0889 mm/);
  function submit(op,value,unit='mm'){
    form.dataset.op=op;
    form.entries=[['traceWidthMm',value],['traceWidthUnit',unit],['p','TX_P'],['n','TX_N']];
    ui.submit(form)
  }
  submit('boards-target','3.5','mil');
  submit('boards-edit-target',' .25 ');
  assert.equal(requests[0].action,'boardTarget');
  assert.equal(requests[1].action,'editTarget');
  assert.deepEqual(requests.map(r=>r.traceWidthMm),['0.0889','.25']);
  assert.ok(requests.every(r=>!('traceWidthUnit' in r)));
  requests.length=0;
  await ui.click('boards-box');
  assert.match(modal.innerHTML,/调整裁剪范围与线宽[^]*name="traceWidthMm" value="0\.0889"/);
  widthControls(modal.innerHTML);
  for(const bad of ['0','-1','NaN','1e-3','1 mil','1.2.3']){
    warning=null;
    submit('boards-box',bad);
    assert.match(warning,/大于零/);
  }
  assert.equal(requests.length,0);
  submit('boards-box','4','mil');
  submit('boards-box','','mil');
  assert.deepEqual(requests.map(r=>r.traceWidthMm),['0.1016','']);
  assert.ok(requests.every(r=>r.action==='boardBox'&&JSON.stringify(r.bbox)===JSON.stringify(bbox)));
  assert.match(ui.cutPage(),/调整范围与线宽[^]*每根 0\.0889 mm/);
  ui.click('boards-cut');
  assert.match(modal.innerHTML,/每根 0\.0889 mm[^]*Path[^]*多边形/);
  submit('boards-cut','1');
  assert.deepEqual(requests.at(-1),{action:'boardCut',boardId:'brd'});
  const row={paths:2,changed:1,originalMm:[0.08,0.0889]};
  context.record.cut={traceWidth:{targetMm:0.0889,nets:{'TX<P>':row,TX_N:row}}};
  assert.match(ui.details(),/TX&lt;P&gt;[^]*0\.08 \/ 0\.0889 → 0\.0889 mm · 已改 1 \/ 2 条[^]*TX_N/);
  assert.match(ui.handoff(),/每根 0\.0889 mm/);
  delete context.record.traceWidthMm;
  ui.click('boards-cut');
  assert.match(modal.innerHTML,/沿用源板线宽/);
  console.log('ok')
});
"""

LAYER_CHECK = r"""
setImmediate(()=>{
  let hint;
  context.document.createElement=()=>({setAttribute(){}});
  context.Event=class {constructor(type,options){this.type=type;this.bubbles=options.bubbles}};
  const names=['L03_SIG','SIG_L3','L3GND','LAYER03','L-03','L30','L13','SIGNAL3','L3_L4','GND&lt;'];
  function bind(value,layers=names,multiple=false){
    const item={value,closest:()=>({after:el=>{hint=el}}),setAttribute(){},focus(){},setSelectionRange(){},
      addEventListener(name,listener){this.render=listener},
      dispatchEvent(event){assert.ok(event.bubbles);assert.equal(event.type,'input');this.render()}};
    hint=null;
    ui.bindLayer(item,layers,multiple);
    return item
  }
  const pick=i=>hint.onclick({target:{closest:()=>({dataset:{layerIndex:String(i)}})}});
  let item=bind('L3');
  assert.match(hint.innerHTML,/请选全名/);
  for(const name of names.slice(0,5))assert.ok(hint.innerHTML.includes('>'+name+'<'),name);
  for(const name of names.slice(5))assert.ok(!hint.innerHTML.includes('>'+name+'<'),name);
  pick(1);assert.equal(item.value,'SIG_L3');assert.match(hint.innerHTML,/已匹配/);
  item=bind('L3',[...names,'L3']);
  assert.match(hint.innerHTML,/已匹配/);assert.doesNotMatch(hint.innerHTML,/L03_SIG/);
  bind('l3_sig');assert.match(hint.innerHTML,/L03_SIG/);assert.doesNotMatch(hint.innerHTML,/SIG_L3/);
  bind('L3_BAD');assert.match(hint.innerHTML,/未找到/);assert.doesNotMatch(hint.innerHTML,/L03_SIG/);
  item=bind('GND，L3 / VSS L4',['L03_SIG','L04_GND'],true);
  assert.match(hint.innerHTML,/GND · 保留网络名/);
  pick(0);assert.equal(item.value,'GND，L03_SIG / VSS L4');
  pick(0);assert.equal(item.value,'GND，L03_SIG / VSS L04_GND');
  item=bind('GND, L03 HIGH SPEED / L4  VSS',['L03 HIGH SPEED','L04 PLANE'],true);
  assert.match(hint.innerHTML,/已匹配 · L03 HIGH SPEED/);
  assert.doesNotMatch(hint.innerHTML,/HIGH · 保留网络名/);
  pick(0);assert.equal(item.value,'GND, L03 HIGH SPEED / L04 PLANE,  VSS');
  assert.match(hint.innerHTML,/已匹配 · L04 PLANE/);
  bind('',['<script>']);assert.match(hint.innerHTML,/&lt;script&gt;/);assert.doesNotMatch(hint.innerHTML,/<script>/);
  bind('L3',[]);assert.equal(hint,null);
  console.log('ok')
});
"""

IMPEDANCE_CHECK = r"""
setImmediate(async()=>{
  vm.runInNewContext('t=record; db={board,revision:50};',context);
  const timers=new Set(),calls=[],tick=()=>new Promise(resolve=>setImmediate(resolve));
  context.setTimeout=fn=>{timers.add(fn);return fn};
  context.clearTimeout=fn=>timers.delete(fn);
  async function advance(){for(const fn of [...timers]){timers.delete(fn);fn()}await tick()}
  let warning;
  context.notify=m=>{warning=m};
  context.request=(action,body)=>requests.push({action,...body});
  context.apiAction=async(action,body,revision)=>{
    assert.equal(revision,50);
    if(action==='boardImpedance')return new Promise((resolve,reject)=>calls.push({
      body:JSON.parse(JSON.stringify(body)),reply:data=>resolve({revision:50,...data}),reject
    }));
    if(action==='boardImpedanceStackup'){
      assert.deepEqual(JSON.parse(JSON.stringify(body)),{boardId:'brd',filename:'test.xml',data:'YQ=='});
      return {revision,stackupKey:'xml-key',stackupName:'test.xml'}
    }
    return {revision,nets:[],total:0,bounds:board.bounds,pPins:[pins[0]],nPins:[pins[1]]}
  };
  const target=field('targetOhm'),frequency=field('frequencyGHz'),route=field('route');
  const output=element('#z-result'),button=element('[type=submit]'),chooser=element('#z-choice');
  const change=(el,value)=>{el.value=value;el.oninput()};
  function submit(op='boards-edit-target'){
    form.dataset.op=op;
    form.entries=[['p','TX_P'],['n','TX_N'],['traceWidthMm','0.25'],['traceWidthUnit','mm'],['route',route.value]];
    ui.submit(form)
  }
  const params={layer:'L3',widthMm:.1,pitchMm:.3,gapMm:.2,lengthMm:2.3,frequencyGHz:10,actualOhm:97.2};
  const answer=(targetOhm,token)=>({...params,targetOhm,finalWidthMm:.12,finalOhm:targetOhm,token});
  ui.click('boards-edit-target');await tick();await advance();
  const original=calls.shift();
  assert.equal(original.body.targetOhm,null);
  assert.equal(original.body.frequencyGHz,10);
  assert.deepEqual(original.body.bbox,bbox);
  const edge={...params,choice:'edge',reachesEdge:true};
  original.reply({match:edge,choices:[{...params,choice:'short'},edge],detail:'路径另有不同间距'});await tick();
  assert.equal(element('#z-options').hidden,false);
  assert.match(chooser.innerHTML,/value="1" selected>L3 · 切边/);
  assert.match(output.innerHTML,/路径另有不同间距/);
  assert.match(output.innerHTML,/97\.2 Ω/);
  assert.equal(route.value,'L3');
  change(route,'l03');change(target,'90');await advance();
  const short=calls.shift();
  assert.equal(short.body.layer,'l03');
  const options=['first','second'].map(choice=>({...params,layer:'L03_SIG',choice}));
  short.reply({match:null,choices:options,resolvedLayer:'L03_SIG'});await tick();
  chooser.value='1';chooser.onchange();await advance();
  const segment=calls.shift();
  assert.equal(segment.body.layer,'L03_SIG');
  segment.reply({match:{...answer(90,'short-token'),layer:'L03_SIG',choice:'second'},resolvedLayer:'L03_SIG'});await tick();
  assert.equal(route.value,'l03');
  assert.equal(button.disabled,false);
  submit();
  assert.equal(requests.pop().impedanceToken,'short-token');
  change(route,'');change(target,'');
  change(target,'oops');assert.equal(button.disabled,true);
  assert.match(output.innerHTML,/大于零的目标阻抗/);
  change(target,'89');change(target,'90');
  assert.equal(button.disabled,true);
  submit();assert.equal(requests.length,0);
  await advance();
  assert.equal(calls.length,1);
  const first=calls.shift();
  assert.equal(first.body.targetOhm,90);
  first.reply({pending:true,detail:'读取中'});await tick();await advance();
  assert.match(output.innerHTML,/读取中/);
  const late=calls.shift();
  change(frequency,'12');await advance();
  const live=calls.shift();
  assert.equal(live.body.frequencyGHz,12);
  live.reply({choices:[{...params,choice:'left'},{...params,choice:'right'}],match:null,detail:'选择线段'});
  await tick();
  assert.equal(element('#z-options').hidden,false);
  assert.equal(button.disabled,true);
  chooser.value='1';chooser.onchange();await advance();
  const chosen=calls.shift();
  assert.equal(chosen.body.choice,'right');
  assert.equal(chosen.body.layer,'L3');
  chosen.reply({match:{...answer(90,'fresh'),frequencyGHz:12,choice:'right',stackupName:'<x>'}});
  await tick();
  late.reply({match:answer(90,'stale')});await tick();
  assert.equal(button.disabled,false);
  assert.match(output.innerHTML,/0\.12 mm[^]*0\.18 mm[^]*&lt;x&gt;/);
  submit('boards-target');submit();
  assert.deepEqual(requests.map(r=>r.action),['boardTarget','editTarget']);
  assert.ok(requests.every(r=>r.impedanceToken==='fresh'&&r.traceWidthMm===''));
  requests.length=0;
  inputs[2].valueAsNumber=7;inputs[2].oninput();
  submit();assert.equal(requests.length,0);
  await advance();
  const moved=calls.shift();
  assert.equal(moved.body.bbox[2],7);
  assert.equal(moved.body.choice,'');
  assert.equal(moved.body.layer,'');
  moved.reject(Error('当前叠层无效'));await tick();
  assert.match(output.innerHTML,/当前叠层无效/);
  assert.equal(button.disabled,true);
  change(target,'0');submit();
  assert.equal(requests.length,0);
  change(target,'');submit();
  assert.equal(requests.pop().impedanceToken,'');
  assert.equal(button.disabled,false);
  context.record.impedance=answer(90,'previous');
  context.record.stackupFile={name:'old.xml'};
  target.value='90';frequency.value='10';
  inputs[2].valueAsNumber=8;
  await ui.click('boards-box');await advance();
  assert.match(modal.innerHTML,/name="targetOhm" value="90"/);
  assert.match(modal.innerHTML,/name="traceWidthMm" value=""/);
  const prior=calls.shift();
  assert.equal(prior.body.taskId,context.record.id);
  prior.reply({match:answer(90,'verified')});await tick();
  assert.equal(button.disabled,false);
  context.FileReader=class {readAsDataURL(){this.result='data:application/xml;base64,YQ==';this.onload()}};
  const xml=element('#z-xml');xml.files=[{name:'test.xml',size:1}];
  await xml.onchange();
  assert.equal(button.disabled,true);
  await advance();
  const uploaded=calls.shift();
  assert.equal(uploaded.body.stackupKey,'xml-key');
  uploaded.reply({match:{...answer(90,'wrong'),finalOhm:91}});await tick();
  submit('boards-box');assert.equal(requests.length,0);
  element('#z-retry').onclick();await advance();
  calls.shift().reply({match:answer(90,'updated')});await tick();
  submit('boards-box');
  const saved=requests.pop();
  assert.equal(saved.impedanceToken,'updated');
  assert.equal(saved.stackupKey,'xml-key');
  assert.equal(saved.traceWidthMm,'');
  assert.equal(saved.action,'boardBox');
  vm.runInNewContext('db.revision++',context);
  submit('boards-box');
  assert.equal(requests.length,0);
  assert.match(warning,/核对/);
  console.log('ok')
});
"""
