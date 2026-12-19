"use strict";
// Board pages share the task workspace's revision, modal, dispatcher and read-only polling.
const boards=(()=>{
  const labels={importing:'转换与索引中',ready:'索引可用',failed:'导入失败'};
  const headline=()=>db.board?`${db.board.project} / ${db.board.name} · ${labels[db.board.status]}`:'项目首页';
  const next=()=>({ready:'选择差分网络和器件端，创建优化目标。',importing:'正在生成整板 AEDB，重开后核对网络和引脚。',failed:'核对转换器和原始文件后重试。'}[db.board?.status]||'导入 BRD 或 MCM，或继续已有任务。');
  const stateTag=b=>tag(labels[b.status]||'已接收',b.status==='ready'?'green':'amber');
  const size=n=>n<1024?n+' B':n<1048576?(n/1024).toFixed(1)+' KiB':(n/1048576).toFixed(1)+' MiB';
  const formatBox=b=>b?`(${b[0]}, ${b[1]}) → (${b[2]}, ${b[3]}) mm`:'';
  const source=b=>pair('原始文件',b.filename)+pair('文件大小',size(b.size))+pair('SHA-256',b.sha256)+pair('板次 ID',b.id)+pair('整板 AEDB',b.aedb);
  const tasksFor=id=>db.tasks.filter(x=>id?x.boardId===id:!x.boardId);
  function taskRows(tasks){
    const owners=new Map((db.cases||[]).map(x=>[x.id,x.owner]));
    return tasks.slice().reverse().map(x=>{
      const state={paused:'已暂停',manual:'已接手'}[x.mode]||db.phases[x.phase];
      return `<button class="source-line" data-action="boards-task" data-id="${esc(x.id)}">
        <span><strong>${esc(x.name)}</strong><small>${esc([x.refdes,x.interface,x.p,x.n,x.version,owners.get(x.id)&&'负责人 '+owners.get(x.id)].filter(Boolean).join(' · ')||x.id)}</small></span>
        ${tag(state)}${icon('arrow')}</button>`
    }).join('');
  }
  function taskList(id,tasks=tasksFor(id)){
    if(!id&&!tasks.length)return '';
    return `<section class="panel">${head(id?'优化目标':'独立任务',tag(tasks.length+' 项'))}
      ${taskRows(tasks)||'<div class="inner"><p>还没有优化目标。每个目标对应一对 P/N 和一个器件端，两端请分别创建。</p></div>'}</section>`
  }
  function removeButton(project,board){
    const label=board?'删除板子':'删除项目';
    return `<button type="button" class="btn plain danger source-remove"
      data-action="boards-delete-${board?'board':'project'}" data-project="${esc(project)}"${board?` data-id="${esc(board.id)}"`:''}
      aria-label="${label} ${esc(board?board.name:project)}">${icon('trash')}${label}</button>`
  }
  function projectPanel(project,{items,standalone}){
    const counts=[items.length&&items.length+' 个板次',standalone.length&&standalone.length+' 个独立任务'].filter(Boolean).join(' · ');
    return `<section class="panel source-project">
      ${head(`<span>${esc(project||'未命名项目')}</span>${tag(counts)}`,project?removeButton(project):'')}
      ${items.map(b=>`<div class="source-board-row">
        <button class="source-line" data-action="boards-open" data-id="${esc(b.id)}">
          <span><strong>${esc(b.name)}</strong><small>${esc(b.filename)} · ${esc((b.sha256||b.id).slice(0,10))} · ${tasksFor(b.id).length} 个目标</small></span>
          ${stateTag(b)}${icon('arrow')}</button>
        ${removeButton(project,b)}</div>`).join('')}
      ${standalone.length&&items.length?'<h3 class="source-independent">独立任务</h3>':''}
      ${taskRows(standalone)}</section>`
  }
  function home(){
    if(db.board)return boardPage(db.board);
    const projects=new Map();
    function group(project){
      if(!projects.has(project))projects.set(project,{items:[],standalone:[]});
      return projects.get(project)
    }
    for(const b of (db.boards||[]).slice().reverse())group(b.project).items.push(b);
    const ungrouped=[];
    for(const x of tasksFor(null)){
      if(x.project)group(x.project).standalone.push(x);
      else ungrouped.push(x)
    }
    const rows=Array.from(projects,([project,group])=>projectPanel(project,group)).join('')+taskList(null,ungrouped);
    return `<main class="board-home">
      <div class="source-intro ${rows?'populated':''}">
        <div><h1>项目与源板</h1><p>导入 PCB 或封装，从同一板次创建多个独立的优化目标。</p></div>
        ${btn('boards-import','导入源板','upload','primary')}
        ${rows?'':`<svg viewBox="0 0 250 130" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.5">
          <defs><pattern id="pads" width="22" height="22" patternUnits="userSpaceOnUse"><circle cx="11" cy="11" r="4"/></pattern></defs>
          <rect x="0" y="4" width="85" height="124" fill="url(#pads)" stroke="none"/>
          <path d="M81 33h43l40 40h84M81 55h34l40 40h93" stroke-width="4"/>
          <path d="M81 11h84l35 35h48M81 77h25l40 40h102M81 99h16l29 29"/>
        </svg>`}
      </div>
      <div class="source-columns"><div class="source-stack">${rows}</div>
      <section class="panel source-legacy">${head('已有模型')}
        <button class="source-line" data-action="new">${icon('board')}<span><strong>从局部工程开始</strong><small>登记建模步骤、Validate 和送审资料</small></span>${icon('arrow')}</button>
        <button class="source-line" data-action="newReviewed">${icon('check')}<span><strong>已有签收模型</strong><small>沿用已签收版，进入优化配置预检</small></span>${icon('arrow')}</button>
      </section></div>
      <p class="source-foot">首次创建项目时，请指定空间充足的本机目录。导入和裁剪不会启动求解。</p>
    </main>`
  }
  function boardPage(b){
    const ready=b.status==='ready',failed=b.status==='failed';
    const stats=[['设计',b.design],['网络',b.netCount],['引脚',b.pinCount],['信号层',b.layers?.length]];
    const steps=db.dag?.nodes.find(node=>node.id==='board')?.steps||[];
    return `<main class="board-home source-stack">
      <div class="row crumb"><div>${esc(b.project)}<span>/</span>${esc(b.filename)}</div>${btn('reload','刷新','sync','plain')}</div>
      <div class="row source-title"><div><h1>${esc(b.name)}</h1>${stateTag(b)}</div>
        ${ready?btn('boards-target','新建优化目标','plus','primary'):failed?btn('boards-retry','重试导入','sync','primary'):''}</div>
      <section class="panel"><div class="inner">
        <ol class="source-steps" aria-label="源板 DAG">${steps.map((s,i)=>`<li class="${esc(s.state)}" ${s.state==='current'?'aria-current="step"':''}><i>${s.state==='done'?icon('check'):i+1}</i>${esc(s.label)}</li>`).join('')}</ol>
        ${ready?`<dl class="source-stats">${stats.map(([k,v])=>`<div><dt>${k}</dt><dd>${esc(v??'—')}</dd></div>`).join('')}</dl>`
          :failed?`<div class="banner" role="alert">${esc(b.error||'未读到有效索引')}</div>`:'<progress aria-label="正在转换源板"></progress>'}
        ${b.projectPath?pair('项目目录',b.projectPath):'<p class="banner">旧版板次仍用原目录。需要换盘时，请先指定项目目录并重新导入板次。</p>'}
        <p>${next()}</p>
        <details class="source-detail"><summary>源板记录 · ${esc((b.sha256||b.id).slice(0,12))}</summary>
          ${source(b)}${ready?pair('索引范围',formatBox(b.bounds))+pair('层名',b.layers?.join(' · ')):''}</details>
      </div></section>
      ${taskList(b.id)}
      <div class="actions source-board-actions">${btn('boards-import','导入另一板次','upload')}${removeButton(b.project,b)}</div>
    </main>`
  }
  function origin(){
    if(!t.boardId)return '';
    const b=db.board;
    return `<div class="source-origin">
      <button data-action="boards-open" data-id="${esc(t.boardId)}">${icon('board')}${esc(b?[b.project,b.name].join(' / '):t.sourceFilename)}</button>
      ${b?.status==='ready'?btn('boards-target','新建优化目标','plus','plain'):''}</div>`
  }
  function taskLabel(item){
    const source=db.boards?.find(b=>b.id===item.boardId);
    return [item.name,source?.project||item.project,source?.name,item.interface].filter(Boolean).join(' · ')
  }
  const widthLabel=width=>width?`每根 ${width} mm`:'沿用源板线宽';
  // Mirror layer_names.candidates for suggestions only. Saving still uses the server's layer table.
  function layerParts(text){
    const hits=Array.from(text.matchAll(/(?<![a-z0-9])l(?:ayer)?[ _-]?([0-9]+)/g));
    if(hits.length!==1)return null;
    const [hit]=hits;
    return {prefix:text.slice(0,hit.index),number:hit[1].replace(/^0+/,'')||'0',suffix:text.slice(hit.index+hit[0].length)}
  }
  function layerMatches(query,names){
    const folded=query.toLowerCase(),part=layerParts(folded);
    const exact=[],insensitive=[],numbered=[];
    for(const name of names){
      const text=name.trim().toLowerCase();
      if(name===query)exact.push(name);
      else if(text===folded)insensitive.push(name);
      else if(part){
        const other=layerParts(text);
        if(other?.number===part.number&&(!part.prefix&&!part.suffix||
            part.prefix===other.prefix&&part.suffix===other.suffix))numbered.push(name)
      }
    }
    return exact.length?exact:insensitive.length?insensitive:numbered
  }
  let hintId=0;
  function bindLayer(input,source,multiple=false){
    const names=(source||[]).filter(name=>typeof name==='string'&&name.trim());
    const host=input?.closest?.('label');
    if(!host||!names.length)return ()=>{};
    const hint=document.createElement('div');
    hint.className='layer-hint';hint.id='layer-hint-'+(++hintId);
    hint.setAttribute('aria-live','polite');
    input.setAttribute('aria-describedby',hint.id);
    host.after(hint);
    function update(){
      const value=input.value,replacements=[];
      const tokens=[];
      for(const group of value.matchAll(multiple?/[^,，/]+/g:/.+/g)){
        const raw=group[0].trim();
        if(!raw)continue;
        const start=group.index+group[0].indexOf(raw);
        // A conductor name may itself contain spaces. Treat an intact match as a unit.
        if(!multiple||layerMatches(raw,names).length)tokens.push({raw,start});
        else for(const word of raw.matchAll(/\S+/g))tokens.push({raw:word[0],start:start+word.index})
      }
      function buttons(candidates,start,end){
        return `<div class="layer-picks">${candidates.map(name=>{
          const i=replacements.push({name,start,end})-1;
          return `<button type="button" data-layer-index="${i}">${esc(name)}</button>`
        }).join('')}</div>`
      }
      const rows=tokens.map(({raw,start})=>{
        const found=layerMatches(raw,names),text=esc(raw);
        if(!found.length)return multiple?`<span>${text} · 保留网络名</span>`:'<span class="layer-warn">层表中未找到该名称，请核对层号或全名。</span>';
        if(found.length===1&&found[0]===raw)return `<span>已匹配 · ${text}</span>`;
        return (found.length===1?`<span>${text} 对应</span>`:`<span class="layer-warn">${text} 有多个匹配，请选全名</span>`)+
          buttons(found,start,start+raw.length)
      });
      if(!tokens.length||multiple&&/[,，/\s]$/.test(value)){
        rows.push(`<details><summary>可选层名（${names.length}）</summary>${buttons(names,value.length,value.length)}</details>`)
      }
      hint.innerHTML=rows.join('');
      hint.onclick=e=>{
        const pick=replacements[e.target.closest('[data-layer-index]')?.dataset.layerIndex];
        if(!pick||value!==input.value)return;
        let left=value.slice(0,pick.start),right=value.slice(pick.end);
        if(multiple&&/\s/.test(pick.name)){
          // Isolate a multiword name from adjacent, whitespace-delimited references.
          if(/[^,，/\s]\s+$/.test(left))left=left.replace(/(\s+)$/,',$1');
          if(/^\s+[^,，/\s]/.test(right))right=','+right
        }
        input.value=left+pick.name+right;
        const cursor=left.length+pick.name.length;
        input.focus();input.setSelectionRange(cursor,cursor);
        input.dispatchEvent(new Event('input',{bubbles:true}))
      }
    }
    input.addEventListener('input',update);
    update();
    return update
  }
  const frequencyDefault=10;
  const widthEditors=new WeakMap(),stackupUploads=new WeakMap();
  function widthField(task){
    const z=task?.impedance,decimal='inputmode="decimal" autocomplete="off" maxlength="32"';
    return `<section class="source-z" aria-label="差分阻抗与线宽">
      <div class="source-z-head"><b>差分阻抗</b><span id="z-reading"></span><button type="button" class="btn plain" id="z-retry">重新测算</button></div>
      <div class="grid2">
        ${field('目标差分阻抗 (Ω)','targetOhm','留空仅测量',false,'text',z?.targetOhm??'',decimal)}
        ${field('频率 (GHz)','frequencyGHz',String(frequencyDefault),false,'text',z?.frequencyGHz??frequencyDefault,decimal)}
      </div>
      <div class="source-z-stack">
        <input type="file" id="z-xml" accept=".xml,application/xml,text/xml" hidden>
        <button type="button" class="btn" id="z-upload">${icon('upload')}选择叠层 XML</button>
        <span id="z-stack"></span><button type="button" class="btn plain" id="z-clear" hidden>撤销上传</button>
      </div>
      <label id="z-options" hidden>选择耦合线段<select id="z-choice"></select></label>
      <div id="z-result" role="status" aria-live="polite"></div>
    </section><div class="source-width">
      ${field('手动指定单根线宽（选填）','traceWidthMm','留空沿用源板线宽',false,'text',z?.targetOhm?'':task?.traceWidthMm,
        'inputmode="decimal" autocomplete="off" maxlength="32" aria-describedby="width-hint"')}
      <label>单位<select name="traceWidthUnit"><option>mm</option><option>mil</option></select></label>
      <output aria-live="polite"></output>
    </div>
    <p id="width-hint">填目标时固定中心距，仅调整所选层耦合组的整条 P/N 走线（Path）。手动改宽会调整经过选区的两网走线。操作仅在副本进行，焊盘和多边形铜皮不变。</p>`
  }
  function widthMm(raw,unit){
    if(typeof raw!=='string')return null;
    const value=raw.trim();
    if(!value)return '';
    if(value.length>32||!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(value)||!(Number(value)>0))return null;
    if(unit==='mm')return value;
    if(unit!=='mil')return null;
    // 1 mil = 254/10000 mm。保留输入精度，避免浮点尾数或科学计数法。
    const [integral,fraction='']=value.split('.'),scale=fraction.length+4;
    const digits=(BigInt(integral+fraction)*254n).toString().padStart(scale+1,'0');
    const mm=(digits.slice(0,-scale)+'.'+digits.slice(-scale)).replace(/\.?0+$/,'');
    return mm.length<=32?mm:null
  }
  function impedanceSummary(z){
    if(!z)return '';
    const length=x=>Number.isFinite(x)?mm(x)+' mm':'—';
    const resistance=x=>Number.isFinite(x)?Number(x.toFixed(3))+' Ω':'—';
    const target=z.targetOhm!=null;
    const row=(name,before,after)=>`<tr><th scope="row">${name}</th><td>${before}</td>${target?`<td>${after}</td>`:''}</tr>`;
    const layers=[z.topReference,z.bottomReference].filter(Boolean);
    const gap=Number.isFinite(z.finalWidthMm)?z.pitchMm-z.finalWidthMm:null;
    return `<div class="source-z-summary">
      <div class="source-z-head"><b>${esc(z.layer)}</b><span>${esc(z.frequencyGHz)} GHz${target?' · 目标 '+resistance(z.targetOhm):''}</span></div>
      <table><thead><tr><th scope="col">差分对</th><th scope="col">当前</th>${target?'<th scope="col">改宽后</th>':''}</tr></thead><tbody>
      ${row('差分阻抗',resistance(z.actualOhm),resistance(z.finalOhm))}
      ${row('单根线宽',length(z.widthMm),length(z.finalWidthMm))}
      ${row('净间距',length(z.gapMm),length(gap))}
      </tbody></table>
      <p>中心距 ${length(z.pitchMm)} · 耦合长度 ${length(z.lengthMm)}</p>
      <p>${esc(z.stackupName||'源板叠层')}${z.xmlLayer?' · '+esc(z.xmlLayer):''}${layers.length?' · 参考层 '+esc(layers.join(' / ')):''}</p>
    </div>`
  }
  function bindWidth(task,route=null,editing=task){
    const form=$('#form'),submit=form.querySelector('[type=submit]'),boardId=db.board.id,revision=db.revision;
    const input=$('.source-width input'),unit=$('.source-width select'),hint=$('.source-width output');
    const target=form.elements.namedItem('targetOhm'),freq=form.elements.namedItem('frequencyGHz');
    const result=$('#z-result'),choices=$('#z-choice'),file=$('#z-xml'),stack=$('#z-stack'),clear=$('#z-clear');
    const existing=editing?.stackupFile,prior=task?.impedance,uploaded=stackupUploads.get(form);
    const hintRoute=bindLayer(route,db.board.layers);
    let range,match,timer,version=0,lastKey,layer=prior?.layer||route?.value||'',choice=prior?.choice||'';
    let stackupKey=uploaded?.stackupKey||'',uploading=false,uploadSequence=0,uploadError='';
    let automaticRoute=route?.value===prior?.layer?route?.value:'',resolvedRoute='';
    function update(){
      const value=widthMm(input.value,unit.value);
      hint.textContent=value===null?'请输入大于零的十进制线宽。':value&&unit.value==='mil'?widthLabel(value):'';
    }
    input.oninput=unit.onchange=update;
    update();
    const wantsTarget=()=>!!target.value.trim();
    const number=raw=>/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(raw.trim())?Number(raw):NaN;
    function params(){
      return {boardId,...range,layer,choice,targetOhm:wantsTarget()?number(target.value):null,
        frequencyGHz:freq.value.trim()?number(freq.value):frequencyDefault,
        ...(existing?{taskId:editing.id}:{}),...(stackupKey?{stackupKey}:{})}
    }
    // In JSON a failed number parse becomes null, just like the measure-only target.
    const signature=()=>JSON.stringify([params(),target.value,freq.value]);
    const active=()=>widthEditors.get(form)===editor&&form.isConnected&&result.isConnected!==false&&!form.closest?.('dialog:not([open])')&&
      db.revision===revision&&db.board?.id===boardId;
    const blocked=()=>!range||uploading||!!uploadError||(wantsTarget()&&!match?.token);
    const message=(msg,error=false)=>{
      result.innerHTML=`<p class="${error?'z-error':''}">${esc(msg)}</p>`;
      submit.disabled=blocked()
    };
    function setChoices(list,selected){
      const options=[...list];
      $('#z-options').hidden=!options.length||!!selected&&options.length===1&&!choice;
      const format=x=>Number.isFinite(x)?mm(x):'—';
      const width=x=>x.widthMm==null?[format(x.pWidthMm),format(x.nWidthMm)].join('/'):format(x.widthMm);
      const chosen=x=>x.layer===(selected?.layer??layer)&&(x.choice||'')===(selected?.choice??choice);
      choices.innerHTML='<option value="">选择出线层与线段</option>'+options.map((x,i)=>
        `<option value="${i}" ${chosen(x)?'selected':''}>${esc(x.layer)}${x.reachesEdge?' · 切边':''} · 宽 ${width(x)} · 中心距 ${format(x.pitchMm)} · 长 ${format(x.lengthMm)} mm</option>`).join('');
      choices.onchange=()=>{
        const item=options[choices.value];
        layer=item?.layer||'';choice=item?.choice||'';
        refresh()
      }
    }
    async function calculate(args,id){
      const current=()=>id===version&&active()&&lastKey===signature();
      if(!current())return;
      try{
        const data=await apiAction('boardImpedance',args,revision);
        if(!current())return;
        if(data.revision!==revision)throw Error('记录已变化，请关闭弹窗并刷新后核对。');
        if(data.pending){
          message(data.detail||'正在读取走线与叠层…');
          timer=setTimeout(()=>calculate(args,id),900);
          return
        }
        const z=data.match,typed=route?.value.trim(),resolved=data.resolvedLayer||args.layer;
        // Keep the server's expansion of the typed alias when the user picks a specific segment.
        if(typed&&typed===args.layer)resolvedRoute=resolved;
        if(data.choices)setChoices(data.choices,z);
        if(!z)return message(data.detail||(data.choices?.length?'请选择耦合线段。':'未找到可测量的差分线段。'),true);
        if(!Number.isFinite(z.actualOhm)||z.frequencyGHz!==args.frequencyGHz||(z.targetOhm??null)!==args.targetOhm||
           (resolved&&resolved!==z.layer)||(args.choice&&args.choice!==z.choice))
          throw Error('计算结果与当前选择不符，请重新测算。');
        if(wantsTarget()&&typed&&route.value!==automaticRoute&&typed!==z.layer&&resolvedRoute!==z.layer)
          throw Error('所选线段与手填出线层不符，请修改或清空出线层后再测算。');
        if(args.targetOhm!==null&&(!z.token||
           !Number.isFinite(z.finalWidthMm)||!(z.finalWidthMm>0&&z.finalWidthMm<z.pitchMm)||!Number.isFinite(z.finalOhm)||
           Math.abs(z.finalOhm-args.targetOhm)>.1))
          throw Error(data.detail||'当前条件不能达到目标 ±0.1 Ω，请核对目标或叠层。');
        match=z;
        if(route&&(!route.value||route.value===automaticRoute)){
          route.value=automaticRoute=z.layer;hintRoute()
        }
        $('#z-reading').textContent=`${z.layer} · ${Number(z.actualOhm.toFixed(3))} Ω`;
        result.innerHTML=impedanceSummary(z)+(data.detail?`<p>${esc(data.detail)}</p>`:'')+
          (wantsTarget()?`<p class="z-ready">复算符合目标 ±0.1 Ω。确认裁剪时采用计算线宽，建模沿用${stackupKey||existing?'当前叠层 XML':'从源板生成的叠层 XML'}。</p>`:'');
        submit.disabled=blocked()
      }catch(err){
        if(current())message(err.message+(wantsTarget()?' 清空目标可改为手动设置。':''),true)
      }
    }
    function refresh(force=false){
      if(!active())return;
      const args=params(),key=signature();
      if(!force&&lastKey===key)return;
      lastKey=key;match=null;clearTimeout(timer);
      const id=++version;
      $('#z-reading').textContent='';
      input.disabled=unit.disabled=$('.source-width').hidden=wantsTarget();
      if(uploading||uploadError)return message(uploadError||'正在核对叠层 XML…',!!uploadError);
      if(!range)return message('选择引脚并确认有效裁剪框后自动测量。');
      if(wantsTarget()&&!(args.targetOhm>0))return message('请输入大于零的目标阻抗，或留空仅测量。',true);
      if(!(args.frequencyGHz>0))return message('请输入大于零的频率。',true);
      message(wantsTarget()?'正在计算目标线宽…':'正在测量当前差分阻抗…');
      timer=setTimeout(()=>calculate(args,id),300)
    }
    const editor={
      select(data,bbox){
        const next=data&&!problem(data,bbox)?{p:data.p,n:data.n,bbox}:null;
        if(range&&JSON.stringify(next)!==JSON.stringify(range)){
          layer=route&&route.value!==automaticRoute?route.value.trim():'';
          if(route&&automaticRoute&&route.value===automaticRoute){route.value=automaticRoute='';hintRoute()}
          choice='';setChoices([])
        }
        range=next;refresh()
      },
      settings(actual){
        if(!active()||blocked()||lastKey!==signature()||
           JSON.stringify(range)!==JSON.stringify(actual))return null;
        return {impedanceToken:wantsTarget()?match.token:'',...(stackupKey?{stackupKey}:{})}
      }
    };
    widthEditors.set(form,editor);
    target.oninput=freq.oninput=()=>refresh();
    if(route)route.oninput=()=>{automaticRoute=resolvedRoute='';layer=route.value.trim();choice='';refresh()};
    $('#z-retry').onclick=()=>refresh(true);
    const stackLabel=()=>existing?'任务附件 · '+existing.name:'自动读取源板叠层';
    stack.textContent=uploaded?.stackupName||stackLabel();
    clear.hidden=!stackupKey;
    $('#z-upload').onclick=()=>file.click();
    clear.onclick=()=>{
      ++uploadSequence;file.value='';stackupKey=uploadError='';clear.hidden=true;uploading=false;
      stackupUploads.delete(form);
      stack.textContent=stackLabel();refresh(true)
    };
    file.onchange=async()=>{
      const xml=file.files[0];
      if(!xml)return;
      const id=++uploadSequence;
      stackupUploads.delete(form);
      uploading=true;stackupKey=uploadError='';clear.hidden=false;file.value='';
      stack.textContent=xml.name;refresh(true);
      try{
        if(!xml.size||xml.size>4194304||!/\.xml$/i.test(xml.name))throw Error('请选择 4 MiB 以内的非空 XML 文件。');
        const data=await encode(xml);
        if(id!==uploadSequence||!active())return;
        const saved=await apiAction('boardImpedanceStackup',{boardId,filename:xml.name,data},revision);
        if(id!==uploadSequence||!active())return;
        if(saved.revision!==revision||!saved.stackupKey)throw Error('叠层未确认，请刷新后重新选择。');
        stackupUploads.set(form,saved);
        stackupKey=saved.stackupKey;stack.textContent=saved.stackupName||xml.name
      }catch(err){
        if(id===uploadSequence)uploadError=err.message
      }finally{
        if(id===uploadSequence){uploading=false;refresh(true)}
      }
    };
    refresh();
    return editor
  }
  function handoff(){
    const storage=t.directory?`任务目录 ${t.directory}，请在该目录下的 modeling 文件夹保存新建工程和证据。\n`:'';
    if(!t.boardId)return storage;
    const cut=t.cut?.review?`裁剪作业 ${t.cut.jobId} 已由 ${t.cut.review.reviewer} 复核`:
      t.cut?.status==='ready'&&t.cut.autoVerified?`裁剪作业 ${t.cut.jobId} 已通过原生回读`:
      t.cut?.status==='running'?'裁剪中，请勿重复执行':t.cut?.error||'请核实裁剪状态';
    return storage+`源板 ${t.sourceFilename}（板次 ${t.boardId}），${t.refdes} · ${t.interface}，P ${t.p} / ${t.pPin}，N ${t.n} / ${t.nPin}，范围 ${formatBox(t.bbox)}。P/N 线宽设定为${widthLabel(t.traceWidthMm)}。${cut}。请保持整板只读。\n`
  }
  function cutDetails(cut){
    if(!cut)return '';
    const review=cut.review;
    const widths=Object.entries(cut.traceWidth?.nets||{}).map(([net,item])=>Array.isArray(item?.originalMm)?
      pair(net+' · 线宽',`${item.originalMm.join(' / ')} → ${cut.traceWidth.targetMm} mm · 已改 ${item.changed} / ${item.paths} 条`):'').join('');
    return pair('裁剪作业',cut.jobId)+widths+pair('局部副本',cut.aedb)+pair('副本 SHA-256',cut.aedbSha256)+pair('回读证据',cut.evidence)+
      (review?pair('复核人',review.reviewer+' · '+review.time)+pair('复核依据',review.detail):cut.autoVerified?pair('裁剪校验','原生回读通过'):'')
  }
  function details(){
    return t.boardId?pair('源板',t.sourceFilename)+pair('板次 ID',t.boardId)+pair('源板 SHA-256',t.sourceSha256)+pair('裁剪框',formatBox(t.bbox))+
      pair('P/N 线宽设定',widthLabel(t.traceWidthMm))+impedanceSummary(t.impedance)+cutDetails(t.cut):''
  }

  function projectFields(){
    return `${field('项目名称','project','输入新名称或选择已有项目',true,'text',db.board?.project,'list="projects" maxlength="120" autocomplete="off"')}
      <datalist id="projects"></datalist>
      <div class="project-path">
        <div class="project-field">
          ${field('项目目录','projectPath','例如 D:\\Ansys\\主板项目',true,'text','','aria-describedby="path-note" autocomplete="off" spellcheck="false"')}
          ${db.canPickProjectPath?'<button class="btn" id="choose-path" type="button">浏览…</button>':''}
        </div>
        <p id="path-note" role="status"></p>
      </div>`
  }
  function bindProject(){
    const paths=new Map();
    for(const item of [...(db.boards||[]),...db.tasks]){
      if(item.project)paths.set(item.project,item.projectPath||paths.get(item.project)||'')
    }
    const form=$('#form'),name=form.elements.namedItem('project'),path=form.elements.namedItem('projectPath');
    const chooser=$('#choose-path');
    for(const project of paths.keys())$('#projects').append(new Option(project,project));
    function sync(){
      const key=name.value.trim(),saved=paths.get(key);
      if(saved||path.readOnly)path.value=saved||'';
      path.readOnly=!!saved;
      if(chooser)chooser.hidden=!!saved;
      const note=saved?'已沿用该项目的目录。':(paths.has(key)?'旧项目首次续建，请指定目录。旧文件保留原位。':'请填写空间充足的本机绝对路径。');
      $('#path-note').textContent=note+'新导入的源板、AEDB、裁剪副本和任务文件将存放在这里。'
    }
    name.oninput=sync;
    if(chooser)chooser.onclick=async()=>{
      if(busy||path.readOnly)return;
      busy=true;
      chooser.disabled=name.disabled=path.disabled=true;
      const revision=db.revision;
      try{
        const {projectPath}=await apiAction('pickProjectPath',{},revision);
        if(projectPath&&form.isConnected&&revision===db.revision)path.value=projectPath
      }catch(err){notify(err.message)}
      finally{
        busy=false;
        chooser.disabled=name.disabled=path.disabled=false
      }
    };
    sync()
  }
  function importDialog(){
    box('导入源板',`${projectFields()}
      <label>源文件（.brd 或 .mcm）<input type="file" accept=".brd,.mcm" id="source-file" required></label>
      ${field('板次名称','name','例如 主板 Rev B',true,'text','','maxlength="120"')}
      <div id="upload-status" role="status"></div>`,'开始导入','boards-import');
    bindProject();
    $('#source-file').onchange=e=>{
      const file=e.target.files[0];
      if(!file)return;
      const name=$('#form').elements.namedItem('name');
      if(!name.value||name.value===name.defaultValue)name.value=name.defaultValue=file.name.replace(/\.[^.]+$/,'').slice(0,120);
      $('#upload-status').textContent=size(file.size)
    }
  }
  function encode(blob){
    return new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(reader.result.split(',')[1]);
      reader.onerror=()=>reject(Error('文件读取失败，请重新选择源文件。'));
      reader.readAsDataURL(blob)
    })
  }
  const uploads=new WeakMap();
  async function upload(form,fields){
    const file=$('#source-file').files[0];
    if(!file||!/.+\.(brd|mcm)$/i.test(file.name)||!file.size)return notify('请选择非空的 BRD 或 MCM 文件。');
    const revision=db.revision;
    const status=$('#upload-status');
    status.innerHTML='<progress value="0" aria-label="分块上传"></progress><p>正在准备上传…</p>';
    const progress=status.querySelector('progress'),message=status.querySelector('p');
    const send=(action,payload)=>apiAction(action,payload,revision);
    let uploadId;
    try{
      busy=true;
      for(const el of form.elements)el.disabled=true;
      const prior=uploads.get(form);
      let offset=0;
      if(prior?.file===file&&prior.name===fields.name&&prior.project===fields.project&&prior.projectPath===fields.projectPath){
        uploadId=prior.uploadId;
        ({offset}=await send('boardOffset',{uploadId}));
        if(!Number.isSafeInteger(offset)||offset<0||offset>file.size)throw Error('续传偏移不匹配，请重新选择文件。')
      }else{
        ({uploadId}=await send('boardBegin',{...fields,filename:file.name,size:file.size}));
        uploads.set(form,{...fields,file,uploadId})
      }
      while(offset<file.size){
        const part=file.slice(offset,offset+3*1024*1024);
        const data=await encode(part);
        const chunk=await send('boardChunk',{uploadId,offset,data});
        if(chunk.offset!==offset+part.size)throw Error('分块回执不匹配，请重新导入。');
        offset=chunk.offset;
        progress.value=offset/file.size;
        message.textContent=`已接收 ${size(offset)} / ${size(file.size)}`
      }
      message.textContent='文件已接收，正在核对摘要…'
    }catch(err){
      message.textContent=uploadId?'传输中断。保持项目、目录、文件和板次不变，再次点击“开始导入”即可续传。':'尚未开始传输，请核对信息后重试。';
      return notify(err.message)
    }finally{
      busy=false;
      for(const el of form.elements)el.disabled=false
    }
    await request('boardFinish',{uploadId},'已接收源文件，可在项目首页查看转换状态');
    if(form.isConnected)message.textContent='请先刷新项目列表，核实本次导入状态。'
  }

  const coord=pin=>`${pin.refdes}.${pin.pin} · ${pin.layer||'层未知'} · (${pin.x}, ${pin.y}) mm`;
  const contains=(b,p)=>b[0]<=p.x&&p.x<=b[2]&&b[1]<=p.y&&p.y<=b[3];
  const mm=x=>Number(x.toPrecision(6));
  function extent(pins){
    const {x,y}=pins[0];
    return pins.reduce(([l,b,r,u],p)=>[Math.min(l,p.x),Math.min(b,p.y),Math.max(r,p.x),Math.max(u,p.y)],[x,y,x,y])
  }
  function candidate({pins,bounds},margin){
    return extent(pins).map((v,i)=>i<2?Math.max(bounds[i],+(v-margin).toFixed(8)):Math.min(bounds[i],+(v+margin).toFixed(8)))
  }
  const hasBounds=bounds=>Array.isArray(bounds)&&bounds.length===4&&bounds.every(Number.isFinite);
  function problem({pins,other,bounds,p},box){
    if(!hasBounds(bounds))return '缺少源板范围，请重新核对板次与索引。';
    if(!box.every(Number.isFinite))return '请填写四边的毫米坐标。';
    if(box[0]>=box[2]||box[1]>=box[3])return '最小坐标必须小于最大坐标。';
    if(box.some((x,i)=>i<2?x<bounds[i]:x>bounds[i]))return '裁剪框越出源板范围。';
    if(!pins.every(pin=>box[0]<pin.x&&pin.x<box[2]&&box[1]<pin.y&&pin.y<box[3]))return '选定端的引脚必须在框内，不能压线。';
    const inside=other.filter(pin=>contains(box,pin));
    const refs=new Set(inside.filter(pin=>pin.net===p).map(pin=>pin.refdes));
    const far=inside.find(pin=>pin.net!==p&&refs.has(pin.refdes));
    if(far)return `框内还包含 ${far.refdes} 的另一对 P/N 引脚，请缩小范围。`;
    return ''
  }
  function traces(data,X,Y){
    return [data.p,data.n].map((net,i)=>{
      const paths=data.paths?.[net]||[],vias=data.vias?.[net]||[];
      const color=i?'#3965b8':'#007b68';
      return `<g fill="none" stroke="${color}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">
        ${paths.map(path=>`<polyline points="${path.points.map(([x,y])=>X(x).toFixed(2)+','+Y(y).toFixed(2)).join(' ')}"><title>${esc(net+' · '+path.layer)}</title></polyline>`).join('')}
        ${vias.map(v=>`<circle cx="${X(v.x)}" cy="${Y(v.y)}" r="4" fill="white"><title>${esc(net+' · '+v.start+' → '+v.stop)}</title></circle>`).join('')}
      </g>`
    }).join('')
  }
  function mapNote(data){
    const available=[data.p,data.n].some(net=>data.paths?.[net]?.length||data.vias?.[net]?.length);
    const scope=available?'绿 P、蓝 N，走线按中心线绘制，弧线按弦示意。':'未显示 P/N 走线和过孔。';
    const warning=data.previewTruncated?.length?'部分 P/N 走线或过孔已省略。':'';
    return scope+warning+'灰点为其他引脚。圆形为地孔，菱形为 GND 引脚（含 BGA / Bump 焊盘）；悬停查看网名、引脚号和层别。请在原版图核对孔径、切边和回流路径。'
  }
  // Match the neighbourhood queried by boardGround. Never expand the actual cut box.
  const groundMargin=0.5;
  function groundLayer(ground,box,X,Y,scale){
    if(!ground)return {holes:'',pins:'',legend:''};
    const {groundVias=[],groundPins=[],groundState,groundTotal=0,groundPinTotal=0,groundMessage}=ground;
    const [l,b,r,u]=box,counts={inside:0,outside:0,edge:0},pinCounts={inside:0,outside:0,edge:0};
    const labels={inside:'框内',outside:'框外',edge:'孔心压线'};
    const radius=Math.min(4,Math.max(1.5,scale*.12));
    // Stacked vias share a centre in plan view. Keep every net and span in the tooltip.
    const sites=new Map();
    for(const {x,y,net,start,stop} of groundVias){
      const key=`${x},${y}`;
      if(!sites.has(key))sites.set(key,{x,y,spans:[]});
      sites.get(key).spans.push(`${net} · ${start} → ${stop}`)
    }
    const holes=Array.from(sites.values(),({x,y,spans})=>{
      const d=Math.min(x-l,y-b,r-x,u-y);
      const pos=d===0?'edge':d>0?'inside':'outside';
      counts[pos]++;
      const title=`${labels[pos]} · (${x}, ${y}) mm\n${spans.join('\n')}`;
      return `<circle class="ground-hole ${pos}" cx="${X(x)}" cy="${Y(y)}" r="${radius}"><title>${esc(title)}</title></circle>`
    }).join('');
    const pinsBySite=new Map();
    for(const {x,y,net,refdes,pin,layer} of groundPins){
      const key=`${x},${y}`;
      if(!pinsBySite.has(key))pinsBySite.set(key,{x,y,names:[]});
      pinsBySite.get(key).names.push(`${refdes}.${pin} · ${layer||'层未知'} · ${net}`);
    }
    const pinMarks=Array.from(pinsBySite.values(),({x,y,names})=>{
      const d=Math.min(x-l,y-b,r-x,u-y);
      const pos=d===0?'edge':d>0?'inside':'outside';
      pinCounts[pos]++;
      const title=`${labels[pos]} GND 引脚 · (${x}, ${y}) mm\n${names.join('\n')}`;
      const cx=X(x),cy=Y(y);
      return `<path class="ground-pin ${pos}" d="M${cx} ${cy-radius}L${cx+radius} ${cy}L${cx} ${cy+radius}L${cx-radius} ${cy}Z"><title>${esc(title)}</title></path>`
    }).join('');
    const limited=groundTotal>groundVias.length,pinLimited=groundPinTotal>groundPins.length;
    const status=groundState==='loading'?(groundMessage||'正在读取地孔…'):
      groundState!=='ready'?(groundMessage||'地孔数据不完整，请核对原版图。'):
      [limited?`地孔密集，仅显示 ${groundVias.length} / ${groundTotal} 条跨层记录，请缩小范围。`:'',
       pinLimited?`GND 引脚密集，仅显示 ${groundPins.length} / ${groundPinTotal} 个，请缩小范围。`:''].filter(Boolean).join(' ');
    const hasPins=groundPins.length||groundPinTotal;
    const stats=groundVias.length||hasPins||groundState==='ready'?`<div class="ground-legend">
      <strong>${limited||groundState!=='ready'?'已显示的地孔':'GND 孔位'}</strong>
      <span class="inside">框内 ${counts.inside}</span><span class="outside">框外 ${groundMargin} mm 内 ${counts.outside}</span>
      ${counts.edge?`<span class="edge">孔心压线 ${counts.edge}</span>`:''}
      ${hasPins?`<span class="pin-total">GND 引脚：框内 ${pinCounts.inside} · 框外 ${groundMargin} mm 内 ${pinCounts.outside}${pinCounts.edge?' · 中心压线 '+pinCounts.edge:''}</span>`:''}</div>`:'';
    return {holes,pins:pinMarks,legend:stats+(status?`<p class="${groundState==='loading'?'hint':'banner'}">${esc(status)}</p>`:'')}
  }
  // Project millimetres into the viewport with equal X and Y scale, positive Y pointing up.
  function preview(data,box,all=false,ground=null){
    const {pins,other,bounds,p}=data;
    const error=problem(data,box);
    if(!hasBounds(bounds)||!box.every(Number.isFinite)||box[0]>=box[2]||box[1]>=box[3])return `<p class="banner">${esc(error)}</p>`;
    const [l,b,r,u]=box;
    const pad=ground?groundMargin:0;
    const [x0,y0,x1,y1]=extent([...pins,...(all?other:[]),{x:l-pad,y:b-pad},{x:r+pad,y:u+pad}]);
    const s=Math.min(360/(x1-x0),176/(y1-y0));
    if(!(s>0&&Number.isFinite(s)))return '<p class="banner">请核对坐标范围。</p>';
    const X=x=>210+(x-(x1+x0)/2)*s,Y=y=>122-(y-(y1+y0)/2)*s;
    const rect=([left,bottom,right,top])=>`x="${X(left)}" y="${Y(top)}" width="${(right-left)*s}" height="${(top-bottom)*s}"`;
    const visible=other.filter(pin=>X(pin.x)>=0&&X(pin.x)<=420&&Y(pin.y)>=0&&Y(pin.y)<=244);
    const included=other.filter(pin=>contains(box,pin));
    const color=error?'#b65030':'#087c72';
    const interval=10**Math.floor(Math.log10(75/s));
    const unit=[5,2,1].find(n=>n*interval*s<=75)*interval;
    const labelsOverlap=Math.hypot(pins[0].x-pins[1].x,pins[0].y-pins[1].y)*s<28;
    const {holes,pins:groundPins,legend}=groundLayer(ground,box,X,Y,s);
    return `<svg class="source-map" viewBox="0 0 420 244" role="img" aria-label="引脚、过孔和裁剪框预览，X 向右、Y 向上">
      <rect width="420" height="244" fill="#e3eaee"/><rect ${rect(bounds)} fill="#f7fafc"/>
      <path d="${Array.from({length:Math.ceil(420/(unit*s))},(_,i)=>`M${i*unit*s} 0V244M0 ${i*unit*s}H420`).join('')}" stroke="#dce5eb"/>
      <rect ${rect(box)} stroke="${color}" stroke-width="2" fill="${color}" fill-opacity=".08" stroke-dasharray="6 3"/>
      ${holes}
      ${traces(data,X,Y)}
      ${visible.map(pin=>`<circle cx="${X(pin.x)}" cy="${Y(pin.y)}" r="4" fill="${contains(box,pin)?'#c2730f':'#7b8b9c'}"><title>${esc(coord(pin))}</title></circle>`).join('')}
      ${groundPins}
      ${pins.map((pin,i)=>{
        const x=X(pin.x),y=Y(pin.y),dy=labelsOverlap?(i?19:-19):0;
        return `<g transform="translate(${x} ${y})" fill="${i?'#3965b8':'#007b68'}">
          <title>${esc(coord(pin))}</title><circle r="4"/><path d="M0 0V${dy}" stroke="#274c56"/>
          <circle cy="${dy}" r="11"/><text y="${dy+4}" fill="white" text-anchor="middle">${i?'N':'P'}</text></g>`
      }).join('')}
      <g fill="#536779"><path d="M12 226v4h${unit*s}v-4" stroke="#536779" fill="none"/>
        <text x="12" y="222">${mm(unit)} mm</text><text x="405" y="231" text-anchor="end">X →　Y ↑</text></g>
    </svg>
    ${legend}
    <div class="source-caption"><strong>${mm(r-l)} × ${mm(u-b)} mm</strong><span>其他引脚 ${visible.length} / ${other.length}</span></div>
    ${error?`<p class="banner">${esc(error)}</p>`:included.length?`<p class="banner">框内另有 ${esc(included.map(pin=>pin.refdes+'.'+pin.pin).join('、'))}，请核对。</p>`:''}`
  }
  function mapPanel(data,box,edit=false){
    const {pins,other,bounds}=data;
    return `<div class="source-caption"><strong>裁剪范围 · mm</strong>
      <label class="tick"><input type="checkbox" class="ground-toggle" checked>显示 GND 孔与引脚</label>
      ${other.length?'<label class="tick"><input type="checkbox" class="overview">显示所有端</label>':''}</div>
      <div class="source-preview" aria-live="polite">${preview(data,box,false,{groundState:'loading'})}</div>
      ${edit?`<div class="actions">${[1,3].map(m=>`<button type="button" class="btn" data-margin="${m}">外扩 ${m} mm</button>`).join('')}</div>
        <div class="source-coords">${['X 最小','Y 最小','X 最大','Y 最大'].map((key,i)=>field(key,'edge'+i,'',true,'number',box[i])).join('')}</div>
        <p>源板范围 ${esc(formatBox(bounds))}</p>`:pair('左下 → 右上',formatBox(box))}
      ${pins.map((pin,i)=>pair(i?'N 引脚':'P 引脚',coord(pin))).join('')}
      <p class="source-note">${mapNote(data)}</p>`
  }
  function bindMap(root,data,initial,edit=false,editor){
    const inputs=Array.from(root.querySelectorAll('.source-coords input'));
    const overview=root.querySelector('.overview');
    const toggle=root.querySelector('.ground-toggle'),plot=root.querySelector('.source-preview');
    const boardId=db.board.id,revision=db.revision;
    const read=()=>edit?inputs.map(el=>el.valueAsNumber):initial.slice();
    let pending,timer,ground;
    const draw=()=>{plot.innerHTML=preview(data,read(),overview?.checked,ground)};
    // A new endpoint can replace the preview inside the same wizard root.
    const current=box=>pending===box&&plot.isConnected&&!plot.closest?.('dialog:not([open])')&&
      db.revision===revision&&db.board?.id===boardId;
    async function query(box){
      if(!current(box))return;
      try{
        const result=await apiAction('boardGround',{boardId,bbox:box},revision);
        if(!current(box))return;
        if(result.revision!==revision)throw Error('记录已变化，请刷新后核对。');
        ground=result;
        if(result.groundState==='loading')timer=setTimeout(()=>query(box),1500)
      }catch(err){
        if(!current(box))return;
        ground={groundState:'partial',groundMessage:'地孔预览不可用。'+err.message}
      }
      draw()
    }
    const update=()=>{
      clearTimeout(timer);
      const box=read();
      const valid=box[0]<box[2]&&box[1]<box[3]&&box.every((v,i)=>Number.isFinite(v)&&
        (i<2?v>=data.bounds?.[i]:v<=data.bounds?.[i]));
      pending=toggle.checked&&valid?box:null;
      ground=pending?{groundState:'loading'}:null;
      draw();
      if(pending)timer=setTimeout(()=>query(box),150);
      if(editor)editor.select(data,box);
      else if(edit)$('#form [type=submit]').disabled=!!problem(data,box)
    };
    toggle.onchange=update;
    if(overview)overview.onchange=draw;
    for(const input of inputs)input.oninput=update;
    for(const button of root.querySelectorAll('[data-margin]'))button.onclick=()=>{
      const box=candidate(data,Number(button.dataset.margin));
      inputs.forEach((input,i)=>input.value=box[i]);
      update()
    };
    update();
    return draw
  }
  const taskData=()=>({pins:t.anchorPins,other:t.otherPins||[],bounds:db.board.bounds,p:t.p,n:t.n});
  async function bindTaskMap(root,edit=false,editor){
    const data=taskData(),revision=db.revision;
    const draw=bindMap(root,data,t.bbox,edit,editor),note=root.querySelector('.source-note');
    try{
      const {paths,vias,previewTruncated,revision:received}=await apiAction('boardPins',{boardId:t.boardId,p:t.p,n:t.n},revision);
      if(!root.isConnected||db.revision!==revision)return;
      if(received!==revision)throw Error('记录已变化，请刷新后重试。');
      Object.assign(data,{paths,vias,previewTruncated});
      draw();note.textContent=mapNote(data)
    }catch(err){
      note.textContent='走线与过孔预览不可用。'+err.message
    }
  }
  function cutPage(){
    const {status,aedb,error,verified,evidence}=t.cut||{};
    const active=t.mode==='active',ready=status==='ready'&&verified===true&&aedb&&evidence&&t.cut.jobId&&t.cut.aedbSha256&&
      t.cut.boardId===t.boardId&&JSON.stringify(t.cut.bbox)===JSON.stringify(t.bbox)&&
      (t.cut.traceWidthMm||'')===(t.traceWidthMm||'');
    const recut=status==='failed'&&aedb;
    const state=ready?'已回读':status==='running'?'裁剪与回读中':recut?'副本失效 · 需重裁':status==='failed'?'裁剪失败':status?'回读待核实':'待确认范围';
    const editable=active&&(!status||status==='failed');
    return `<div class="columns source-cut">
      <section class="panel">${head('局部预览',editable||active&&status==='ready'?btn('boards-box','调整范围与线宽','edit'): '')}
        <div class="inner source-plot">${mapPanel(taskData(),t.bbox)}</div></section>
      <section class="panel">${head('局部裁剪',tag(state,ready?'green':'amber'))}<div class="inner">
        ${pair('目标端',t.refdes+' · '+t.interface)+pair('P 网络',t.p)+pair('N 网络',t.n)+pair('P/N 线宽设定',widthLabel(t.traceWidthMm))}
        ${impedanceSummary(t.impedance)}
        ${status==='running'?'<progress aria-label="正在裁剪和回读"></progress><p>本机正在生成独立副本。可切换任务，结果会自动更新。</p>':''}
        ${error?`<div class="banner" role="alert">${esc(error)}</div>`:''}
        ${cutDetails(t.cut)}
        ${pair('任务目录',t.directory)}
        ${ready&&!active?'<p>恢复工作后自动核验裁剪副本。</p>':editable?'<p>从整板 AEDB 生成独立副本。原生回读通过后自动进入叠层检查。</p>':''}
        ${editable?`<div class="actions pad">${t.rounds.length?'':btn('boards-edit-target','上一步','arrow')}${btn('boards-cut',recut?'按原框重新裁剪':status?'重试裁剪':'确认裁剪范围','board','primary')}</div>`:''}
        <details class="source-detail"><summary>源板与裁剪记录</summary>${source(db.board)}
          ${(t.cutHistory||[]).map(item=>pair('历史裁剪框',formatBox(item.bbox))+cutDetails(item)+(item.error?pair('异常',item.error):'')).join('')}</details>
      </div></section></div>`
  }

  function mate(net){
    const last=Array.from(net.matchAll(/(?:^(?![PN]\d)|[_./\d-]|TX|RX|CLK|DATA|DQS|D)([PN])(?=$|[0-9\[<_./-])|([+-])$/gi)).at(-1);
    if(!last)return '';
    const i=last.index+last[0].length-1;
    const opposite={P:'N',N:'P',p:'n',n:'p','+':'-'}[net[i]];
    return net.slice(0,i)+opposite+net.slice(i+1)
  }
  function targetDialog(edit=false){
    const boardId=db.board.id,revision=db.revision;
    const customName=edit&&t.name!==(t.systemName||t.p+' · '+t.refdes)?t.name:'';
    box(edit?'修改优化目标':'新建优化目标',`${edit?'<p>在原任务中重新选择差分对、器件端和范围。请核对保留的建模参数是否仍适用。</p>':''}<div class="source-wizard">
      <div class="source-stack">
        <p>${esc(headline())}</p>
        <div class="task-name-field">
          ${field('任务名称（选填）','name','留空使用系统名称',false,'text',customName,'maxlength="2000" aria-describedby="target-system-name"')}
          <small class="system-name" id="target-system-name" aria-live="polite"></small>
        </div>
        <label>搜索网络<input id="board-query" type="search" autocomplete="off" placeholder="输入部分网名"></label>
        <div id="nets" class="source-nets"></div>
        <div id="chosen"></div><div id="suggestion"></div><div id="ends" class="source-stack"></div>
      </div>
      <div id="preview-box" class="source-plot"></div></div>`,edit?'保存目标':'创建目标',edit?'boards-edit-target':'boards-target');
    const form=$('#form'),query=$('#board-query'),results=$('#nets'),ends=$('#ends'),plot=$('#preview-box');
    if(edit)form.dataset.nameVersion=String(t.nameVersion??0);
    const submit=form.querySelector('[type=submit]'),hint=$('#suggestion');
    let searchId=0,pairId=0,delay,p=edit?t.p:'',n=edit?t.n:'';
    function showSystemName(ref){
      $('#target-system-name').textContent=p&&ref?'系统名称　'+p+' · '+ref:'选择 P 网络和器件端后生成系统名称'
    }
    const reset=()=>{
      submit.disabled=true;
      widthEditors.get(form)?.select();
      plot.innerHTML='<div class="source-empty">'+icon('board')+'<strong>局部预览</strong><p>选择一对真实网络、共同器件端和引脚，生成初始裁剪框。</p></div>'
    };
    async function read(action,fields){
      const data=await apiAction(action,{boardId,...fields},revision);
      if(data.revision!==revision||db.revision!==revision)throw Error('记录已变化，请关闭并刷新后核对。');
      return data
    }
    async function search(id){
      if(!form.isConnected)return;
      try{
        const {nets,total}=await read('boardSearch',{q:query.value.trim()});
        if(!form.isConnected||id!==searchId)return;
        results.innerHTML=`<p>显示 ${nets.length} / ${total} 个网络${!total?'，请更换关键词':total>nets.length?'，可输入更多字符缩小范围':''}</p>`+
          nets.map((net,i)=>`<div><span>${esc(net)}</span>${['P','N'].map(role=>`<button class="btn" type="button" data-net="${i}" data-role="${role}" aria-label="设 ${esc(net)} 为 ${role}">选 ${role}</button>`).join('')}</div>`).join('');
        for(const b of results.querySelectorAll('button'))b.onclick=()=>choose(b.dataset.role,nets[b.dataset.net])
      }catch(err){if(id===searchId)results.textContent=err.message}
    }
    query.oninput=()=>{
      const id=++searchId;
      results.textContent='正在查询…';
      clearTimeout(delay);delay=setTimeout(()=>search(id),250)
    };
    query.onkeydown=e=>{if(e.key==='Enter')e.preventDefault()};
    async function choose(role,net){
      if(role==='P')p=net;
      if(role==='N')n=net;
      const id=++pairId;
      $('#chosen').innerHTML=pair('P 网络',p)+pair('N 网络',n);
      showSystemName();
      widthEditors.delete(form);
      hint.textContent='';ends.innerHTML='';reset();
      if(!p&&!n)return;
      if(p===n){hint.textContent='请选择两个不同的网络。';return}
      try{
        if(!p||!n){
          const q=mate(p||n);
          if(!q)return;
          const {nets}=await read('boardSearch',{q});
          if(id!==pairId||!form.isConnected)return;
          const options=nets.filter(s=>s.toLowerCase()===q.toLowerCase());
          if(options.length===1){
            const missing=p?'N':'P';
            hint.innerHTML=`<button type="button" class="btn chosen">建议 ${missing} · ${esc(options[0])}</button>`;
            hint.firstChild.onclick=()=>choose(missing,options[0])
          }
          return
        }
        hint.textContent='正在核对共同器件端…';
        const data=await read('boardPins',{p,n});
        if(id!==pairId||!form.isConnected)return;
        hint.innerHTML=(data.warnings||[]).map(s=>`<p class="banner">${esc(s)}</p>`).join('');
        showEnds(data);
        const ref=form.elements.namedItem('refdes');
        if(!ref.value)overview(id,data.bounds,ref)
      }catch(err){if(id===pairId)hint.textContent=err.message}
    }
    async function overview(id,bounds,ref){
      // 未选器件端时提供整对概览。选端后按该端的裁剪框独立测算。
      const live=()=>pairId===id&&form.isConnected&&plot.isConnected&&db.revision===revision&&
        !ref.value&&!form.closest?.('dialog:not([open])');
      if(!live())return;
      try{
        const info=await read('boardImpedance',{p,n,bbox:bounds,overview:true,frequencyGHz:frequencyDefault});
        if(!live())return;
        if(info.pending){
          plot.textContent=info.detail;
          setTimeout(()=>overview(id,bounds,ref),900);
          return
        }
        if(info.match){
          plot.innerHTML='<div class="source-z"><b>整对概览 · 累计耦合最长的截面</b>'+
            impedanceSummary(info.match)+'<p>选择共同器件端后，按局部裁剪框重新测算。</p></div>'
        }else plot.textContent=info.detail||'选择器件端后按局部裁剪框测算。'
      }catch(err){if(live())plot.textContent=err.message}
    }
    function showEnds({pPins,nPins,bounds,paths,vias,previewTruncated}){
      const nRefs=new Set(nPins.map(pin=>pin.refdes));
      const refs=Array.from(new Set(pPins.map(pin=>pin.refdes).filter(ref=>nRefs.has(ref))));
      if(!refs.length){hint.textContent='未找到共同器件端，请核对网名和串联器件。';return}
      ends.innerHTML=`<input type="hidden" name="p" value="${esc(p)}"><input type="hidden" name="n" value="${esc(n)}">
        <div class="grid2">
        <label>共同器件端<select name="refdes" required><option value="">选择器件</option>${refs.map(ref=>`<option>${esc(ref)}</option>`).join('')}</select></label>
        <label>目标界面<select name="interface" required><option value="">选择界面</option><option>BGA</option><option>Bump</option><option>连接器</option><option>其他</option></select></label></div>
        <div id="pins" class="source-stack"></div>`;
      const refdes=form.elements.namedItem('refdes');
      refdes.onchange=()=>{
        const ref=refdes.value;
        showSystemName(ref);
        widthEditors.delete(form);
        reset();$('#pins').innerHTML='';
        if(!ref)return;
        const pinSelect=(label,key,pins)=>{
          const list=pins.filter(pin=>pin.refdes===ref);
          return `<label>${label}<select name="${key}" required>${list.length===1?'':'<option value="">选择引脚</option>'}
            ${list.map(pin=>`<option value="${esc(pin.pin)}">${esc(coord(pin))}</option>`).join('')}</select></label>`
        };
        const same=edit&&p===t.p&&n===t.n&&ref===t.refdes;
        $('#pins').innerHTML=pinSelect('P 引脚','pPin',pPins)+pinSelect('N 引脚','nPin',nPins)+
          '<div class="layer-field">'+field('出线层（选填）','route','自动识别',false)+'</div>'+widthField(same?t:null);
        if(same){
          for(const key of ['pPin','nPin','route'])form.elements.namedItem(key).value=t[key]||''
        }
        const editor=bindWidth(same?t:null,form.elements.namedItem('route'),edit?t:null);
        const draw=()=>{
          const selected=(pins,key)=>pins.find(pin=>pin.refdes===ref&&pin.pin===form.elements.namedItem(key).value);
          const a=selected(pPins,'pPin'),b=selected(nPins,'nPin');
          if(!a||!b)return reset();
          if(a.layer&&b.layer&&a.layer!==b.layer){
            reset();plot.textContent='引脚不在同一器件层。请核对 Bump 和 BGA 界面。';return
          }
          const remaining=(pins,anchor,net)=>pins.filter(pin=>pin!==anchor).map(pin=>({...pin,net}));
          const data={pins:[a,b],other:[...remaining(pPins,a,p),...remaining(nPins,b,n)],bounds,p,n,paths,vias,previewTruncated};
          const initial=same&&a.pin===t.pPin&&b.pin===t.nPin?t.bbox:candidate(data,1);
          plot.innerHTML=mapPanel(data,initial,true);bindMap(plot,data,initial,true,editor)
        };
        for(const key of ['pPin','nPin'])form.elements.namedItem(key).onchange=draw;
        draw()
      };
      if(edit){
        form.elements.namedItem('interface').value=t.interface;
        refdes.value=t.refdes;
        if(refdes.value)refdes.onchange()
      }else if(refs.length===1){
        refdes.value=refs[0];
        refdes.onchange()
      }
    }
    choose();search(++searchId);query.focus()
  }
  // The confirmation belongs to this form, including the exact set of records the user saw.
  const removals=new WeakMap();
  function confirmRemoval(op,button){
    const single=op==='boards-delete-board';
    const {project,id}=button.dataset;
    const items=(db.boards||[]).filter(b=>(b.project||'')===project&&(!single||b.id===id));
    const ids=new Set(items.map(b=>b.id));
    const tasks=db.tasks.filter(x=>x.boardId?ids.has(x.boardId):!single&&project&&x.project===project);
    if(single?items.length!==1:!project||(!items.length&&!tasks.length))return notify('项目或板次已变化，请刷新后重新选择。');
    const standalone=tasks.filter(x=>!x.boardId).length;
    const title=single?'删除板子':'删除项目';
    const counts=[items.length+' 个板次',tasks.length-standalone+' 个优化目标',!single&&standalone+' 个独立任务'];
    const list=items.map(b=>pair('板次',b.name+' · '+b.id))
      .concat(tasks.map(x=>pair(x.boardId?'优化目标':'独立任务',x.name+' · '+x.id))).join('');
    box(title,pair('项目',project||'未命名项目')+(single?pair('原始文件',items[0].filename):'')+
      pair('删除范围',counts.filter(Boolean).join(' · '))+
      `<div class="source-removal-list" tabindex="0" role="region" aria-label="待删除记录">${list}</div>
      <p>仅删除以上工作台记录，操作无法撤销。保留磁盘上的全部文件，包括源板、AEDB、工程和结果。${single?'同项目其他板次和独立任务不受影响。':''}</p>`+
      (tasks.length?check('acknowledge','我已核对清单，同意一并删除以上 '+tasks.length+' 个任务的记录',true):''),
      '确认'+title,op);
    const form=$('#form');
    removals.set(form,{project,boardIds:[...ids],taskIds:tasks.map(x=>x.id),revision:db.revision,...(single?{boardId:id}:{})});
    $('#form [data-action=close]').focus()
  }
  function click(op,button){
    if(op==='boards-delete-project'||op==='boards-delete-board')return confirmRemoval(op,button);
    if(op==='boards-home')return request('boardHome');
    if(op==='boards-open')return request('boardOpen',{boardId:button.dataset.id});
    if(op==='boards-task')return request('select',{id:button.dataset.id});
    if(op==='boards-import')return importDialog();
    if(op==='boards-retry')return request('boardRetry',{boardId:db.board.id});
    if(op==='boards-target')return targetDialog();
    if(op==='boards-edit-target')return targetDialog(true);
    if(op==='boards-box'){
      const notice=t.cut?.status==='ready'?'<p class="banner">修改范围或线宽后需要重新裁剪。当前副本会保留在裁剪记录中。</p>':'';
      box('调整裁剪范围与线宽',notice+widthField(t)+`<div class="source-plot">${mapPanel(taskData(),t.bbox,true)}</div>`,'保存设置',op);
      return bindTaskMap($('#form .source-plot'),true,bindWidth(t))
    }
    if(op==='boards-cut')return box('确认执行 Cutout',pair('源板',t.sourceFilename)+pair('目标',t.name)+pair('器件端',t.refdes+' · '+t.interface)+
      pair('P / N',t.p+' / '+t.n)+pair('左下 → 右上',formatBox(t.bbox))+pair('裁剪前 P/N 线宽',widthLabel(t.traceWidthMm))+
      impedanceSummary(t.impedance)+
      (t.impedance?.targetOhm?'<p>仅等宽调整所选物理层和耦合组所属的整条 P/N 走线（Path），保留中心距和其他线段的线宽。</p>':
        t.traceWidthMm?'<p>先在副本中等宽调整两网经过选区的 Path。仅由多边形构成的走线无法直接改宽，届时将停止裁剪。</p>':'')+
      '<p>将启动本机原生裁剪，生成独立 AEDB 并重开核实。不会修改整板或启动求解。</p>'+
      check('scope','已核对差分极性、引脚、范围和线宽，确认只处理该端',true),'执行裁剪',op)
  }
  function submit(form){
    const fields=Object.fromEntries(new FormData(form));
    const op=form.dataset.op;
    if(op==='boards-delete-project'||op==='boards-delete-board'){
      const scope=removals.get(form);
      if(!scope||scope.revision!==db.revision)return notify('记录已变化，请关闭弹窗并刷新后重新选择。');
      if(scope.taskIds.length&&fields.acknowledge!=='on')return notify('请先核对并确认关联任务。');
      return request(scope.boardId?'deleteBoard':'deleteProject',{...scope,confirmDelete:true},'已删除工作台记录，磁盘文件已保留')
    }
    if(op==='boards-import')return upload(form,fields);
    const boardId=db.board.id;
    if(op==='boards-cut')return request('boardCut',{boardId});
    const bbox=[0,1,2,3].map(i=>form.elements.namedItem('edge'+i).valueAsNumber);
    const {p,n}=op==='boards-box'?t:fields;
    const settings=widthEditors.get(form)?.settings({p,n,bbox});
    if(!settings)return notify('请核对当前裁剪范围、叠层和阻抗计算状态后再保存。');
    const traceWidthMm=settings.impedanceToken?'':widthMm(fields.traceWidthMm,fields.traceWidthUnit);
    if(traceWidthMm===null)return notify('请输入大于零的十进制线宽，或留空沿用源板线宽。');
    if(op==='boards-box')return request('boardBox',{boardId,bbox,traceWidthMm,...settings});
    if(op==='boards-target'||op==='boards-edit-target'){
      const {name,refdes,interface:side,pPin,nPin,route}=fields;
      const edit=op==='boards-edit-target';
      return request(edit?'editTarget':'boardTarget',{boardId,name,p,n,refdes,interface:side,pPin,nPin,route,bbox,traceWidthMm,
        ...settings,...(edit?{nameVersion:Number(form.dataset.nameVersion??0)}:{})})
    }
  }
  function bind(){
    const plot=$('#root .source-plot');
    if(plot)bindTaskMap(plot)
  }
  return {home,headline,next,origin,taskLabel,handoff,details,cutPage,click,submit,bind,projectFields,bindProject,bindLayer}
})();
