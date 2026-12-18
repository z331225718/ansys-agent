"use strict";
// Parameters describe work to do. Only a separate, explicit readback can advance a step.
const modelInputs=(()=>{
  const keys=['cut','stackup','drill','copper','component','trace','setup'];
  const instructions={
    cut:'指定已有的局部工程。核对目标端、P/N 引脚、切边和回流范围。',
    stackup:'从板厂或设计资料中选择实际叠层 XML。助手将核对材料、层序、参考层及出线层映射。',
    drill:'按钻孔表填写主钻直径，再选择信号孔的背钻面。没有对应过孔时填 na。',
    copper:'指定局部电源铜皮的处理方式。先核对原始网络、悬空铜和回流路径。',
    component:'按实际接触结构选择端口形式。连接器也可使用 BGA 焊球或 Bump 凸点。',
    trace:'选择切边出线方式。走线端使用双 Edge 端口，需核对 P/N 极性、参考和去嵌。',
    setup:'建模时应用所选设置，回读并执行 Validate，不启动求解。'
  };
  const readbacks={
    cut:['已核实的局部范围','器件端、保留范围与回流边界'],
    stackup:['实际层序与映射','出线层、参考层及材料核对结果'],
    drill:['实际孔径与背钻','带单位的主钻、背钻方向及残桩，或未背钻'],
    copper:['铜皮与回流结果','核对过的网络、连通性和实际处理'],
    component:['器件端口回读','实际端口名、结构与参考地'],
    trace:['双 Edge 端口回读','P/N 端口名、参考和去嵌结果']
  };
  // A condition controls both visibility and inclusion in the group replacement.
  const controls={
    cut:[['model','局部工程路径','已有 .aedt 文件或 .aedb 目录'],['scope','保留范围（选填）','切边、出线及回流范围'],['route','出线层（选填）']],
    stackup:[['file','预期 XML 文件名（可选）','直接上传时自动填写']],
    drill:[
      ['signalMm','信号孔主钻 (mm)','直径或 na'],
      ['groundMm','地孔主钻 (mm)','直径或 na'],
      ['backdrill','信号孔背钻',{bottom:'从底面背钻',top:'从顶面背钻',none:'不背钻'}],
      ['toolMm','背钻刀径 (mm)','直径','backdrill:bottom,top'],
      ['stubMil','目标残桩 (mil)','','backdrill:bottom,top'],
      ['toLayer','背钻目标层','物理层名','backdrill:bottom,top']
    ],
    copper:[
      ['mode','铜皮处理',{keep:'保留原网',inspect:'先检查悬空再决定',ground:'指定区域等效接地'}],
      ['nets','目标电源网络','需处理的网络','mode:ground'],
      ['reference','参考地网络','完整网名','mode:ground']
    ],
    component:[
      ['kind','端口形式',{bga:'BGA 焊球',bump:'Bump 凸点'}],
      ['reference','参考地网络','完整网名'],
      ['d1Um','接触直径 D1 (μm)','','kind:bga,bump'],
      ['dmaxUm','最大直径 Dmax (μm)','','kind:bga'],
      ['heightUm','高度 (μm)','','kind:bga,bump']
    ],
    trace:[
      ['mode','出线方式',{existing:'使用现有走线',synthesize:'合成出线'}],
      ['trim','切边处理',{auto:'必要时规整',keep:'保留现有切边'}],
      ['impedanceOhm','差分阻抗 (Ω)'],
      ['reference','参考层或网络','多个名称用逗号、斜线或空格分隔'],
      ['pitchMil','线对中心距 (mil)','','mode:synthesize'],
      ['frequencyGHz','设计频率 (GHz)','','mode:synthesize']
    ],
    setup:[
      ['mode','求解设置',{serdes112g:'112G SerDes（内置）',existing:'沿用已有设置',custom:'自定义设置'}],
      ['setupName','Setup 名称','','mode:existing,custom'],
      ['sweepName','Sweep 名称','','mode:existing,custom'],
      ['startGHz','起始频率 (GHz)','','mode:custom'],
      ['stopGHz','截止频率 (GHz)','','mode:custom'],
      ['stepMHz','扫频步长 (MHz)','','mode:custom'],
      ['adaptiveGHz','自适应频点 (GHz)','多个频点用英文逗号分隔','mode:custom']
    ]
  };
  const imports=new WeakMap();
  let selected,scope;
  const current=()=>keys[t.steps.length];
  const title=key=>db.modeling[keys.indexOf(key)];
  const done=key=>keys.indexOf(key)<t.steps.length;
  const ready=key=>db.modelPlan.readyKeys.includes(key);
  const canRecord=()=>!(t.modelInputHash||t.modelInputsSha256)||ready(current());
  function usingPreset(){
    const setup=t.modelInputs?.setup||{};
    return setup.mode==='serdes112g'||!Object.values(setup).some(v=>String(v).trim())
  }
  const presetSummary=()=>
    pair('设置与扫频','Setup1 / Sweep1')+pair('宽带自适应','5–67 GHz · ΔS 0.02 · 最多 20 次')+
    pair('插值扫频','0–67 GHz · 间隔 50 MHz')+pair('设计网格','Phi Plus');
  function inputRow([name,label,options,condition],values){
    const value=values[name]||'';
    const placeholder=options?.serdes112g&&Object.hasOwn(options,value)?'':'<option value="">请选择</option>';
    const editable=typeof options==='object'?
      `<label>${esc(label)}<select name="${name}">${placeholder}${Object.entries(options).map(([key,text])=>
        `<option value="${key}" ${key===value?'selected':''}>${esc(text)}</option>`).join('')}</select></label>`:
      field(label,name,options||'',false,'text',value,'autocomplete="off"');
    return `<div class="mi-control" ${condition?`data-when="${condition}"`:''}>${editable}</div>`
  }
  function issues(key){
    const list=db.modelPlan.issues[key]||[];
    if(!list.length)return '';
    return `<div class="mi-issues"><strong>待补充或核对</strong><ul>${list.map(item=>`<li>${esc(item)}</li>`).join('')}</ul></div>`
  }
  function status(key){
    return done(key)?'已完成':ready(key)?'参数就绪':'待补充'
  }
  function navigation(){
    const options=keys.map((key,i)=>`<option value="${key}" ${key===selected?'selected':''}>${i+1} · ${esc(title(key))} · ${status(key)}</option>`).join('');
    const items=keys.map((key,i)=>`<button type="button" data-action="mi-show" data-key="${key}" ${key===selected?'aria-current="true"':''}>
      <i class="${done(key)?'mi-done':''}">${done(key)?icon('check'):i+1}</i>
      <span>${esc(title(key))}</span><small>${status(key)}</small></button>`).join('');
    return `<div class="mi-nav"><select aria-label="选择建模步骤" id="mi-select">${options}</select>
      <div role="group" aria-label="查看各步参数">${items}</div></div>`
  }
  function stackup(active){
    const f=t.stackupFile, {boardSignalCount:board,stackupCounts:xml}=db.modelPlan;
    const counts=[board?`源板导体 ${esc(board)} 层`:'',
      xml?`XML 导体 ${esc(xml.signal)} 层 · 介质 ${esc(xml.dielectric)} 层`:''].filter(Boolean);
    return `<section class="mi-upload">${active?btn('mi-stackup','导入叠层 XML','upload','primary'):''}
      <p>${f?'已上传 '+esc(f.name):'请选择叠层文件。建模配置只保存文件名。'}</p>
      ${counts.length?`<p>${counts.join(' · ')}</p>`:''}
      ${f?`<details><summary>文件摘要与位置</summary>${pair('SHA-256',f.sha256)+pair('任务副本',f.path)}</details>`:''}</section>`
  }
  function pager(active){
    const i=keys.indexOf(selected);
    const back=i>0?btn('mi-prev','上一步','arrow'):'';
    const forward=i<keys.length-1?btn('mi-next','下一步','arrow',active?'primary':''):'';
    const edit=active&&!done(selected);
    const save=edit?btn('mi-save','保存本项','save',forward?'':'primary')+btn('mi-discard','放弃修改','','plain'):'';
    return `<div class="actions mi-actions">${back}${save}${forward}
      ${edit?'<span id="mi-status" role="status">切换参数不会执行建模</span>':''}</div>
      ${edit?'<div id="mi-switch" role="status" hidden></div>':''}`
  }
  function editor(active){
    const key=selected,i=keys.indexOf(key),completed=done(key);
    // A preset has fixed parameters. They must not silently fill an existing or custom setup.
    const values=key==='setup'&&usingPreset()?{mode:'serdes112g'}:{...(t.modelInputs?.[key]||{})};
    if(key==='cut'&&!t.modelInputs?.cut)Object.assign(values,{model:t.model,route:t.route});
    const header=head(`${i+1} · ${esc(title(key))}`,tag(status(key),completed||ready(key)?'green':'amber'));
    const recut=t.boardId&&t.steps.length===1&&t.cut?.autoVerified&&t.cut.status==='ready';
    if(completed)return `${header}<div class="inner">${pair('实际回读',t.steps[i])}
      ${active?`<div class="mi-reopen">${btn('mi-reopen','修改这一步','edit','primary')}
        <p>${t.boardId&&i===0?'需要重新选择区域并裁剪。':''}从这一步起重做，保留参数与历史，原工程不会回退。</p></div>`:''}
      ${key==='cut'?boards.details():key==='stackup'?stackup(false):''}
      ${pager(active)}</div>`;
    return `${header}<div class="inner">
      ${key==='component'?pair('目标器件',t.refdes+' · '+t.interface):''}
      <p>${esc(instructions[key])}</p>
      ${key==='stackup'?stackup(active):''}
      ${key==='trace'&&t.boardId?pair('裁剪时 P/N 线宽',t.traceWidthMm?'每根 '+t.traceWidthMm+' mm':'沿用源板线宽')+
        '<p>选择「使用现有走线」将保留裁剪后的线宽。差分阻抗用于端口设置，改宽请返回裁剪步骤。</p>':''}
      ${(key==='stackup'||key==='drill')&&t.route?`<p>目标出线层 · ${esc(t.route)}</p>`:''}
      <fieldset id="mi-fields" ${active?'':'disabled'}>${controls[key].map(row=>inputRow(row,values)).join('')}
        ${key==='setup'?`<div class="mi-preset" data-when="mode:serdes112g">
          <p>自动应用 Ansys 录制的预设，无需上传脚本或填写参数。</p>${presetSummary()}</div>`:''}
      </fieldset>
      ${issues(key)}
      ${pager(active)}
      ${active&&recut&&key==='stackup'?btn('boards-box','调整裁剪范围与线宽','edit','plain'):''}
    </div>`
  }
  function execution(active){
    const key=current(),prepared=ready(key);
    const note=prepared?'参数已就绪。请交给助手在 AEDT 中操作并回读，或登记已经完成的结果。':
      '先补齐当前步骤的参数。只有在 AEDT 中实际完成并核对结果后，进度才会更新。';
    return `<section class="mi-execution"><div><strong>当前执行 · ${t.steps.length+1} ${esc(title(key))}</strong><p>${note}</p></div>
      ${active?`<div class="actions">${selected!==key?btn('mi-current','回到当前步骤','arrow'):''}
        ${prepared?btn('handoff','交给 '+agentName,'list','primary'):''}
        ${canRecord()?btn('mi-result','我已在 AEDT 完成','check','plain'):''}</div>`:''}</section>`
  }
  function render(active){
    const nextScope=[t.id,t.cycleId,t.steps.length].join(':');
    if(nextScope!==scope){scope=nextScope;selected=current()}
    const plan=db.modelPlan;
    return `<div id="mi-root">
      <section class="panel mi-library">
        <div class="mi-bar"><div><h2>初始建模参数</h2><p>${plan.ready?'所需参数已齐全':plan.nextKey&&plan.nextKey!==selected?`<button type="button" data-action="mi-gap">请补充 · ${esc(title(plan.nextKey))} ${icon('arrow')}</button>`:'请补充本步参数'} · 与优化配置分开保存</p></div>
          <div class="actions">${active?btn('mi-import','导入建模配置','upload'):''}${btn('mi-template','下载模板','save','plain')}${btn('mi-export','导出配置','save','plain')}</div>
        </div>
        <input type="file" hidden id="mi-file" accept=".xml,application/xml,text/xml">
        <div class="mi-work">${navigation()}<div class="mi-editor">${editor(active)}</div></div>
        ${execution(active)}
      </section>
      <details class="mi-records panel"><summary>任务目录与模型资料 <span>${esc(t.directory)}</span></summary><div class="inner">${pair('建模配置',plan.xmlPath)+details()}</div></details>
    </div>`
  }
  function download(xml,filename){
    const a=document.createElement('a');
    a.href=URL.createObjectURL(new Blob([xml],{type:'application/xml;charset=utf-8'}));
    a.download=filename;
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),5000)
  }
  function preview(xml){
    if(/<!DOCTYPE|<!ENTITY/i.test(xml))throw Error('XML 不能包含 DTD 或自定义实体。');
    const doc=new DOMParser().parseFromString(xml,'application/xml');
    if(doc.querySelector('parsererror'))throw Error('无法解析 XML，请检查文件格式。');
    const root=doc.documentElement;
    if(root.tagName!=='viaModel'||root.getAttribute('version')!=='1')
      throw Error('请选择建模配置 model-inputs.xml。实际叠层 XML 请在第 2 步导入。');
    const rows=[],seen=new Set();
    for(const group of root.children){
      const key=group.tagName;
      if(!keys.includes(key))throw Error('未知参数组 '+key);
      if(seen.has(key)||group.children.length||group.textContent.trim())throw Error('参数组不可重复、嵌套或包含正文。');
      seen.add(key);
      if(key==='component'&&(group.getAttribute('kind')?.trim().toLowerCase()==='connector'||group.getAttribute('model')?.trim()))
        throw Error('旧配置中的连接器模型无法确定端口形式。请删除 component 的 model 属性，并按第 5 步实际结构将 kind 改为 bga 或 bump。');
      const fields=[];
      for(const attr of group.attributes){
        if(key==='component'&&attr.name==='model')continue; // 旧版模板的空 model 属性
        const row=controls[key].find(item=>item[0]===attr.name);
        if(!row)throw Error('未知字段 '+key+'.'+attr.name);
        const value=attr.value.trim();
        if(!value)continue;
        const options=row[2];
        const display=typeof options==='object'&&Object.hasOwn(options,value)?options[value]:value;
        fields.push(pair(row[1],display))
      }
      if(key==='component'&&!done(key)){
        const old=t.modelInputs?.component?.kind,kind=group.getAttribute('kind')?.trim();
        if(old&&kind&&old!==kind)fields.push('<p>更换端口形式后，原尺寸不会沿用。请核对新尺寸。</p>')
      }
      if(key==='setup'&&fields.length&&!done(key)){
        const preset=group.getAttribute('mode')?.trim()==='serdes112g';
        if(preset&&fields.length===1)fields.push(presetSummary());
        if(preset!==usingPreset())fields.push('<p>切换预设将替换此任务的求解参数。</p>')
      }
      if(fields.length)rows.push(`<details open><summary>${esc(title(key))}${done(key)?' · 已完成，不可覆盖':''}</summary>${fields.join('')}</details>`)
    }
    if(!rows.length)throw Error('配置中没有可导入的值，请先填写模板。');
    return rows.join('')
  }
  function chooseFile(op){
    const input=$('#mi-file'),revision=db.revision;
    input.value='';
    input.onchange=async()=>{
      const file=input.files[0];
      if(!file)return;
      if(!file.size||file.size>4194304||!/\.xml$/i.test(file.name))return notify('请选择 4 MiB 以内的非空 XML 文件。');
      try{
        const data=await new Promise((resolve,reject)=>{
          const reader=new FileReader();
          reader.onload=()=>resolve(reader.result.split(',')[1]);
          reader.onerror=()=>reject(Error('文件读取失败，请重新选择。'));
          reader.readAsDataURL(file)
        });
        const payload={filename:file.name,data};
        if(!input.isConnected||revision!==db.revision||busy||modal.open)return notify('任务状态已变化，请重新选择文件。');
        if(op==='mi-stackup'){
          const expected=t.modelInputs?.stackup?.file;
          if(!expected||expected===file.name)return request('stackupUpload',payload,'叠层已保存');
          box('更换叠层文件',pair('配置中的文件名',expected)+pair('本次选择',file.name)+
            '<p>请核对板次。继续后将更新配置中的文件名，并保存所选叠层文件。</p>','换用所选文件','mi-replace');
          imports.set($('#form'),{payload:{...payload,replaceExpected:expected},revision});
          return
        }
        const xml=new TextDecoder('utf-8',{fatal:true}).decode(Uint8Array.from(atob(data),ch=>ch.charCodeAt(0)));
        box('预览建模配置',pair('文件',file.name)+
          '<p>以下非空字段将合并到当前任务。已完成的步骤不能修改。导入后请补齐缺项并单独上传实际叠层文件。</p>'+
          `<div class="mi-preview">${preview(xml)}</div>`,'合并配置','mi-import');
        imports.set($('#form'),{payload,revision})
      }catch(err){notify(err instanceof TypeError?'请将 XML 另存为 UTF-8 后再导入。':err.message)}
    };
    input.click()
  }
  function readback(){
    const key=current(),last=key==='setup';
    const actual=last?
      field('送审版本','version','本次实际版号')+
      field('最终工程文件（.aedt）','model','已保存的 .aedt 文件路径',true,'text','','pattern=".*\\.[aA][eE][dD][tT]" title="请填写最终 .aedt 文件路径"'):
      field(readbacks[key][0],'actual',readbacks[key][1],true,'text','','maxlength="800"');
    box('登记回读 · '+title(key),
      `<p>请从 AEDT 已保存的工程中读取实际结果。此处只记录回读，不执行建模或求解。</p>`+
      actual+field(last?'Validate 证据或文件名':'回读证据或文件名','evidence',last?'Validate 报告文件名或日志路径':'记录位置、截图或报告文件名',true,'text','','maxlength="900"')+
      check('verified',last?'已核实 Setup、Sweep、端口配对并通过 Validate':'我已在 AEDT 完成本步并核对回读结果',true),
      '确认完成本步','mi-result');
    Object.assign($('#form').dataset,{key,revision:db.revision,id:t.id})
  }
  function submit(form){
    if(['mi-import','mi-replace'].includes(form.dataset.op)){
      const pending=imports.get(form);
      if(!pending||pending.revision!==db.revision)return notify('任务已变化，请重新选择文件。');
      if(form.dataset.op==='mi-replace')return request('stackupUpload',pending.payload,'叠层已更换');
      return request('modelImport',pending.payload,'建模配置已合并')
    }
    const {id,key,revision}=form.dataset;
    if(form.dataset.op!=='mi-result'||id!==t.id||revision!==String(db.revision)||key!==current()||!canRecord())
      return notify('当前步骤或参数已变化，请刷新后重新核对。');
    const values=Object.fromEntries(new FormData(form));
    const last=key==='setup',evidence=values.evidence.trim(),actual=values.actual?.trim();
    const placeholder=value=>!value||/^(?:tbd|todo|na|none|null|unknown|pending|待定|待填|待确认|待核实|待核对|待补|待补充|未知|未确认|未完成|未执行|暂无|无)$/i.test(value.replace(/[\s.,。!！?？…_—\-，/]+/g,''));
    if(!values.verified||placeholder(evidence)||(!last&&placeholder(actual)))return notify('请填写实际回读和可核查的证据，并确认已完成。');
    const fields=last?
      {version:values.version.trim(),model:values.model.trim(),validated:true,detail:'端口配对及 Setup、Sweep 已核实，Validate 通过。证据 · '+evidence}:
      {detail:readbacks[key][0]+' · '+actual+'。证据 · '+evidence};
    return request('step',fields,last?'已记录 Validate 结果，请审查最终模型':'已登记本步实际回读')
  }
  function updateFields(fields){
    for(const row of fields.querySelectorAll('[data-when]')){
      const [name,options]=row.dataset.when.split(':');
      const value=fields.elements.namedItem(name).value;
      // Keep partially imported setup values visible until a mode is chosen.
      row.hidden=selected==='setup'&&!value?row.classList.contains('mi-preset'):!options.split(',').includes(value)
    }
  }
  function bindPortSizes(fields){
    const kind=fields.elements.namedItem('kind');
    const inputs=['d1Um','dmaxUm','heightUm'].map(name=>fields.elements.namedItem(name));
    // 切换端口时分开暂存两套尺寸，返回可继续编辑，只保存当前形式。
    const drafts=new Map();
    let last=t.modelInputs?.component?.kind;
    kind.oninput=()=>{
      if(last)drafts.set(last,inputs.map(el=>el.value));
      if(last||drafts.size)inputs.forEach((el,i)=>{el.value=drafts.get(kind.value)?.[i]||''});
      last=kind.value
    }
  }
  function bind(){
    const fields=$('#mi-fields'),selector=$('#mi-select');
    if(!selector)return;
    selector.onchange=()=>{
      const key=selector.value;
      selector.value=selected;
      if(!busy)click('mi-show',{dataset:{key}})
    };
    if(!fields)return;
    if(selected==='component')bindPortSizes(fields);
    const layerField={cut:'route',drill:'toLayer',trace:'reference'}[selected];
    if(layerField){
      const layers=db.modelPlan.conductorLayers;
      boards.bindLayer(fields.elements.namedItem(layerField),layers?.length?layers:db.board?.layers,selected==='trace')
    }
    updateFields(fields);
    fields.oninput=()=>{
      updateFields(fields);
      fields.dataset.dirty='1';
      $('#mi-status').textContent='有未保存的修改';
      const next=$('#mi-root [data-action="mi-next"]');
      if(next){
        next.textContent=next.title='保存并下一步';
        next.setAttribute('aria-label',next.title)
      }
      for(const b of document.querySelectorAll('#mi-root [data-action="handoff"],#mi-root [data-action="boards-box"]'))b.disabled=true
    }
  }
  function show(key){
    selected=key;
    $('#mi-root').outerHTML=render(t.mode==='active');
    bind();
    const editor=$('.mi-editor');
    if(editor.getBoundingClientRect().top<0)editor.scrollIntoView({block:'start'})
  }
  function go(key,reopen){
    if(reopen&&done(key)&&t.mode==='active')return reopenModel(keys.indexOf(key));
    show(key)
  }
  async function save(fields,key,reopen){
    if(!fields||fields.disabled)return;
    const values={},before=db,taskId=t.id;
    for(const el of fields.elements)if(el.name&&!el.closest('[hidden]'))values[el.name]=el.value.trim();
    fields.disabled=true;
    try{
      await request('modelInputs',{key:selected,values},'参数已保存');
      // request leaves db and the editor intact when validation or revision checks fail.
      if(key&&db!==before&&t?.id===taskId&&$('#mi-root'))go(key,reopen)
    }finally{fields.disabled=false}
  }
  function askSwitch(key,reopen){
    const prompt=$('#mi-switch');
    prompt.hidden=false;
    prompt.dataset.key=key;
    prompt.dataset.reopen=reopen?'1':'';
    prompt.innerHTML=`<p>本项有未保存的修改。切换到「${esc(title(key))}」前要保存吗？</p>
      <div class="actions">${btn('mi-switch-save','保存后切换','save','primary')}${btn('mi-switch-discard','放弃后切换')}${btn('mi-stay','继续编辑','','plain')}</div>`;
    prompt.scrollIntoView({block:'nearest'})
  }
  function click(op,button){
    const fields=$('#mi-fields');
    if(op==='mi-discard')return show(selected);
    if(op==='mi-template')return download(db.modelPlan.template,'model-inputs.template.xml');
    if(op==='mi-save')return save(fields);
    const i=keys.indexOf(selected);
    if(op==='mi-reopen'&&done(selected)&&t.mode==='active')return reopenModel(i);
    if(op==='mi-switch-save'||op==='mi-switch-discard'||op==='mi-stay'){
      const prompt=$('#mi-switch');
      const {key,reopen}=prompt.dataset;
      if(op==='mi-stay'){prompt.hidden=true;return}
      if(op==='mi-switch-save')return save(fields,key,!!reopen);
      if(reopen)show(selected);
      return go(key,!!reopen)
    }
    const key=op==='mi-prev'?keys[i-1]:op==='mi-next'?keys[i+1]:
      op==='mi-gap'?db.modelPlan.nextKey:op==='mi-current'?current():button?.dataset.key;
    if(keys.includes(key)){
      if(key===selected)return;
      const reopen=op==='mi-prev'&&done(key);
      if(fields?.dataset.dirty)return op==='mi-next'?save(fields,key):askSwitch(key,reopen);
      return go(key,reopen)
    }
    if(fields?.dataset.dirty)return notify('请先保存本项，再继续操作。');
    if(op==='mi-export')return download(db.modelPlan.xml,'model-inputs.xml');
    if(op==='mi-import'||op==='mi-stackup')return chooseFile(op);
    if(op==='mi-result'&&canRecord())return readback();
  }
  return {render,click,submit,bind,usingPreset}
})();
