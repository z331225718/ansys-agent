"""地孔图层应随裁剪框缩放，慢回包不能覆盖当前选择。"""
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
class GroundUiTests(unittest.TestCase):
    def test_ground_overlay(self):
        result = subprocess.run(["node", "-"], cwd=ROOT, input=CLIENT_BASE + GROUND_CHECK,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


GROUND_CHECK = r"""
Object.assign(state,{board:{id:'brd',status:'ready'},tasks:[]});
context.document.querySelector=s=>['#mi-root','#diagram','#root .source-plot'].includes(s)?null:element(s);
const src=fs.readFileSync('web/boards.js','utf8').replace('return {home,','return {preview,mapPanel,bindMap,home,');
const ui=vm.runInNewContext(src+'\n'+fs.readFileSync('web/app.js','utf8')+'\nboards',context);
const box=[2,2,6,6], data={bounds:[0,0,50,50],p:'P',n:'N',pins:[{x:3,y:5},{x:5,y:4}],other:[{x:31,y:4}]};
const via={x:3.25,y:4.75,start:'<TOP>',stop:'L5',net:'GND<A>'};
const ready={revision:50,groundState:'ready',groundTotal:3,groundVias:[via,{...via,x:6.5},{...via,y:2}]};
const plot=ui.preview(data,box,false,ready);
for(const bounds of [undefined,[],[0,1,2,NaN]]){
  assert.match(ui.preview({...data,bounds},box,false,ready),/缺少源板范围/);
}
assert.match(ui.mapPanel(data,box),/<input[^>]*class="ground-toggle"[^>]*checked/);
assert.match(plot,/GND&lt;A&gt;/);
assert.match(plot,/&lt;TOP&gt;[^<]*L5/);
assert.match(plot,/\(3\.25, 4\.75\) mm/);
assert.match(plot,/框内 1[^]*框外 0\.5 mm 内 1[^]*孔心压线 1/);
assert.doesNotMatch(plot,/<A>|<TOP>/);
const stacked=ui.preview(data,box,false,{...ready,groundTotal:4,groundVias:[
  ...ready.groundVias,{...via,start:'L5',stop:'L12'}
]});
assert.equal(stacked.match(/class="ground-hole inside"/g).length,1);
assert.match(stacked,/框内 1[^]*框外 0\.5 mm 内 1/);
assert.match(stacked,/&lt;TOP&gt; → L5[^<]*L5 → L12/);
function point(html,kind){
  const re=new RegExp('<circle[^>]+class="ground-hole '+kind+'"[^>]*>');
  const [tag]=html.match(re);
  return ['cx','cy'].map(key=>Number(tag.match(new RegExp(key+'="([^"]+)"'))[1]))
}
const [x,y]=point(plot,'inside'), [right]=point(plot,'outside'), [,bottom]=point(plot,'edge');
assert.ok(x<210 && y<122 && right>210 && right<420 && bottom>122 && bottom<244);
assert.ok(Math.abs((right-x)/3.25-(bottom-y)/2.75)<0.02); // equal mm scale, positive Y up
const all=ui.preview(data,box,true,ready);
assert.ok(point(all,'outside')[0]-point(all,'inside')[0]<right-x);
assert.match(ui.preview(data,box,false,{...ready,groundState:'partial',groundMessage:'旧索引 <缺失>'}),
             /旧索引 &lt;缺失&gt;/);
const empty={...ready,groundTotal:0,groundVias:[]};
assert.match(ui.preview(data,box,false,empty),/框内 0[^]*框外 0\.5 mm 内 0/);
for(const [groundState,warning] of [['loading',/读取地孔/],['partial',/地孔数据不完整/]]){
  const pending=ui.preview(data,box,false,{...empty,groundState});
  assert.match(pending,warning);
  assert.doesNotMatch(pending,/框内 0|ground-legend/);
}
const dense=ui.preview(data,box,false,{...ready,groundTotal:1520});
assert.match(dense,/已显示的地孔[^]*仅显示 3 \/ 1520/);
const pin={x:3.25,y:2.25,refdes:'U21',pin:'B7',layer:'TOP',net:'VSS<G>'};
const withPins={...ready,groundPinTotal:2,groundPins:[pin,{...pin,x:6.5,refdes:'U1',pin:'A1',net:'GND'}]};
const pinsPlot=ui.preview(data,box,false,withPins);
assert.match(pinsPlot,/ground-pin inside/);
assert.match(pinsPlot,/ground-pin outside/);
assert.match(pinsPlot,/U21\.B7 · TOP · VSS&lt;G&gt;/);
assert.match(pinsPlot,/GND 引脚：框内 1 · 框外 0\.5 mm 内 1/);
assert.match(ui.mapPanel(data,box),/显示 GND 孔与引脚/);
assert.doesNotMatch(pinsPlot,/<G>/);
assert.equal(pinsPlot.match(/class="ground-pin inside"/g).length,1);
assert.equal(pinsPlot.match(/class="ground-hole inside"/g).length,1);
assert.match(ui.preview(data,box,false,{...ready,groundPinTotal:1520,groundPins:withPins.groundPins}),
             /GND 引脚密集，仅显示 2 \/ 1520 个/);

setImmediate(async()=>{
  const inputs=box.map(valueAsNumber=>({valueAsNumber})),toggle=element('.ground-toggle'),view=element('.source-preview');
  toggle.checked=true;toggle.isConnected=view.isConnected=true;
  const root={isConnected:true,querySelector:element,querySelectorAll:s=>s==='.source-coords input'?inputs:[]};
  const timers=new Set(),tick=()=>new Promise(resolve=>setImmediate(resolve));
  context.setTimeout=fn=>{timers.add(fn);return fn};
  context.clearTimeout=fn=>timers.delete(fn);
  async function advance(){for(const fn of [...timers]){timers.delete(fn);fn()}await tick()}
  context.fetch=(url,opts)=>new Promise((resolve,reject)=>requests.push({
    body:JSON.parse(opts.body),reply:json=>resolve({ok:true,json:async()=>json}),reject
  }));
  ui.bindMap(root,data,box,true);
  await advance();
  const first=requests.shift();
  assert.deepEqual(first.body,{action:'boardGround',boardId:'brd',bbox:box,revision:50});
  const change=x=>{inputs[2].valueAsNumber=x;inputs[2].oninput()};
  change(7);change(8);await advance();
  assert.equal(requests.length,1);
  const latest=requests.shift();
  assert.deepEqual(latest.body.bbox,[2,2,8,6]);
  latest.reply({...ready,groundState:'loading'});await tick();await advance();
  requests.shift().reply(ready);await tick();
  assert.match(view.innerHTML,/GND&lt;A&gt;/);
  const rendered=view.innerHTML;
  first.reply({...ready,groundVias:[],groundTotal:0});await tick();
  assert.equal(view.innerHTML,rendered);
  change(9);await advance();
  toggle.checked=false;toggle.onchange();
  requests.shift().reply(ready);await tick();
  assert.doesNotMatch(view.innerHTML,/ground-hole|GND&lt;A&gt;/);
  toggle.checked=true;toggle.onchange();await advance();
  requests.shift().reject(Error('offline'));await tick();
  assert.match(view.innerHTML,/地孔预览不可用。offline/);
  assert.doesNotMatch(view.innerHTML,/框内 0|ground-legend/);
  assert.equal(element('#form [type=submit]').disabled,false);
  change(NaN);await advance();
  assert.equal(requests.length,0);
  assert.equal(element('#form [type=submit]').disabled,true);
  console.log('ok')
});
"""
