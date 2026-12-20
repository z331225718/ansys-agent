"use strict";
// Store only the disclosure preference. The current step and guidance stay visible.
const dagPreference='hfss-via:fold-flow';
let foldedFlow=false;
try{foldedFlow=window.sessionStorage.getItem(dagPreference)==='1'}catch{}
document.addEventListener('toggle',event=>{
  if(event.target.id!=='task-flow'||!event.target.isConnected)return;
  foldedFlow=!event.target.open;
  try{window.sessionStorage.setItem(dagPreference,foldedFlow?'1':'0')}catch{}
},true);
// Render the same DAG consumed by the agent. Only a click can open evidence.
window.viaDag=function(dag,esc,icon,editableModel=false){
  if(!dag)return '';
  const labels={ready:'可继续',waiting:'待操作',paused:'已暂停',manual:'人工接手',archived:'已归档',blocked:'需处理'};
  const nodes=dag.nodes;
  const current=nodes.find(n=>n.id===dag.current);
  const point=key=>nodes.findIndex(n=>n.id===key);
  const branch=dag.edges.find(e=>point(e.to)-point(e.from)>1);
  const route=dag.edges.map(e=>{
    const start=point(e.from),end=point(e.to);
    if(end<=start)return '';
    const type=e.state==='pending'?'future':'reached';
    if(end===start+1)return `<i aria-hidden="true" style="--at:${end}" class="connector ${type}"></i>`;
    return `<i class="jump ${type}" style="--at:${start+.5};--span:${end-start}"><span>${esc(e.label)}</span></i>`;
  }).join('');
  const names={current:'当前',done:'已完成',skipped:'已跳过',pending:'尚未开始'};
  const graph=nodes.map((n,i)=>{
    const done=n.state==='done'||(n.state==='current'&&dag.status==='archived');
    return `<button type="button" data-action="stage${i}" class="vertex ${n.state}"
      title="${esc(n.label)} · ${names[n.state]}" ${n.state==='current'?'aria-current="step"':''}
      ${['skipped','pending'].includes(n.state)?'disabled':''}><b>${done?icon('check'):n.state==='skipped'?'–':String(i+1).padStart(2,'0')}</b>
      <span>${esc(n.label)}</span></button>`;
  }).join('');
  const steps=current.steps.map((s,i)=>{
    const inner=`<i>${s.state==='done'?icon('check'):i+1}</i>${esc(s.label)}`;
    const key=s.id.split('.')[1];
    const link=dag.current==='model'&&editableModel;
    return `<li class="${s.state}" ${s.id===dag.currentStep?'aria-current="step"':''}>${link?
      `<button type="button" data-action="mi-show" data-key="${esc(key)}">${inner}</button>`:inner}</li>`
  }).join('');
  return `<section class="dag panel ${dag.status}" aria-label="任务 DAG">
    <details id="task-flow" ${foldedFlow?'':'open'}>
      <summary class="dag-title"><strong>DAG</strong><b>${esc(dag.headline)}</b><span>${labels[dag.status]}</span>
        <code>${esc(dag.currentStep)}</code><small><span class="fold-label">收起流程</span><span class="unfold-label">展开流程</span>${icon('down')}</small>
      </summary>
      <nav class="graph ${branch?'branch':''}" aria-label="查看流程节点">${route}${graph}</nav>
      ${current.steps.length>1?`<div class="dag-info"><ol>${steps}</ol></div>`:''}
    </details>
    <p class="dag-guidance" role="status">${esc(dag.detail)}</p>
  </section>`;
};
