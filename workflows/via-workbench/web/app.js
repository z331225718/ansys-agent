"use strict";
const $=s=>document.querySelector(s);
const inDSH=window.parent!==window && new URLSearchParams(location.search).get('agent')==='dsh';
const canDraft=inDSH && new URLSearchParams(location.search).get('draft')==='1';
const agentName=inDSH?'DSH':'Codex';
document.body.classList.toggle('dsh',inDSH);
// The host theme can differ from the OS preference. Only update the palette,
// leaving the live editor, diagrams and dialogs in place.
if(inDSH&&typeof MutationObserver!=='undefined'){
  try{
    const host=window.parent.document.body;
    const syncTheme=()=>{
      document.documentElement.dataset.theme=host.hasAttribute('data-ds-dark-theme')?'dark':'light';
    };
    const observer=new MutationObserver(syncTheme);
    const followTheme=()=>{
      syncTheme();
      observer.observe(host,{attributes:true,attributeFilter:['data-ds-dark-theme']});
    };
    followTheme();
    window.addEventListener('pagehide',()=>observer.disconnect());
    window.addEventListener('pageshow',e=>{if(e.persisted)followTheme()});
  }catch{ /* Keep the standalone palette if the parent is inaccessible. */ }
}
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icons={
  cases:"M3 4h7v7H3zM14 4h7v4h-7zM3 15h7v5H3zM14 12h7v8h-7z",
  search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0zM15 15l6 6",
  logo:"M3 7l9-5 9 5-9 5zM3 12l9 5 9-5M3 17l9 5 9-5M12 7h.1",
  file:"M14 3H5v18h14V8zM14 3v6h5M8 13h8m-8 4h5",
  plus:"M12 5v14M5 12h14", down:"M6 9l6 6 6-6",arrow:"M5 12h14m-6-6 6 6-6 6",
  upload:"M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5",save:"M12 3v13m-5-5 5 5 5-5M4 15v5h16v-5",
  check:"M4 12l5 5L20 6",pause:"M8 5v14M16 5v14",more:"M5 12h.1M12 12h.1M19 12h.1",
  x:"M6 6l12 12M18 6 6 18",sync:"M3 12a9 9 0 1 1 2 6M3 5v7h7",play:"M6 4l14 8-14 8z",
  clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v6l3 2",
  board:"M3 3h18v18H3zM6 8h6v7h6M9 18H6v-3m12-6V6h-3",
  settings:"M3 7h5m4 0h9M3 17h10m4 0h4M8 5h4v4H8zM13 15h4v4h-4z",
  edit:"M5 15L16 4l4 4L9 19l-6 2zM14 6l4 4",list:"M9 6h12M9 12h12M9 18h12M3 6h1M3 12h1M3 18h1",
  trash:"M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5m4-5v5",
  user:"M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21v-2a8 6 0 0 1 16 0v2"
};
const icon=k=>k?`<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="${icons[k]}"/></svg>`:'';
const btn=(id,txt,ic='',cls='')=>`<button type="button" data-action="${id}" class="btn ${cls}" aria-label="${txt}" title="${txt}">${icon(ic)}${txt}</button>`;
const tag=(txt,c='')=>`<span class="tag ${c}">${esc(txt)}</span>`;
const pair=(key,v)=>`<div class="pair"><span>${esc(key)}</span><strong>${esc(v===0?0:v||'—')}</strong></div>`;
const head=(title,right='')=>`<div class="head"><h2>${title}</h2>${right}</div>`;
let db,t,c,busy=false,rendered=false,toastTimer;
const modal=$('#modal');
let disconnected=false,watching=false,refreshOnReturn=false;
// The view follows this window, independently of work dispatched to an Agent.
function initialSelection(){
  try{
    const saved=inDSH?window.frameElement?.dataset?.viaSelection:window.history?.state?.viaSelection;
    return typeof saved==='string'&&/^(?:home|(?:board|task)\/[A-Za-z0-9_-]{1,80})$/.test(saved)?saved:''
  }catch{return ''}
}
let selection=initialSelection();
const selectionHeaders=()=>selection?{'X-Via-Selection':selection}:{};
const selectionOf=state=>state.task?.id?'task/'+state.task.id:state.board?.id?'board/'+state.board.id:'home';
function showState(state){
  db=state;t=db.task;c=db.config;disconnected=false;
  if(chatDrafts.size&&Array.isArray(db.tasks)){
    const ids=new Set(db.tasks.map(row=>row.id));
    for(const id of chatDrafts.keys())if(!ids.has(id))chatDrafts.delete(id)
  }
  const next=selectionOf(state);
  if(selection===next)return;
  selection=next;
  if(!inDSH&&window.history){
    try{window.history.replaceState({...window.history.state,viaSelection:selection},'')}
    catch{ /* Continue with the in-memory selection if history is unavailable. */ }
  }
}
function notify(msg){
  if(modal.open){
    let warn=modal.querySelector('.error');
    if(!warn){warn=document.createElement('div');warn.className='error';warn.role='alert';modal.querySelector('.head').after(warn)}
    warn.textContent=msg;modal.scrollTop=0;return
  }
  const el=$('#toast');el.textContent=msg;el.classList.add('show');clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>el.classList.remove('show'),4000)
}
// Bound the whole GET, including the response body. Never replay a write on timeout.
async function timedRead(read){
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),15000);
  try{return await read(controller.signal)}
  catch(err){
    if(controller.signal.aborted)throw Error('读取本机工作台超时，请稍后重试。');
    throw err
  }finally{clearTimeout(timer)}
}
function readState(){
  return timedRead(async signal=>{
    const response=await fetch('api/state',{cache:'no-store',signal,headers:selectionHeaders()});
    const state=await response.json();
    if(!response.ok||!state)throw Error(state?.error||'无法读取记录');
    return state
  })
}
function recovery(title,err){
  disconnected=true;
  $('#root').innerHTML=`<main><section class="panel" role="alert">${head(title)}
    <div class="inner"><p>${esc(err.message)}</p>
      <p>可重新读取记录，或进入任务总控查看其他任务。刷新不会重新派发作业。</p>
      <div class="actions">${btn('reload','重新读取','sync','primary')}${btn('cases-recover','进入任务总控','cases')}
        <a class="btn plain" href="">重新加载页面</a></div>
    </div></section></main>`
}
async function apiAction(action,fields={},revision=db.revision){
  if(action==='step'&&t?.phase===0&&t.modelInputHash)fields={modelInputHash:t.modelInputHash,...fields};
  const headers={'Content-Type':'application/json','x-via-workbench':'1',...selectionHeaders()};
  if(t?.id&&selection==='task/'+t.id&&revision===db.revision){
    const current=db.cases?.find(row=>row.id===t.id);
    if(Number.isSafeInteger(current?.revision)&&current.revision>=0)headers['X-Via-Revision']=String(current.revision)
  }
  const response=await fetch('api/action',{method:'POST',headers,
    body:JSON.stringify({id:t?.id,revision,action,...fields})});
  const result=await response.json();
  if(!response.ok)throw Error(result.error||'无法保存');
  return result
}
async function request(action=null,fields={},success=''){
  if(busy)return;
  busy=true;
  let controlSaved=false;
  try{
    let state;
    if(action&&fields.caseId){
      // The reply describes only the controlled case. Keep the workspace selection.
      await apiAction(action,fields,fields.revision);
      // Keep the dialog open until the refreshed table is ready for the next click.
      controlSaved=true
    }else if(action)state=await apiAction(action,fields);
    if(!state)state=await readState();
    const moved=t?.id!==state.task?.id || db?.board?.id!==state.board?.id || db?.dag?.currentStep!==state.dag?.currentStep ||
      db?.dag?.status!==state.dag?.status || db?.dag?.round!==state.dag?.round;
    showState(state);
    if(action==='select')caseDesk.leave();
    if(modal.open)modal.close();
    if(!render())return;
    if(action && (moved||action==='select'))window.scrollTo(0,0);
    if(state.removalWarning)box('已删记录，文件未全部清理','<p>'+esc(state.removalWarning)+'</p>');
    else if(success)notify(success)
    return state
  }catch(err){
    if(controlSaved){
      if(modal.open)modal.close();
      disconnected=true;
      return notify('任务状态已保存，列表刷新失败。请刷新核对，勿重复提交。')
    }
    if(!db||!rendered)return recovery('无法读取本机工作记录',err);
    notify(err.message)
  }finally{busy=false}
}
const currentNode=()=>db.dag.nodes.find(n=>n.id===db.dag.current);
const verification=()=>t.verification==='reviewed'?(t.signed?'人工签收手改版':'手改版待签收'):t.verification==='native'?'生成版已通过 Validate':t.verification==='digest'?'已核对文件摘要':t.verification==='manual'?'人工登记':'核验来源未记录';
// Build checks are independent of project state. A refresh never happens automatically.
const uiMeta=$('meta[name="via-ui"]');
const releaseValue=v=>/^\d+\.\d+\.\d+(?:[-.][\w.-]+)?$/.test(v||'')?v:'未知';
const uiRelease=releaseValue(uiMeta?.dataset.release),uiFingerprint=uiMeta?.content;
const shellRelease=releaseValue(new URLSearchParams(location.search).get('shell'));
let buildInfo,buildWarning='',checkingVersion;
function versionIssue(info){
  const restart=inDSH?'请完全退出并重新打开 DSH。':'请重启独立工作台服务。';
  if(!info?.disk||!info?.running)return '无法读取版本信息。请核对工作台服务和安装版本。';
  if(info.running.backend!==info.disk.backend||info.running.version!==info.disk.version)
    return '工作台服务仍在运行更新前的代码。'+restart;
  if(inDSH&&(info.hostFingerprint!==info.disk.plugin||info.hostVersion!==info.disk.version))
    return 'DSH 插件和工作台目录的版本不一致。请从目标版本目录重新安装到当前 DSH 配置并重启。';
  if(inDSH&&shellRelease!==info.hostVersion)
    return 'DSH 页面和插件版本不一致。'+restart;
  if(uiFingerprint!==info.ui||uiRelease!==info.running.version)
    return '已打开的页面和当前服务资源不同。请保存表单后重新加载页面。';
  return ''
}
function inspectBuild(){
  if(checkingVersion)return checkingVersion;
  checkingVersion=(async()=>{
    try{
      const status=await timedRead(async signal=>{
        const res=await fetch('api/version',{cache:'no-store',signal});
        buildInfo=res.ok?await res.json():null;
        return res.status
      });
      buildWarning=status===404?(inDSH?'DSH 插件或服务版本较旧。请从新版工作台目录重新安装插件并重启 DSH。':'当前服务不提供版本检查。请确认已更新并重启独立工作台服务。'):versionIssue(buildInfo)
    }catch{buildInfo=null;buildWarning=versionIssue(null)}
    finally{checkingVersion=null}
    const message=$('#build-warning');
    if(message){message.textContent=buildWarning;message.hidden=!buildWarning}
    $('#build-tag')?.classList.toggle('mismatch',!!buildWarning)
  })();
  return checkingVersion
}
function versionText(){
  const stamp=s=>/^[0-9a-f]{12}$/.test(s||'')?s:'未知';
  const running=buildInfo?.running,disk=buildInfo?.disk;
  const rows=[
    '过孔优化工作台 · '+(inDSH?'DSH 插件':'独立模式'),
    '视口尺寸  '+innerWidth+' × '+innerHeight+' px',
    '当前页面  '+uiRelease+' / '+stamp(uiFingerprint),
    '服务资源  '+stamp(buildInfo?.ui),
    '运行服务  '+releaseValue(running?.version)+' / '+stamp(running?.backend),
    '磁盘代码  '+releaseValue(disk?.version)+' / '+stamp(disk?.backend)
  ];
  if(inDSH)rows.push('DSH 页面  '+shellRelease,
    '运行插件  '+releaseValue(buildInfo?.hostVersion)+' / '+stamp(buildInfo?.hostFingerprint),
    '插件源文件  '+stamp(disk?.plugin));
  return rows.join('\n')
}
async function versionDialog(){
  box('工作台版本','<p id="version-result">正在核对页面和服务…</p>');
  const result=$('#version-result');
  await inspectBuild();
  if(!result.isConnected||!modal.open)return;
  result.textContent=buildWarning||'当前页面与服务匹配。请对照另一台机器的版本和指纹。若均相同，请检查窗口宽度及所在任务步骤。';
  result.insertAdjacentHTML('afterend',
    `<textarea id="version-data" aria-label="工作台版本信息" rows="${inDSH?9:6}" readonly>${esc(versionText())}</textarea>
    <div class="actions">${btn('version-copy','复制版本信息','list','primary')}${hasModelEdits()?'':btn('version-reload','重新加载页面','sync')}</div>
    <p id="version-copy-status" role="status">仅包含运行模式、窗口尺寸、版本和指纹，不含本机路径或任务数据。</p>`)
}
async function copyVersion(){
  const el=$('#version-data'),result=$('#version-copy-status');
  el.select();
  try{await navigator.clipboard.writeText(el.value);result.textContent='版本信息已复制。'}
  catch{result.textContent='请按 Ctrl+C 复制选中的版本信息。'}
}

// Show local admission budgets and the last known JobQueue states. Never poll the Master from the browser.
function updateQueue(){
  const panel=$('#case-queue'),q=db.queue;
  panel.hidden=!q;
  if(!q)return;
  const {limits={},used={},entries=[],jobs=[]}=q;
  const resources=[['build','建模'],['solve','求解'],['cores','CPU 核'],['memoryGB','内存 GB'],['licenses','许可']];
  $('#queue-budget').innerHTML=resources.map(([key,label])=>
    `<span>${label} <b>${esc(used[key]??'—')} / ${esc(limits[key]??'—')}</b></span>`).join('');

  const names=new Map(db.cases.map(x=>[x.id,x.name]));
  const identity=id=>`<strong>${esc(names.get(id)||'未找到任务')}</strong> <code>${esc(id)}</code>`;
  let waiting=0,alerts=0;
  const reservations=entries.map(x=>{
    const pending=x.state==='waiting';
    if(pending)waiting++;
    if(!pending&&x.reason)alerts++;
    const state=pending?'排队第 '+waiting+' 位':x.state==='active'?'占用中':x.state;
    return `<li><div>${tag(x.kind==='build'?'建模':'求解')}${tag(state,pending||x.reason?'amber':'green')}${identity(x.id)}</div>
      ${x.reason?`<p>${esc(x.reason)}</p>`:''}</li>`
  }).join('');
  const states=new Map([
    ['WAITING','等待资源'],['DISPATCHING','派发中'],['UNKNOWN','失联待核对'],['QUEUED','已接收 · 排队中'],
    ['DISPATCHED','已分配'],['RUNNING','执行中'],['STAGE_OUT','结果回传中'],['RECONCILING','核对中 · 仍占用名额'],
    ['SUCCEEDED','成功'],['FAILED','失败'],['CANCELLED','已取消'],['WITHDRAWN','已撤回']
  ]);
  const live=jobs.filter(j=>!j.closed).length;
  const records=jobs.map(j=>{
    const warning=['UNKNOWN','RECONCILING','FAILED'].includes(j.state)||!states.has(j.state)||j.state==='SUCCEEDED'&&!j.fetched;
    if(warning&&!j.closed)alerts++;
    const mode=j.mode==='mock'?tag('模拟 · mock'):j.mode==='real'?tag('真实 · real','real'):tag('模式未知','amber');
    const status=tag(states.get(j.state)||j.state||'状态未知',warning?'amber':j.state==='SUCCEEDED'?'green':'');
    const result=j.fetched?'已取回':j.state==='SUCCEEDED'?'待取回核验':'';
    const updated=j.updated?'更新于 '+String(j.updated).replace('T',' ').slice(0,19):'';
    return `<li><div>${mode}${status}${j.closed?tag('已结束'):''}<b>${j.jobId==null?'暂无作业号':'#'+esc(j.jobId)}</b>${identity(j.id)}</div>
      <p>版本 ${esc(j.version||'—')} · 意图 <code>${esc(j.intentId||'—')}</code></p>
      ${result||j.detail||updated?`<p>${esc([result,j.detail,updated].filter(Boolean).join(' · '))}</p>`:''}</li>`
  }).join('');
  $('#queue-overview').innerHTML=[
    q.runner?.state==='running'?tag('优化调度中','green'):q.runner?.state==='failed'?tag('调度异常','amber'):'',
    waiting?tag('本机排队 '+waiting,'amber'):'',
    q.configured||live?'JobQueue 在途 '+live+' 项':q.error?'JobQueue':'JobQueue 未配置',
    alerts?tag(alerts+' 项待关注','amber'):'',
    q.error?tag('读取异常','amber'):'',
    disconnected?tag('已断开 · 显示上次记录','amber'):''
  ].join('');
  const offsets=['#queue-reservations','#queue-jobs'].map(id=>[id,$(id)?.scrollTop]);
  $('#queue-info').innerHTML=`
    ${q.error?`<div class="case-error" role="alert">${esc(q.error)}</div>`:''}
    <section><h2>本机资源 <small>申报合计 / 工作台预算</small></h2>
      <p>CPU、内存按同类核算，求解申报峰值不阻挡建模；并发数与许可跨类共享。预算修改即时生效。</p>
      ${waiting?'<p>按申请时间编号，资源满足后可执行。</p>':''}
      ${reservations?`<ul id="queue-reservations">${reservations}</ul>`:!q.error?'<p>暂无占用或排队任务</p>':''}</section>
    <section><h2>JobQueue <small>只读${jobs.length>live?' · 含最近结束的 '+(jobs.length-live)+' 项':''}</small></h2>
      ${q.configured?'<p>这里显示本机记录，远端状态由调度器同步。</p>':!q.error?'<p>未配置 JobQueue，仍可使用本机建模。</p>':''}
      ${records?`<ul id="queue-jobs">${records}</ul>`:q.configured&&!q.error?'<p>暂无作业</p>':''}</section>`;
  for(const [id,offset] of offsets)if(offset&&$(id))$(id).scrollTop=offset
}
function resultNote(id,best=false){
  const s=id&&db.resultStorage?.[id];
  if(!s)return '';
  const note={kept:'本机保留完整结果',removed:best?'重评选中的是已清理版本，交付前需重新取得结果':'本机仅保留记录',
    protected:'文件受保护，待核对',pending:'本机待回收'}[s.state];
  const staging={acknowledged:'服务端暂存已回收',unconfirmed:'服务端回执待核对',pending:'服务端待确认'}[s.staging];
  return `<p>${esc([note,staging,s.detail].filter(Boolean).join(' · '))}${s.state==='kept'?'　<code>'+esc(s.folder)+'</code>':''}</p>`
}
// The optimization plan keeps its starting revision even as the underlying case advances.
const optimizationDesk=(()=>{
  const picks=new Map(),limit=3;
  const states=new Map([['ready','待分派'],['requested','已请求'],['running','执行中'],['completed','已完成'],
    ['blocked','受阻'],['failed','失败'],['paused','已暂停']]);
  const execution=mode=>mode==='parallel'?'子 Agent 并发':mode==='serial'?'单会话串行':'待选择';
  const kind=mode=>mode==='real'?'真实 · real':mode==='mock'?'模拟 · mock':'模式未知';
  const plans=()=>Array.isArray(db.optimizations)?db.optimizations:[];
  const ready=x=>x.state==='ready'&&!x.ownerId&&!x.rootId&&!x.execution&&!!x.runId&&
    Number.isSafeInteger(x.revision)&&['mock','real'].includes(x.mode);
  const status=x=>x.state==='completed'&&!x.settled||x.state==='ready'&&!ready(x)?'pending':x.state;
  const key=x=>JSON.stringify([x.id,x.revision,x.runId,x.mode]);
  const selected=x=>ready(x)&&picks.get(x.id)===key(x);
  function page(){
    return `<details id="case-optimizations" class="panel" hidden>
      <summary><strong>多案例优化</strong><span id="opt-overview" role="status"></span>${icon('down')}</summary>
      <div id="opt-toolbar">
        <p>勾选 1–${limit} 项已授权计划，选择执行方式后核对 DSH 指令。并发需开启团队协作。</p>
        <div class="actions"><span id="opt-count" role="status"></span>${btn('opt-clear','清空勾选','','plain')}
          ${btn('opt-parallel',execution('parallel'),'cases','chosen')}${btn('opt-serial',execution('serial'),'list','chosen')}</div>
      </div>
      <div id="opt-list"></div>
    </details>`
  }
  function delivery(x){
    const dbValue=v=>Number.isFinite(v)?Number(v.toFixed(3))+' dB':'—';
    return `<div class="opt-delivery">
      <p>执行方式 · ${execution(x.execution)}　计划 <code>${esc(x.runId)}</code></p>
      <p>根会话 <code>${esc(x.rootId||'—')}</code>　执行会话 <code>${esc(x.ownerId||'—')}</code></p>
      <strong>${x.mode==='mock'?'模拟记录 · 不作真实交付':'交付清单'}</strong>
      ${x.bestOnly?`<p>已评轮次仅保留最佳版的完整结果 · ${x.purgeStaging?'已授权回收落选轮的服务端暂存':'不清理服务端暂存'}</p>`:''}
      ${btn('report','导出优化报告','','plain')}
      ${(x.rounds||[]).map((r,i)=>`<div>
        <b>${esc(r.version)}</b> · 作业 ${r.jobId==null?'—':'#'+esc(r.jobId)} · 主频段 ${dbValue(r.main)} · 高频段 ${dbValue(r.high)} · ${esc(r.decision||'待判定')}
        <p>曲线摘要 <code>${esc(r.curveHash||'—')}</code></p>
        <p>工程摘要 <code>${esc(r.projectHash||'—')}</code></p>
        ${resultNote(r.intentId)}
        ${plotButton(i)}
      </div>`).join('')||'<p>暂无轮次记录</p>'}
    </div>`
  }
  function row(x,name,expanded){
    const state=status(x),warning=['blocked','failed','paused','pending'].includes(state);
    return `<article data-plan="${esc(x.id)}">
      <input type="checkbox" aria-label="勾选优化 ${esc(x.id)} · ${kind(x.mode)}" ${ready(x)&&!disconnected?'':'disabled'} ${selected(x)?'checked':''}>
      <details data-run="${esc(key(x))}" ${expanded?'open':''}>
        <summary>
          <span><strong>${esc(name||x.id)}</strong> <code>${esc(x.id)} · r${esc(x.revision)}</code></span>
          ${tag(kind(x.mode),x.mode==='real'?'real':'')}
          ${tag(state==='pending'?'待核对':states.get(state)||state,warning?'amber':state==='completed'?'green':'')}
          ${warning?tag(x.settled?'已结算':'未结算','amber'):''}
          <span>试调 ${esc(x.used)} / ${esc(x.limit)} 轮 · 保留版 ${esc(x.best||'—')}</span>
          <span class="opt-more">详情${icon('down')}</span>
          <span class="opt-stage${warning?' warn':''}">${esc([x.stage,x.detail].filter(Boolean).join(' · '))}</span>
        </summary>
        ${delivery(x)}
      </details>
    </article>`
  }
  function count(){
    $('#opt-count').textContent=`已选 ${picks.size} / ${limit} 项`;
    $('[data-action="opt-clear"]').hidden=!picks.size;
    for(const mode of ['parallel','serial'])
      $('[data-action="opt-'+mode+'"]').disabled=disconnected||!picks.size||picks.size>limit
  }
  function update(){
    const panel=$('#case-optimizations'),items=plans();
    panel.hidden=!Array.isArray(db.optimizations);
    for(const id of picks.keys())if(!items.some(x=>x.id===id&&selected(x))){
      picks.delete(id);
      notify('优化计划已变化，已取消对应勾选。')
    }
    if(panel.hidden)return;
    $('#opt-overview').innerHTML=disconnected?'已断开 · 显示上次记录':!items.length?'暂无授权计划 · 查看准备步骤':
      ['real','mock'].map(mode=>{
        const group=items.filter(x=>x.mode===mode);
        const total=(label,...keys)=>{
          const n=group.filter(x=>keys.includes(status(x))).length;
          return n?label+' '+n:''
        };
        const counts=[total('待分派','ready'),total('已请求','requested'),total('执行中','running'),
          total('已完成','completed'),total('待关注','blocked','failed','paused','pending')].filter(Boolean);
        return group.length?`<span>${tag(kind(mode),mode==='real'?'real':'')} ${counts.join('　')}</span>`:''
      }).join('');
    $('#opt-toolbar').hidden=!items.some(ready);
    const open=new Set(Array.from(document.querySelectorAll('#opt-list details[open]'),d=>d.dataset.run));
    const names=new Map(db.cases.map(x=>[x.id,x.name]));
    $('#opt-list').innerHTML=items.map(x=>row(x,names.get(x.id),open.has(key(x)))).join('')||
      '<p>请工程师在本机用 <code>optimizer.py authorize</code> 配置已审工程和候选方案，逐案授权后刷新。此处不会启动真实求解。</p>';
    count()
  }
  function bind(){
    $('#opt-list').onchange=e=>{
      const x=plans().find(x=>x.id===e.target.closest('[data-plan]').dataset.plan);
      if(!x||!ready(x)||disconnected)return update();
      if(!e.target.checked)picks.delete(x.id);
      else if(picks.size>=limit){
        e.target.checked=false;
        return notify(`每批最多选择 ${limit} 项优化计划。`)
      }else picks.set(x.id,key(x));
      count()
    }
  }
  function click(mode){
    if(mode==='clear'){picks.clear();return update()}
    const available=new Map(plans().filter(selected).map(x=>[x.id,x]));
    const chosen=Array.from(picks.keys(),id=>available.get(id)).filter(Boolean);
    if(disconnected||!chosen.length||chosen.length!==picks.size||chosen.length>limit||!['parallel','serial'].includes(mode))return update();
    const targets=chosen.map(({id,revision})=>({id,revision}));
    const prompt=`请在 DSH 根会话中按各案已授权计划执行优化（${execution(mode)}）。
仅调用一次 via_workbench_optimize({action:"dispatch",mode:"${mode}",cases:${JSON.stringify(targets)}})，禁止使用其他工具。
根会话不得另行创建子会话、改派或重试，不得代为批准、签收或启动未授权作业。工具不可用或状态不明时停止并报告。
逐案按 ID 报告模式、状态、试调轮数、保留版、交付证据和异常。模拟结果不得作为真实交付。`;
    const review=chosen.map((x,i)=>pair((i+1)+'. '+kind(x.mode),x.id+' · r'+x.revision)).join('');
    handoffBox('多案例优化 · '+execution(mode),prompt,
      '<p>请核对任务 ID、计划起始版本和模式。真实计划可按授权启动作业。</p>'+review,'DSH')
  }
  return {page,bind,update,click,clear:()=>picks.clear()}
})();
// Local navigation and checked IDs are deliberately separate from db.task.
// Pin the checked revision so an edited case has to be checked again.
const caseDesk=(()=>{
  let active=false,filter='all';
  const teamLimit=3;
  const picks=new Map();
  const eligible=x=>x.phase===0&&x.mode==='active'&&x.readyToBuild===true&&
    !x.owner&&!x.pending&&!x.running&&!x.error;
  const filters=[
    ['all','全部',()=>true],['ready','可分派',eligible],['owned','已认领',x=>!!x.owner],
    ['busy','在途',x=>x.running||x.pending],['review','待审模',x=>x.phase===1],
    ['paused','已暂停',x=>x.mode==='paused'],['manual','人工接手',x=>x.mode==='manual'],
    ['error','异常',x=>!!x.error],['archive','已归档',x=>x.phase===5]
  ];
  const matches=(x,query)=>[x.id,x.name,x.systemName,x.project,x.refdes,x.interface,x.p,x.n,x.owner,x.version,x.best,x.boardId]
    .some(s=>String(s??'').toLowerCase().includes(query));
  function page(){
    return `<main id="case-center">
      <div class="case-heading"><div><h1>任务总控</h1><p>勾选建模任务，在 DSH 开启团队协作。每批 1–${teamLimit} 项，每个子会话负责一项。</p></div>
        <div class="actions">${btn('reload','刷新','sync','plain')}${btn('queue-settings','JobQueue 配置','settings')}${btn('cases-dispatch','手动分派','list')}${btn('cases-team','交给 DSH 团队','cases','primary')}</div></div>
      <details id="case-queue" class="panel" hidden>
        <summary><strong>资源与队列</strong><span id="queue-budget"></span><span id="queue-overview"></span>${icon('down')}</summary>
        <div id="queue-info"></div>
        <div class="jq-tools"><span>连接服务器，查看在线 Worker 和本机并发预算</span>${btn('queue-settings','配置与测试','settings')}</div>
      </details>
      ${optimizationDesk.page()}
      <section class="panel">
        <div class="case-filters" role="group" aria-label="按状态筛选"></div>
        <div class="case-tools">
          <label>${icon('search')}<input id="case-query" type="search" autocomplete="off" placeholder="搜索任务名称、项目、ID、器件、网络或负责人" aria-label="搜索任务"></label>
          <span id="case-count" role="status"></span>${btn('cases-clear','清空勾选','','plain')}
        </div>
        <div class="case-grid case-labels" aria-hidden="true"><span>项目 / 任务</span><span>器件端 / 差分网络</span><span>阶段 / 负责人</span><span>试调 / 保留版</span><span>操作</span></div>
        <div id="case-list"></div>
      </section>
      <p class="case-foot">每 5 秒同步本机记录。暂停或接手会撤销认领，正在执行的外部作业不会停止。</p>
    </main>`
  }
  function row(x){
    const ready=eligible(x),archived=x.phase===5,paused=x.mode!=='active';
    const action=(op,label,cls='plain')=>btn('cases-'+op,label,'',cls);
    const badges=[
      archived?tag('已归档'):paused?tag(x.mode==='manual'?'人工接手':'已暂停','amber'):'',
      x.running&&x.error?tag('需核对','amber'):x.running?tag(x.cutting?'裁剪中':'建模中','live'):'',x.pending?tag('作业在途','live'):'',
      ready?tag('可分派','green'):'',
      !paused&&x.phase===0&&!x.readyToBuild&&!x.owner&&!x.pending&&!x.running&&!x.error?tag('待准备 · 打开补齐'):'',
      x.phase===1&&!paused?tag('待审模','amber'):''
    ].join('');
    const owner=x.mode==='manual'?'工程师':x.owner||(!archived?'未认领':'—');
    return `<article class="case-grid case-item${picks.has(x.id)?' picked':''}" data-case="${esc(x.id)}">
      <div class="case-name">
        <input type="checkbox" aria-label="勾选 ${esc(x.name)} · ${esc(x.id)}" ${ready?'':'disabled'} ${picks.has(x.id)?'checked':''}>
        <div><small>${esc(x.project||'—')}</small>
          <div class="case-title"><strong>${esc(x.name)}</strong></div>
          ${x.systemName&&x.systemName!==x.name?`<small class="system-name">系统名称　${esc(x.systemName)}</small>`:''}
          <code>${esc(x.id)}</code></div>
      </div>
      <div class="case-target"><strong>${esc([x.refdes,x.interface].filter(Boolean).join(' · ')||'—')}</strong>
        <code>P　${esc(x.p||'—')}</code><code>N　${esc(x.n||'—')}</code></div>
      <div class="case-phase"><strong>${esc(x.stage)}</strong><small>${icon('user')}${esc(owner)}</small>
        ${badges?`<div>${badges}</div>`:''}</div>
      <div class="case-history"><strong>${x.used==null?'—':esc(x.used)+' 轮'}</strong>
        <small>保留版　${esc(x.best||'—')}</small><small>当前版　${esc(x.version||'—')}</small></div>
      <div class="case-actions">${action('open','打开','chosen')}${archived?'':paused?action('resume','恢复'):action('pause','暂停')+action('manual','接手')}</div>
      ${x.error?`<div class="case-error">异常 · ${esc(x.error)}</div>`:''}
    </article>`
  }
  function count(){
    const shown=document.querySelectorAll('#case-list article').length;
    const over=picks.size>teamLimit;
    $('#case-count').textContent=`显示 ${shown} 项 · 已选 ${picks.size} 项`+(over?` · 团队每批最多 ${teamLimit} 项，可手动分派`:'');
    $('[data-action="cases-clear"]').hidden=!picks.size;
    $('[data-action="cases-team"]').disabled=!picks.size||over;
    $('[data-action="cases-dispatch"]').disabled=!picks.size
  }
  function rows(){
    const query=$('#case-query').value.trim().toLowerCase();
    const test=filters.find(([key])=>filter===key)[2];
    const visible=db.cases.filter(x=>test(x)&&matches(x,query));
    const empty=db.cases.length?'没有匹配的任务，请调整搜索词或状态。':'还没有任务。请返回工作台导入源板或登记局部工程。';
    $('#case-list').innerHTML=visible.map(row).join('')||`<p class="case-empty">${empty}</p>`;
    count()
  }
  function update(){
    const selected=db.cases.filter(x=>picks.has(x.id)&&picks.get(x.id)===x.revision&&eligible(x));
    if(selected.length!==picks.size){
      picks.clear();
      for(const x of selected)picks.set(x.id,x.revision);
      notify('部分任务已变化，已取消对应勾选。请重新核对。')
    }
    if(!disconnected)$('.local').innerHTML='<i></i>本机工作区';
    updateQueue();
    optimizationDesk.update();
    $('.case-filters').innerHTML=filters.map(([key,label,test])=>{
      const n=db.cases.filter(test).length;
      return `<button type="button" data-action="cases-filter" data-filter="${key}" class="${key==='error'&&n?'has-errors':''}" aria-pressed="${key===filter}">${label}<b>${n}</b></button>`
    }).join('');
    rows()
  }
  function bind(){
    optimizationDesk.bind();
    $('#case-query').oninput=rows;
    $('#case-list').onchange=e=>{
      const item=e.target.closest('[data-case]'),x=db.cases.find(x=>x.id===item.dataset.case);
      if(!x||!eligible(x))return rows();
      if(e.target.checked)picks.set(x.id,x.revision);else picks.delete(x.id);
      item.classList.toggle('picked',e.target.checked);
      count()
    };
    update()
  }
  function teamPrompt(targets){
    const cases=JSON.stringify(targets);
    return `请在 DSH 总控会话中使用原生团队协作。若未开启团队协作或工具不可用，请停止并提示我。
仅调用一次 via_workbench_team({action:"dispatch",cases:${cases}})，每个子会话只在工作副本建模到 Validate。禁止求解、签收或代交回执。
随后用相同的任务和版本调用 via_workbench_team({action:"status",cases:${cases}}) 对账，逐项汇报进度与异常。只有工作台的工程回执与待审模状态一致才算完成。若超时、部分失败或状态不明，只查状态，禁止重派。`
  }
  function prompt(targets){
    return `请在 DSH 总控会话里仅为这些任务 ID 和版本分工 ${JSON.stringify(targets)}。
先用 via_workbench_cases({action:"list"}) 逐项核对，只给版本未变化且仍可分派的每个 ID 安排一个独立子 Agent，转交对应的 id、revision 和下列步骤。不得按名称或页面当前任务定位。总控只跟踪并按 ID 汇总负责人、验证报告和异常，不代交回执。
每个子 Agent 只处理分给自己的一个 ID，按以下顺序执行。
1. 用 via_workbench_cases({action:"list"}) 核对本案 revision，若与分派时不同则停止并回报。以自己的唯一名称为 owner，调用 via_workbench_cases({action:"claim",id,revision,owner})。未认领成功只能查看并回报，禁止替换目标。
2. 认领后重新调用 via_workbench_status({id})。核对目标、参数和副本，仅当 nativePlan.available 为真时，使用此次返回的新 id、revision、modelInputHash 调用一次 via_workbench_build({id,revision,modelInputHash})。只在工作副本建模到 Validate。
3. 重新调用 via_workbench_status({id})，核对工程重开、Validate 和回执，报告 .aedt 路径和证据。验证完成后用最新本案版本调用 via_workbench_cases({action:"release",id,revision})。
遇到冲突、异常、暂停或在途作业，停止并报告。超时先核实状态，禁止自动重试、重复登记或在作业未明时释放。禁止代替人工审模、审批、确认配置或启动求解。`
  }
  function dispatch(team){
    const chosen=db.cases.filter(x=>eligible(x)&&picks.has(x.id)&&picks.get(x.id)===x.revision);
    if(!chosen.length||chosen.length!==picks.size)return update();
    if(team&&chosen.length>teamLimit)return notify(`团队每批最多 ${teamLimit} 项。请减少勾选或使用手动分派。`);
    const targets=chosen.map(({id,revision})=>({id,revision}));
    const summary=chosen.map(x=>pair([x.name,x.refdes].filter(Boolean).join(' · '),x.id+' · r'+x.revision)).join('');
    if(team)return handoffBox('交给 DSH 团队 · '+chosen.length+' 项',teamPrompt(targets),
      '<p>请在 DSH 总控会话开启团队协作，核对全部勾选项（含筛选隐藏项）。仅建模到 Validate。</p>'+summary,'DSH');
    box('DSH 分派指令 · '+chosen.length+' 项',
      '<p>请核对全部勾选项，包括筛选隐藏的任务。复制后粘贴到 DSH 总控会话，工作台不会自动发送。</p>'+
      summary+
      `<textarea id="case-prompt" readonly rows="8" aria-label="分派指令">${esc(prompt(targets))}</textarea>
      <div class="actions">${btn('cases-copy','复制分派指令','list','primary')}<span id="case-copy-status" role="status"></span></div>`)
  }
  async function copy(){
    const el=$('#case-prompt'),status=$('#case-copy-status');
    el.select();
    try{await navigator.clipboard.writeText(el.value);status.textContent='已复制，尚未发送。'}
    catch{status.textContent='请按 Ctrl+C 复制选中的指令。'}
  }
  function control(op,id){
    const x=db.cases.find(x=>x.id===id);
    if(!x)return notify('任务已变化，请刷新。');
    const resume=op==='resume',required=op==='manual'||resume&&x.mode==='manual';
    const title={pause:'暂停后续',manual:'工程师接手',resume:'恢复工作'}[op];
    const label={pause:'暂停原因（选填）',manual:'交接说明',resume:required?'接手期间的变更与复核结果':'复核说明（选填）'}[op];
    const automatic=t?.id===id&&db.baselinePlan?.automatic;
    const hint=automatic?(resume?'恢复后可续办原自动流程。':op==='manual'?'接手后再恢复，可手动处理。':'暂停保留自动进度。')+
      '已提交的外部作业不会自动停止。':resume?'请核对最新模型和配置。恢复后需重新认领。':'暂停后续登记并撤销原认领。不会终止正在执行的原生进程或外部作业。';
    box(title,pair('任务',x.name)+pair('任务 ID',x.id)+(x.owner?pair('负责人',x.owner):'')+
      (x.running||x.pending?'<div class="banner">有在途作业，请先核对工作目录、进程与回执。</div>':'')+
      '<p>'+hint+'</p>'+
      area(label,'detail',required),title,op);
    const form=$('#form');
    form.dataset.caseId=id;
    form.dataset.revision=String(x.revision)
  }
  function submit(form,detail){
    const {caseId,revision,op}=form.dataset;
    if(form.elements.detail.required&&!detail.trim())return notify('请填写交接或复核说明。');
    return request(op,{id:caseId,caseId,revision:Number(revision),detail:detail.trim()},'任务状态已更新')
  }
  function leave(){active=false;picks.clear();optimizationDesk.clear();filter='all'}
  function click(op,button){
    if(op==='recover'){
      active=true;
      if(!Array.isArray(db?.cases))return request();
      return render()
    }
    if(op==='toggle'){
      if(active)leave();else active=true;
      render();window.scrollTo(0,0);return
    }
    if(op==='filter'){
      filter=button.dataset.filter;
      for(const el of document.querySelectorAll('[data-filter]'))el.setAttribute('aria-pressed',String(el===button));
      return rows()
    }
    if(op==='clear'){picks.clear();return rows()}
    if(op==='dispatch'||op==='team')return dispatch(op==='team');
    if(op==='copy')return copy();
    const id=button.closest('[data-case]').dataset.case;
    if(op==='open')return request('select',{id});
    return control(op,id)
  }
  return {get active(){return active},page,bind,update,leave,click,control,submit}
})();
function frame(){
  const top=`<header><div class="brand"><i>${icon('logo')}</i><b>过孔优化工作台</b><button id="build-tag" class="${buildWarning?'mismatch':''}" type="button" title="核对页面和服务版本" aria-label="工作台版本 ${esc(uiRelease)}" data-action="version">v${esc(uiRelease)}</button><span>HFSS 3D Layout</span></div>
    <div class="actions"><span class="local"><i></i>本机工作区</span>${caseDesk.active?btn('cases-toggle','返回工作台','arrow'):
      (Array.isArray(db.cases)?btn('cases-toggle','任务总控','cases'):'')+
      (t||db.board?btn('boards-home','项目首页','logo'):btn('reload','刷新','sync'))}</div></header>
    <div id="build-warning" role="alert" ${buildWarning?'':'hidden'}>${esc(buildWarning)}</div>`;
  if(caseDesk.active)return top+caseDesk.page();
  if(!t)return top+boards.home();
  const sidebar=`<div class="layout"><aside>
    <div class="eyebrow">当前任务</div><div class="selectbox"><select aria-label="切换任务" title="${esc(t.name)}" id="tasks">${db.tasks.map(x=>`<option value="${esc(x.id)}" ${x.id===t.id?'selected':''}>${esc(boards.taskLabel(x))}</option>`).join('')}</select>${icon('down')}</div>
    <div class="sub">${esc([t.refdes,t.interface,t.version].filter(Boolean).join('  /  '))}</div>
    ${db.owner?`<div class="case-owner">${icon('user')}负责人 · ${esc(db.owner)}</div>`:''}`;
  if(t.storageError)return top+sidebar+`</aside><main id="content"><section class="panel">
    ${head('项目目录不可用',btn('reload','刷新','sync'))}
    <div class="inner"><div class="banner" role="alert">${esc(t.storageError)}</div>
      ${pair('项目',t.project)+pair('项目目录',t.projectPath)}
      <p>请检查项目路径、磁盘连接和访问权限，恢复后刷新。也可以切换任务或返回项目首页。</p>
      ${btn('deleteTask','删除任务','trash','danger')}
    </div></section></main></div>`;
  const current=currentNode().phase;
  return top+sidebar+`
    <div class="rule"></div><div class="eyebrow">任务资料</div>
    ${btn('details','模型与端口','board','flat')+btn('history','工作记录','clock','flat')+btn('handoff','交给 '+agentName,'list','flat')+reportButton('flat')+btn('export','导出记录','save','flat')}
    <div class="asidefoot">${esc(t.id)}<br>本地记录 · 求解须先授权</div></aside><main id="content">
    ${boards.origin()}
    <div class="row crumb"><div class="task-target"><strong>${esc([t.refdes,t.interface,t.route&&t.route+' 出线'].filter(Boolean).join(' · '))}</strong>
      <code>${esc([t.p,t.n].filter(Boolean).join(' / '))}</code></div>
    <div class="actions">${btn('reload','刷新','sync','plain')}${btn('note','备注','edit','plain')}</div></div>
    <div class="row title"><div><h1>${['初始模型建立','工程师审模','优化配置预检','第 0 轮基线','逐轮优化','交付归档'][current]}</h1>
    ${t.signed?tag(t.signed+' 已签收 · '+verification(),'green'):''}${tag(stageStatus(),t.mode==='active'?'':'amber')}</div>
    <div class="actions">${canBack()?btn('back','上一步','arrow'):''}${current===5?'':t.mode!=='active'?btn('resume','恢复工作','play','primary'):btn('pause','暂停','pause')+btn('manual','接手','user')}${btn('handoff','交给 '+agentName,'list','compactHandoff')}${btn('menu','更多','more')}</div></div>
    ${inDSH?'<div id="task-chat-slot"></div>':''}
    ${window.viaDag(db.dag,esc,icon,!t.boardId||t.steps.length>0)}
    ${versionSummary()}
    ${tdrPanel(db.tdrPlan)}
    ${t.mode!=='active'&&current!==5&&!localInterruption()?`<div class="banner">${esc(stageStatus())}，恢复前只读。工作台不控制外部求解器。</div>`:''}
    ${directionBanner()}
    ${t?.phase>=4?'<div class="actions">'+btn('memory','本案优化记忆','list')+'</div>':''}
    ${renderPage()}
    <section class="panel latest">${head('工作记录',btn('history','全部记录','clock','plain'))}${history(3)}</section>
    </main></div>`
}
function directionBanner(){
  const ctx=db.dag?.trialContext;
  if(!ctx)return '';
  if(!ctx.active)return ctx.direction?`<div class="banner">指定方向 · ${esc(ctx.direction)}</div>`:'';
  const source=ctx.baseVersion||'出发版未记录';
  const path=ctx.version?source+' → '+ctx.version:'从 '+source+' 出发';
  return `<div class="banner">${esc(['本轮试调',path,ctx.geometry||ctx.direction].filter(Boolean).join(' · '))}</div>`
}
function stageStatus(){
  if(t.phase===5)return '已归档';
  if(t.mode==='manual')return '工程师接手';
  if(t.mode==='paused')return '已暂停';
  if(localInterruption())return '本机求解中断';
  if(db.baselinePlan?.automatic)return '自动优化';
  if(t.intent?.queueManaged)return 'JobQueue 待核对';
  if(t.intent)return '待核对派发';
  if(t.submission)return t.trial.length===4?'待判定':'已提交';
  if(t.stale && db.dag.current==='config')return '待复核配置';
  return ['第 '+(t.steps.length+1)+' / 7 步','等待审模',c.ready?'待确认':c.preview?'待导入配置':'有待补项','待跑基线','已用 '+t.used+' 轮'][currentNode().phase]
}
let dshChat={ready:false,inChat:false,embeddedRight:false,boundTaskId:null},chatReqSeq=0,chatPending=new Map();
// Keep drafts in this tab only. Never carry a prompt over to a different task.
const chatDrafts=new Map(),chatSending=new Set();
function taskChatSection(){
  if(!inDSH||!t||!dshChat.ready)return '';
  if(dshChat.embeddedRight&&dshChat.boundTaskId===t.id)return '';
  if(dshChat.inChat&&dshChat.boundTaskId===t.id){
    return `<div class="task-chat-strip bound" role="status"><span class="task-chat-dot"></span><strong>已直连本任务专属对话</strong><span>可直接在左侧对话，无需手填任务 ID 或交接令牌。</span></div>`
  }
  const bindBtn=dshChat.inChat&&!dshChat.embeddedRight&&!dshChat.boundTaskId?btn('bind-current-chat','绑定当前对话','check'):'';
  const openLabel=dshChat.inChat?'切换到本任务专属对话':'展开本任务对话';
  return `<form class="task-chat-bar" id="task-chat-form" autocomplete="off">
    <input name="prompt" type="text" maxlength="8192" aria-label="本任务消息" placeholder="询问本任务，例如分析 T08 回损">
    <button type="submit" class="btn primary">直接发送</button>
    ${btn('open-task-chat',openLabel,'edit')}
    ${bindBtn}
  </form>`
}
function updateTaskChat(){
  if(!inDSH||caseDesk.active||!t)return;
  const slot=$('#task-chat-slot');
  if(!slot)return;
  slot.innerHTML=taskChatSection();
  const form=$('#task-chat-form');
  if(!form)return;
  const id=t.id,input=form.elements.namedItem('prompt'),submit=form.querySelector('[type=submit]');
  input.value=chatDrafts.get(id)||'';
  input.oninput=()=>input.value?chatDrafts.set(id,input.value):chatDrafts.delete(id);
  submit.disabled=chatSending.has(id);
  form.onsubmit=async e=>{
    e.preventDefault();
    if(chatSending.has(id)||t?.id!==id)return;
    const draft=input.value,text=draft.trim();
    if(!text)return sendToTaskChat({send:false});
    chatDrafts.set(id,draft);
    chatSending.add(id);
    submit.disabled=true;
    try{
      const res=await sendToTaskChat({prompt:text,send:true});
      if(res?.ok&&res.sent&&chatDrafts.get(id)===draft){
        chatDrafts.delete(id);
        const current=t?.id===id&&$('#task-chat-form')?.elements.namedItem('prompt');
        if(current&&current.value===draft)current.value='';
      }
    }finally{
      chatSending.delete(id);
      const button=t?.id===id&&$('#task-chat-form')?.querySelector('[type=submit]');
      if(button)button.disabled=false;
    }
  }
}
function sendToTaskChat({prompt='',send=false}={}){
  if(!inDSH||!t||!dshChat.ready)return notify('当前环境不支持直连任务对话。');
  const requestId='tc-'+(++chatReqSeq);
  return new Promise(resolve=>{
    chatPending.set(requestId,{resolve,id:t.id});
    window.parent.postMessage({
      type:'hfss-via-task-chat',requestId,taskId:t.id,taskName:t.name,
      cwd:t.directory||t.projectPath||'',prompt,send
    },location.origin);
  });
}
function bindCurrentChat(){
  if(!inDSH||!t||!dshChat.inChat)return;
  const requestId='tc-'+(++chatReqSeq);
  return new Promise(resolve=>{
    chatPending.set(requestId,{resolve,id:t.id});
    window.parent.postMessage({
      type:'hfss-via-bind-session',requestId,taskId:t.id,taskName:t.name
    },location.origin);
  });
}
function cleanBoundPrompt(prompt){
  return String(prompt||'').replace(/先调用 via_workbench_status\(\{"handoff":"[^"]*"\}\)，后续只用 via_workbench_status\(\{\}\) 复查原任务/g,
    '本对话已自动绑定该任务，直接调用 via_workbench_status({}) 读取并复查本任务。省略 handoff，严禁传 "{}" 或空串。任务级 caseRevision 与工作区级 workspaceRevision 不可混用');
}
function render(){
  try{renderFrame();rendered=true;return true}
  catch(err){recovery('工作台页面显示失败',err);return false}
}
let antipadTimer=null,antipadFetching=false;
function previewLayers(){
  return (t?.layers?.length?t.layers:db?.antipadLayers)||[]
}
function diagramSection(){
  if(previewLayers().length)return '<section class="panel" id="diagram"></section>';
  const st=db?.antipadPreview?.state;
  if(['pending','loading','error','empty'].includes(st))return '<section class="panel" id="diagram"></section>';
  return ''
}
function pollAntipad(force=false){
  const taskId=t?.id;
  if(!taskId||antipadFetching)return;
  if(antipadTimer){clearTimeout(antipadTimer);antipadTimer=null}
  antipadFetching=true;
  if(force&&db?.antipadPreview){
    db.antipadPreview={...db.antipadPreview,state:'loading',message:'正在重新从签收模型提取反焊盘逐层几何…'};
    if($('#diagram'))window.renderViaGeometryStatus?.($('#diagram'),db.antipadPreview);
  }
  apiAction('antipadPreview',{id:taskId,force}).then(res=>{
    if(t?.id!==taskId)return;
    db.antipadPreview={state:res.state,available:res.available,count:res.count,message:res.message||''};
    if(res.state==='ready'&&Array.isArray(res.layers)&&res.layers.length){
      db.antipadLayers=res.layers;
      if(res.antipadPlots)db.antipadPlots={...(db.antipadPlots||{}),...res.antipadPlots};
      const host=$('#diagram');
      if(host)window.renderViaGeometry?.(host,res.layers);
    }else{
      const host=$('#diagram');
      if(host)window.renderViaGeometryStatus?.(host,db.antipadPreview,()=>pollAntipad(true));
      if(res.state==='loading'&&!document.hidden){
        antipadTimer=setTimeout(()=>pollAntipad(false),1500);
      }
    }
  }).catch(err=>{
    if(t?.id!==taskId)return;
    db.antipadPreview={state:'error',available:true,message:'提取反焊盘几何失败：'+err.message};
    const host=$('#diagram');
    if(host)window.renderViaGeometryStatus?.(host,db.antipadPreview,()=>pollAntipad(true));
  }).finally(()=>{antipadFetching=false});
}
function renderFrame(){
  if(caseDesk.active&&$('#case-center')){
    caseDesk.update();
    return
  }
  if(antipadTimer){clearTimeout(antipadTimer);antipadTimer=null}
  const focused=document.activeElement;
  const caret=focused?.form?.id==='task-chat-form'&&$('#tasks')?.value===t?.id?
    [focused.selectionStart,focused.selectionEnd,focused.selectionDirection]:null;
  $('#root').innerHTML=frame();
  if(caseDesk.active){
    caseDesk.bind();
    if(inDSH)window.parent.postMessage({type:'hfss-via-location',selection,desk:true,headline:'任务总控',detail:'按任务 ID 分工，跟踪负责人、进度和异常。'},location.origin);
    return
  }
  boards.bind();
  if($('#mi-root'))modelInputs.bind();
  if(inDSH)window.parent.postMessage({type:'hfss-via-location',selection,headline:t?.storageError?'项目目录不可用':db.dag?.headline||boards.headline(),
    detail:t?.storageError||db.dag?.detail||boards.next(),
    task:t?{id:t.id,name:t.name,cwd:t.directory||t.projectPath||''}:null},location.origin);
  const diag=$('#diagram');
  if(diag){
    const layers=previewLayers();
    if(layers.length){
      window.renderViaGeometry?.(diag,layers);
    }else if(db?.antipadPreview){
      window.renderViaGeometryStatus?.(diag,db.antipadPreview,()=>pollAntipad(true));
      if(['pending','loading'].includes(db.antipadPreview.state))pollAntipad(false);
    }
  }
  updateTaskChat();
  if(caret){
    const input=$('#task-chat-form')?.elements.namedItem('prompt');
    input?.focus({preventScroll:true});
    input?.setSelectionRange(...caret);
  }
  if($('#tasks'))$('#tasks').onchange=e=>{
    if(hasModelEdits()){e.target.value=t.id;return notify('请先保存本项或放弃修改，再切换任务。')}
    request('select',{id:e.target.value})
  };
}
function oldReviews(){
  return (t.reviewHistory||[]).slice().reverse().map(r=>
    `<details class="source-detail"><summary>周期 ${esc(r.cycleId)} · ${esc(r.version||'未送审')} · 已退回</summary>
      ${pair('原模型',r.model)+pair('签收版',r.signed)+pair('原方向',r.direction)+pair('退回依据',r.reason)}
    </details>`).join('')
}
function history(n,all=false){
  return `<div class="history">${(all?t.history:t.history.filter(currentCycle)).slice(-n).reverse().map(it=>`<div><time>${esc(it.time.slice(5,16).replace('T',' '))}</time><strong>${esc(it.title)}</strong><span>${esc(it.detail)}</span></div>`).join('')}</div>`
}
function details(){
  return pair('工程位置',t.model)+pair('设计',t.design)+pair('版本',t.version)
    +(t.project?pair('项目',t.project):'')+(t.projectPath?pair('项目目录',t.projectPath):'')+pair('任务目录',t.directory)
    +pair('器件 / 界面',t.refdes+' · '+t.interface)+pair('P 网络',t.p)+pair('N 网络',t.n)+pair('器件引脚',t.boardId?t.pPin+' / '+t.nPin:t.pins)+pair('出线层',t.route)
    +boards.details()+(t.signed||t.verification?pair('模型核验',verification()):'')+t.checks.map(e=>pair(e.label,e.value)).join('')
}
function side(){
  const section=diagramSection();
  if(section)return section;
  return `<section class="panel">${head('模型与端口',tag('本机记录'))}<div class="inner">${details()}</div></section>`
}
function configHint(){
  if(t.intent)return '已记录派发计划。先核对外部队列与回执，再复核配置。';
  if(t.trial.length===4)return '本轮已取数，请按原快照登记结果或记录中断，再确认新配置。';
  if(t.submission)return '作业已提交，按提交时快照取数和判定，再复核新配置。';
  if(t.trial.length)return t.stale?'XML 已变化。可恢复原配置继续本轮，或记录本轮中断后确认新配置。':'本轮试调尚未结束。收尾或记录中断后可更换 XML。';
  if(c.preview)return '如果没有现成配置，请下载示例，填写后按 UTF-8 另存为 <b>config.xml</b> 再导入。Anti-pad 最大半径保留 auto 时，由优化 Skill 根据模型和铜间距计算。';
  return c.ready?'确认配置时可选择自动优化，发送授权草稿后才开始求解。':'请按提示修改 XML，重新导入或保存原文件后刷新。';
}
function configPanel(){
  const issues=Object.values(c.errors).flat();
  const status=c.ready?tag('预检通过','green'):tag(issues.length+' 项待处理','amber');
  const inTrial=t.trial.length>0||pendingJob();
  const act=t.mode==='active'&&t.phase!==5&&!inTrial&&!manualLocked();
  const manualConfig=c.preview&&t.model&&!t.local&&!t.projectConfigAllowed;
  const rows=issues.map(s=>{
    const parts=s.match(/^([\w.]+)\s+(.+?)\u3000(.+)$/);
    if(!parts)return `<p>${esc(s)}</p>`;
    const [,path,label,message]=parts;
    const suffix=path.match(/(GHz|Db|Mil|Ohm|Pct)$/)?.[1];
    const unit={GHz:'GHz',Db:'dB',Mil:'mil',Ohm:'Ω',Pct:'%'}[suffix]||'';
    return `<div class="issue"><div>${esc(label)}<small><code>${esc(path)}</code></small>${message!=='待填写'?`<small>${esc(message)}</small>`:''}</div><span>${unit}</span></div>`
  }).join('');
  const cfgWarnings=(Array.isArray(c.warnings)?c.warnings:[]).filter((w,i,a)=>w&&a.indexOf(w)===i);
  return `<section class="panel config">${head('优化配置',status)}<div class="inner">
   <div class="sheet">${icon('file')}<div><strong>${esc(c.filename)}</strong><small>${c.preview?'示例预览 · 尚未导入正式配置':c.source==='model'?'已读取工程目录的配置':'已绑定任务目录的配置'}</small></div>${btn('values','查看','', 'plain')}</div>
   ${manualConfig?`<div class="discovery"><p>网页只记录工程路径。可授权 DSH 先查工程同目录的 <b>config.xml</b>，或在这里直接选择已有的优化配置。请勿导入叠层 XML。</p>${act?btn('upload','导入 XML','upload','primary'):''}</div>`:''}
   ${rows?`<div class="issues">${rows}</div>`:`<div class="issues">${pair('主频段回损',band(false))+pair('高频段回损',band(true))+pair('试调预算',c.values['最大试调轮数']+' 轮')}</div>`}
   ${cfgWarnings.length?`<div class="config-warnings" role="note">${cfgWarnings.map(w=>`<p class="adj-warn">${esc(w)}</p>`).join('')}</div>`:''}
   ${geometryHelp(c.preview)}
   <p class="hint">${configHint()}</p>
   ${c.changed?.length?`<p>已变化 · ${esc(c.changed.join('、'))}</p>`:''}
   <div class="configFoot">${act&&c.ready?btn('freeze','确认配置','check','primary'):''}${act&&!manualConfig?btn('upload',c.preview?'导入 XML':'更换 XML','upload',c.ready?'':'primary'):''}
   <a href="api/template" class="btn" download="config.example.xml">${icon('save')}下载示例</a></div></div></section>`
}
function band(high){
 const v=c.values,key=high?'高频段':'主频段';
 return (high?v['分界频率']:v['起始频率'])+'–'+(high?v['截止频率']:v['分界频率'])+' GHz '+v[key+'比较符']+' '+v[key+'门限']+' dB'
}
function geometryHelp(open=false){
  return `<details class="geometry-help" ${open?'open':''}>
    <summary>最小铜间距量哪里？NFP 最小直径是多少？</summary>
    <p><b>最小铜间距</b>　量同一层不同网络之间最近的两条铜边。比如 NFP 外缘到 GND 铺铜边缘。单位为 mil。</p>
    <p><b>Anti-pad 开窗</b>　量窗内信号铜边到周围参考铜边。若同心圆 Pad 直径 12 mil，最小间距 4 mil，则开窗半径至少 6 + 4 = 10 mil。扩大开窗还要保护邻孔、走线和剩余铜桥。</p>
    <p><b>NFP 非功能焊盘</b>　最小直径和首次加盘直径都取该信号孔的功能 Pad 外径。最大直径还受本层净距限制。</p>
    <p><b>走线高阻</b>　核对 Diff1 时间窗和 P/N 投影，确认邻层开窗使参考地变远后，在受影响的一侧或两侧局部补地。与原地网搭接，保留孔周避空。</p>
    <p><b>每轮调整量</b>　Agent 根据分段回损、Diff1 TDR 和本层可用空间，自主选择开窗半径、NFP 直径或补铜长宽。</p>
    <p><b>入口低阻</b>　优先检查 BGA 或 Bump 正下方两层，在保护回流和异网净距的前提下挖到允许上限。其次检查走线 Pad 上下相邻层，跑道端圆半径略大于 Pad 半径。</p>
    <p>P/N 孔心距、上下层距离和同网铜桥宽度分别核对。</p>
  </details>`
}
function geometryLimits(v){
  if(!v||!Number.isFinite(v['最小铜间距']))return '';
  const mil=n=>Number.isFinite(n)?n+' mil':'自动';
  return pair('同层异网最小铜间距',mil(v['最小铜间距']))+
    pair('Anti-pad',v['调整 Anti-pad']==='是'?v['开窗形状']+' · 最大半径 '+mil(v['Anti-pad 最大半径']):'不调整')+
    pair('NFP',v['调整 NFP']==='是'?'最小直径取功能 Pad 外径 · 最大直径 '+mil(v['NFP 最大直径']):'不调整')+
    pair('参考地补铜',patchEnabled(v)?'走线高阻且确认参考地退让时试调':'不调整')
}
function tdrChange(r){
  if(!r)return '';
  const result=[r.baseVersion,r.version].filter(Boolean).join(' → ');
  const value=r.delta?`${r.aim} @ ${+r.timePs.toFixed(3)} ps　${r.beforeOhm.toFixed(3)} → ${r.afterOhm.toFixed(3)} Ω`:'';
  const anchor=Number.isFinite(r.maxChangePs)?`最大变化在 ${+r.maxChangePs.toFixed(3)} ps`:'';
  return [result,value,anchor,r.detail].filter(Boolean).join(' · ')
}
function tdrPanel(plan){
  if(!plan?.available)return '';
  const {metrics:m,targets,windowPs:w}=plan;
  const unit=x=>(x>0?'+':'')+x.toFixed(3)+' Ω';
  const limit=Math.max(...targets.map(f=>Math.abs(f.errorOhm)),.001);
  const row=f=>`<div class="tdr-target ${f.feature==='peak'?'hot':'cold'}">
    <b>${esc(f.aim)}</b><span>${+f.timePs.toFixed(3)} ps</span>
    <span>${f.ohm.toFixed(3)} Ω</span><span class="tdr-scale"><i style="width:${50*Math.abs(f.errorOhm)/limit}%"></i></span>
    <b>${unit(f.errorOhm)}</b><span>${f.outside?'超差':'带内'}</span></div>`;
  const rest=targets.slice(2);
  return `<section class="panel tdr-panel" aria-label="TDR 平坦度">
    <div class="tdr-line"><strong>TDR 平坦度</strong><span>出发版 ${esc(plan.version)} · ${esc(w.join('–'))} ps · 标称 ${esc(plan.targetOhm)} Ω</span></div>
    <div class="tdr-line tdr-metrics"><span>峰谷差 <b>${m.spanOhm.toFixed(3)} Ω</b></span>
      <span>整窗起伏 σ <b>${m.rippleOhm.toFixed(3)} Ω</b></span><span>平均偏移 <b>${unit(m.biasOhm)}</b></span></div>
    ${targets.length?targets.slice(0,2).map(row).join(''):'<p>窗内未识别到可定位的峰谷，请核对整体偏移及观察窗。</p>'}
    ${rest.length?`<details><summary>其余 ${rest.length} 处峰谷</summary>${rest.map(row).join('')}</details>`:''}
    ${plan.lastTrial?`<p class="tdr-response">${esc(tdrChange(plan.lastTrial))}</p>`:''}
    <p>先核对峰谷对应的结构，按实际回损选版。</p></section>`
}
function versionSummary(){
  const last=activeRounds().at(-1),grade=t.regrades?.filter(currentSeries).filter(g=>[t.frozen,t.best?.gradedSnapshot].includes(g.snapshot)).at(-1);
  if(!t.best&&(!grade||grade.snapshot!==t.frozen)){
    const mock=db.optimizations?.find(p=>p.id===t.id&&p.mode==='mock'&&p.rounds.length);
    if(!mock||t.rounds.length)return '';
    return `<section class="panel versions"><b>合成模拟 · 保留版 ${esc(mock.best||'待判定')}</b>
      ${btn('plots','逐轮曲线','list','plain')+reportButton('plain')}</section>`
  }
  const ctx=db.dag?.trialContext;
  const items=[
    ['最佳版',t.best?.version],
    ['最近试调',last?.number>0?last.version:null],
    ctx?.active?['本轮出发版',ctx.baseVersion||'未记录']:['下一步出发版',t.phase===4?t.resumeVersion:null],
    ['观察期',t.observation==null?'未启用':`剩余 ${t.observation} 轮`]
  ];
  return `<section class="panel versions" aria-label="版本交接">
    <dl>${items.map(([label,value])=>`<div><dt>${label}</dt><dd>${esc(value||'—')}</dd></div>`).join('')}</dl>
    ${btn('decisions',grade?'原判定与重评':'查看判定','list','plain')}
    ${t.rounds.length?btn('plots','逐轮曲线','list','plain'):''}
    ${t.mode==='active'&&t.phase!==5?reportButton('plain'):''}
      ${resultNote(t.best?.submission?.intentId,true)}
    ${grade?`<p>最近重评 · 快照 ${esc(grade.snapshot.slice(0,8))} · 最佳版 ${esc(grade.bestVersion||'待核实')}${grade.gaps.length?' · '+grade.gaps.length+' 项待补证据':''}</p>`:''}
    </section>`
}
function ruling(r){
  const verdict=value=>value==null?'未核定':value?'达标':'未达标';
  const result=key=>(r[key]!=null&&r[key+'Freq']!=null?r[key]+' dB @ '+r[key+'Freq']+' GHz · ':'')+verdict(r[key+'OK']);
  return `<div class="ruling"><strong>第 ${esc(r.number)} 轮 · ${esc(r.version)}</strong>
    ${pair('主频段',result('main'))}
    ${pair('高频段',result('high'))}
    ${r.worst!=null?pair('全带最差值',r.worst+' dB'):''}
    ${r.comparedVersion?pair('对照版',r.comparedVersion):''}
    ${pair('判定',r.decision)+pair('理由',r.reason)}
    </div>`
}
function adjustmentPart(adj,parentUnit=''){
  if(!adj||typeof adj!=='object')return '';
  const unit=adj.unit||parentUnit||'mil';
  const stepText=unit==='mm'?'0.01 mm':'0.5 mil';
  const hasProposed=adj.proposedMil!=null&&Number.isFinite(Number(adj.proposedMil))&&(Number(adj.proposedMil)!==Number(adj.afterMil)||adj.quantized===true);
  const layer=adj.layer?`${adj.layer} · `:'';
  const line=hasProposed
    ? `${layer}原值 ${adj.beforeMil} → 提议 ${adj.proposedMil} → 下发 ${adj.afterMil} ${unit} (${stepText} 步进)`
    : `${layer}原值 ${adj.beforeMil} → 下发 ${adj.afterMil} ${unit}`;
  const hasLimitGrid=adj.limitGridMil!=null&&Number.isFinite(Number(adj.limitGridMil))&&Number(adj.limitGridMil)!==Number(adj.limitMil);
  const limitLine=hasLimitGrid?pair('上限网格值',`${adj.limitGridMil} ${unit}`):'';
  const notes=[];
  if(Array.isArray(adj.warnings))for(const w of adj.warnings)if(w&&!notes.includes(w))notes.push(w);
  if(adj.duplicateOf&&!notes.some(n=>n.includes('重复'))){
    const dup=adj.duplicateOf;
    notes.push(`与第 ${dup.round??dup.number??'?'} 轮${dup.version?'（'+dup.version+'）':''}量化尺寸重复`);
  }
  return pair('尺寸演变',line)+limitLine+notes.map(n=>`<p class="adj-warn">提示 · ${esc(n)}</p>`).join('');
}
function hasPartQuantization(part,parentUnit=''){
  if(!part||typeof part!=='object')return false;
  const unit=part.unit||parentUnit;
  if(unit==='mm')return true;
  if(part.quantized===true)return true;
  if(part.proposedMil!=null&&Number.isFinite(Number(part.proposedMil))&&Number(part.proposedMil)!==Number(part.afterMil))return true;
  if(part.limitGridMil!=null&&Number.isFinite(Number(part.limitGridMil))&&Number(part.limitGridMil)!==Number(part.limitMil))return true;
  if(part.duplicateOf)return true;
  if(Array.isArray(part.warnings)&&part.warnings.some(Boolean))return true;
  return false;
}
function hasQuantizationDetails(adj){
  if(!adj||typeof adj!=='object')return false;
  if(adj.unit==='mm'||adj.duplicateOf||(Array.isArray(adj.warnings)&&adj.warnings.some(Boolean)))return true;
  if(Array.isArray(adj.perLayer))return adj.perLayer.some(p=>hasPartQuantization(p,adj.unit));
  return hasPartQuantization(adj);
}
function adjustmentSummary(adj){
  if(!hasQuantizationDetails(adj))return '';
  if(Array.isArray(adj.perLayer)){
    const parentNotes=[];
    if(Array.isArray(adj.warnings))for(const w of adj.warnings)if(w&&!parentNotes.includes(w))parentNotes.push(w);
    if(adj.duplicateOf&&!parentNotes.some(n=>n.includes('重复'))){
      const dup=adj.duplicateOf;
      parentNotes.push(`与第 ${dup.round??dup.number??'?'} 轮${dup.version?'（'+dup.version+'）':''}量化尺寸重复`);
    }
    return adj.perLayer.map(p=>adjustmentPart(p,adj.unit)).join('')+
      parentNotes.map(n=>`<p class="adj-warn">提示 · ${esc(n)}</p>`).join('');
  }
  if(adj.beforeMil==null&&adj.afterMil==null)return '';
  return adjustmentPart(adj);
}
function decisions(){
  const grades=(t.regrades||[]).slice().reverse().map((g,i)=>`<details ${i||!currentSeries(g)||g.snapshot!==t.frozen?'':'open'}>
    <summary>周期 ${esc(g.cycleId||1)} · ${currentSeries(g)?'':'历史基线 · '}重评 · ${esc(g.previousSnapshot.slice(0,8))} → ${esc(g.snapshot.slice(0,8))}</summary>
    ${pair('重评最佳版',g.bestVersion)}
    ${g.gaps.map(gap=>`<p class="gap">待补证据 · ${esc(gap)}</p>`).join('')}
    ${g.results.map(ruling).join('')}
    </details>`).join('');
  const rounds=t.rounds.slice().reverse().map((r,i)=>`<details ${i||!currentCycle(r)||t.rounds.length<=(t.roundStart||0)?'':'open'}>
    <summary>周期 ${esc(r.cycleId||1)} · 原判定 · 第 ${esc(r.number)} 轮 · ${esc(r.version)}</summary>
    ${pair('配置快照',r.snapshot)}
    ${r.baseVersion?pair('出发版',r.baseVersion):''}
    ${r.submission?pair('外部作业',r.submission.jobId):''}
    ${ruling(r)}
    ${adjustmentSummary(r.adjustment||r.submission?.adjustment)}
    ${plotButton(t.rounds.length-1-i)}
    ${pair('本轮改动',r.change)+pair('结果与 TDR',r.result)}
    ${r.tdrWindow?pair('观察窗口',r.tdrWindow):''}
    ${r.tdrFlatness?pair('峰谷差',r.tdrFlatness.metrics.spanOhm.toFixed(3)+' Ω'):''}
    ${r.tdrFlatness?.response?pair('峰谷复核',tdrChange(r.tdrFlatness.response)):''}
    ${r.tdrOffset!=null?pair('有符号偏移',r.tdrOffset+' Ω'):''}
    ${r.tdrRipple!=null?pair('起伏',r.tdrRipple+' Ω'):''}
    ${r.bandEvidence?pair('全带证据',r.bandEvidence):''}
    ${pair('证据位置',r.evidence)+pair('登记时建议',r.direction)}
    </details>`).join('');
  return `<div class="decisions">${grades}${rounds}</div>`
}
function currentCycle(row){
  return (row.cycleId??1)===(t.cycleId??1)
}
function currentSeries(row){
  return currentCycle(row)&&(row.roundStart??0)===(t.roundStart??0)
}
const pendingJob=()=>!!(t.intent||t.submission);
function activeRounds(){
  return t.rounds.slice(t.roundStart||0).filter(currentCycle)
}
const patchEnabled=v=>(v['调整参考地补铜']??v['调整 Anti-pad'])==='是';
function groundPatchFields(){
  const number=(label,key)=>field(label,key,'',true,'number');
  const copper=i=>`<fieldset data-copper="${i}" ${i?'hidden disabled':''}><legend>补铜层 ${i+1}</legend>
    ${field('实际导体层',i+'layer','填写原名')}
    <div class="grid2">${[['起点 X (mm)','x1'],['起点 Y (mm)','y1'],['终点 X (mm)','x2'],['终点 Y (mm)','y2'],
      ['宽度 (mil)','widthMil'],['实测最小净距 (mil)','gapMil'],['长度上限 (mil)','maxLengthMil'],
      ['宽度上限 (mil)','maxWidthMil'],['净增铜面积 (mil²)','addedAreaMil2']].map(([s,k])=>number(s,i+k)).join('')}</div>
    ${field('搭接对象及重开回读',i+'readback')+check(i+'groundConnected','已核实本层净增铜与原参考地连通',true)}
    </fieldset>`;
  return `<fieldset data-patch hidden disabled><legend>走线参考地补铜</legend>
    <p>只登记因相邻层挖空导致的出线高阻。中轴起止点取矩形两端的中点，使用板级坐标。</p>
    <div class="grid2">${field('出线层','routeLayer','原名',true,'text',t.route||'')+field('参考地网','groundNet')}
      ${number('走线窗起点 (ps)','startPs')+number('走线窗终点 (ps)','endPs')+number('窗内 Diff1 峰值 (Ω)','routePeakOhm')}</div>
    ${field('全部导体层（按实际层序）','signalLayers','逗号分隔，跳过介质层')+area('入射端、出线投影及参考地变远的依据','referenceEvidence')}
    ${copper(0)+check('bothSides','另一侧也有补铜')+copper(1)}</fieldset>`
}
function patchFields(fields){
  const perLayer=(fields.bothSides?[0,1]:[0]).map(i=>{
    const value=key=>fields[i+key];
    return {layer:value('layer'),startMm:[+value('x1'),+value('y1')],endMm:[+value('x2'),+value('y2')],
      widthMil:+value('widthMil'),maxLengthMil:+value('maxLengthMil'),maxWidthMil:+value('maxWidthMil'),
      gapMil:+value('gapMil'),addedAreaMil2:+value('addedAreaMil2'),groundConnected:value('groundConnected')==='on',
      readback:value('readback'),netChanged:fields.netChanged,validated:fields.validated}
  });
  return {kind:fields.kind,detail:fields.detail,cause:'routeReferenceLoss',groundNet:fields.groundNet,
    ...(fields.tdrFocus?{tdrFocus:fields.tdrFocus}:{}),
    routeLayer:fields.routeLayer,signalLayers:fields.signalLayers.split(/[,，]/).map(s=>s.trim()),
    referenceEvidence:fields.referenceEvidence,routeWindowPs:[+fields.startPs,+fields.endPs],
    routePeakOhm:+fields.routePeakOhm,perLayer,readback:fields.readback,netChanged:fields.netChanged,validated:fields.validated}
}
function adjustmentFields(){
  const v=t.frozenValues;
  const targets=db?.tdrPlan?.targets||[];
  const kinds=[];
  if(v['调整 Anti-pad']==='是')kinds.push(['antiPad','Anti-pad 半径']);
  if(v['调整 NFP']==='是')kinds.push(['nfp','NFP 直径']);
  if(patchEnabled(v))kinds.push(['groundPatch','走线参考地补铜']);
  const num=(label,key,attrs='min="0"',req=true,hint='')=>field(label,key,hint||'mil',req,'number','',attrs);
  return `
    ${targets.length?`<label>本轮峰谷目标<select name="tdrFocus"><option value="">未绑定目标 · 仅记录整窗变化</option>
      ${targets.map(f=>`<option value="${esc(f.key)}">${esc(f.aim)} · ${+f.timePs.toFixed(3)} ps · ${f.ohm.toFixed(3)} Ω · ${f.outside?'超差':'带内'}</option>`).join('')}</select></label>`:''}
    <label>调整对象<select name="kind" required><option value="">选择已启用项</option>${kinds.map(([key,label])=>`<option value="${key}">${label}</option>`).join('')}</select></label>
    ${patchEnabled(v)?groundPatchFields():''}
    <fieldset data-standard><div class="grid2">
    <div class="layer-field">${field('物理层','layer','例如 L2_GND')}</div>
    ${num('原尺寸 (mil)','beforeMil','min="0" step="any"')+num('重开后尺寸 (mil · 0.5 步进)','afterMil','min="0" step="0.5"')}
    ${num('本层可达上限 (mil)','limitMil','min="0" step="any"')+num('同层异网铜边最小净距 (mil)','gapMil','min="0" step="any"')}
    ${num('原始提议值 (mil，可选)','proposedMil','min="0" step="any"',false,'留空则同重开后尺寸')}
    </div>
    <p>修改后同层异网铜边净距至少 ${esc(v['最小铜间距'])} mil。新增 NFP 时原直径填 0，新直径取目标孔功能 Pad 外径，后续不得缩到该外径以下。重开后尺寸必须填写已按 0.5 mil（mm 单位按 0.01 mm）对齐并完成实铜修改后的回读值；可选的原始提议值用于留痕记录连续提议尺寸。</p>
    ${geometryHelp()}
    ${kinds.some(([k])=>k==='antiPad')&&v['开窗形状']==='跑道形'?check('bridge','同半径双圆加桥，已核实中段净距'):''}
    </fieldset>
    ${area('重开回读记录及证据位置','readback')}
    ${check('netChanged','已核实目标层有实际铜形变化',true)}
    ${check('validated','已核对本版端口、配对并通过 Validate',true)}`
}
function managedJob(){
  const job=t.intent||t.submission;
  if(!job?.queueManaged)return null;
  const terminal=t.submission?.queueTerminal;
  const ended=['SUCCEEDED','FAILED','CANCELLED'].includes(terminal);
  const canRecord=terminal==='SUCCEEDED'&&job.queueMode==='real';
  const mode=job.queueMode==='mock'?'模拟 · mock':job.queueMode==='real'?'真实 · real':'模式未知';
  const hint=!ended?'请在任务总控查看队列记录，等待回执与结果核验。请勿重复提交。':
    terminal==='FAILED'?'作业失败，请核实后记录中断。':terminal==='CANCELLED'?'作业已取消，请核实后记录中断。':
    canRecord?'真实作业结果已取回，请人工复核后登记。':'仅可登记真实作业结果，请核实后记录中断。';
  return {ended,canRecord,mode,hint}
}
function localInterruption(){
  const item=db.localInterruption,job=t.submission;
  if(!item?.receiptHash||!job||t.intent||job.queueManaged||job.baselineQueue||t.automation?.mode!=='local'||
     ![3,4].includes(t.phase)||!job.intentId||!job.jobId||otherRun()||
     job.intentId!==item.intentId||job.jobId!==item.jobId)return null;
  return item
}
function submissionInfo(managed){
  const job=t.submission||t.intent;
  if(!job)return '';
  const interrupted=localInterruption();
  const label=t.phase===3?'基线 · 不扣预算':t.trial.length===4?'已取数 · 已计 1 轮':'已提交 · 已计 1 轮';
  const hint=db.baselinePlan?.automatic?'自动流程沿用原作业和配置快照，请勿重复提交。':
    managed?managed.hint:t.intent?'先核实外部是否已有作业，避免重复提交。收到回执后登记编号。':'按提交时快照收尾。取数和登记结果不重复计数。';
  return `<div class="submission">
    ${tag(t.intent?'待核对外部派发 · 未计次':label,t.intent||interrupted?'amber':'green')}
    ${managed?tag('JobQueue 托管 · '+managed.mode):''}
    ${t.intent?pair('派发记录号',job.intentId):pair('外部作业编号',job.jobId)}
    ${t.phase===4?pair('本轮出发版',job.baseVersion||'未记录'):''}
    ${pair('版本',job.version)+pair('配置快照',job.snapshot||t.frozen)+pair('依据',job.detail)}
    ${interrupted?'':`<p>${hint}</p>`}
    </div>`
}
const autoAgent=inDSH?'DSH':'Agent';
function afterFreezeOptions(){
  if(t.phase!==2||otherRun())return '';
  const remote=db.autoQueueLabel?`<option value="jobqueue">JobQueue 自动优化 · ${esc(db.autoQueueLabel)}</option>`:'';
  return `<label>确认配置后<select name="handoff"><option value="local">本机自动优化</option>${remote}<option value="manual">只保存配置</option></select></label>
    <p>自动优化将生成一份授权草稿。发给 ${autoAgent} 后自动完成第 0 轮、试调和归档，期间可暂停或接手。</p>`
}
async function confirmConfig(choice){
  const id=t.id;
  const state=await request('freeze',{hash:c.hash},'配置已确认');
  if(!state||id!==t?.id||!['local','jobqueue'].includes(choice))return;
  autoHandoff(choice==='jobqueue')
}
function otherRun(){
  return db.owner||db.optimizations?.some(x=>x.id===t.id&&(!['completed','failed'].includes(x.state)||x.settled===false))
}
function manualLocked(){
  return [3,4].includes(t.phase)&&(db.baselinePlan?.automatic||db.baselinePlan?.kind==='running'||otherRun())
}
function autoReady(queue=false){
  const plan=db.baselinePlan;
  if(!plan?.available||!(queue?plan.queuePrompt:plan.prompt)||t.mode!=='active'||t.storageError||t.stale||
     otherRun()||!['baseline','trial'].includes(db.dag.current)||![3,4].includes(t.phase))return false;
  if(plan.kind==='start')return !plan.automatic&&!pendingJob()&&!t.trial.length;
  if(queue)return false;
  if(plan.kind==='reconcile')return pendingJob();
  if(plan.kind==='collect')return !!t.submission;
  return plan.kind==='continue'&&plan.automatic
}
function autoTitle(queue=false){
  if(queue)return '通过 JobQueue 自动优化';
  if(localInterruption())return '交给 '+autoAgent+' 核对原单';
  if(db.baselinePlan.automatic)return '交给 '+autoAgent+' 继续优化';
  return '交给 '+autoAgent+' 自动优化'
}
function autoScope(queue=false){
  if(localInterruption())return '<p>只核对原单已有结果，不重新求解或启动下一轮。</p>';
  const plan=db.baselinePlan;
  const start=pendingJob()?'先核对原作业，禁止重复提交或求解。':
    t.phase===3?'自动跑第 0 轮并登记基线，不占试调预算。':'从当前进度继续，沿用已登记的基线。';
  const remote=queue?`仅将本案求解作业发送到已配置的 JobQueue 服务器 ${esc(plan.queueLabel)}。`:'';
  return `<p>${start}自动试调，每轮保留 SDD11 / SDD21 和 Diff1 TDR 双图，选出最佳版后自动归档。</p>
    <p>${remote}核对草稿并发送后才授权。仅限本案签收副本、已确认的配置和剩余试调预算。</p>`
}
function autoPanel(){
  const plan=db.baselinePlan;
  const interrupted=localInterruption();
  if(interrupted)return `<div class="banner" role="status"><b>本机求解中断</b>　${esc(interrupted.reason)}
    <div>解除会结束本次自动流程，保留原文件、配置和已用预算，不会重新求解。如需找回已有结果，请先核对原单。</div>
    <div class="actions trial-actions">${btn('release-interrupted','一键解除中断','check','primary')}
    ${autoReady()?btn('auto-run',autoTitle(),'list'):''}</div></div>`;
  if(!plan||t.mode!=='active')return '';
  const reason=otherRun()?'当前任务已被认领或已有优化计划。请在任务总控核对进度，勿重复派发。':plan.reason;
  const info=(reason?`<p>${esc(reason)}</p>`:'')+(plan.automatic?
    '<p>暂停保留自动进度。如需手动处理，请先接手再恢复。</p>':'');
  if(!autoReady())return info;
  const queue=autoReady(true);
  return `${info}${plan.automatic?'':autoScope()}
    <div class="actions trial-actions">${btn('auto-run',autoTitle(),'play','primary')}
    ${queue?btn('auto-queue',autoTitle(true),'list'):''}</div>
    ${queue?pair('JobQueue 服务器',plan.queueLabel):''}`
}
function taskRead(){
  const start=db.handoff?JSON.stringify({handoff:db.handoff}):'{}';
  return `先调用 via_workbench_status(${start})，后续只用 via_workbench_status({}) 复查原任务，不带 id，不认领任务。`+
    (db.handoff?'每次确认 revisionScope=task 和原任务编号。顶层 revision 是任务级 caseRevision，不可用工作区级 workspaceRevision 替代。切页或新建不影响本案。交接失效时停止，禁止改用当前页面或重复派发。':'')
}
function autoHandoff(queue){
  if(busy||disconnected||!autoReady(queue))return notify('当前无法自动优化，请刷新并核对任务状态。');
  const plan=db.baselinePlan;
  const read=inDSH?taskRead():
    `在 workflows/via-workbench 目录运行 python sync.py --port ${location.port}。`;
  const update=localInterruption()?'':inDSH?'用 via_workbench_update 记录事件，event 为 JSON 字符串。':'用同一命令加 --event <事件文件> 记录事件。';
  const prompt=`请用 hfss-via-optimization 处理本机工作台单案 ${t.id}。${read}${update}每次核对最新的顶层 id 和 revision，任务不符立即停止。
${queue?plan.queuePrompt:plan.prompt}`;
  const summary=pair('签收版本',t.signed)+pair('配置快照',t.frozen)+autoScope(queue);
  return handoffBox(autoTitle(queue),prompt,summary,autoAgent)
}
function progressHandoff(){
  const read=inDSH?taskRead():
    `仅在 workflows/via-workbench 目录运行 python sync.py --port ${location.port}。`;
  const prompt=`请用 hfss-via-optimization 查看本机工作台单案 ${t.id}。${read}任务编号不符立即停止。
只核对并报告基线、试调、最佳版和在途作业进度。不得登记事件、派发、修改、求解或归档。`;
  return handoffBox('交给 '+agentName,prompt,tag('仅查看进度'))
}
function nextAction(managed){
  if(t.mode!=='active'||db.dag.current==='archive'){
    const final=db.dag.current==='archive'?btn('final-report','导出单页报告（HTML）','file'):'';
    return reportButton('primary')+final+btn('export','导出记录','save')
  }
  if(managed&&!managed.canRecord)return '';
  if(t.intent)return btn('submit','登记已提交','plus','primary');
  if(db.dag.current==='baseline'){
    if(t.submission)return btn('record','登记基线结果','plus','primary');
    const canPrepare=!db.baselinePlan||autoReady()&&db.baselinePlan.kind==='start';
    return btn('record','登记已有基线','plus')+(canPrepare?btn('prepare','准备新基线','list'):'')
  }
  if(t.trial.length===4)return btn('record','登记结果','plus','primary');
  if(t.submission)return btn('step','登记取数','plus','primary');
  if(db.dag.status==='blocked')return '';
  if(t.trial.length===3)return btn('prepare','登记派发计划','list','primary');
  return btn('step',['说明调整方向','填写预览方案','核对几何回读'][t.trial.length],'plus','primary')
}
function manualActions(managed){
  if(localInterruption())return '';
  const manual=t.mode==='active'&&db.dag.current!=='archive';
  if(manual&&manualLocked())return '';
  const canAbort=manual&&(pendingJob()||t.trial.length)&&(!managed||managed.ended);
  const controls=nextAction(managed)+(canAbort?btn('abort',t.intent?'撤回计划':'记录中断'):'')+
    (manual&&!pendingJob()&&!t.trial.length?btn('finish','结束并归档'):'');
  if(!controls)return '';
  const actions=`<div class="actions trial-actions">${controls}</div>`;
  return manual&&db.baselinePlan?`<details class="decisions"><summary>手动处理</summary>${actions}</details>`:actions
}
function renderPage(){
  const stage=db.dag.current,active=t.mode==='active';
  if(stage==='config')return (t.stale?'<div class="banner">当前配置与快照不同。复核配置后再继续，历史结果保留原判定。</div>':'')+`<div class="columns config-layout">${side()}${configPanel()}</div>`+(t.trial.length&&active?btn('abort','记录本轮中断'):'');
  if(t.boardId&&stage==='model'&&!t.steps.length)return boards.cutPage();
  if(stage==='model')return modelInputs.render(active);
  if(stage==='review'){
    const actions=btn('approve','审模通过','check','primary')+btn('return','退回返工');
    const built=t.local&&['native','reviewed'].includes(t.verification);
    return `<div class="columns"><section class="panel">${head(built?'生成版建模检查':'建模检查',tag(t.steps.length+' / 7'))}
      <div class="inner">${db.modeling.map((s,i)=>`<div class="step ${t.steps[i]?'complete':''}"><b>${t.steps[i]?icon('check'):i+1}</b><div>${esc(s)}<small>${esc(t.steps[i])}</small></div></div>`).join('')}</div></section>
      <div class="side-stack"><section class="panel">${head('送审资料')}<div class="inner">
        ${active&&built?`<p>可在 AEDT 中删线或精简叠层。请原位保存并关闭工程。</p>
          <p>点击「审模通过」后，优化将使用<b>当前保存的工程和配套 AEDB</b>。原 Validate 记录只对应生成版。</p>
          <p>通过后进入配置预检，求解需另行授权。</p>`:
          active?`<p>请检查最终 AEDT 模型 <b>${esc(t.version)}</b>。通过后进入配置预检，求解需另行授权。</p>`:''}
        ${active?`<div class="actions trial-actions">${actions}</div>`:''}
        ${details()}</div></section>${diagramSection()}</div></div>`
  }
  const last=activeRounds().at(-1),limit=t.frozenValues?.['最大试调轮数'],managed=managedJob();
  return `<div class="columns"><section class="panel">${head(stage==='archive'?'归档结论':stage==='baseline'?'建立基线':'试调记录',tag('已用 '+t.used+(limit==null?'':' / '+limit)+' 轮'))}
  <div class="inner">${stage!=='archive'?autoPanel():''}
  ${(stage==='trial'||stage==='baseline')&&t.stale?`<div class="banner">配置已变更。请按原快照 ${esc(t.frozen.slice(0,8))} 收尾，再复核新配置。</div>`:''}
  ${submissionInfo(managed)}
  ${manualActions(managed)}
  ${stage==='trial'?currentNode().steps.map((s,i)=>`<div class="step ${s.state}"><b>${s.state==='done'?icon('check'):i+1}</b><div>${esc(s.label)}<small>${esc(t.trial[i])}</small></div></div>`).join(''):''}
  ${stage==='archive'?pair('结论',t.history.at(-1).detail):''}
  ${last?`<div class="last-round"><strong>第 ${esc(last.number)} 轮 · ${esc(last.version)} · 原判定</strong>
    ${last.reflectionChange?pair('回损变化',last.reflectionChange):''}
    ${pair('改了什么',last.change)+pair('结果说明',last.result)+pair('决定',last.decision)+pair('理由',last.reason)}</div>`:''}
  ${activeRounds().map(r=>pair('第 '+r.number+' 轮 · '+r.version,r.main+' / '+r.high+' dB · '+r.decision)).join('')}</div></section>
  <div class="side-stack">${diagramSection()}<section class="panel">${head('已确认配置',btn('config','查看配置','settings','plain'))}<div class="inner">${pair('配置版本',t.frozen.slice(0,8))+geometryLimits(t.frozenValues)}${details()}</div></section></div></div>`
}

function box(title,content,submit='',action=''){
  modal.innerHTML=`<div class="head"><h2>${esc(title)}</h2>${btn('close','关闭','x','plain')}</div>
  <form id="form" data-op="${action}"><div class="dialog-body">${content}</div>${submit?`<footer>${btn('close','取消')}<button type="submit" class="btn primary">${esc(submit)}</button></footer>`:''}</form>`;
  if(!modal.open)modal.showModal();
}
function handoffBox(title,prompt,summary,target=agentName){
  const direct=inDSH&&dshChat.ready&&!!t&&prompt.length<=8192;
  const append=canDraft&&prompt.length<=8192;
  const hint=direct?'点击「直接发给本任务对话」会自动打开本任务专属对话并发送，无需复制或手动绑定。':
    append?'将指令追加到当前对话草稿，保留已有文字。请勿重复追加。':
    (canDraft?'指令较长，请完整复制到 ':'复制指令到 ')+target+' 对话。';
  box(title,`${summary}<p>${hint}${direct?'':'工作台不会自动发送。'}</p>
    <textarea id="handoff" data-target="${target}" aria-label="交接指令" readonly rows="6">${esc(prompt)}</textarea>
    <div class="actions">${direct?btn('send-task-chat','直接发给本任务对话','play','primary'):''}${append?btn('draft','追加到草稿','edit',direct?'':'primary'):''}${btn('copy','复制给 '+target,'list',direct||append?'':'primary')}</div>`)
}
const field=(label,key,placeholder='',required=true,type='text',value='',attrs='')=>`<label>${esc(label)}<input type="${type}" ${type==='number'&&!/\bstep\s*=/i.test(attrs)?'step="any"':''} name="${key}" value="${esc(value)}" placeholder="${esc(placeholder)}" ${required?'required':''} ${attrs}></label>`;
const area=(label,key='detail',required=true)=>`<label>${esc(label)}<textarea name="${key}" rows="3" ${required?'required':''}></textarea></label>`;
const check=(key,label,required=false)=>`<label class="tick"><input type="checkbox" name="${key}" ${required?'required':''}>${esc(label)}</label>`;
function taskNameField(){
  return `<div class="task-name-field">
    ${field('任务名称（必填）','name','例如 MEZZ L38 近端',true,'text','','maxlength="255" pattern=".*\\S.*" title="请填写任务名称" aria-describedby="task-name-help"')}
    <small id="task-name-help" class="system-name">将用作 tasks 下的文件夹名。同一项目内不能重名，创建后不能修改。</small>
  </div>`
}
function exportTask(){
  const blob=new Blob([JSON.stringify({task:t,config:c},null,2)],{type:'application/json'});
  const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='via-'+t.id+'.json';a.click();
  setTimeout(()=>URL.revokeObjectURL(url),5000)
}
function plotButton(index){
  return `<button type="button" data-action="plots" class="btn plain" data-round="${index}">查看曲线</button>`
}
async function openPlots(button){
  const row=button?.closest('[data-plan]'),id=row?.dataset.plan||t?.id;
  const plan=db.optimizations?.find(x=>x.id===id);
  if(!id||row&&!plan)return notify('优化计划已变化，请刷新后查看。');
  busy=true;
  try{
    // Fetch a single case on demand. A plan's revision is the starting revision.
    const state=row?await apiAction('caseState',{id}):db;
    const target=state.task,fresh=state.optimizations?.find(x=>x.id===id);
    if(target?.id!==id||fresh?.runId!==plan?.runId)
      throw Error('任务或优化计划已变化，请刷新后查看。');
    const managed=row||(!target.rounds?.length&&fresh?.mode==='mock');
    const items=managed?fresh.rounds:target.rounds;
    if(!items?.length)return notify('暂无已评分轮次。');
    const best=managed?items.findIndex(r=>r.version===fresh.best):items.findIndex((r,i)=>
      i>=(target.roundStart||0)&&(r.cycleId??1)===(target.cycleId??1)&&r.version===target.best?.version);
    const selected=Number(button?.dataset?.round??(best<0?items.length-1:best));
    if(!items[selected])throw Error('轮次已变化，请刷新后查看。');
    const numbers=new Map((target.attempts||[]).filter(a=>a.intentId).map(a=>[a.intentId,a.number]));
    const options=items.map((r,i)=>{
      const number=r.number??numbers.get(viaPlotKey(r))??i;
      const label=[!managed?'周期 '+(r.cycleId??1):'',number===0?'基线':'第 '+number+' 轮',
        r.version,i===best?'最佳版':'',r.decision].filter(Boolean).join(' · ');
      return `<option value="${i}" ${i===selected?'selected':''}>${esc(label)}</option>`
    });
    box(managed&&fresh.mode==='mock'?'合成模拟 · 逐轮曲线':'逐轮曲线与反焊盘尺寸图',
      `<style>${viaPlotStyle}${ANTIPAD_MODAL_STYLE}</style><section class="plot-panel"><label>选择轮次<select id="curve-round">${options.join('')}</select></label>
       <div id="curve-view"></div><div id="antipad-view"></div></section>`);
    const select=$('#curve-round'),view=$('#curve-view');
    const plot=()=>state.roundPlots?.[viaPlotKey(items[select.value])];
    const antipad=()=>state.antipadPlots?.[viaAntipadKey(items[select.value])];
    const refresh=()=>{
      const cur=items[select.value];
      view.innerHTML=viaRoundPlots(plot(),{buttons:true});
      const adjHtml=adjustmentSummary(cur?.adjustment||cur?.submission?.adjustment);
      $('#antipad-view').innerHTML=viaAntipadFigure(cur,state.antipadPlots||{},{download:true})+(adjHtml?`<div class="plot-adj">${adjHtml}</div>`:'');
    };
    select.onchange=refresh;
    view.onclick=e=>{
      const download=e.target.closest('[data-wave]')?.dataset.wave;
      if(!download)return;
      const svg=viaRoundPlots(plot(),{download});
      if(!svg)return notify('本轮未留存所选曲线。');
      const name=[id,select.value,items[select.value].version,download].join('-').replace(/[^\w.-]/g,'_');
      saveFile(new Blob([svg],{type:'image/svg+xml;charset=utf-8'}),'via-'+name+'.svg')
    };
    $('#antipad-view').onclick=e=>{
      const index=e.target.closest('[data-antipad]')?.dataset.antipad;
      if(index==null)return;
      const snapshot=antipad(),layer=snapshot?.layers?.[Number(index)];
      if(!layer?.svg)return notify('本轮未留存该层反焊盘图。');
      const name=[id,select.value,items[select.value].version,layer.layer,'antipad'].join('-').replace(/[^\w.-]/g,'_');
      saveFile(new Blob([layer.svg],{type:'image/svg+xml;charset=utf-8'}),'via-'+name+'.svg')
    };
    select.onchange();
    modal.scrollTop=0
  }catch(err){notify('无法查看曲线。'+err.message)}
  finally{busy=false}
}
function saveFile(blob,name){
  const url=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=url;a.download=name;a.click();
  setTimeout(()=>URL.revokeObjectURL(url),5000)
}
async function exportFinalReport(){
  const id=t?.id;
  if(!id||t.phase!==5)return notify('请先选择要导出的归档任务。');
  busy=true;
  try{
    if(t.best?.entryHash||t.rounds?.some(r=>r?.version===t.best?.version&&r.entryHash)){
      const started=Date.now();
      let waiting=false;
      while(Date.now()-started<190000){
        const res=await apiAction('antipadPreview',{id,finalReport:true});
        if(t?.id!==id||res.id!==id)return notify('任务已切换，已停止导出。');
        if(res.state!=='loading')break;
        if(!waiting)notify('正在读取保留版几何，完成后自动下载。');
        waiting=true;
        await new Promise(resolve=>setTimeout(resolve,1000))
      }
    }
    const response=await fetch('api/final-report',{cache:'no-store',headers:{'X-Via-Selection':'task/'+id}});
    if(!response.ok)throw Error((await response.json()).error||'归档数据不可用');
    const name=response.headers.get('Content-Disposition')?.match(/filename="(via-final-[A-Za-z0-9_-]+[.]html)"/)?.[1];
    if(!name)throw Error('未收到报告文件，请检查工作台版本。');
    saveFile(await response.blob(),name)
  }catch(err){notify('无法导出 Final 报告。'+err.message)}
  finally{busy=false}
}
function reportButton(cls=''){
  return t.phase>=3||t.rounds?.length||t.attempts?.length||db.optimizations?.some(x=>x.id===t.id)
    ?btn('report','导出优化报告','file',cls):''
}
async function exportReport(button){
  const row=button?.closest('[data-plan]'),id=row?.dataset.plan||t?.id;
  const plan=db.optimizations?.find(x=>x.id===id);
  if(!id||row&&!plan)return notify('优化计划已变化，请刷新后导出。');
  busy=true;
  try{
    // Read one consistent snapshot without changing the selected task or plan.
    const state=await apiAction('caseState',{id});
    const fresh=state.optimizations?.find(x=>x.id===id);
    if(state.task?.id!==id||fresh?.runId!==plan?.runId)
      throw Error('任务或优化计划已变化，请刷新后导出。');
    const blob=new Blob([viaReport(state)],{type:'text/html;charset=utf-8'});
    saveFile(blob,'via-report-'+id.replace(/[^\w-]/g,'_')+'.html');
    if(modal.open)modal.close();
    notify('报告可离线打开，按 Ctrl+P 可另存为 PDF。')
  }catch(err){notify('无法导出优化报告。'+err.message)}
  finally{busy=false}
}
function canBack(){
  if(!t||t.mode!=='active'||pendingJob())return false;
  if(manualLocked())return false;
  return [1,2,3].includes(t.phase)||(t.phase===4&&t.trial.length>0&&t.trial.length<4)
}
function reopenModel(index){
  const last=t.phase===1?6:t.steps.length-1;
  if(index<0||index>last||t.mode!=='active'||pendingJob())return;
  const affected=db.modeling.slice(index,last+1).join('、');
  const note=index===0&&t.boardId?'将保留当前裁剪副本，返回源板目标重新核对范围并裁剪。':'将在保留的参数上修改，原工程里的操作不会自动撤销。';
  box('回到「'+db.modeling[index]+'」',`<input type="hidden" name="step" value="${index}">
    ${pair('需要重新核对',affected)}<p>${note}历史记录会保留。</p>`,'返回修改','back')
}
function confirmDeletion(){
  if(pendingJob()||t.trial.length===4||t.cut?.status==='running')
    return box('暂不能删除任务','<p>请先等裁剪回读完成，或核对并收尾当前作业。</p>');
  box('删除任务',pair('任务',t.name)+pair('目标',[t.refdes,t.p,t.n].join(' · '))+pair('任务编号',t.id)+
    '<p>将从工作台移除此任务及全部历史记录。删除后无法撤销，共用源板和其他任务保留。</p>'+
    (t.directory?pair('任务目录',t.directory)+check('removeFiles','同时删除本任务目录（包括其下的工程和结果）'):
      '<p>项目目录不可用，只移除记录。</p>')+
    '<p id="remove-note">默认保留所有磁盘文件。</p>','确认删除任务','deleteTask');
  const files=$('#form [name=removeFiles]');
  if(files)files.onchange=()=>{
    $('#remove-note').textContent=files.checked?'请核对上方目录，提交将永久清理该目录内的全部文件。':'默认保留所有磁盘文件。';
    $('#form button[type=submit]').textContent=files.checked?'删除任务和目录':'确认删除任务'
  };
  $('#form [data-action=close]').focus()
}
function hasModelEdits(){return !!$('#mi-fields')?.dataset.dirty}
function memoryResult(out){
  const reasons={duplicate:'已验证重复',dip:'回流待查',relocate:'重新定位',worse:'响应恶化',improved:'响应改善',conflict:'证据冲突'};
  const rows=out.ranked.map(k=>'候选 '+k).concat(out.duplicates.map(k=>'重复 '+k),
    out.matches.map(m=>m.key+' · '+reasons[m.reason]+' · '+m.sampleId.slice(0,10)),out.checks);
  return rows.map(x=>'<p>'+esc(x)+'</p>').join('')||'<p>暂无合格候选或可比证据</p>';
}
async function memoryDialog(){
  const id=t.id,caseRevision=db.cases.find(x=>x.id===id).revision;
  async function send(action,fields={}){
    if(t?.id!==id)throw Error('任务已切换，请重新打开');
    const response=await fetch('api/memory',{method:'POST',headers:{'Content-Type':'application/json',
      'x-via-workbench':'1','X-Via-Selection':'task/'+id},body:JSON.stringify({...fields,id,caseRevision,action})});
    const result=await response.json();
    if(!response.ok)throw Error(result.error);
    if(t?.id!==id||db.cases.find(x=>x.id===id)?.revision!==caseRevision)throw Error('任务已变化，请重新读取');
    return result;
  }
  try{
    const {events,scope,canConfirm}=await send('correctionList');
    const checks={verifyReturn:'核查回流',verifyExitCopper:'核查出线参考铜',relocate:'重新定位峰谷'};
    const names={peak:'峰',valley:'谷',entry:'入口',exit:'出口',barrel:'孔身',create:'录入',disable:'禁用',revoke:'撤销',expire:'到期',constraint:'约束',hypothesis:'假设'};
    const select=(name,keys)=>'<select aria-label="'+name+'" name="'+name+'">'+keys.map(k=>'<option value="'+k+'">'+(names[k]||checks[k])+'</option>').join('')+'</select>';
    const button=(op,label,i='')=>'<button class="btn" type="button" data-mem="'+op+'" data-index="'+i+'">'+label+'</button>';
    box('本案优化记忆',`<p>任务 ${esc(id)} · 周期 ${scope.cycleId} · 轮段 ${scope.roundStart}</p>
      <h3>改模前候选</h3><label>查询 JSON（target、evidenceIds、candidates）<textarea name="query" rows="4">{}</textarea></label>
      ${button('memoryQuery','查询候选')}<div id="memory-result" aria-live="polite">暂无查询结果</div>
      <h3>用户纠偏</h3>${events.map((e,i)=>`<p>${esc([names[e.op],names[e.kind],names[e.trigger.feature],names[e.trigger.role],checks[e.check],e.at,e.active?'生效':'未生效'].join(' · '))}
        ${canConfirm&&e.active?button('correctionDisable','禁用',i)+button('correctionRevoke','撤销',i):''}</p>`).join('')||'<p>暂无纠偏</p>'}
      ${canConfirm?select('feature',['peak','valley'])+select('role',['entry','exit','barrel'])+select('kind',['hypothesis','constraint'])+
        select('check',Object.keys(checks))+button('correctionCreate','发起独立确认'):'<p>当前只读。写入需本案操作权限与独立用户确认通道。</p>'}`);
    const form=modal.querySelector('form');
    form.onsubmit=e=>{e.preventDefault();e.stopPropagation()};
    form.onclick=async e=>{
      const b=e.target.closest('[data-mem]');
      if(!b||form.dataset.pending)return;
      form.dataset.pending='1';
      try{
        const data=Object.fromEntries(new FormData(form)),op=b.dataset.mem;
        if(op==='memoryQuery'){
          const {target,evidenceIds,candidates}=JSON.parse(data.query);
          const out=await send(op,{target,evidenceIds,candidates});
          form.querySelector('#memory-result').innerHTML=memoryResult(out);
          return;
        }
        const fields=op==='correctionCreate'?{kind:data.kind,check:data.check,trigger:{feature:data.feature,role:data.role}}:
          {correctionId:events[b.dataset.index].correctionId,reason:'用户确认'};
        await send(op,{...fields,scope,requestId:crypto.randomUUID()});
        modal.close();
        await request();
      }catch(err){notify(err.message)}finally{delete form.dataset.pending}
    };
  }catch(err){notify(err.message)}
}
function click(op,button){
  if(op==='memory')return memoryDialog();
  if(op==='version')return versionDialog();
  if(op==='version-copy')return copyVersion();
  if(op==='version-reload'&&!hasModelEdits()){
    const fresh=new URL(location.href);
    fresh.searchParams.set('reload',String(Date.now()));
    return location.replace(fresh.href)
  }
  if(op.startsWith('mi-'))return modelInputs.click(op,button);
  if(hasModelEdits()&&!['close','history','details','menu','export','report','plots','open-task-chat'].includes(op)&&!op.startsWith('stage'))
    return notify('请先保存本项或放弃修改，再继续操作。');
  if(op==='final-report')return exportFinalReport();
  if(op==='report')return exportReport(button);
  if(op==='plots')return openPlots(button);
  if(op==='close')return modal.close();
  if(op==='queue-settings')return queueSettings.open();
  if(op.startsWith('jq-'))return; // Bound directly inside the settings dialog.
  if(op==='reload')return request(null,{},'已重新读取本地记录');
  if(op.startsWith('cases-'))return caseDesk.click(op.slice(6),button);
  if(op.startsWith('opt-'))return optimizationDesk.click(op.slice(4));
  // The case desk is also available on the project home page without a selected task.
  if(op==='open-task-chat'){
    if(button)button.disabled=true;
    return sendToTaskChat({send:false}).finally(()=>{if(button)button.disabled=false});
  }
  if(op==='bind-current-chat'){
    if(button)button.disabled=true;
    return bindCurrentChat().finally(()=>{if(button)button.disabled=false});
  }
  if(op==='send-task-chat'){
    const field=$('#handoff');
    if(!field||button?.disabled||field.value.length>8192)return;
    if(button)button.disabled=true;
    const text=cleanBoundPrompt(field.value);
    return sendToTaskChat({prompt:text,send:true}).then(res=>{
      if(res?.ok&&res.sent&&modal.open&&field===$('#handoff'))modal.close();
    }).finally(()=>{if(button)button.disabled=false});
  }
  if(op==='draft'&&canDraft){
    const field=$('#handoff');
    if(!field||button?.disabled||field.value.length>8192)return;
    if(button)button.disabled=true;
    return window.parent.postMessage({type:'hfss-via-draft',text:field.value},location.origin)
  }
  if(op==='copy'){
    const el=$('#handoff');el.select();if(!navigator.clipboard)return notify('请按 Ctrl+C 复制选中文本');
    navigator.clipboard.writeText(el.value).then(()=>{modal.close();notify('已复制，粘贴到 '+el.dataset.target+' 即可')}).catch(()=>notify('请按 Ctrl+C 复制选中文本'));return
  }
  if(op.startsWith('boards-'))return boards.click(op,button);
  if(op==='new'||op==='newReviewed'){
    const reviewed=op==='newReviewed';
    const previous=modal.open&&$('#form')?.dataset.op==='new'?new FormData($('#form')):null;
    box('新建任务',`<div class="actions">${btn('new','从建模开始','board',reviewed?'':'chosen')+btn('newReviewed','已有签收模型','check',reviewed?'chosen':'')}</div><p>每个任务只填一对 P/N 网络、一个器件位号和一个界面。两端请分别建任务。${reviewed?'仅登记已审模型，直接进入配置预检。此处不回读工程文件。':''}</p>`+
    boards.projectFields()+
    taskNameField()+`<div class="grid2">${field('器件位号','refdes','例如 U1')}<label>目标界面<select name="interface"><option>BGA</option><option>Bump</option><option>连接器</option><option>其他</option></select></label>${field('P 网络','p','完整名称')+field('N 网络','n','完整名称')+field('P / N 引脚','pins','可选',false)+field('出线层','route','可选',false)}</div>`+
    field(reviewed?'签收工程位置':'局部工程位置（可选）','model','仅在已授权目录内查找优化配置',reviewed)+
    (reviewed?'<input type="hidden" name="reviewed" value="on">'+field('签收版本','version')+field('设计名','design','可选',false):''),'创建任务','new');
    const inputs=$('#form').elements;
    if(previous){
      for(const key of ['project','projectPath','name','refdes','interface','p','n','pins','route','model']){
        inputs.namedItem(key).value=previous.get(key)??''
      }
    }
    return boards.bindProject()
  }
  if(!t)return;
  if(op==='release-interrupted'){
    if(busy||button?.disabled||button?.isConnected===false)return;
    const item=localInterruption();
    if(disconnected||!item)return notify('请刷新后核对当前本机作业。');
    const {intentId,jobId,receiptHash}=item;
    if(button)button.disabled=true;
    return request('releaseInterrupted',{intentId,jobId,receiptHash},'已解除中断，原文件和已用预算已保留。')
      .finally(()=>{if(button)button.disabled=false})
  }
  if(op==='auto-run'||op==='auto-queue')return autoHandoff(op==='auto-queue');
  if(['pause','manual','resume'].includes(op)&&db.cases)return caseDesk.control(op,t.id);
  if(op==='deleteTask')return confirmDeletion();
  if(op==='back'&&canBack()){
    if(t.phase===1)return reopenModel(6);
    const destination=t.phase===2?'人工审模':t.phase===3?'优化配置':db.trialSteps[t.trial.length-1];
    const message=t.phase===2?'撤回本版审模确认，保留工程和已填写的配置。':
      t.phase===3?'撤回配置确认，保留已上传的 XML。重新确认后再继续基线。':'这一步将重新填写。保留原记录，不撤销 AEDT 改动或返还试调预算。';
    return box('回到'+destination,'<p>'+message+'</p>','返回上一步','back')
  }
  if(op==='approve'&&t.mode==='active'&&db.dag.current==='review'){
    return request('approve',{id:t.id,version:t.version,model:t.model,cycleId:t.cycleId??1},'审模通过，请核对优化配置')
  }
  if(op==='handoff'){
    if(!inDSH||t.phase!==0)return openHandoff();
    // 轮询间隔内可能已保存参数。令牌、任务版本和摘要必须来自同一份最新状态。
    const id=t.id;
    return request().then(state=>{
      if(!state)return;
      if(state!==db||t?.id!==id||t.phase!==0)return notify('任务或阶段已变化，请核对后重新交接。');
      return openHandoff()
    })
  }
  function openHandoff(){
    if(t.phase===3||t.phase===4)return progressHandoff();
    if(db.owner)return notify('当前任务已由 '+db.owner+' 认领。请先核对进度，避免重复分派。');
    const skill=t.phase<2?'hfss-via-opt-initial-modeling':'hfss-via-optimization';
    const initial=t.phase===0&&t.mode==='active'&&db.dag.current==='model';
    if(db.nativePlan?.interrupted)return notify(db.nativePlan.reason);
    if(db.nativePlan?.running)return notify('快速建模进行中 · '+db.nativePlan.reason+'，请勿重复启动');
    const fast=initial&&db.nativePlan?.available===true&&t.modelInputHash;
    const read=inDSH?taskRead()+'核对返回的顶层 id 和 revision，勿使用 workspaceRevision。'+(fast?'':'仅在授权后用 via_workbench_update 同步真实证据。'):`先读 workflows/via-workbench/README.md，在该目录运行 python sync.py --port ${location.port}，核对当前任务、版本和人工指令。`;
    const lead=`请用 ${skill} 跟进本机过孔工作台任务 ${t.id}。当前节点为 ${db.dag.currentStep}。\n${boards.handoff()}${read}任务编号不匹配时请停止。`;
    const optimization=`核对审模周期、派发记录（intent）、最佳版、最近试调版、下一步出发版（resumeVersion）、观察期和在途作业，以最新状态为准。若存在派发计划，请先核实外部作业，禁止重复派发。\n配置优先使用用户指定文件，否则只在授权范围内依次检查任务目录和初始工程同目录的 config.xml。只询问缺项。请先报告进度，暂不修改模型或发起求解。`;
    let instruction=optimization;
    if(t.mode!=='active'||t.phase===5)instruction='只核对状态，暂停、接手或归档的任务不得继续执行。';
    else if(t.phase===1)instruction='请给出已生成的 .aedt 路径和 Validate 回读，等待我在工作台审模。请勿代为确认或求解。';
    else if(fast){
      const target={id:t.id,revision:inDSH&&db.handoff?db.cases.find(row=>row.id===t.id).revision:db.revision,modelInputHash:t.modelInputHash};
      const run=inDSH?`只调用一次 via_workbench_build，参数为 ${JSON.stringify(target)}。`:
        `在 workflows/via-workbench 目录仅运行一次 python fast_model.py --port ${location.port} --id ${t.id} --hash ${t.modelInputHash} --revision ${db.revision}。`;
      instruction=`请在本任务副本建立初始模型。确认 nativePlan.available 为真，且状态中的 id、revision 和 modelInputHash 与下列参数完全一致，否则停止并提示变化。\n${run}\n工具会自动建模和登记证据，请勿重复逐项搭建或登记。完成后重新读取状态，给出 .aedt 路径、Validate 结果和报告，等待我审模。异常或超时请先核对状态，禁止重复启动。不要代替审模或启动求解。`;
    }
    else if(t.phase===0){
      const plan=db.modelPlan,key=db.dag.currentStep.split('.')[1];
      instruction=(!plan.readyKeys.includes(key)||!t.modelInputHash||t.boardId&&!t.steps.length)?
        '先核对裁剪状态和 modelPlan。仅提示实际缺少的建模参数，等我确认后再执行。请勿修改模型或求解。':
        `请按我已保存的建模参数继续完成当前和后续就绪步骤。核对本任务 modelInputHash 为 ${t.modelInputHash}，与最新状态不符时停止。读取 modelInputs 和 stackupFile，核实叠层附件的路径和摘要。只在该目标 modeling 目录内的工作副本建模。逐步复查 modelPlan、当前节点和版本，只在真实回读后用 step 携带当前 modelInputHash 和 detail 同步结果。遇到缺项或参数冲突时暂停并告知我。最终保存 .aedt，完成端口核对与 Validate 后提交 version、model、validated 和证据，等我审模。禁止启动求解。`;
    }
    if(initial&&!fast&&t.steps.length<5&&db.modelPlan.readyKeys.includes('component')){
      const port={bga:'BGA 焊球',bump:'Bump 凸点'}[t.modelInputs?.component?.kind];
      if(port)instruction+='\n第 5 步按已选的 '+port+'建模，保留器件原类型。';
    }
    if(initial&&!fast&&db.modelPlan.readyKeys.includes('setup')&&modelInputs.usingPreset())
      instruction+='\n第七步使用内置 112G SerDes 预设（serdes112g），无需索取脚本或手填扫频参数。若已有求解设置冲突，请保留原设置并告知我。';
    if(t.verification==='reviewed'&&t.signed)
      instruction+='\n请以工程师签收的手改版及其配套 AEDB 为基准。原始 Validate 回读只对应生成版，请重新核对保留的层、网络、端口和参考面。';
    const prompt=lead+'\n'+instruction;
    const readiness=fast?tag('快速建模已就绪 · 仅到 Validate','green'):
      initial&&db.nativePlan?.reason?`<p>快速建模暂不可用。${esc(db.nativePlan.reason)}</p>`:'';
    return handoffBox('交给 '+agentName,prompt,readiness)
  }
  if(op.startsWith('stage')){
    const phase=Number(op.slice(5));
    if(phase===currentNode().phase){modal.close();window.scrollTo(0,0);return}
    if(phase===2)return click('config');
    const entries=t.history.filter(it=>currentCycle(it)&&it.phase===phase);
    return box(db.phases[phase],(phase<=1?details():'')+(phase===0?t.steps.map((s,i)=>pair(db.modeling[i],s)).join(''):'')+entries.map(it=>pair(it.title,it.detail)).join('')+(phase>=3?activeRounds().filter(r=>(r.number===0)===(phase===3)).map(r=>pair(r.version,r.result+' · '+r.decision)).join(''):''))
  }
  if(op==='menu'){
    const change=t.mode==='active'&&t.phase!==5&&!pendingJob()&&!manualLocked();
    return box('任务操作',`<div class="menu">${btn('details','查看模型与端口','board')+btn('history','查看工作记录','list')+
      (t.phase>=2?btn('config','查看优化配置','settings'):'')+(change?btn('direction','调整方向','edit'):'')+
      (change&&t.phase>=1?btn('return','退回建模','sync'):'')+(change&&!t.trial.length?btn('finish','结束并归档','check'):'')+
      reportButton()+btn('export','导出完整记录 JSON','save')+(manualLocked()?'':btn('deleteTask','删除任务','trash','danger'))}</div>`)
  }
  if(op==='decisions')return box('原判定与配置重评',decisions());
  if(op==='details')return box('模型与端口',details());
  if(op==='config')return box('当前配置',configPanel()+pair('当前文件',c.path)+pair('确认快照',t.frozen));
  if(op==='history')return box('工作记录',(t.rounds.length||t.regrades?.length?btn('decisions','原判定与重评','list'):'')+oldReviews()+history(t.history.length,true));
  if(op==='export')return exportTask();
  if(op==='upload'){
    const chooser=$('#xml');
    chooser.dataset.revision=String(db.revision);
    return chooser.click()
  }
  if(op==='values')return box(c.preview?'模板示例值 · 未确认':'配置字段',Object.entries(c.values).map(([k,v])=>{
    if(k==='Anti-pad 半径步长'||k==='NFP 直径步长')return '';
    const unit=k.includes('频率')||k==='扫频上限'?' GHz':k.endsWith('门限')?' dB':k==='目标差分阻抗'?' Ω':
      /直径|半径|铜间距/.test(k)&&Number.isFinite(v)?' mil':'';
    const item=pair(k,k==='TDR 允许偏差'?Number((v*100).toPrecision(15))+' %':String(v)+unit);
    return k==='调整 NFP'&&v==='是'?item+pair('NFP 最小直径','目标信号孔功能 Pad 外径'):item
  }).join('')+geometryHelp()+pair('文件',c.path));
  if(op==='freeze')return box('确认本次配置',pair('主频段',band(false))+pair('高频段',band(true))+geometryLimits(c.values)+pair('试调轮数',c.values['最大试调轮数'])+
    geometryHelp()+'<p>请确认频段、制造约束和方向适用于本模型。</p>'+c.impacts.map(v=>`<p>${esc(v)}</p>`).join('')+afterFreezeOptions(),'确认配置','freeze');
  if(op==='prepare')return box(t.phase===3?'准备第 0 轮基线':'登记派发计划',
    '<p>先记录本次授权和工况，再到外部派发。这里只保存计划，不提交作业，也不扣预算。</p>'+
    pair('出发版',t.phase===3?t.signed:t.resumeVersion)+pair('配置快照',t.frozen)+
    field('可恢复模型版本','version','',true,'text',t.phase===3?t.signed:'')+
    area('授权依据、目标设计、Setup 和 Sweep'),'保存派发计划','prepare');
  if(op==='submit'&&t.intent)return box('登记已提交',
    '<p>只登记已在外部提交的作业。'+(t.phase===3?'第 0 轮不计入试调预算。':'登记后计 1 轮，之后中断仍计数。')+'</p>'+
    pair('派发记录号',t.intent.intentId)+pair('版本',t.intent.version)+
    field('外部作业编号','jobId')+area('回执依据与作业记录位置'),'登记已提交','submit');
  if(op==='abort'&&t.intent)return box('撤回派发计划',
    '<p>若已经发出作业，请先登记作业编号。状态不明确时保留计划，先核对外部队列。</p>'+
    check('notSubmitted','已核实没有发出作业',true)+area('核实依据与中断原因'),'撤回未派发计划','abort');
  if(op==='step'&&db.dag.current==='trial'){
    const i=t.trial.length,title=currentNode().steps.find(s=>s.id===db.dag.currentStep)?.label||currentNode().steps[i].label;
    box(title,(i===2?adjustmentFields():'')+
      (t.submission?pair('外部作业编号',t.submission.jobId)+pair('候选版',t.submission.version)+'<p>本轮已计入预算，登记取数不会重复扣除。</p>':'')+
      area(["异常位置、出发版和预期方向","层、孔心、网络、原值、目标和限制","本版调整说明及核对结果","外部求解记录、Setup、Sweep 和结果路径"][i]),'保存记录','step')
    if(i===2&&t.verification!=='reviewed'&&previewLayers().length)
      boards.bindLayer($('#form [name="layer"]'),previewLayers().map(layer=>layer.name));
    return
  }
  if(op==='record')return box('登记外部结果',
    '<p>仅登记已核实的外部证据。人工登记不执行原生回读。分界频点同时属于两个频段。</p>'+
    field('可恢复模型版本','version','',true,'text',t.submission?.version||(t.phase===3?t.signed:''),t.submission?'readonly':'')+
    `<div class="grid2">${['main','high'].map(k=>field((k==='main'?'主':'高')+'频段最差值 (dB)',k,'',true,'number')+field('频点 (GHz)',k+'Freq','',true,'number')).join('')}</div>`+
    roundInputFields()+field('S4P、TDR 及收敛记录位置','evidence')+area('结果与 TDR 平坦度','result')+field('下一步方向','direction')+
    field('TDR 观察窗口（选填）','tdrWindow','例如 10–80 ps',false)+
    `<div class="grid2">${field('噪声阈值 (Ω)','tdrNoiseOhm','有测量依据时填写',false,'number','','min="0"')+field('时间分辨率 (ps)','tdrResolutionPs','有测量依据时填写',false,'number','','min="0"')}</div>`+
    `<div class="grid2">${field('有符号偏移 (Ω)','tdrOffset','选填',false,'number')+field('起伏 (Ω)','tdrRipple','选填，非负',false,'number','','min="0"')}</div>`+
    (db.dag.current==='trial'?check('flatter','TDR 更平坦且偏移受控')+check('bandBetter','与最佳版对照后，确认全带表现更好')+
      '<p>以 TDR 平坦度为由延续试调时，两版需有相同的观察窗及完整偏移和起伏。两版都达标后，换版需提供超出求解波动的整带和高段依据。仅一段改善、持平或有取舍时，还需确认全带更好。</p>':'')+
    area('全带改善依据（选填）','bandEvidence',false)+
    check('dip','插损有待排查的凹陷')+check('verified','已核实收敛、端口、频段覆盖及同一 TDR 工况',true),'登记并比较','record');
  const map={
   pause:['暂停后续','暂停原因（选填）','工作台只暂停后续登记，外部在途求解需单独处理。'],
   manual:['工程师接手','交接说明（选填）','暂停工作流推进。接手后如改动固定结构，请恢复后退回建模复核。'],
   resume:['恢复工作',t.mode==='manual'?'接手期间的变更与复核结果':'说明（选填）','请核对最新模型和配置。'],
   note:['添加备注','工作备注'],direction:['调整方向','下一步要验证什么'],
   abort:[t.phase===3?'中断基线':'中断试调','中断原因',t.phase===3?'请另行确认外部作业状态。基线不计试调预算。':t.submission||t.trial.length===4?'本轮已计入预算。登记中断不会取消外部作业，请单独核对外部状态。':'只记录工作流中断，不会操作外部求解器。'],
   finish:['结束并归档','结论、保留版及未解决风险','归档后仅可查看和导出，外部求解需另行处理。'],
   return:['退回建模','返工原因','会保留历史，清除本轮选版和原几何预览。']
  };
  const d=map[op];if(!d)return;
  box(d[0],(d[2]?`<p>${esc(d[2])}</p>`:'')+(op==='return'?`<label>返回步骤<select name="step">${db.modeling.map((s,i)=>`<option value="${i}">${i+1} · ${esc(s)}</option>`).join('')}</select></label>`:'')+area(d[1],'detail',!d[1].includes('选填')),d[0],op)
}
document.addEventListener('click',e=>{const b=e.target.closest('[data-action]');if(b&&!busy)click(b.dataset.action,b)});
modal.addEventListener('input',e=>{if(e.target.form)e.target.form.dataset.edited='1'});
modal.addEventListener('cancel',e=>{if(busy)e.preventDefault()});
function roundInputFields(){
  const src=db.plotSources||{};
  return '<fieldset class="round-input"><legend>本轮保留曲线</legend>'+
    field('单端端口顺序 · 输入 P、输入 N、输出 P、输出 N','portOrder','例如 1,2,3,4')+
    (src.s4p?'<p>SDD11 / SDD21 · 使用本轮 JobQueue 回传的 S4P</p>':
      '<label>单端四端口文件<input type="file" accept=".s4p" name="s4p"></label>')+
    (src.tdr?'<p>Diff1 TDR · 使用本轮 JobQueue 回传的 CSV</p>':
      '<label>Diff1 阶跃阻抗 CSV<input type="file" accept=".csv" name="tdr"></label>'+
      '<p>仅导出同一解的 Time [ps] 和 TDRZ(Diff1) [ohm] 两列，确认使用 Hamming 窗。</p>')+
    (src.s4p&&src.tdr?'':'<details><summary>从任务目录读取（适合大文件）</summary>'+
      '<p>将缺少的文件放在本任务 measurements 下同一个子目录，命名为 channel.s4p 和 Diff1_TDR.csv。使用此方式时请勿再选附件。</p>'+
      field('子目录名','plotFolder','例如 round_03',false)+'</details>')+
    '<p>核对 Diff1 的正负极和入射方向。保存两张图后才会回收落选轮的作业文件。</p></fieldset>'
}
async function readPlotFiles(fields){
  const ports=fields.portOrder.trim().split(/[,，\s]+/).map(Number);
  if([...ports].sort().join(',')!=='1,2,3,4')throw Error('请按实际端口顺序填入 1 到 4 的四个不同编号');
  const files=['s4p','tdr'].filter(k=>k in fields&&fields[k].name);
  const folder=fields.plotFolder?.trim();
  if(folder&&files.length)throw Error('请从上传附件和任务子目录中选择一种方式');
  if(!folder&&['s4p','tdr'].some(k=>k in fields&&!files.includes(k)))throw Error('请补全本轮 S4P 和 Diff1 TDR 曲线');
  if(files.reduce((total,k)=>total+fields[k].size,0)>4194304)
    throw Error('附件合计超过 4 MiB，请通过任务目录 measurements 登记');
  const inputs={ports};
  if(folder)inputs.folder=folder;
  for(const k of files){
    const file=fields[k];
    if(!file.size||!file.name.toLowerCase().endsWith(k==='s4p'?'.s4p':'.csv'))throw Error('请核对 S4P 和 CSV 扩展名及文件内容');
    inputs[k]=await new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(String(reader.result).split(',')[1]);
      reader.onerror=()=>reject(Error('曲线附件读取失败'));
      reader.readAsDataURL(file)
    });
  }
  delete fields.s4p;
  delete fields.tdr;
  delete fields.plotFolder;
  delete fields.portOrder;
  fields.plotInputs=inputs
}
modal.addEventListener('change',e=>{
  const form=e.target.form;
  if(!form?.querySelector('[data-patch]'))return;
  const show=(selector,on)=>{
    const el=form.querySelector(selector);
    el.hidden=el.disabled=!on;
  };
  const patch=form.elements.kind.value==='groundPatch';
  show('[data-standard]',!patch);
  show('[data-patch]',patch);
  show('[data-copper="1"]',patch&&form.elements.bothSides.checked);
});
modal.addEventListener('submit',async e=>{
 e.preventDefault();
 if(busy)return;
 if(e.target.dataset.op==='queue-settings')return queueSettings.save(e.target);
 if(e.target.dataset.op.startsWith('mi-'))return modelInputs.submit(e.target);
 if(e.target.dataset.op.startsWith('boards-'))return boards.submit(e.target);
 const fields=Object.fromEntries(new FormData(e.target));
 if(e.target.dataset.op==='freeze')return confirmConfig(fields.handoff);
 if(e.target.dataset.op==='record'){
   busy=true;
   try{await readPlotFiles(fields)}
   catch(err){notify(err.message);return}
   finally{busy=false}
 }
 if(e.target.dataset.caseId)return caseDesk.submit(e.target,fields.detail);
 if(e.target.dataset.op==='deleteTask')return request('deleteTask',
   {confirmDelete:true,removeFiles:fields.removeFiles==='on'},fields.removeFiles?'任务和专属目录已删除':'任务记录已删除，磁盘文件已保留');
 if(e.target.dataset.op==='back')return request('back',fields.step==null?{}:{step:Number(fields.step)},'已返回，原记录保留');
 for(const k of ['netChanged','bridge','notSubmitted','validated','reviewed','verified','flatter','dip','bandBetter'])if(k in fields)fields[k]=fields[k]==='on';
 for(const k of ['tdrFocus','tdrNoiseOhm','tdrResolutionPs','tdrOffset','tdrRipple','tdrWindow','bandEvidence','proposedMil'])if(!fields[k]?.trim())delete fields[k];
 for(const k of ['beforeMil','afterMil','limitMil','gapMil','proposedMil','step','main','mainFreq','high','highFreq','tdrOffset','tdrRipple','tdrNoiseOhm','tdrResolutionPs'])if(k in fields)fields[k]=Number(fields[k]);
 if(e.target.dataset.op==='submit'&&t.intent)Object.assign(fields,{intentId:t.intent.intentId,version:t.intent.version});
 const event=fields.kind==='groundPatch'?patchFields(fields):fields;
 request(e.target.dataset.op,{...event,hash:c?.hash},'工作记录已更新')
});
$('#xml').onchange=e=>{
  const revision=e.target.dataset.revision??String(db.revision);
  delete e.target.dataset.revision;
  const file=e.target.files[0]; e.target.value='';if(!file)return;
  const name=file.name.trim().toLowerCase();
  if(!name.endsWith('.xml')||name.endsWith('.example.xml'))return notify('请将填写后的示例另存为 config.xml，再导入正式配置');
  if(file.size>4194304)return notify('配置文件最大 4 MiB');
  const reader=new FileReader();
  reader.onload=()=>{
    if(revision!==String(db.revision)||busy)return notify('任务已变化或正在更新，请核对后重新选择配置');
    request('upload',{data:String(reader.result).split(',')[1],filename:file.name},'已读取 XML，请核对预检结果')
  };
  reader.onerror=()=>notify('无法读取 XML 文件');reader.readAsDataURL(file)
};
async function watch(){
  if(watching||busy||modal.open||document.hidden)return;
  if(!db)return request();
  const observed=db,revision=db.revision,view=selection;
  const outdated=()=>busy||document.hidden||refreshOnReturn||db!==observed||db.revision!==revision||selection!==view;
  watching=true;
  try{
    const fresh=await readState();
    if(outdated()||modal.open||hasModelEdits())return;
    const casesChanged=caseDesk.active&&JSON.stringify(db.cases)!==JSON.stringify(fresh.cases);
    const autoChanged=JSON.stringify(db.baselinePlan)!==JSON.stringify(fresh.baselinePlan)||
      JSON.stringify(db.localInterruption)!==JSON.stringify(fresh.localInterruption);
    if(disconnected||view!==selectionOf(fresh)||revision!==fresh.revision||casesChanged||autoChanged||JSON.stringify(db.modelPlan?.issues)!==JSON.stringify(fresh.modelPlan?.issues)||JSON.stringify(db.nativePlan)!==JSON.stringify(fresh.nativePlan)||t?.storageError!==fresh.task?.storageError||t?.projectConfigAllowed!==fresh.task?.projectConfigAllowed||c?.hash!==fresh.config?.hash||JSON.stringify(c?.errors)!==JSON.stringify(fresh.config?.errors)||JSON.stringify(c?.warnings||[])!==JSON.stringify(fresh.config?.warnings||[])){
      showState(fresh);
      if(!render())return;
      if(!caseDesk.active)notify('已同步本机工作记录');
    }else{
      if(JSON.stringify(db.queue)!==JSON.stringify(fresh.queue)){
        db.queue=fresh.queue;
        if(caseDesk.active)updateQueue()
      }
      if(JSON.stringify(db.optimizations)!==JSON.stringify(fresh.optimizations)||
          JSON.stringify(db.resultStorage)!==JSON.stringify(fresh.resultStorage)){
        db.optimizations=fresh.optimizations;
        db.resultStorage=fresh.resultStorage;
        db.roundPlots=fresh.roundPlots;
        db.antipadPlots=fresh.antipadPlots;
        if(caseDesk.active)optimizationDesk.update()
      }
      if(!db.antipadLayers?.length&&fresh.antipadLayers?.length){
        db.antipadLayers=fresh.antipadLayers;
        db.antipadPreview=fresh.antipadPreview;
        db.antipadPlots=fresh.antipadPlots;
        if($('#diagram'))window.renderViaGeometry?.($('#diagram'),previewLayers());
      }
    }
  }catch{
    if(outdated())return;
    disconnected=true;const status=$('.local');if(status)status.textContent='本机服务已断开';
    if(caseDesk.active){updateQueue();optimizationDesk.update()}
  }finally{
    watching=false;
    if(refreshOnReturn){refreshOnReturn=false;watch()}
  }
}
function refreshVisible(){
  if(document.hidden)return;
  if(watching)refreshOnReturn=true;else watch()
}
document.addEventListener('visibilitychange',refreshVisible);
window.addEventListener?.('pageshow',e=>{if(e.persisted)refreshVisible()});
if(inDSH)window.addEventListener?.('message',e=>{
  if(e.source!==window.parent||e.origin!==location.origin)return;
  if(e.data?.type==='hfss-via-chat-context'){
    const next={ready:!!e.data.ready,inChat:!!e.data.inChat,embeddedRight:!!e.data.embeddedRight,boundTaskId:e.data.boundTaskId||null};
    const changed=next.ready!==dshChat.ready||next.inChat!==dshChat.inChat||next.embeddedRight!==dshChat.embeddedRight||next.boundTaskId!==dshChat.boundTaskId;
    dshChat=next;
    if(changed&&rendered)updateTaskChat();
    return
  }
  if(e.data?.type==='hfss-via-task-chat-result'){
    const pending=chatPending.get(e.data.requestId);
    if(!pending)return;
    chatPending.delete(e.data.requestId);
    pending.resolve(e.data);
    if(t?.id!==pending.id||caseDesk.active)return;
    if(e.data.ok){
      notify(e.data.bound?'已将当前对话绑定到本任务，后续直接对话即可。':
        e.data.sent?'已发送到本任务专属对话。':e.data.requestedSend?
          '未确认发送，原文已保留。请先核对专属对话和草稿。':'已打开本任务专属对话。');
    }else if(e.data.error){
      notify(e.data.error);
    }
    return
  }
  if(canDraft&&e.data?.type==='hfss-via-draft-result'&&modal.open&&$('#handoff')){
    if(e.data.ok)modal.close();
    notify(e.data.ok?'已追加到当前草稿，请核对后发送。':'当前对话不支持追加，请复制指令。');
  }
});
window.__viaHasEdits=()=>hasModelEdits()||chatDrafts.size>0||
  !!(modal.open&&modal.querySelector('form[data-edited]'));
window.__viaBooted=true;
inspectBuild();
setInterval(()=>{if(!document.hidden)inspectBuild()},30000);
setInterval(watch,5000);
request();
