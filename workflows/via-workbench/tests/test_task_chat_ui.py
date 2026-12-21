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
  if(selector==='#task-chat-form'&&!element('#task-chat-slot').innerHTML.includes('id="task-chat-form"'))return null;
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
let dark=true,themeChanged;
context.window.parent.document={body:{hasAttribute:key=>key==='data-ds-dark-theme'&&dark}};
context.document.documentElement={dataset:{}};
context.MutationObserver=class{
  constructor(fn){themeChanged=fn}
  observe(target,options){assert.equal(target,context.window.parent.document.body)}
  disconnect(){}
};
vm.runInNewContext(fs.readFileSync('web/report.js','utf8')+'\n'+fs.readFileSync('web/app.js','utf8'),context);
setTimeout(async()=>{
  assert.equal(context.document.documentElement.dataset.theme,'dark');
  dark=false;themeChanged();
  assert.equal(context.document.documentElement.dataset.theme,'light');
  // 1. 启动后向宿主同步位置并携带当前任务元数据（供右侧嵌入式对话自动绑定）
  const loc=posted.find(p=>p.msg.type==='hfss-via-location');
  assert.ok(loc);
  assert.equal(loc.msg.task.id,'f0ecc7d4d3b245');
  assert.equal(loc.msg.task.name,'MEZZ_L9');
  // 2. 宿主通知支持任务直连对话（未展开右侧原生对话时显示兜底快捷栏）
  for(const fn of listeners.message){
    fn({source:context.window.parent,origin:'http://127.0.0.1',data:{type:'hfss-via-chat-context',ready:true,inChat:false,embeddedRight:false,boundTaskId:null}});
  }
  const chat=element('#task-chat-slot');
  assert.match(chat.innerHTML,/id="task-chat-form"/);
  assert.match(chat.innerHTML,/展开本任务对话/);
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
  assert.equal(context.window.__viaHasEdits(),false);
  // 只确认打开对话时保留原文。收到回执时不能清空新输入的下一条。
  const input=element('input:prompt');
  const complete=sent=>{
    const {requestId}=posted.at(-1).msg;
    for(const fn of listeners.message){
      fn({source:context.window.parent,origin:context.location.origin,data:{type:'hfss-via-task-chat-result',requestId,ok:true,sent,requestedSend:true}});
    }
  };
  input.value='尚未确认';input.oninput();
  const pending=element('#task-chat-form').onsubmit({preventDefault(){}});
  complete(false);await pending;
  assert.equal(input.value,'尚未确认');
  assert.equal(context.window.__viaHasEdits(),true);
  const second=element('#task-chat-form').onsubmit({preventDefault(){}});
  input.value='下一条';input.oninput();
  complete(true);await second;
  assert.equal(input.value,'下一条');
  // 4. 交接弹窗提供「直接发给本任务对话」且自动剥离 handoff 样板
  context.click('handoff');
  assert.match(element('#modal').innerHTML,/直接发给本任务对话/);
  element('#handoff').value='请用 hfss-via-optimization 处理。先调用 via_workbench_status({"handoff":"f0ecc7d4d3b245.12.abc"})，后续只用 via_workbench_status({}) 复查原任务。';
  context.click('send-task-chat');
  const direct=posted.filter(p=>p.msg.type==='hfss-via-task-chat').at(-1);
  assert.equal(direct.msg.send,true);
  assert.doesNotMatch(direct.msg.prompt,/"handoff":/);
  assert.match(direct.msg.prompt,/省略 handoff.*caseRevision.*workspaceRevision/);
  assert.match(direct.msg.prompt,/本对话已自动绑定该任务/);
  // 5. 切入已直连专属对话的侧边栏模式：显示绿色直连状态条
  element('#modal').open=false;
  for(const fn of listeners.message){
    fn({source:context.window.parent,origin:'http://127.0.0.1',data:{type:'hfss-via-chat-context',ready:true,inChat:true,embeddedRight:false,boundTaskId:'f0ecc7d4d3b245'}});
  }
  assert.match(chat.innerHTML,/已直连本任务专属对话/);
  assert.doesNotMatch(chat.innerHTML,/id="task-chat-form"/);
  // 6. 切入主工作站右栏嵌入式原生对话：隐藏冗余小输入框和提示条，释放左侧空间
  for(const fn of listeners.message){
    fn({source:context.window.parent,origin:'http://127.0.0.1',data:{type:'hfss-via-chat-context',ready:true,inChat:true,embeddedRight:true,boundTaskId:'f0ecc7d4d3b245'}});
  }
  assert.doesNotMatch(chat.innerHTML,/id="task-chat-form"|已直连本任务专属对话/);
  // 开合对话只更新消息栏，不重建任务区，未保存的参数和打开的弹窗不受影响。
  element('#root').innerHTML='editor';
  element('#mi-fields').dataset.dirty='1';
  element('#modal').open=true;
  for(const fn of listeners.message){
    fn({source:context.window.parent,origin:context.location.origin,data:{type:'hfss-via-chat-context',ready:true,inChat:false,embeddedRight:false}});
  }
  assert.equal(element('#root').innerHTML,'editor');
  assert.equal(input.value,'下一条');
  vm.runInNewContext("t={id:'bbb111bbb111bb'}; updateTaskChat()",context);
  assert.equal(input.value,'');
  vm.runInNewContext('t=db.task; updateTaskChat()',context);
  assert.equal(input.value,'下一条');
  console.log('ok');
},60);
"""
        result = subprocess.run(["node", "-"], cwd=ROOT, input=script,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_dsh_shell_uses_host_theme_without_fixed_colors(self):
        client = (ROOT / "dsh/client.js").read_text(encoding="utf-8")
        self.assertNotIn("--dsh-surface-", client)
        self.assertNotRegex(client, r"#[0-9a-fA-F]{3,8}\b|rgba?\(")

    def test_flow_preference_keeps_guidance_visible_without_task_storage(self):
        script = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const prefs=new Map();
function load(){
  let toggle;
  const context={
    window:{sessionStorage:{getItem:k=>prefs.get(k),setItem:(k,v)=>prefs.set(k,v)}},
    document:{addEventListener:(name,fn)=>{if(name==='toggle')toggle=fn}}
  };
  vm.runInNewContext(fs.readFileSync('web/dag.js','utf8'),context);
  return {
    fold:()=>toggle({target:{id:'task-flow',open:false,isConnected:true}}),
    render:()=>context.window.viaDag({
      current:'model',status:'ready',headline:'初始建模',detail:'确认裁剪范围',currentStep:'model.cut',
      nodes:[{id:'model',label:'初始建模',state:'current',steps:[]}],edges:[]
    },v=>v,()=>'')
  }
}
const flow=load();
assert.match(flow.render(),/<details id="task-flow" open>/);
flow.fold();
const after=load().render();
assert.doesNotMatch(after,/<details[^>]+open/);
assert.match(after,/<\/details>[^]*确认裁剪范围/);
assert.deepEqual([...prefs.values()],['1']);
"""
        result = subprocess.run(["node", "-"], cwd=ROOT, input=script,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_main_workstation_auto_hides_dsh_sidebar_and_embeds_right_chat(self):
        script = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const origin='https://dsh.local',frame={current:{contentWindow:{postMessage(){}}}};
let mod,mainComp,childComp,mainMeta,listener,cursor,values=[],first=true,resize,health,offline=false;
const react={
  createElement:(type,props,...children)=>({type,props,children}),
  useRef:()=>frame,useReducer:()=>[0,()=>{}],
  useState:initial=>{const n=cursor++;if(values[n]===undefined)values[n]=typeof initial==='function'?initial():initial;return [values[n],x=>{values[n]=typeof x==='function'?x(values[n]):x}]},
  useEffect:fn=>{if(first)fn()}
};
let toggled=0,closedRight=0,retainedId=null,createdCount=0,savedBind=null;
const sessions={
  list:{getSnapshot:()=>({byId:{}})},
  refresh:async()=>{},
  create:async()=>{createdCount++;return 'sess-auto-1'},
  retain:(id)=>{retainedId=id;return {sessionId:id,release(){}}},
  using:async(id,opts,fn)=>fn({binding:{session:{rename:async()=>{}}}})
};
const layout={toggleSidebar(){toggled++},closeRightbar(){closedRight++},selectPanel(){}};
const host={
  window:{__ModuleLoader__:{load:m=>{mod=m}},addEventListener:(n,fn)=>{if(n==='message')listener=fn},removeEventListener(){}},
  document:{visibilityState:'visible',querySelector:()=>null},
  location:{origin},AbortController,setTimeout:(fn,ms)=>{if(ms===8000)health=fn},clearTimeout(){},
  ResizeObserver:class{
    constructor(fn){resize=width=>fn([{contentRect:{width}}])}
    observe(){}
    disconnect(){}
  },
  fetch:async(path,opts)=>{
    if(path.endsWith('/start'))return {ok:true,json:async()=>({running:true,hostVersion:'older-host'})};
    if(path.endsWith('/status')&&offline)throw Error('disconnected');
    if(path.includes('/task-session')&&opts?.method==='GET')return {ok:true,json:async()=>({taskId:'f0ecc7d4d3b245',sessionId:null})};
    if(path.includes('/task-session')&&opts?.method==='POST'){savedBind=JSON.parse(opts.body);return {ok:true,json:async()=>({ok:true,...savedBind})}}
    return {ok:true,json:async()=>({running:true})}
  }
};
vm.runInNewContext(fs.readFileSync('dsh/client.js','utf8'),host);
const ctx={
  effect(){},
  inject(deps,fn){
    if(deps.includes('sessions'))fn({sidebarRight:{},sidebarRightTabs:{register(){}},sessions,effect(){},slots:ctx.slots});
    if(deps.includes('layout'))fn({layout,effect(){}});
  },
  slots:{
    inject(name,fn){fn()},
    register(meta,comp){
      if(meta.name==='main'){mainMeta=meta;mainComp=comp}
      if(meta.name==='via.task.conversation')childComp=comp;
    }
  }
};
mod.factory(()=>react).apply(ctx);
assert.ok(mainMeta.children['via.task.conversation']);
assert.equal(mainMeta.children['via.task.conversation'].scope,'session');
assert.ok(childComp);
function blankConversation(items){
  return childComp({
    sessionId:'sess-auto-1',
    useSession:fn=>fn({blank:true,openState:'open'}),
    useConversation:fn=>fn({}),
    useSessions:fn=>fn({byId:{}}),
    useWorkspaces:fn=>fn({items}),
    renderFactorySlot:(slot,props)=>({slot,...props})
  });
}
const standalone=blankConversation([]);
assert.equal(standalone.slot,'conversation.content');
assert.equal(standalone.variant,'embedded');
assert.equal(standalone.hero,false); // 仅绑定任务目录时，原生 Hero 会禁用输入
assert.equal(standalone.phase,'active');
assert.equal(blankConversation([{sessionIds:['sess-auto-1']}]).phase,'hero');
const SessionProvider=props=>({type:'SessionProvider',props});
const renderSlot=(name)=>({type:'Slot',name});
function render(){cursor=0;return mainComp({SessionProvider,renderSlot})}
setImmediate(async()=>{
  first=true;render();first=false;
  // 启动主插件时自动收起 DSH 外层左侧栏和右栏
  assert.equal(toggled,1);
  assert.equal(closedRight,1);
  await new Promise(setImmediate);
  const tree=render();
  // 首页保留导航，任务对话不占空间。
  const headerTexts=tree.children[0].children.map(c=>c?.children?.[0]).filter(Boolean);
  assert.ok(headerTexts.includes('DSH 导航'));
  assert.ok(headerTexts.includes('返回 DSH'));
  assert.ok(!headerTexts.includes('收起对话'));
  const split=tree.children.at(-1);
  assert.equal(split.children.length,3);
  assert.equal(split.children[0].children[0].type,'iframe');
  assert.ok(!split.children[1]);
  const pane=split.children[2];
  assert.equal(pane.props.style.display,'none');
  assert.equal(pane.props.style.background,'var(--dsw-alias-bg-base)');
  assert.equal(pane.props.style.color,'var(--dsw-alias-label-primary)');
  split.props.ref({});
  const alert=tree.children.find(c=>c?.props?.role==='alert');
  assert.equal(alert.props.style.background,'var(--dsw-alias-state-warn-tertiary)');
  assert.equal(alert.props.style.color,pane.props.style.color);
  // 模拟左侧打开任务 f0ecc7d4d3b245 -> 自动创建并绑定专属会话
  listener({source:frame.current.contentWindow,origin,data:{
    type:'hfss-via-location',selection:'task/f0ecc7d4d3b245',headline:'逐轮优化',detail:'',
    task:{id:'f0ecc7d4d3b245',name:'MEZZ_L9',cwd:'D:\\proj'}
  }});
  first=true;render();first=false;
  await new Promise(r=>setTimeout(r,30));
  assert.equal(createdCount,1);
  assert.equal(savedBind.taskId,'f0ecc7d4d3b245');
  assert.equal(savedBind.sessionId,'sess-auto-1');
  assert.equal(retainedId,'sess-auto-1');
  const tree2=render();
  const headerButton=(node,label)=>node.children[0].children.find(c=>c.children[0]===label);
  assert.equal(headerButton(tree2,'收起对话').props.style.borderColor,'var(--dsw-alias-state-business-primary)');
  const divider=()=>render().children.at(-1).children[1].props;
  assert.equal(divider().role,'separator');
  assert.equal(divider().tabIndex,0);
  assert.equal(divider().style.borderLeft,'1px solid var(--dsw-alias-border-l2)');
  const press=key=>divider().onKeyDown({key,preventDefault(){}});
  assert.equal(divider()['aria-valuenow'],60);
  press('ArrowRight');assert.equal(divider()['aria-valuenow'],65);
  press('Home');assert.equal(divider()['aria-valuenow'],35);
  press('End');assert.equal(divider()['aria-valuenow'],78);
  press('Enter');assert.equal(divider()['aria-valuenow'],60);
  headerButton(tree2,'收起对话').props.onClick();
  const hidden=render(),collapsed=hidden.children.at(-1);
  assert.equal(collapsed.children[0].children[0].type,'iframe');
  assert.equal(collapsed.children[0].children[0].props.src,split.children[0].children[0].props.src);
  assert.equal(collapsed.children[2].props.style.display,'none');
  assert.equal(collapsed.children[2].children[0].props['data-via-task-chat'],'f0ecc7d4d3b245');
  headerButton(hidden,'展开对话').props.onClick();
  assert.equal(createdCount,1);
  const rightPane=tree2.children.at(-1).children[2];
  const strip=rightPane.children[0].children[0];
  assert.equal(strip.props.style.background,'var(--dsw-alias-bg-layer-1)');
  assert.equal(strip.children[0].props.style.color,pane.props.style.color);
  assert.equal(strip.children[1].props.style.color,'var(--dsw-alias-label-secondary)');
  assert.equal(rightPane.children[0].props['data-via-task-chat'],'f0ecc7d4d3b245');
  // 窄窗单栏切换不重建任务页，放宽后恢复用户之前设定的比例。
  resize(1600);press('ArrowRight');
  resize(800);
  assert.equal(divider()['aria-valuenow'],57);
  resize(640);
  const compact=render();
  assert.ok(!compact.children.at(-1).children[1]);
  headerButton(compact,'查看对话').props.onClick();
  const onlyChat=render();
  assert.equal(onlyChat.children.at(-1).children[0].props.style.display,'none');
  assert.equal(onlyChat.children.at(-1).children[2].props.style.display,'flex');
  headerButton(onlyChat,'返回任务').props.onClick();
  assert.equal(render().children.at(-1).children[0].props.style.display,'flex');
  resize(1600);assert.equal(divider()['aria-valuenow'],65);
  // 短暂失联后只重试健康检查，保留原 iframe 和会话。
  offline=true;await health();
  const interrupted=render();
  assert.ok(interrupted.children.find(c=>c?.props?.role==='status'));
  assert.equal(interrupted.children.at(-1).children[0].children[0].props.src,split.children[0].children[0].props.src);
  offline=false;await health();
  assert.ok(!render().children.find(c=>c?.props?.role==='status'));
  assert.equal(createdCount,1);
  listener({source:frame.current.contentWindow,origin,data:{
    type:'hfss-via-location',desk:true,selection:'task/f0ecc7d4d3b245',headline:'任务总控',detail:''
  }});
  assert.equal(render().children.at(-1).children[2].props.style.display,'none');
  // 返回首页时释放旧会话；未完成的切换不能把旧任务重新挂载到右栏。
  let finish;
  sessions.create=()=>new Promise(resolve=>{finish=resolve});
  function navigate(task){
    listener({source:frame.current.contentWindow,origin,data:{
      type:'hfss-via-location',selection:task?'task/'+task.id:'home',task,headline:'',detail:''
    }});
    first=true;render();first=false;
  }
  navigate({id:'bbb111bbb111bb',name:'B'});
  await new Promise(setImmediate);
  const placeholder=render().children.at(-1).children[2].children[0];
  assert.equal(placeholder.children[0].children[0],'正在打开本任务专属对话…');
  assert.equal(placeholder.props.style.color,'var(--dsw-alias-label-secondary)');
  assert.equal(placeholder.children[0].props.style.color,pane.props.style.color);
  navigate(null);
  finish('late-session');
  await new Promise(setImmediate);
  assert.equal(retainedId,'sess-auto-1');
  assert.equal(render().children.at(-1).children[2].children[0],null);
  console.log('ok');
});
"""
        result = subprocess.run(["node", "-"], cwd=ROOT, input=script,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
