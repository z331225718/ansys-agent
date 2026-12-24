"use strict";
// Both the workbench and the offline report use the same reduced point series.
// Axis labels stay at a fixed font size. Only the nested SVG paths scale with the panel.
function viaRoundPlots(plot,{download,buttons=false}={}){
  const finite=Number.isFinite;
  const ports=plot?.ports;
  const origin=plot?.source==='mock'?'合成模拟':plot?.source==='native'?'工程数据':'';
  const pins=Array.isArray(ports)&&ports.length===4&&ports.every(Number.isSafeInteger)
    ?`Diff1 (+/−) ${ports[0]}/${ports[1]}　Diff2 (+/−) ${ports[2]}/${ports[3]}`:'';
  const axes=[
    {name:'SDD11',color:'#006e65',label:'左轴 · dB'},
    {name:'SDD21',color:'#a24817',label:'右轴 · dB'},
    {name:'Diff1 TDR',color:'#414ca7',label:'差分阻抗 · Ω'}
  ];
  function scale(rows,column){
    let lo=Infinity,hi=-Infinity;
    for(const row of rows){
      if(!finite(row?.[0])||!finite(row[column]))continue;
      lo=Math.min(lo,row[column]);hi=Math.max(hi,row[column])
    }
    if(!finite(lo))return null;
    if(column){
      const pad=(hi-lo)*.04||Math.max(.1,Math.abs(lo)*.02);
      const step=10**Math.floor(Math.log10((hi-lo+2*pad)/4));
      lo=Math.floor((lo-pad)/step)*step;hi=Math.ceil((hi+pad)/step)*step
    }
    if(!(hi>lo)||!finite(hi-lo))return null;
    function label(i){
      const n=+(lo+(hi-lo)*i/4).toPrecision(10);
      return String(n).length>8?n.toExponential(2):String(n)
    }
    return {at:n=>(n-lo)/(hi-lo),label}
  }
  function series(rows,column,x,y,color,dash){
    let d='',pen='M';
    for(const row of rows){
      if(!finite(row?.[0])||!finite(row[column])){pen='M';continue}
      const px=+(x.at(row[0])*1000).toFixed(2),py=+((1-y.at(row[column]))*500).toFixed(2);
      d+=pen+px+','+py+(pen==='M'?'h0':'');
      pen='L'
    }
    return `<path d="${d}" fill="none" stroke="${color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"${dash?' stroke-dasharray="6 3"':''}/>`
  }
  const source=[origin,pins].filter(Boolean).join(' · ');
  function markers(key,rows,x,ys){
    const labels=[],neutral='#38576b';
    let svg='';
    const position=v=>+(100*v).toFixed(5)+'%';
    const label=(text,color=neutral)=>labels.push({text,color});
    function point(time,value,axis,color,title,ring=false){
      const cx=position(x.at(time)),cy=position(1-ys[axis].at(value));
      svg+=`<circle cx="${cx}" cy="${cy}" r="${ring?6.5:4.5}" fill="${ring?'none':color}"
        stroke="${ring?color:'white'}" stroke-width="2"><title>${title}</title></circle>`
    }
    if(key==='frequency'){
      const target=26.56,tag='26.56 GHz';
      const exact=rows.find(r=>finite(r?.[0])&&Math.abs(r[0]-target)<=1e-12);
      const i=exact?-1:rows.findIndex(r=>finite(r?.[0])&&r[0]>target);
      const a=exact||rows[i-1],b=exact||rows[i];
      if(!exact&&!(finite(a?.[0])&&a[0]<target&&b?.[0]>target)){
        label(tag+' 超出扫频范围');
        return {labels,svg}
      }
      const px=position(x.at(exact?exact[0]:target));
      svg+=`<line x1="${px}" x2="${px}" y2="100%" stroke="#577386" stroke-dasharray="4 3"/>`;
      const values=ys.map((y,j)=>{
        const l=a[j+1],r=b[j+1];
        if(!y||!finite(l)||!finite(r))return null;
        return exact?l:l+(r-l)*(target-a[0])/(b[0]-a[0])
      });
      label(tag+(!exact&&values.some(finite)?' · 线性插值':''));
      values.forEach((v,j)=>{
        const {name,color}=axes[j];
        const text=name+' '+(finite(v)?v.toFixed(3)+' dB':'无有效值');
        label((j?'○ ':'● ')+text,color);
        if(finite(v))point(exact?exact[0]:target,v,j,color,labels[0].text+' · '+text,j===1)
      })
    }else{
      let high,low;
      for(const row of rows){
        if(!finite(row?.[0])||!finite(row[1]))continue;
        if(!high||row[1]>high[1])high=row;
        if(!low||row[1]<low[1])low=row
      }
      function extremum(row,name,color){
        const text=name+' '+row[1].toFixed(2)+' Ω @ '+Number(row[0].toPrecision(7))+' ps';
        label('● '+text,color);
        point(row[0],row[1],0,color,text)
      }
      if(high===low)extremum(high,'最高 = 最低',axes[2].color);
      else{
        extremum(high,'最高','#ac4319');
        extremum(low,'最低','#1958a5')
      }
    }
    return {labels,svg}
  }
  function chart(key,channels,unit){
    const data=plot?.[key];
    const rows=Array.isArray(data)?data:[];
    const x=scale(rows,0),ys=channels.map((_,j)=>scale(rows,j+1));
    const names=channels.map(c=>c.name).join(' / ');
    if(!x||!ys.some(Boolean))return download?'':`<p class="wave-empty">${names} · ${rows.length?'有效点不足':'曲线未留存'}</p>`;
    const legend=channels.map((c,j)=>`${j?'┄':'━'} ${c.name}　${ys[j]?c.label:'无有效点'}`);
    const grid=[0,1,2,3,4].map(i=>{
      const p=i*25+'%';
      const ticks=channels.map((c,j)=>ys[j]?
        `<text x="${j?'100%':'0'}" dx="${j?7:-7}" y="${p}" dy=".35em" text-anchor="${j?'start':'end'}" fill="${c.color}">${ys[j].label(4-i)}</text>`:'').join('');
      return `${ticks}<line x2="100%" y1="${p}" y2="${p}" stroke="#d4dee4"/>
        <line x1="${p}" x2="${p}" y2="100%" stroke="#e0e8ee"/>
        <text x="${p}" y="100%" dy="18" text-anchor="middle" fill="#38576b"${i%2?' class="minor"':''}>${x.label(i)}</text>`
    }).join('');
    const lines=channels.map((c,j)=>ys[j]?series(rows,j+1,x,ys[j],c.color,j):'').join('');
    const {labels,svg}=markers(key,rows,x,ys);
    const contents=`${grid}<svg viewBox="0 0 1000 500" preserveAspectRatio="none">${lines}</svg>${svg}`;
    if(download)return `<svg xmlns="http://www.w3.org/2000/svg" width="936" height="390" viewBox="0 0 936 390"
        font-family="Segoe UI, Microsoft YaHei, sans-serif" font-size="14" fill="#38576b">
      <title>${names} · ${unit}</title><rect width="936" height="390" fill="white"/>
      ${legend.map((s,j)=>`<text x="${68+j*220}" y="28" fill="${channels[j].color}" font-weight="bold">${s}</text>`).join('')}
      <text x="68" y="52">${source}</text>
      ${labels.map(({text,color},i)=>`<text x="${68+i*800/labels.length}" y="80" fill="${color}" font-weight="bold">${text}</text>`).join('')}
      <svg x="68" y="106" width="800" height="216" overflow="visible">${contents}</svg>
      <text x="468" y="370" text-anchor="middle">${unit}</text></svg>`;
    return `<figure class="wave"><figcaption>
      ${legend.map((s,j)=>`<span style="color:${channels[j].color}">${s}</span>`).join('')}
      ${buttons?`<button type="button" class="btn plain" data-wave="${key}" aria-label="下载 ${names} SVG">下载 SVG</button>`:''}</figcaption>
      <div class="wave-markers">${labels.map(({text,color})=>`<span style="color:${color}">${text}</span>`).join('')}</div>
      <div class="wave-body"><svg width="100%" height="100%" role="img" aria-label="${names} · ${unit}">
        ${contents}
      </svg></div><div class="wave-unit">${unit}</div></figure>`
  }
  const frequency=()=>chart('frequency',axes.slice(0,2),'频率 (GHz)');
  const tdr=()=>chart('tdr',axes.slice(2),'时间 (ps)');
  if(download)return download==='frequency'?frequency():download==='tdr'?tdr():'';
  return `<div class="round-waves">${source?`<div class="wave-origin">${source}</div>`:''}${frequency()}${tdr()}</div>`
}
function viaPlotKey(r){
  return r.plotKey||r.submission?.intentId||r.intentId
}
function viaAntipadKey(r){
  if(!r)return '';
  if(r.antipadKey)return r.antipadKey;
  return 'auto:'+(r.cycleId??1)+':'+(r.number??'')+':'+(r.version??'');
}
function viaAntipadFigure(round, plots={}, {download=false, best=false}={}){
  const key=viaAntipadKey(round);
  const snap=key&&plots?.[key];
  if(!snap||!Array.isArray(snap.layers)||!snap.layers.length)return '';
  const safe=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num=x=>Number.isFinite(x)?String(+x.toFixed(4)):'—';
  const vers=safe(snap.version||round.version||'');
  const number=snap.number===0?'基线':snap.number!=null&&snap.number!==''?'第 '+safe(snap.number)+' 轮':'';
  const cards=snap.layers.map((layer,i)=>{
    const axes=(layer.axes||[]).map(a=>{
      const unit=safe(a.unit||'mil');
      const hasProposed=a.proposedMil!=null&&Number.isFinite(Number(a.proposedMil))&&(Number(a.proposedMil)!==Number(a.afterMil)||a.quantized===true);
      const dual=hasProposed?` · 提议 ${num(Number(a.proposedMil))} → 下发 ${num(a.afterMil)}`:'';
      return `<span><b>${safe(a.label||'')}</b> R ${num(a.afterMil)} ${unit}
      <small>原 ${num(a.beforeMil)}${dual} · 上限 ${num(a.limitMil)}${a.gapMil!=null?' · 净距 '+num(a.gapMil):''}${a.bridge?' · 拟加桥':''}</small></span>`;
    }).join('');
    const patches=(layer.patches||[]).map(p=>`<span><b>${safe(p.net)} 补铜</b> ${num(p.lengthMil)} × ${num(p.widthMil)} mil
      <small>${p.points?.length?'紫色为登记的补铜范围':'缺少全局原点，仅列尺寸'}</small></span>`).join('');
    return `<figure class="antipad-layer${layer.changed?' changed':''}">
      <figcaption><strong>${safe(layer.layer)}</strong>${layer.changed?'<span class="antipad-tag">本轮调整</span>':''}
      ${download?`<button type="button" class="btn plain" data-antipad="${i}" aria-label="下载 ${safe(layer.layer)} 反焊盘尺寸图">下载 SVG</button>`:''}</figcaption>
      <div class="antipad-svg">${layer.svg||''}</div><div class="antipad-dims">${axes}${patches}</div></figure>`;
  }).join('');
  const units=[...new Set(snap.layers.flatMap(l=>(l.axes||[]).map(a=>a.unit||'mil')))];
  const unitText=units.length===1?units[0]:units.join(' / ');
  return `<section class="antipad"><h3>反焊盘逐层尺寸图 ${number}${vers?' · '+vers:''}${best?' <small>最终报告 · 最佳组</small>':''}</h3>
    <div class="antipad-grid">${cards}</div>
    <p>图示为任务记录的反焊盘几何预估与登记尺寸，半径单位 ${safe(unitText)}，黄色尺寸线标出本轮/该版端半径，右下小字为原半径、可达上限、异网最小净距及形状。供 Layout 修改参考，实际工程以软件回读、DRC 和 Validate 为准。</p></section>`;
}
const viaPlotStyle=`
.round-waves{min-width:0;container-type:inline-size;break-inside:avoid}
.wave-empty,.wave-origin,.wave-unit{font-size:12px;color:#476074}
.wave-origin{margin-top:10px;overflow-wrap:anywhere}
.wave{margin:12px 0 0;break-inside:avoid}
.wave figcaption{display:flex;flex-wrap:wrap;gap:3px 22px;font-weight:600;font-size:13px}
.wave-markers{display:flex;align-items:center;flex-wrap:wrap;gap:3px 18px;margin-top:5px;padding:5px 9px;background:#f2f6f9;border-radius:5px;font:600 12px/1.5 'Segoe UI','Microsoft YaHei',sans-serif;font-variant-numeric:tabular-nums}
.wave-markers span{overflow-wrap:anywhere}
.wave-body{margin:14px 64px 22px;height:182px}
.wave-body>svg{display:block;overflow:visible;font:12px 'Segoe UI',sans-serif;font-variant-numeric:tabular-nums}
.wave-unit{text-align:center}
@container(max-width:460px){
  .wave-body{margin-inline:48px;height:154px}
  .wave-body>svg{font-size:10px}
  .wave-body .minor{display:none}
  .wave figcaption{font-size:12px}
}`;
var ANTIPAD_MODAL_STYLE=`
.antipad{margin:16px 0 6px}
.antipad h3{font-size:14px;color:#165369;margin:0 0 8px}
.antipad h3 small{font-weight:500;color:#5b7485}
.antipad-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.antipad-layer{margin:0;border:1px solid #c8d7dd;border-radius:7px;background:#102538;overflow:hidden;break-inside:avoid}
.antipad-layer.changed{border-color:#169889;box-shadow:0 0 0 1px #16988933}
.antipad-layer figcaption{display:flex;align-items:center;gap:8px;padding:6px 10px;background:#e8f1f5;color:#163f51;font-size:13px}
.antipad-layer figcaption strong{display:inline;font-size:13px}
.antipad-layer figcaption .btn{margin-left:auto;padding:2px 8px;font-size:11px}
.antipad-tag{font-size:11px;font-weight:600;color:#006e64;background:#d8f5ef;border-radius:4px;padding:1px 6px}
.antipad-svg{line-height:0}
.antipad-svg svg{display:block;width:100%;height:auto}
.antipad-dims{display:grid;gap:3px;padding:7px 10px;background:#f4f8fa;color:#1e465a;font-size:12px}
.antipad-dims span{display:block}
.antipad-dims small{color:#587283;margin-left:5px;font-size:11px}
.antipad>p{font-size:12px;color:#557080;margin:7px 0 0}
`;

// Offline document. Allowlist the fields below: do not embed task JSON, files or URLs.
function viaReport({task:t,optimizations=[],resultStorage={},roundPlots={},antipadPlots={}}){
  const plan=optimizations.find(p=>p.id===t.id);
  const attempts=t.attempts||[],grades=t.regrades||[],rounds=t.rounds||[];
  const cycle=t.cycleId??1,start=t.roundStart??0;
  const current=(r,i)=>i>=start&&(r.cycleId??1)===cycle;
  const active=rounds.filter(current),history=rounds.filter((r,i)=>!current(r,i));
  const simulated=plan?.mode==='mock',v=t.frozenValues||{};
  const matches=plan&&(!plan.cycle||plan.cycle===cycle)&&(!plan.frozenHash||plan.frozenHash===t.frozenHash);
  const byIntent=new Map(attempts.filter(a=>a.intentId).map(a=>[a.intentId,a]));
  const receipts=new Map((plan?.rounds||[]).filter(r=>r.intentId).map(r=>[r.intentId,r]));
  const present=x=>x!=null&&x!=='';
  const finite=Number.isFinite;
  const num=x=>finite(x)?String(+x.toFixed(4)):'—';
  const fmt=(x,unit)=>finite(x)?num(x)+' '+unit:'—';
  // Notes may include local evidence locations pasted by engineers.
  const text=x=>String(x??'').replace(/(?:\b[a-z]:[\\/]|\\\\|https?:\/\/|(?:^|\s)\/[\w.-]+\/)[^\n，。；]*/gi,' [位置已省略]')
    .replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const join=xs=>xs.filter(present).map(text).join(' · ');
  const mark=(name,value)=>present(value)?`<span><small>${name}</small> ${text(value)}</span>`:'';
  const note=(name,value)=>present(value)?`<p><b>${name}</b> ${text(value)}</p>`:'';
  const title=(name,aside='')=>`<h2>${name} <small>${text(aside)}</small></h2>`;
  const verdict=x=>x==null?'未核定':x?'<em>达标</em>':'<em class="warn">未达标</em>';
  const freq=(r,k)=>fmt(r[k+'Freq'],'GHz');
  const label=(r,i)=>r.number===0?'基线':'第 '+text(r.number??i)+' 轮';
  const worst=r=>finite(r.worst)?r.worst:Math.max(r.main??NaN,r.high??NaN);
  const identity=r=>r.intentId||r.submission?.intentId;
  function bytes(n){
    const scale=n>=2**30?3:n>=2**20?2:n>=1024?1:0;
    return +((n/1024**scale).toFixed(2))+' '+['B','KiB','MiB','GiB'][scale]
  }
  function usage(rows){
    const entries=Array.from(new Set(rows.map(identity).filter(Boolean)),id=>resultStorage[id]).filter(Boolean);
    if(!entries.length)return '';
    const count=state=>entries.filter(s=>s.state===state).length;
    const freed=entries.reduce((n,s)=>n+(finite(s.bytes)?s.bytes:0),0);
    return `<div class="meta">${mark('本机已回收',bytes(freed))+mark('已清理',count('removed')+' 份')}
      ${mark('保留结果',count('kept')+' 份')+mark('待清理或受保护',(count('pending')+count('protected'))+' 份')}</div>`
  }
  function storage(id){
    const s=id&&resultStorage[id];
    if(!s)return '';
    const status={kept:'保留结果',removed:'已清理',pending:'待清理',protected:'受保护'}[s.state];
    const folder=s.state==='kept'&&s.folder==='jobqueue/'+id&&/^[\w-]+$/.test(id)?s.folder:'';
    const staging={pending:'待确认',unconfirmed:'待核对',acknowledged:'已清理'}[s.staging]
      ||(s.state==='removed'?'未授权远端回收':'');
    return mark('本机存储',[status,s.bytes>0?'已回收 '+bytes(s.bytes):'',folder,s.detail].filter(Boolean).join(' · '))
      +mark('服务端暂存',staging)
  }
  function limits(){
    const band=(name,lo,hi)=>finite(lo)&&finite(hi)&&finite(v[name+'门限'])
      ?mark(name,`${lo}–${hi} GHz　${v[name+'比较符']} ${v[name+'门限']} dB`):'';
    return `<div class="meta">
      ${band('主频段',v['起始频率'],v['分界频率'])+band('高频段',v['分界频率'],v['截止频率'])}
      ${finite(v['目标差分阻抗'])?mark('差分阻抗',fmt(v['目标差分阻抗'],'Ω')+(finite(v['TDR 允许偏差'])?' ± '+fmt(100*v['TDR 允许偏差'],'%'):'')):''}
      ${finite(v['最小铜间距'])?mark('同层异网最小铜间距',fmt(v['最小铜间距'],'mil')):''}
      ${v['调整 NFP']==='是'?mark('NFP 直径','下限取功能 Pad 外径，配置上限 '+fmt(v['NFP 最大直径'],'mil')):''}
        ${(v['调整参考地补铜']??v['调整 Anti-pad'])==='是'?mark('参考地补铜','限邻层挖空导致的出线高阻'):''}
      ${mark('冻结快照',t.frozen)}
    </div>`
  }
  function trend(rows){
    if(rows.length<2)return '';
    const values=rows.flatMap(r=>[r.main,r.high]).filter(finite);
    if(!values.length)return '';
    const lo=Math.floor(Math.min(...values))-1,hi=Math.ceil(Math.max(...values))+1;
    const x=i=>62+i*682/(rows.length-1),y=d=>18+(hi-d)*126/(hi-lo);
    const ticks=Array.from({length:5},(_,i)=>{
      const d=hi-(hi-lo)*i/4;
      return `<path d="M62 ${y(d)}H744" stroke="#d3dfe2"/><text x="51" y="${y(d)+4}" text-anchor="end">${num(d)}</text>`
    }).join('');
    const axis=rows.map((r,i)=>i===rows.length-1||i%Math.ceil((rows.length-1)/11)===0
      ?`<text x="${x(i)}" y="166" text-anchor="middle">${text(r.number??i)}</text>`:'').join('');
    function line(key,color,dash){
      let d='',dots='',pen='M';
      rows.forEach((r,i)=>{
        if(!finite(r[key])){pen='M';return}
        d+=pen+x(i)+' '+y(r[key]);pen='L';
        dots+=`<circle cx="${x(i)}" cy="${y(r[key])}" r="3.2"><title>${text(r.version)} · ${fmt(r[key],'dB')}</title></circle>`
      });
      return `<path stroke="${color}" stroke-width="2.6" stroke-dasharray="${dash}" fill="none" d="${d}"/><g fill="${color}">${dots}</g>`
    }
    return `<figure><figcaption><b>各轮最差回损</b>　<span class="main">━ 主频段</span>　<span class="high">┄ 高频段</span></figcaption>
      <svg viewBox="0 0 776 178" role="img" aria-label="按已评分轮次排列的两段最差值趋势，单位 dB">
      ${ticks+axis+line('main','#007260','none')+line('high','#4856b9','7 4')}</svg>
      <small>纵轴为 dB，越低越好。横轴按已评分轮次等距排列，第 0 轮为基线。</small></figure>`
  }
  function summary(best,rows,mock){
    const base=rows.find(r=>r.number===0);
    const name=mock?'模拟最佳版':t.phase===5?'归档最佳版':'当前最佳版';
    if(!best)return `<div class="summary"><h2>${name}　待判定</h2><p>本组尚无已确认的最佳结果。</p></div>`;
    function card(key,heading){
      const value=r=>key==='worst'?worst(r):r[key];
      const d=base&&value(best)-value(base);
      const delta=finite(d)&&best.version!==base.version?'较基线 '+(d>0?'+':'')+fmt(d,'dB')+
        (d<0?'（改善）':d>0?'（变差）':'（持平）'):'';
      return `<div><small>${heading}</small><strong>${fmt(value(best),'dB')}</strong>
        ${key==='worst'?'':freq(best,key)+'　'+verdict(best[key+'OK'])}<small>${delta}</small></div>`
    }
    const missing=resultStorage[identity(best)]?.state==='removed';
    return `<div class="summary"><h2>${name}　${text(best.version)} <small>${label(best,0)}</small></h2>
      <div class="cards">${card('main','主频段最差值')+card('high','高频段最差值')+card('worst','全带最差值')}</div>
      ${mock?'':note('TDR',timeDomain(best))+note('几何改动',best.number?best.change:'')}
      ${note('判定依据',best.reason||best.decision)}
      ${missing?'<p class="warn">该版的本机求解文件已清理，仅保留评分记录。交付前需重新取得结果。</p>':''}
      ${viaAntipadFigure(best,antipadPlots,{best:true})}
      <div class="meta">${mark('评分快照',best.gradedSnapshot||best.snapshot)+mark('对照版',best.gradedAgainst??best.comparedVersion)}
      ${mark('作业',best.jobId??best.submission?.jobId)}
      ${mock?'':(t.submission||t.intent?mark('本轮出发版',(t.submission||t.intent).baseVersion||'未记录'):t.phase===4?mark('下轮出发版',t.resumeVersion):'')+mark('观察期',t.observation==null?'':'剩余 '+t.observation+' 轮')}
      ${storage(identity(best))}</div></div>`
  }
  function geometry(a,parentUnit=''){
    if(!a)return '';
    if(a.kind==='groundPatch')return note('出线参考地补铜',
      `${a.routeLayer} · ${a.groundNet} · Diff1 ${a.routeWindowPs.join('–')} ps · 峰值 ${fmt(a.routePeakOhm,'Ω')}`)
      +note('参考地退让依据',a.referenceEvidence)+note('整体验收',a.readback)
      +a.perLayer.map(p=>note('局部地铜',`${p.layer} · ${num(p.lengthMil)} × ${num(p.widthMil)} mil · 净增 ${fmt(p.addedAreaMil2,'mil²')} · 同层异网最小铜间距 ${fmt(p.gapMil,'mil')}`)
        +note('中轴坐标 (mm)',`(${p.startMm.join(', ')}) → (${p.endMm.join(', ')})`)+note('接地回读',p.readback)).join('');
    if(Array.isArray(a.perLayer))return note('联合开窗',a.readback)+a.perLayer.map(p=>geometry(p,a.unit||parentUnit)).join('');
    const unit=a.unit||parentUnit||'mil';
    const kind=a.kind==='antiPad'?'Anti-pad 半径':a.kind==='nfp'?'NFP 直径':'尺寸';
    const pad=a.kind==='nfp'&&finite(a.padDiameterMil)?' · 功能 Pad 外径 '+fmt(a.padDiameterMil,unit):'';
    const hasProposed=finite(a.proposedMil)&&(a.proposedMil!==a.afterMil||a.quantized===true);
    const span=hasProposed?`${num(a.beforeMil)} → 提议 ${num(a.proposedMil)} → 下发 ${num(a.afterMil)} ${unit}`:`${num(a.beforeMil)} → ${num(a.afterMil)} ${unit}`;
    const limitGrid=finite(a.limitGridMil)&&a.limitGridMil!==a.limitMil?`（网格上限 ${fmt(a.limitGridMil,unit)}）`:'';
    const dup=a.duplicateOf?` · 与第 ${a.duplicateOf.round??a.duplicateOf.number??'?'} 轮${a.duplicateOf.version?'（'+a.duplicateOf.version+'）':''}量化尺寸重复`:'';
    return note('几何',`${a.layer} · ${kind} ${span}${a.bridge?' · 加桥':''}${pad} · 可达上限 ${fmt(a.limitMil,unit)}${limitGrid} · 同层异网最小铜间距 ${fmt(a.gapMil,unit)}${dup}`)
      +note('回读',a.readback)
  }
  function timeDomain(r){
    const flat=r.tdrFlatness,trial=flat?.response;
    return [finite(r.tdrOffset)?'偏移 '+fmt(r.tdrOffset,'Ω'):'',finite(r.tdrRipple)?'起伏 '+fmt(r.tdrRipple,'Ω'):'',
      flat?'峰谷差 '+fmt(flat.metrics.spanOhm,'Ω'):'',
      trial?.delta?`${trial.aim} @ ${fmt(trial.timePs,'ps')}　${fmt(trial.beforeOhm,'Ω')} → ${fmt(trial.afterOhm,'Ω')}`:'',
      trial?.detail,
      r.tdrWindow,r.flatter?'更平坦':'',r.tdrIssue].filter(Boolean).join(' · ')
  }
  function details(r,i){
    const id=identity(r),a=byIntent.get(id)||r.submission||{},receipt=receipts.get(id)||{};
    const plot=roundPlots[viaPlotKey(r)];
    const step=r.steps||a.steps||[];
    const level=k=>`<span>${k==='main'?'主':'高'}段 <b>${fmt(r[k],'dB')}</b> @ ${freq(r,k)}　${verdict(r[k+'OK'])}</span>`;
    const job=r.jobId??a.jobId;
    return `<article><h3>${label(r,i)}　${text(r.version)} <small>${text(r.decision)}</small></h3>
      <div class="meta">${level('main')+level('high')}</div>
      ${note('回损变化',r.reflectionChange)}
      <div class="meta">${mark('出发版',r.baseVersion)+mark('对照版',r.comparedVersion)+mark('后续版',r.resumeVersion)}
      ${mark('作业',job)+mark('快照',r.snapshot||a.snapshot)+mark('时间',r.time||a.closedAt)}</div>
      ${note('改动',r.change||step[2]||a.preparation)+geometry(a.adjustment||r.adjustment)}
      ${note('TDR',timeDomain(r))+note('插损',r.dip?'凹陷待排查':'')+note('结果',r.result)}
      ${note('判定理由',r.reason)+note('全带依据',r.bandEvidence)+note('登记时建议',r.direction)}
      ${note('结果依据',r.evidence)}
      <div class="meta">${mark('采样点',receipt.samples)+mark('指标',receipt.metric)+storage(id)}</div>
      <div class="hash">${mark('工程摘要',receipt.projectHash)+mark('曲线摘要',receipt.curveHash||plot?.curveHash)}
      ${mark('TDR 摘要',plot?.tdrHash)+mark('回执摘要',receipt.reportHash||a.queueReportHash)}</div>
      ${viaRoundPlots(plot)}
      ${viaAntipadFigure(r,antipadPlots)}
      </article>`
  }
  function grading(g){
    return `<article><h3>${join(['周期 '+(g.cycleId??1),g.time])} <small>重评最佳版　${text(g.bestVersion||'待核实')}</small></h3>
      ${note('快照',[g.previousSnapshot,g.snapshot].filter(Boolean).join(' → '))}
      ${(g.results||[]).map(r=>`<p><b>${text(r.version)}</b>　主段 ${fmt(r.main,'dB')} ${verdict(r.mainOK)}　高段 ${fmt(r.high,'dB')} ${verdict(r.highOK)}
        <br>${join([r.comparedVersion?'对照 '+r.comparedVersion:'',r.decision,r.reason,r.tdrIssue])}</p>`).join('')}
      ${(g.gaps||[]).map(gap=>`<p class="warn">待补证据　${text(gap)}</p>`).join('')}</article>`
  }
  function pending(){
    const open=attempts.filter(a=>!['recorded','simulation'].includes(a.status));
    const states={prepared:'已准备',submitted:'已提交',collected:'已取数',aborted:'已中断',cancelled:'已取消'};
    const stops=(t.history||[]).filter(h=>['中断当前试调','中断试调','中断基线'].includes(h.title));
    if(!open.length&&!stops.length&&!t.trial?.length)return '';
    return title('未评分作业与中断记录')+open.map(a=>`<article>
      <h3>${join(['周期 '+(a.cycleId??1),a.version,states[a.status]||a.status])} <small>${text(a.closedAt||a.time)}</small></h3>
      <div class="meta">${mark('出发版',a.baseVersion)+mark('作业',a.jobId)+storage(a.intentId)}</div>
      ${geometry(a.adjustment)+note('说明',a.outcome||a.collection||a.detail)}</article>`).join('')
      +stops.map(h=>note(join([h.title,h.time]),h.detail)).join('')
      +note('进行中的试调',t.trial?.join(' · '))
  }
  function engineering(){
    if(simulated&&!rounds.length&&!t.best&&!grades.length)return '';
    return title('工程结果','审模周期 '+cycle)+limits()+usage(active)+summary(t.best,active,false)+trend(active)
      +(active.length?title('逐轮优化','保留登记时的判定')+active.map(details).join(''):'')
      +(grades.length?title('门限重评','各次重评独立列示')+grades.map(grading).join(''):'')
      +(history.length?title('历史轮次','不计入本次趋势')+history.map(r=>`<p class="period">审模周期 ${text(r.cycleId??1)}</p>`+details(r)).join(''):'')
  }
  function simulation(){
    if(!simulated)return '';
    const rows=plan.rounds.map((r,i)=>({...r,number:byIntent.get(r.intentId)?.number??i}));
    return title('合成模拟记录','仅验证调度与优化流程，不作工程交付')
      +(matches?limits():'<p class="warn">历史模拟计划，冻结条件与当前任务不同。</p>')
      +usage(rows)+summary(rows.find(r=>r.version===plan.best),rows,true)+trend(rows)
      +(rows.length?title('模拟轮次')+rows.map(details).join(''):'')
  }
  function schedule(){
    if(!plan)return '';
    const mode=plan.execution==='serial'?'单会话串行':plan.execution==='parallel'?'多会话并发':'';
    const state={ready:'待分派',requested:'已请求',running:'执行中',blocked:'受阻',completed:'已完成',failed:'失败',paused:'暂停'}[plan.state];
    return `<div class="plan${simulated?' mock':''}"><b>${join(['JobQueue',simulated?'合成模拟':'真实计划',mode,state||plan.state,plan.settled?'已结算':'未结算'])}</b>
      <p>${join([plan.stage,plan.detail])}</p>
      <div class="meta">${mark('计划',plan.runId)+mark('周期',plan.cycle)+mark('试调',plan.used+' / '+plan.limit+' 轮')}
      ${plan.bestOnly?mark('本机策略','仅保留最佳版'):''}</div></div>`
  }
  const status=t.phase===5?'已归档':t.mode==='paused'?'已暂停':t.mode==='manual'?'工程师接手':
    plan?.settled&&matches?'计划已收尾':'进行中';
  const now=new Date().toISOString().slice(0,19).replace('T',' ')+' UTC';
  return `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>过孔优化报告 · ${text(t.name||t.id)}</title><style>${reportStyle}</style></head>
<body><main><header><div class="top"><b>过孔优化报告</b><small>${now}　<span class="screen">Ctrl+P 打印 / 另存 PDF</span></small></div>
<h1>${text(t.name||t.id)}</h1>
<p>${join([t.refdes,t.interface,t.route,t.p,t.n])}</p>
<div class="meta">${mark('任务',t.id)+mark('状态',status)+mark('设计',t.design)+mark('签收版',t.signed)+mark('已用试调',t.used)}</div></header>
${schedule()+engineering()+simulation()+pending()}
<footer>由过孔优化工作台根据已保存的记录生成。指标最多显示四位小数，达标与选版以登记判定和重评记录为准。图表使用保留的采样点，未嵌入仿真工程、场数据或原始曲线文件。</footer>
</main></body></html>`
}

const reportStyle=`
${viaPlotStyle}
*{box-sizing:border-box}
body{margin:0;background:#eef3f5;color:#183348;font:15px/1.58 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{max-width:960px;margin:30px auto;background:white;border-top:6px solid #007260;padding:34px 48px}
h1,h2,h3,p,figure{margin:0}
h1{font-size:30px;line-height:1.3;margin:15px 0 6px}
h2,h3,.top,.meta{display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 20px}
h2,h3,.top{justify-content:space-between;break-after:avoid}
h2{font-size:20px;margin:1.4em 0 .45em}
h3{font-size:16px}
small,footer,.hash{font-size:.87em;color:#52687a;font-weight:400}
.top,.main,em,h3 small{color:#007260;font-weight:700;font-style:normal}
.high{color:#4856b9;font-weight:700}
.warn,.mock b{color:#994412}
.meta:not(:empty),p{margin-top:5px}
.meta{font-size:.95em}
.plan,.summary{margin-top:16px;background:#f2f9f8;border:1px solid #bcdad4;padding:15px 20px;border-radius:9px;break-inside:avoid}
.plan{border-left:4px solid #007260}
.mock{background:#fff9ef;border-color:#e6cda3;border-left-color:#994412}
.summary h2{margin-top:0}
.cards{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:12px 0}
.cards div{border-left:2px solid #bcdad4;padding-left:12px}
.cards small,strong{display:block}
strong{font-size:1.5em;line-height:1.45}
figure{margin:22px 0;break-inside:avoid}
svg{display:block;width:100%;font-size:13px;fill:#36556a}
article{padding:14px 0;border-top:1px solid #c8d7dd;break-inside:avoid}
article p{font-size:.95em;white-space:pre-wrap}
article p b{margin-right:6px}
.hash span{display:block;font-family:Consolas,monospace}
.period{color:#007260;break-after:avoid}
footer{margin-top:28px;border-top:1px solid #c8d7dd;padding-top:12px}
.antipad{margin:16px 0 20px;break-inside:avoid}
.antipad h3{margin:0 0 8px;font-size:14px;color:#165369}
.antipad h3 small{font-weight:500;color:#5b7485}
.antipad-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.antipad-layer{margin:0;border:1px solid #c8d7dd;border-radius:7px;background:#102538;overflow:hidden;break-inside:avoid}
.antipad-layer.changed{border-color:#169889;box-shadow:0 0 0 1px #16988933}
.antipad-layer figcaption{display:flex;align-items:center;gap:8px;padding:6px 10px;background:#e8f1f5;color:#163f51;font-size:13px}
.antipad-layer figcaption strong{display:inline;font-size:13px}
.antipad-layer figcaption .btn{margin-left:auto;padding:2px 8px;font-size:11px}
.antipad-tag{font-size:11px;font-weight:600;color:#006e64;background:#d8f5ef;border-radius:4px;padding:1px 6px}
.antipad-svg{line-height:0}
.antipad-svg svg{display:block;width:100%;height:auto}
.antipad-dims{display:grid;gap:3px;padding:7px 10px;background:#f4f8fa;color:#1e465a;font-size:12px}
.antipad-dims span{display:block}
.antipad-dims small{color:#587283;margin-left:5px;font-size:11px}
.antipad>p{font-size:12px;color:#557080;margin:7px 0 0}
@media screen and (max-width:720px){
  main{padding:18px;margin:0}h1{font-size:24px}.cards{grid-template-columns:1fr}.meta{gap:3px 12px}
  .antipad-grid{grid-template-columns:1fr}
}
@page{size:A4;margin:16mm}
@media print{
  body{background:white;font-size:10pt}
  main{margin:0;padding:12px 0;border-width:3px}
  h1{font-size:19pt}h2{font-size:14pt}h3{font-size:11pt}
  .screen{display:none}.summary,.plan{padding:10px 14px}
  article{padding:9px 0}
  .wave-body{height:148px}
}`;
