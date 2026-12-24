"""离线 HTML 只取所选任务快照，保留判定和趋势，排除原始附件和工作台凭据。"""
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
class ReportUiTests(unittest.TestCase):
    def check_client(self, script):
        result = subprocess.run(["node", "-"], cwd=ROOT, input=CLIENT_BASE + REPORT + script,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_hand_review_regrade_and_interruption(self):
        self.check_client(MANUAL)

    def test_plan_isolation_and_storage(self):
        self.check_client(AUTOMATIC)

    def test_two_layer_window_keeps_separate_limits_and_readbacks(self):
        self.check_client(r"""
const perLayer=['L2','L3'].map((layer,i)=>({kind:'antiPad',layer,beforeMil:8,afterMil:10+i,
  gapMil:4+i,limitMil:12+i,readback:layer+' 地铜已核实'}));
const adjustment={kind:'antiPad',perLayer,readback:'联合回读'};
const html=render({task:{...sample,attempts:[sample.attempts[0],{...sample.attempts[1],adjustment}]}});
for(const text of ['联合回读','L2 地铜已核实','L3 地铜已核实','8 → 10 mil','8 → 11 mil','12 mil','13 mil'])
  assert.ok(html.includes(text),text);
assert.doesNotMatch(html,/undefined|NaN/);
console.log('ok');
""")

    def test_ground_patch_keeps_width_length_and_evidence_separate_from_windows(self):
        self.check_client(r"""
const perLayer=['L6','L8'].map((layer,i)=>({layer,startMm:[0,0],endMm:[.254,0],lengthMil:10,widthMil:5+i,
  gapMil:4+i,addedAreaMil2:30+i,readback:layer+' 接地已核实'}));
const adjustment={kind:'groundPatch',perLayer,readback:'两侧均连通',routeWindowPs:[50,65],routePeakOhm:99,
  routeLayer:'L7',groundNet:'VSS',referenceEvidence:'出线投影缺口'};
const html=render({task:{...sample,attempts:[sample.attempts[0],{...sample.attempts[1],adjustment}]}});
for(const text of ['出线参考地补铜','VSS','50–65 ps','99 Ω','L6 接地已核实','L8 接地已核实',
  '10 × 5 mil','10 × 6 mil','31 mil²','两侧均连通'])assert.ok(html.includes(text),text);
assert.doesNotMatch(html,/联合开窗|undefined|NaN/);
console.log('ok');
""")

    def test_download_does_not_select_another_case_or_change_json(self):
        self.check_client(DOWNLOAD)

    def test_round_curves_keep_linear_coordinates_and_independent_axes(self):
        self.check_client(CURVES)

    def test_exact_markers_on_screen_in_report_and_in_svg_downloads(self):
        self.check_client(MARKER_HELPERS + EXACT_MARKERS)

    def test_frequency_markers_interpolate_each_axis_without_crossing_gaps(self):
        self.check_client(MARKER_HELPERS + INTERPOLATED_MARKERS)

    def test_report_shows_measured_pad_and_in_flight_source(self):
        self.check_client(r"""
const pendingTask={...sample,submission:{version:'T02',baseVersion:'T01'},
  frozenValues:{...sample.frozenValues,'调整 NFP':'是','NFP 最大直径':15,'最小铜间距':4},
  rounds:[...sample.rounds,{...trial,version:'T01',submission:{intentId:'new',adjustment:{
    layer:'L4',kind:'nfp',beforeMil:0,afterMil:11,limitMil:13,gapMil:4.2,padDiameterMil:11}}}]};
const html=render({task:pendingTask});
assert.match(html,/同层异网最小铜间距[^]*4 mil/);
assert.match(html,/下限取功能 Pad 外径，配置上限 15 mil/);
assert.match(html,/本轮出发版[^]*T01/);
assert.match(html,/功能 Pad 外径 11 mil/);
assert.doesNotMatch(html,/下轮出发版/);
console.log('ok');
""")

    def test_constant_tdr_has_one_shared_extremum(self):
        self.check_client(MARKER_HELPERS + r"""
const flat={tdr:[[-3,90],[0,90],[5,90]]};
for(const chart of [charts(flat),charts(flat,{download:'tdr'})]){
  assert.match(visible(chart),/最高 = 最低 90\.00 Ω @ -3 ps/);
  assert.deepEqual(dots(chart).map(p=>p.x),[0]);
}
console.log('ok');
""")

    def test_best_group_and_each_round_show_dimensioned_antipad_layers(self):
        self.check_client(r"""
const mk=(layer,changed,label,before,after,limit,gap,bridge)=>({layer,changed,axes:[
  {label,beforeMil:before,afterMil:after,limitMil:limit,gapMil:gap,bridge}],
  svg:`<svg class="antipad-fixture"><text>${layer} · R ${after} mil</text></svg>`});
const dims={version:'alt',number:2,layers:[
  mk('L2',true,'微孔',10,12,18,6,true),mk('L4',false,'深孔',11,13,16,4,false)]};
const round={...trial,version:'alt',number:2,antipadKey:'k-alt'};
const reportTask={...sample,best:round,rounds:[sample.rounds[0],baseline,round]};
const html=render({task:reportTask,antipadPlots:{'k-alt':dims}});
assert.equal((html.match(/class="antipad"/g)||[]).length,2);
assert.match(html,/反焊盘逐层尺寸图 第 2 轮 · alt[\s\S]*最终报告 · 最佳组/);
assert.match(html,/L2<\/strong><span class="antipad-tag">本轮调整/);
assert.match(html,/微孔<\/b> R 12 mil\s*<small>原 10 · 上限 18 · 净距 6 · 拟加桥/);
assert.match(html,/L4<\/strong>[\s\S]*?R 13 mil/);
assert.ok(html.includes(dims.layers[0].svg)&&html.includes(dims.layers[1].svg));
assert.doesNotMatch(render({task:reportTask,antipadPlots:{}}),/class="antipad"/);
console.log('ok');
""")

    def test_report_and_antipad_figure_show_dual_values_and_units(self):
        self.check_client(r"""
const dims={version:'alt',number:2,layers:[
  {layer:'L2',changed:true,axes:[
    {label:'微孔',beforeMil:10,proposedMil:12.3,afterMil:12.5,limitMil:18.2,gapMil:6,bridge:true,quantized:true}
  ],svg:'<svg class="antipad-fixture"><text>L2</text></svg>'},
  {layer:'L4',changed:false,axes:[
    {label:'深孔',beforeMil:0.25,proposedMil:0.304,afterMil:0.3,limitMil:0.5,gapMil:0.1,unit:'mm'}
  ],svg:'<svg class="antipad-fixture"><text>L4</text></svg>'}
]};
const round={...trial,version:'alt',number:2,antipadKey:'k-dual',submission:{intentId:'intent2',jobId:'J02',
  adjustment:{kind:'antiPad',perLayer:[
    {kind:'antiPad',layer:'L2',beforeMil:10,proposedMil:12.3,afterMil:12.5,limitMil:18.2,limitGridMil:18,gapMil:6,
      duplicateOf:{round:1,version:'r1'}},
    {kind:'antiPad',layer:'L4',beforeMil:0.25,proposedMil:0.304,afterMil:0.3,limitMil:0.5,gapMil:0.1,unit:'mm'}
  ]}}};
const reportTask={...sample,best:round,rounds:[sample.rounds[0],baseline,round],attempts:[]};
const html=render({task:reportTask,antipadPlots:{'k-dual':dims}});
for(const expected of [
  '提议 12.3 → 下发 12.5',
  'R 0.3 mm',
  '提议 0.304 → 下发 0.3',
  '半径单位 mil / mm',
  '10 → 提议 12.3 → 下发 12.5 mil',
  '网格上限 18 mil',
  '与第 1 轮（r1）量化尺寸重复',
  '0.25 → 提议 0.304 → 下发 0.3 mm'
])assert.ok(html.includes(expected),expected);
// Pure mm snapshot prints 半径单位 mm
const mmDims={version:'alt',number:2,layers:[dims.layers[1]]};
const mmHtml=render({task:reportTask,antipadPlots:{'k-dual':mmDims}});
assert.match(mmHtml,/半径单位 mm/);
// Legacy round without proposedMil/unit stays unchanged
const legacyDims={version:'base',number:0,layers:[
  {layer:'L2',changed:false,axes:[{label:'微孔',beforeMil:10,afterMil:10,limitMil:18,gapMil:6,bridge:false}],
   svg:'<svg></svg>'}]};
const legacyHtml=render({task:{...sample,best:baseline,rounds:[baseline]},antipadPlots:{'auto:2:0:base':legacyDims}});
assert.match(legacyHtml,/R 10 mil\s*<small>原 10 · 上限 18 · 净距 6/);
assert.match(legacyHtml,/半径单位 mil/);
assert.doesNotMatch(legacyHtml,/提议|网格上限|量化尺寸重复/);
console.log('ok');
""")


REPORT = r"""
vm.runInNewContext(fs.readFileSync('web/report.js','utf8'),context);
const render=context.viaReport;
const plot={source:'native',ports:[1,2,3,4],curveHash:'x',tdrHash:'y',
  frequency:[[0,-40,-4],[1,-30,-3],[5,null,-2.5],[10,-20,-2]],
  tdr:[[-10,88],[0,90],[30,96],[50,87]]};
const baseline={number:0,cycleId:2,version:'base',main:-11.25,mainFreq:5,high:-8,highFreq:24,
  mainOK:false,highOK:true,tdrOffset:0,tdrRipple:1.25,tdrWindow:'10–20 ps',decision:'保留基线'};
const trial={...baseline,number:2,version:'alt',baseVersion:'base',change:'增大开窗',
  main:-13.1,mainOK:true,tdrOffset:-0.6,high:-10.05,decision:'更新保留版',direction:'核对回流',
  evidence:'D:\\private\\path.s4p',result:'<script>alert("bad")</script>',submission:{intentId:'intent2',jobId:'J02'}};
const sample={id:'case-A',name:'差分通道',refdes:'J13',p:'TX0_P',n:'TX0_N',phase:4,mode:'active',
  cycleId:2,roundStart:1,used:2,signed:'R0',frozen:'S2',frozenHash:'H2',model:'hidden.aedt',
  frozenValues:{'起始频率':0,'分界频率':14,'截止频率':28,'主频段比较符':'≤','主频段门限':-12,
                '高频段比较符':'<','高频段门限':-6,'目标差分阻抗':85,'TDR 允许偏差':.1},
  rounds:[{...baseline,cycleId:1,version:'old'},baseline,trial],
  best:{...baseline,mainOK:true,reason:'重评保留基线',gradedSnapshot:'S2'},resumeVersion:'alt',observation:1,
  attempts:[{intentId:'intent1',status:'aborted',outcome:'求解中断',version:'bad1',number:1,cycleId:2},
    {intentId:'intent2',status:'recorded',adjustment:{kind:'antiPad',layer:'GND1',beforeMil:10,afterMil:12,
      gapMil:6,limitMil:18,readback:'重开已核实'}}],
  regrades:[{cycleId:2,snapshot:'S2',previousSnapshot:'S1',bestVersion:'base',
             results:[{...baseline,mainOK:true}],gaps:['alt · 覆盖不足']}]};
const plan={id:'case-B',runId:'unit',cycle:2,frozenHash:'H2',mode:'mock',state:'completed',execution:'serial',
  settled:true,best:'sim0',used:1,limit:5,detail:'达到停止条件',settings:{secret:'private-token'},
  rounds:[{...baseline,version:'sim0',intentId:'I0'},{...trial,number:1,version:'sim1',intentId:'I1',submission:undefined,
    adjustment:{kind:'nfp',layer:'GND5',beforeMil:0,afterMil:8,limitMil:10,gapMil:6}}]};
const batch={task:{id:'case-B',cycleId:2,frozenHash:'H2',frozenValues:sample.frozenValues},
  optimizations:[{id:'case-X',detail:'unrelated-data'},plan],
  resultStorage:{I0:{state:'kept',folder:'jobqueue/I0'},I1:{state:'removed',bytes:1048576,staging:'unconfirmed'}}};
"""

MANUAL = r"""
const before=JSON.stringify(sample),html=render({task:sample});
assert.equal(JSON.stringify(sample),before);
for(const s of ['当前最佳版　base','重评保留基线','下轮出发版','alt','剩余 1 轮','0–14 GHz','≤ -12 dB',
  '&lt; -6 dB','85 Ω ± 10 %','-13.1 dB','起伏 1.25 Ω','偏移 0 Ω','-0.6 Ω','更新保留版','GND1','10 → 12 mil',
  '求解中断','核对回流','门限重评','S1 → S2','覆盖不足','历史轮次','old','<svg','&lt;script&gt;',
  'Content-Security-Policy','@media print'])assert.ok(html.includes(s),s);
assert.doesNotMatch(html,/<script|<img|hidden\.aedt|private|undefined|NaN|old[^]*<\/svg>/);
assert.match(render({task:{...sample,phase:5}}),/归档最佳版　base/);
assert.match(render({task:{...sample,best:null}}),/当前最佳版　待判定/);
console.log('ok');
"""

AUTOMATIC = r"""
const html=render(batch);
for(const s of ['合成模拟','模拟最佳版　sim0','单会话串行','达到停止条件','jobqueue/I0','已清理','已回收 1 MiB'])
  assert.ok(html.includes(s),s);
assert.doesNotMatch(html,/工程结果|当前最佳版|private-token|unrelated-data/);
assert.match(html,/服务端暂存<\/small> 待核对/);
assert.match(html,/本机已回收<\/small> 1 MiB/);
assert.match(html,/已清理<\/small> 1 份/);
assert.match(html,/GND5 · NFP 直径 0 → 8 mil/);
for(const [staging,message] of [['pending','待确认'],['acknowledged','已清理'],[undefined,'未授权远端回收']]){
  const report=render({...batch,resultStorage:{I1:{state:'removed',staging}}});
  assert.ok(report.includes('服务端暂存</small> '+message));
}
const regraded=render({task:{...sample,best:trial},resultStorage:{intent2:{state:'removed'}}});
assert.match(regraded,/交付前需重新取得结果/);
assert.match(regraded,/较基线 -1.85 dB/);
const real=render({task:sample,optimizations:[{...plan,id:sample.id,mode:'real',best:'alt',
  rounds:[{...trial,intentId:'intent2',curveHash:'curve-sha',curve:'secret-path.s4p',samples:201}]}],
  resultStorage:{intent2:{state:'protected',detail:'请核对文件变动'}}});
for(const s of ['真实计划','当前最佳版　base','curve-sha','201','受保护','请核对文件变动'])
  assert.ok(real.includes(s),s);
assert.doesNotMatch(real,/模拟最佳版|secret-path|private-token/);
console.log('ok');
"""

CURVES = r"""
const charts=context.viaRoundPlots;
const html=render({task:{...sample,rounds:[sample.rounds[0],{...baseline,plotKey:'manual'},trial]},
  roundPlots:{manual:plot,intent2:plot,other:{...plot,source:'mock'}}});
assert.equal(html.match(/class="wave"/g).length,4);
assert.equal(html.match(/曲线未留存/g).length,2);
assert.match(html,/TDR 摘要<\/small> y/);
assert.doesNotMatch(html,/data-wave|<button|<script|合成模拟|NaN|Infinity/);
for(const s of ['SDD11','左轴 · dB','SDD21','右轴 · dB','频率 (GHz)','Diff1 TDR','时间 (ps)','差分阻抗 · Ω'])
  assert.ok(html.includes(s),s);
const freq=charts(plot,{download:'frequency'}),tdr=charts(plot,{download:'tdr'});
assert.match(freq,/^<svg xmlns="http:\/\/www.w3.org\/2000\/svg"/);
assert.match(freq,/SDD21/);
assert.doesNotMatch(freq,/Diff1 TDR/);
assert.match(tdr,/Diff1 TDR/);
assert.doesNotMatch(tdr,/SDD11/);
const paths=Array.from(freq.matchAll(/<path d="([^"]+)"/g),m=>m[1]);
assert.equal(paths.length,2);
// Identical normalized amplitudes on independent scales. x=1 belongs at 10%, not 33%.
assert.match(paths[0],/^M0,[\d.]+h0L100,250M1000,[\d.]+h0$/);
assert.match(paths[1],/^M0,[\d.]+h0L100,250L500,[\d.]+L1000,[\d.]+$/);
assert.match(tdr,/M0,[\d.]+h0L166\.67,/);
const partial=charts({...plot,tdr:undefined,frequency:[[0,null,-1],[1,null,-1]],ports:['<img>',2,3,4]});
assert.match(partial,/Diff1 TDR · 曲线未留存/);
assert.match(partial,/SDD11　无有效点/);
assert.doesNotMatch(partial,/<img|undefined|NaN|Infinity/);
assert.equal(charts({}, {download:'tdr'}),'');
console.log('ok');
"""

MARKER_HELPERS = r"""
const charts=context.viaRoundPlots;
// The values must be visible without hovering over SVG tooltips.
const visible=html=>html.replace(/<title>[^<]*<\/title>/g,'').replace(/<[^>]*>/g,' ');
function dots(html){
  assert.doesNotMatch(html,/NaN|Infinity|undefined/);
  return Array.from(html.matchAll(/<circle\b([^>]*)><title>([^<]*)<\/title>/g),([,attrs,title])=>{
    function coordinate(key){
      const value=Number(attrs.match(new RegExp(key+'="([0-9.]+)%"'))?.[1]);
      assert.ok(value>=0&&value<=100,attrs);
      return value
    }
    return {x:coordinate('cx'),y:coordinate('cy'),title}
  })
}
"""

EXACT_MARKERS = r"""
const data={...plot,frequency:[[0,-40,-4],[26.56+1e-14,-33.214,-2.403],[40,-20,-2]],
  tdr:[[-10,90],[0,100.24],[10,78.12],[20,88],[30,100.24]]};
const before=JSON.stringify(data);
const ui=charts(data,{buttons:true}),report=render({task:sample,roundPlots:{intent2:data}});
const figures=html=>html.match(/<figure class="wave">[^]*?<\/figure>/g);
for(const [freq,tdr] of [figures(ui),figures(report),
                        [charts(data,{download:'frequency'}),charts(data,{download:'tdr'})]]){
  const labels=visible(freq);
  assert.match(labels,/26\.56 GHz/);
  assert.doesNotMatch(labels,/插值|超出扫频范围/);
  assert.match(labels,/SDD11 -33\.214 dB/);
  assert.match(labels,/SDD21 -2\.403 dB/);
  const [left,right]=dots(freq);
  assert.equal(left.x,66.4);
  assert.equal(right.x,left.x);
  assert.ok(left.y>50&&right.y<50);
  assert.match(left.title,/SDD11 -33\.214 dB/);
  assert.match(right.title,/SDD21 -2\.403 dB/);
  assert.match(visible(tdr),/最高 100\.24 Ω @ 0 ps/);
  assert.match(visible(tdr),/最低 78\.12 Ω @ 10 ps/);
  const [high,low]=dots(tdr);
  assert.equal(high.x,25); // First sample wins a tie.
  assert.equal(low.x,50);
  assert.ok(high.y<low.y);
}
assert.equal(JSON.stringify(data),before);
console.log('ok');
"""

INTERPOLATED_MARKERS = r"""
const frequency=rows=>charts({frequency:rows},{download:'frequency'});
// The target is 20% of the way between the two neighbouring dB samples.
const left=[26.4,-10,-5],right=[27.2,-16,-2];
const interpolated=frequency([left,right]);
assert.match(visible(interpolated),/26\.56 GHz · 线性插值/);
assert.match(visible(interpolated),/SDD11 -11\.200 dB/);
assert.match(visible(interpolated),/SDD21 -4\.400 dB/);
assert.deepEqual(dots(interpolated).map(p=>p.x),[20,20]);
for(const [rows,valid,missing] of [
  [[[25,-18,-4],[26.4,null,-5],right], 'SDD21 -4.400 dB','SDD11'],
  [[left,[27.2,-16,null],[30,-18,-1]], 'SDD11 -11.200 dB','SDD21'],
  [[left,[26.56,null,-3],right], 'SDD21 -3.000 dB','SDD11']
]){
  const svg=frequency(rows);
  assert.ok(visible(svg).includes(valid));
  assert.ok(visible(svg).includes(missing+' 无有效值'));
  assert.deepEqual(dots(svg).map(p=>p.title.includes(valid)),[true]);
}
for(const rows of [[left,[26.5,-11,-4]],[right,[40,-8,-3]]]){
  const svg=frequency(rows);
  assert.match(visible(svg),/26\.56 GHz 超出扫频范围/);
  assert.deepEqual(dots(svg),[]);
  assert.doesNotMatch(visible(svg),/插值|SDD(?:11|21) -/);
}
console.log('ok');
"""

DOWNLOAD = r"""
const downloads=[];
let currentBlob;
context.Blob=Blob;
context.URL={createObjectURL(blob){currentBlob=blob;return 'blob:test'}};
context.document.createElement=()=>({click(){downloads.push([this.download,currentBlob])}});
state.task=null;
state.optimizations=[plan];
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  let response=batch;
  context.fetch=async(path,opts)=>{
    assert.equal(path,'api/action');
    requests.push(JSON.parse(opts.body));
    return {ok:true,json:async()=>response}
  };
  const row={closest:()=>({dataset:{plan:'case-B'}})};
  await context.click('report',row);
  assert.equal(requests[0].action,'caseState');
  assert.equal(requests[0].id,'case-B');
  assert.equal(downloads[0][0],'via-report-case-B.html');
  assert.match(downloads[0][1].type,/text\/html/);
  assert.match(await downloads[0][1].text(),/模拟最佳版/);
  assert.equal(vm.runInNewContext('t',context),null);
  response={...batch,optimizations:[{...plan,runId:'changed'}]};
  await context.click('report',row);
  assert.equal(downloads.length,1);
  context.saved=sample;
  vm.runInNewContext("t=saved;c={note:'untouched'}",context);
  response={task:sample};
  await context.click('report');
  assert.equal(requests[2].id,'case-A');
  assert.match(await downloads[1][1].text(),/当前最佳版　base/);
  context.click('export');
  assert.equal(downloads[2][0],'via-case-A.json');
  assert.equal(JSON.parse(await downloads[2][1].text()).config.note,'untouched');
  response={...batch,roundPlots:{I0:{...plot,source:'mock'},I1:plot}};
  element('#curve-round').value='0';
  await context.click('plots',row);
  const view=element('#curve-view');
  assert.equal(requests[3].id,'case-B');
  assert.equal(requests[3].action,'caseState');
  assert.match(view.innerHTML,/合成模拟/);
  assert.match(view.innerHTML,/data-wave="frequency"/);
  assert.match(view.innerHTML,/data-wave="tdr"/);
  element('#curve-round').value='1';
  element('#curve-round').onchange();
  assert.match(view.innerHTML,/工程数据/);
  for(const wave of ['frequency','tdr']){
    view.onclick({target:{closest:()=>({dataset:{wave}})}});
    const [name,file]=downloads.at(-1);
    assert.ok(name.endsWith(wave+'.svg'));
    assert.match(file.type,/image\/svg\+xml/);
    assert.match(await file.text(),wave==='tdr'?/Diff1 TDR/:/SDD11/);
  }
  assert.equal(vm.runInNewContext('t.id',context),'case-A');
  element('#modal').open=false;
  const count=downloads.length;
  await context.click('final-report');
  assert.match(element('#toast').textContent,/归档任务/);
  vm.runInNewContext('t={...saved,phase:5}',context);
  assert.match(vm.runInNewContext("db.dag={current:'archive'}; nextAction()",context),/导出单页报告（HTML）/);
  let available=false;
  context.fetch=async(path,opts)=>{
    assert.equal(path,'api/final-report');
    assert.equal(opts.headers['X-Via-Selection'],'task/case-A');
    if(!available)return {ok:false,json:async()=>({error:'找不到这个任务'})};
    return {ok:true,headers:{get:()=>'attachment; filename="via-final-case-A.html"'},
      blob:async()=>new Blob(['Final R5'])}
  };
  await context.click('final-report');
  assert.match(element('#toast').textContent,/找不到这个任务/);
  assert.equal(downloads.length,count);
  available=true;
  const download=context.fetch;
  let prepared=false;
  vm.runInNewContext("t={...t,best:{...t.best,entryHash:{}}}",context);
  context.fetch=async(path,opts)=>{
    if(path==='api/action'){
      const body=JSON.parse(opts.body);
      assert.equal(body.action,'antipadPreview');
      assert.equal(body.id,'case-A');
      assert.equal(body.finalReport,true);
      prepared=true;
      return {ok:true,json:async()=>({id:body.id,state:'ready'})}
    }
    assert.ok(prepared);
    return download(path,opts)
  };
  await context.click('final-report');
  assert.ok(prepared);
  assert.equal(downloads.at(-1)[0],'via-final-case-A.html');
  assert.equal(await downloads.at(-1)[1].text(),'Final R5');
  assert.equal(vm.runInNewContext('busy',context),false);
  console.log('ok')
});
"""
