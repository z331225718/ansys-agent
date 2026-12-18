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
    def test_width_before_cut(self):
        result = subprocess.run(["node", "-"], cwd=ROOT, input=CLIENT_BASE + WIDTH_CHECK,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


WIDTH_CHECK = r"""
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
setImmediate(async()=>{
  vm.runInNewContext('t=record; db={board,revision:50};',context);
  let warning;
  context.notify=message=>{warning=message};
  context.request=(action,body)=>requests.push({action,...body});
  context.apiAction=async()=>({revision:50,nets:[],total:0,bounds:board.bounds,pPins:[pins[0]],nPins:[pins[1]]});
  const input=element('.source-width input'),unit=element('.source-width select');
  function manualWidthOnly(html){
    assert.match(html,/<button type="button" class="source-width-calc" disabled>根据阻抗计算 · 暂未接入<\/button>/);
    assert.match(html,/请手动填写目标阻抗对应的单根线宽/);
    assert.equal(requests.length,0);
  }
  unit.value='mm';
  ui.click('boards-edit-target');
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(element('#pins').innerHTML,/name="traceWidthMm" value="0\.0889"/);
  assert.match(element('#pins').innerHTML,/name="traceWidthUnit"[^]*mil/);
  manualWidthOnly(element('#pins').innerHTML);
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
  manualWidthOnly(modal.innerHTML);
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
