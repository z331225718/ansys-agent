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

    def test_download_does_not_select_another_case_or_change_json(self):
        self.check_client(DOWNLOAD)

    def test_round_curves_keep_linear_coordinates_and_independent_axes(self):
        self.check_client(CURVES)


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
  console.log('ok')
});
"""
