"""任务页内嵌直连智能体对话：快捷发送、一键打开专属会话、直连状态条与免 handoff 发送。"""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node.js required for web client tests")
class TaskChatUiTests(unittest.TestCase):
    def test_task_chat_bar_direct_send_and_bound_strip(self):
        script = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const elements=new Map();
const listeners={};
function element(selector){
  if(selector==='#case-center'&&!element('#root').innerHTML.includes('id="case-center"'))return null;
  if(selector==='#diagram'&&!element('#root').innerHTML.includes('id="diagram"'))return null;
  if(selector==='#task-chat-form'&&!element('#root').innerHTML.includes('id="task-chat-form"'))return null;
  if(!elements.has(selector))elements.set(selector,{
    value:'',innerHTML:'',dataset:{},classList:{toggle(){},add(){},remove(){}},
    showModal(){this.open=true},close(){this.open=false},
    elements:{namedItem(k){return element('input:'+k)}},
    querySelector:s=>element('q:'+s),querySelectorAll:()=>[],closest:()=>null,
    addEventListener(){},replaceChildren(){},setAttribute(){},getAttribute(){return null}
  });
  return elements.get(selector);
}
const posted=[];
const state={
  revision:12,handoff:'f0ecc7d4d3b245.12.0123456789abcdef0123456789abcdef',
  cases:[{id:'f0ecc7d4d3b245',revision:12}],
  tasks:[{id:'f0ecc7d4d3b245',name:'MEZZ_L9',phase:4,mode:'active',version:'Build-1',nameVersion:1}],
  boards:[],optimizations:[],resultStorage:{},roundPlots:{},antipadPlots:{},antipadLayers:[],
  phases:['建模','审模','配置','基线','优化','归档'],modeling:[],trialSteps:[],
  dag:{current:'trial',currentStep:'trial.measure',headline:'逐轮优化',detail:'',status:'ready',nodes:[{id:'trial',steps:[]}]},
  config:{ready:true,errors:{},values:{'最大试调轮数':15,'最小铜间距':4,'调整 Anti-pad':'是','开窗形状':'跑道形','Anti-pad 最大半径':'自动','调整 NFP':'否'},hash:'h1',snapshot:'s1'},
  task:{
    id:'f0ecc7d4d3b245',name:'MEZZ_L9',systemName:'MEZZ_L9',nameVersion:1,phase:4,mode:'active',
    version:'Build-1',signed:'Build-1',frozen:'eadcd109',frozenValues:{'最大试调轮数':15,'最小铜间距':4,'调整 Anti-pad':'是','开窗形状':'跑道形'},
    directory:'D:\\proj\\tasks\\f0ecc7d4d3b245',projectPath:'D:\\proj',
    model:'D:\\proj\\Initial.aedt',design:'board',refdes:'J1',interface:'连接器',
    p:'MEZZ_P',n:'MEZZ_N',pins:'A1/A2',route:'L09_SIG',used:9,cycleId:1,roundStart:0,
    steps:[],trial:[],checks:[],layers:[],history:[],rounds:[],best:null
  }
};
const context={
  console,URL,URLSearchParams,Blob,AbortController,setTimeout,clearTimeout,setInterval:()=>0,clearInterval(){},
  location:{origin:'http://127.0.0.1',port:'8765',search:'?agent=dsh&draft=1'},
  history:{state:null,replaceState(s){this.state=s}},
  navigator:{},
  document:{hidden:false,body:element('body'),querySelector:element,querySelectorAll:()=>[],addEventListener(){},createElement:()=>element('tmp')},
  window:{
    parent:{postMessage(msg,origin){posted.push({msg,origin})}},
    addEventListener(type,fn){(listeners[type]??=[]).push(fn)},
    scrollTo(){},viaDag:()=>'',renderViaGeometry(){},renderViaGeometryStatus(){}
  },
  boards:{bind(){},taskLabel:t=>t.name,origin:()=>'',details:()=>'',headline:()=>'',handoff:()=>'',next:()=>''},
  modelInputs:{bind(){},render:()=>'',dirty:()=>false},
  fetch:async(path)=>{
    if(path==='api/version')return {ok:true,json:async()=>({running:{version:'2.1.15',backend:'a'},disk:{version:'2.1.15',backend:'a'},ui:'u'})};
    return {ok:true,json:async()=>state};
  }
};
vm.runInNewContext(fs.readFileSync('web/report.js','utf8')+'\n'+fs.readFileSync('web/app.js','utf8'),context);
setTimeout(async()=>{
  // 1. 启动后向宿主同步位置，宿主随即回传 hfss-via-chat-context
  assert.ok(posted.some(p=>p.msg.type==='hfss-via-location'));
  // 2. 宿主通知支持任务直连对话（独立主标签模式）
  for(const fn of listeners.message){
    fn({source:context.window.parent,origin:'http://127.0.0.1',data:{type:'hfss-via-chat-context',ready:true,inChat:false,boundTaskId:null}});
  }
  assert.match(element('#root').innerHTML,/id="task-chat-form"/);
  assert.match(element('#root').innerHTML,/打开本任务对话/);
  // 3. 在快捷输入框直接发送
  element('input:prompt').value='帮我分析 T08 为什么这里回损偏高';
  const sendPromise=element('#task-chat-form').onsubmit({preventDefault(){}});
  const req=posted.find(p=>p.msg.type==='hfss-via-task-chat');
  assert.ok(req);
  assert.equal(req.msg.taskId,'f0ecc7d4d3b245');
  assert.equal(req.msg.send,true);
  assert.equal(req.msg.prompt,'帮我分析 T08 为什么这里回损偏高');
  for(const fn of listeners.message){
    fn({source:context.window.parent,origin:'http://127.0.0.1',data:{type:'hfss-via-task-chat-result',requestId:req.msg.requestId,ok:true,sent:true,sessionId:'sess-1'}});
  }
  await sendPromise;
  assert.equal(element('input:prompt').value,'');
  // 4. 交接弹窗提供「直接发给本任务对话」且自动剥离 handoff 样板
  context.click('handoff');
  assert.match(element('#modal').innerHTML,/直接发给本任务对话/);
  element('#handoff').value='请用 hfss-via-optimization 处理。先调用 via_workbench_status({"handoff":"f0ecc7d4d3b245.12.abc"})，后续只用 via_workbench_status({}) 复查原任务。';
  context.click('send-task-chat');
  const direct=posted.filter(p=>p.msg.type==='hfss-via-task-chat').at(-1);
  assert.equal(direct.msg.send,true);
  assert.doesNotMatch(direct.msg.prompt,/handoff/);
  assert.match(direct.msg.prompt,/本对话已自动绑定该任务/);
  // 5. 切入已直连专属对话的侧边栏模式：显示绿色直连状态条
  element('#modal').open=false;
  for(const fn of listeners.message){
    fn({source:context.window.parent,origin:'http://127.0.0.1',data:{type:'hfss-via-chat-context',ready:true,inChat:true,boundTaskId:'f0ecc7d4d3b245'}});
  }
  assert.match(element('#root').innerHTML,/已直连本任务专属对话/);
  assert.doesNotMatch(element('#root').innerHTML,/id="task-chat-form"/);
  console.log('ok');
},60);
"""
        result = subprocess.run(["node", "-"], cwd=ROOT, input=script,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
