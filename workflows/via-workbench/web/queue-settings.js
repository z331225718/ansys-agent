"use strict";
// The dialog has a separate revision (stamp). Neither credentials nor connection
// details belong in task state, exports, model tools or draft messages.
const queueSettings=(()=>{
  const running=r=>r.state==='running'||r.state==='stopping';
  const field=(label,key,value,min=1,max=2147483647)=>`<label>${label}
    <input type="number" name="${key}" min="${min}" max="${max}" required step="1" value="${esc(value)}"></label>`;
  const dimensions=[['cores','CPU 核'],['memoryGB','内存 GB'],['licenses','许可']];
  function budget({limits,build,solve}){
    return `<details class="jq-budget">
      <summary>本机并发预算<span>建模 ${limits.build} · 求解 ${limits.solve}</span></summary>
      <div class="jq-grid two">${field('建模并发','limits.build',limits.build)}${field('求解并发','limits.solve',limits.solve)}</div>
      ${[['limits','总容量',limits],['build','单项建模',build],['solve','单项求解',solve]].map(([group,label,row])=>
        `<div class="jq-grid">${dimensions.map(([key,name])=>field(label+' · '+name,group+'.'+key,row[key])).join('')}</div>`).join('')}
      <p>建模优先：CPU、内存申报按同类核算，求解的申报峰值不阻挡建模；并发数与许可跨类共享，求解仍按在途建模与求解申报核算。修改预算即时用于后续准入，不终止在途作业。</p>
    </details>`
  }
  function contents(data){
    const {config:c,policy,tokenSaved,vaultAvailable,tokenWarning,warning}=data;
    return `<div class="jq-section">
      <div class="jq-heading"><h3>服务器连接</h3>${data.configured?tag('已配置','green'):tag('尚未配置')}</div>
      ${warning?`<p class="banner">${esc(warning)}</p>`:''}
      <label>Master 地址<input name="server" type="url" placeholder="https://jobqueue.example.com:8000"
        autocomplete="off" spellcheck="false" required maxlength="300" value="${esc(c.server)}"></label>
      <p id="jq-transport" class="jq-warning" hidden>HTTP 会明文传输令牌，请仅连接可信内网，优先使用 HTTPS。</p>
      <label>API Token<input type="password" id="jq-secret" autocomplete="new-password" spellcheck="false"
        maxlength="4096" placeholder="${tokenSaved?'已加密保存，留空沿用':'输入 JobQueue 令牌'}"></label>
      <div class="jq-secret-note"><p>${vaultAvailable?'令牌由当前 Windows 用户加密，仅用于对应服务器。':'本机无法加密保存令牌，可临时输入令牌测试连接。'}</p>
      ${tokenSaved||tokenWarning?'<label class="tick"><input type="checkbox" name="clearToken">清除已存令牌</label>':''}</div>
      ${tokenWarning?`<p class="jq-warning">${esc(tokenWarning)}</p>`:''}
      <p id="jq-switch" class="jq-warning" hidden>更换服务器将清除原令牌。请为新地址输入对应令牌。</p>
      <div class="jq-check">${btn('jq-test','测试连接','sync')}<p>只查询 Worker，无需上传工程。</p></div>
      <div id="jq-result" aria-live="polite"></div>
    </div>
    <div class="jq-section"><h3>作业设置</h3><div class="jq-grid">
      <label>队列<select name="queue">${['normal','high','batch'].map(q=>`<option${c.queue===q?' selected':''}>${q}</option>`).join('')}</select></label>
      <label>Ansys 版本<input name="solverVersion" required pattern="20[0-9]{2}[.][12]" maxlength="6" title="如 2026.1 或 2025.2" value="${esc(c.solverVersion)}"></label>
      ${field('执行时限（秒）','timeoutSec',c.timeoutSec,60,86400)}</div>
      <label class="tick"><input type="checkbox" name="allowReal" ${c.allowReal?'checked':''}>允许真实求解，仍须逐案授权</label>
      ${budget(policy)}
    </div>
    <div class="jq-section" id="jq-scheduler"></div>`
  }
  function workers({workers,online,total},version){
    const match=workers.some(w=>w.online&&w.versions.includes(version));
    const deployed={ONLINE:'在线',DRAINED:'暂停接单',OFFLINE:'离线'};
    return `<section class="jq-workers">
      <div class="jq-heading"><strong>连接成功</strong><span>在线 ${online} / ${total} 台</span></div>
      ${workers.length?`<ul>${workers.map(w=>`<li>
        <div>${tag(deployed[w.status]||'未知',w.online?'green':'')}<strong>${esc(w.hostname)}</strong></div>
        <div>${esc(w.cores??'—')} 核 · ${esc(w.memoryGB??'—')} GB</div>
        <div>${w.versions.length?'Ansys '+esc(w.versions.join(' / ')):'未上报 Ansys 版本'}</div></li>`).join('')}</ul>`:''}
      ${total>workers.length?`<p>仅列出前 ${workers.length} 台，在线节点优先。</p>`:''}
      ${online&&!match?`<p class="jq-warning">所列在线节点均未上报 Ansys ${esc(version)}，请在真实求解前核对版本。</p>`:''}
      ${!online?'<p>尚无在线 Worker，请核对服务器上的 Worker 服务。</p>':''}
    </section>`
  }
  function values(form){
    const el=key=>form.elements.namedItem(key);
    const config={server:el('server').value.trim(),queue:el('queue').value,
      timeoutSec:el('timeoutSec').valueAsNumber,solverVersion:el('solverVersion').value.trim(),
      allowReal:el('allowReal').checked};
    const policy={limits:{},build:{},solve:{}};
    for(const input of form.querySelectorAll('.jq-budget input')){
      const [group,key]=input.name.split('.');
      policy[group][key]=input.valueAsNumber
    }
    const token=form.querySelector('#jq-secret').value;
    return {config,policy,clearToken:!!el('clearToken')?.checked,...(token?{token}:{})}
  }
  let current;
  async function open(){
    box('JobQueue 配置','<p id="jq-loading">正在读取本机配置…</p>');
    const loading=$('#jq-loading');
    try{
      const data=await apiAction('queueConfigRead');
      if(loading.isConnected&&modal.open)show(data)
    }catch(e){if(loading.isConnected)loading.textContent=e.message}
  }
  function show(data){
    box('JobQueue 配置',contents(data),'保存配置','queue-settings');
    modal.scrollTop=0;
    const form=$('#form'),find=sel=>form.querySelector(sel);
    const el=key=>form.elements.namedItem(key);
    const footer=find('footer'),submit=find('[type=submit]'),secret=find('#jq-secret');
    form.autocomplete='off';
    const done=find('footer [data-action=close]');
    done.textContent=done.title='完成';
    done.setAttribute('aria-label','完成');
    const feedback=document.createElement('p');
    feedback.setAttribute('role','status');feedback.className='jq-feedback';footer.prepend(feedback);
    const test=find('[data-action=jq-test]'),result=find('#jq-result'),schedule=find('#jq-scheduler');
    let runner=data.runner,dirty=false,working=false,testing=false,probeId=0,poll;
    const live=()=>modal.open&&form.isConnected;
    const message=(text,error=false)=>{
      feedback.classList.toggle('jq-warning',error);feedback.textContent=text
    };
    function controls(){
      const active=running(runner);
      submit.disabled=working||testing;
      test.disabled=working||testing||!!el('clearToken')?.checked;
      // 调度运行中仍可改本机并发预算；预算即时生效且不打断当前轮询。
      for(const input of form.querySelectorAll('.jq-section:not(#jq-scheduler) input,.jq-section select'))
        input.disabled=working||(active&&!input.closest('.jq-budget'));
      secret.disabled=working||active||!!el('clearToken')?.checked;
      if(el('clearToken'))el('clearToken').disabled=working||active||!!secret.value;
      find('#jq-transport').hidden=!/^http:\/\//i.test(el('server').value);
      find('#jq-switch').hidden=!(data.tokenSaved&&el('server').value.trim()!==data.config.server);
      secret.placeholder=data.tokenSaved&&find('#jq-switch').hidden?'已加密保存，留空沿用':'输入 JobQueue 令牌';
      const start=find('[data-action=jq-start]');
      if(start)start.disabled=working||testing||dirty||!data.configured||!data.tokenSaved;
      const confirm=find('[data-action=jq-confirm]');
      if(confirm)confirm.disabled=working||testing||dirty
    }
    function scheduler(){
      const active=running(runner),stopping=runner.state==='stopping';
      const titles={running:'运行中',stopped:'未运行',failed:'已异常停止',stopping:'正在停止'};
      schedule.innerHTML=`<div class="jq-heading"><h3>本机优化调度</h3>${tag(titles[runner.state],active?'green':runner.state==='failed'?'amber':'')}</div>
        <div class="jq-check"><p>${esc(active||runner.state==='failed'?runner.message:
          data.tokenSaved?'只推进已授权且由 DSH 分派的计划。退出工作台服务后停止。':'保存服务器和令牌后，即可在这里启动优化调度。')}</p>
          ${active?btn('jq-stop','停止调度'):btn('jq-start','启动调度','play')}</div>`;
      if(active){
        const stop=find('[data-action=jq-stop]');
        stop.disabled=stopping;
        stop.onclick=()=>command('Stop')
      }else{
        find('[data-action=jq-start]').onclick=()=>{
          schedule.innerHTML=`<p class="banner">确认向 ${esc(data.config.server)} 持续派发本工作台已授权且已分派的优化计划？包括随后分派的计划，模拟也会上传工程副本。${data.config.allowReal?'已逐案授权的真实计划可消耗求解许可。':''}</p>
            <div class="actions">${btn('jq-back','取消启动')}${btn('jq-confirm','确认启动','play','primary')}</div>`;
          find('[data-action=jq-back]').onclick=scheduler;
          find('[data-action=jq-confirm]').onclick=()=>command('Start');
          schedule.scrollIntoView({block:'end'})
        }
      }
      controls();
      clearTimeout(poll);
      if(active)poll=setTimeout(async()=>{
        if(!live()||working)return;
        try{
          const status=await apiAction('queueConfigStatus');
          if(!live()||working)return;
          if(status.state!==runner.state||status.message!==runner.message)message(status.message);
          runner=status;scheduler()
        }catch{message('无法读取调度状态，请重新打开配置核对。',true)}
      },stopping?750:4000)
    }
    async function command(op){
      if(working||!live())return;
      working=busy=true;controls();
      try{
        runner=await apiAction('queueConfig'+op,{stamp:data.stamp,server:data.config.server,confirm:op==='Start'});
        message(runner.message)
      }catch(e){message(e.message,true)}
      finally{working=busy=false;scheduler()}
    }
    async function probe(){
      if(working||testing||!el('server').reportValidity())return;
      const id=++probeId;
      testing=true;controls();message('');
      result.innerHTML='<p>正在验证令牌并查询 Worker…</p>';
      const {config,token}=values(form);
      try{
        const response=await apiAction('queueConfigProbe',{stamp:data.stamp,config,token});
        if(live()&&probeId===id)result.innerHTML=workers(response,config.solverVersion)
      }catch(e){
        if(live()&&probeId===id)result.innerHTML=`<p class="jq-warning">${esc(e.message)}</p>`
      }finally{
        if(live()&&probeId===id){testing=false;controls()}
      }
    }
    test.onclick=probe;
    form.addEventListener('invalid',e=>{
      const parent=e.target.closest('details');
      if(parent)parent.open=true
    },true);
    form.oninput=e=>{
      dirty=true;
      done.textContent=done.title='取消';
      done.setAttribute('aria-label','取消');
      if(e.target===el('server'))secret.value='';
      if(e.target.closest('.jq-budget')){
        find('.jq-budget summary span').textContent=`建模 ${el('limits.build').value||'—'} · 求解 ${el('limits.solve').value||'—'}`
      }
      if(e.target===el('server')||e.target===secret||e.target===el('solverVersion')||e.target===el('clearToken')){
        probeId++;testing=false;result.replaceChildren()
      }
      if(find('[data-action=jq-confirm]'))scheduler();
      message('尚未保存');controls()
    };
    scheduler();
    current={form,save:async()=>{
      if(working||testing)return;
      const body=values(form);
      if(body.token&&!data.vaultAvailable)return message('当前系统不能加密保存令牌，请清空令牌后再保存。',true);
      working=busy=true;controls();
      try{
        const updated=await apiAction('queueConfigSave',{...body,stamp:data.stamp});
        secret.value='';
        const previous=result.innerHTML;
        show(updated);
        $('#jq-result').innerHTML=previous;
        $('.jq-feedback').textContent=updated.tokenSaved?'已保存，令牌已加密':'已保存，未存储令牌'
      }catch(e){message(e.message,true)}
      finally{working=busy=false;if(live())controls()}
    }};
    modal.addEventListener('close',()=>{
      secret.value='';clearTimeout(poll);
      if(current?.form===form){current=null;form.remove();watch()}
    },{once:true})
  }
  return {open,save:form=>current?.form===form&&current.save()}
})();
