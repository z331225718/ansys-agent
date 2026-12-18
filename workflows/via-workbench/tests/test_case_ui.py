"""Run the shipped client with fake DOM and HTTP endpoints. No browser or host required."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node.js required for web client tests")
class CaseUiTests(unittest.TestCase):
    def test_dispatch_and_control(self):
        result = subprocess.run(["node", "-"], cwd=ROOT, input=CLIENT_CHECK,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


CLIENT_CHECK = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const elements=new Map();
function element(selector){
  if(selector==='#case-center'&&!element('#root').innerHTML.includes('id="case-center"'))return null;
  if(!elements.has(selector))elements.set(selector,{
    value:'',innerHTML:'',dataset:{},classList:{toggle(){},add(){}},addEventListener(){},
    close(){this.open=false},showModal(){this.open=true}
  });
  return elements.get(selector)
}
const task={name:'<same>',refdes:'U21',phase:0,stage:'初始建模',mode:'active',readyToBuild:true};
const a={...task,id:'case-A',revision:3,p:'TX0_P'},b={...task,id:'case-B',revision:8,p:'TX1_P'};
const state={revision:50,cases:[a,b,{...task,id:'case-C',revision:9,owner:'<worker>'}]};
const requests=[];
const context={
  document:{querySelector:element,querySelectorAll:()=>[],body:element('body'),addEventListener(){}},
  location:{search:''},window:{scrollTo(){}},URLSearchParams,boards:{home:()=>''},
  setInterval(){},setTimeout(){},clearTimeout(){},
  async fetch(path,options){
    if(path==='api/action'){
      const body=JSON.parse(options.body);
      requests.push(body);
      return {ok:true,json:async()=>({caseId:body.caseId,revision:body.revision+1})}
    }
    assert.ok(['api/state','api/version'].includes(path));
    return {ok:true,json:async()=>JSON.parse(JSON.stringify(state))}
  }
};
context.window.parent=context.window;
vm.runInNewContext(fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  const click=context.click,modal=element('#modal'),list=element('#case-list'),query=element('#case-query');
  const dispatch=element('[data-action="cases-dispatch"]');
  const team=element('[data-action="cases-team"]');
  const item=id=>({closest:()=>({dataset:{case:id},classList:{toggle(){}}}),checked:true});
  const check=id=>list.onchange({target:item(id)});
  click('cases-toggle');
  assert.equal(dispatch.disabled,true);
  assert.equal(team.disabled,true);
  assert.match(list.innerHTML,/&lt;same&gt;/);
  assert.match(list.innerHTML,/&lt;worker&gt;/);
  check('case-C');
  assert.equal(dispatch.disabled,true);
  check('case-A');
  query.value='tx1_p';query.oninput();
  assert.doesNotMatch(list.innerHTML,/case-A/);
  check('case-B');
  assert.equal(team.disabled,false);
  click('cases-team');
  const draft=modal.innerHTML.match(/<textarea id="handoff"[^>]*>([^]*?)<\/textarea>/)[1].replaceAll('&quot;','"');
  assert.doesNotMatch(draft,/case-C|same|TX0_P|TX1_P|U21|via_workbench_cases|via_workbench_build/);
  const targets=JSON.stringify([{id:'case-A',revision:3},{id:'case-B',revision:8}]);
  assert.deepEqual(draft.match(/via_workbench_team\(.*?\)/g),[
    `via_workbench_team({action:"dispatch",cases:${targets}})`,
    `via_workbench_team({action:"status",cases:${targets}})`
  ]);
  assert.match(draft,/Validate[^]*禁止求解、签收[^]*禁止重派/);
  assert.match(modal.innerHTML,/复制给 DSH/);
  assert.doesNotMatch(modal.innerHTML,/追加到草稿/);
  assert.deepEqual(requests,[]);
  modal.close();
  a.running=true;
  await context.watch(); // same global and case revisions
  assert.equal(query.value,'tx1_p');
  assert.match(list.innerHTML,/checked/);
  click('cases-dispatch');
  assert.match(modal.innerHTML,/case-B/);
  assert.match(modal.innerHTML,/revision.{1,12}8/);
  assert.doesNotMatch(modal.innerHTML,/case-A|case-C/);
  assert.match(modal.innerHTML,/via_workbench_cases.*claim[^]*via_workbench_status[^]*via_workbench_build[^]*release/);
  modal.close();
  b.revision++;state.revision++;
  await context.watch();
  assert.equal(dispatch.disabled,true);
  assert.equal(team.disabled,true);
  query.value='';query.oninput();
  state.cases.push(...['D','E','F'].map(id=>({...task,id:'case-'+id,revision:5})));
  await context.watch();
  for(const id of ['B','D','E'])check('case-'+id);
  assert.equal(team.disabled,false);
  check('case-F');
  assert.equal(team.disabled,true);
  assert.equal(dispatch.disabled,false);
  click('cases-team');
  assert.equal(modal.open,false);
  click('cases-dispatch');
  assert.match(modal.innerHTML,/case-B[^]*case-D[^]*case-E[^]*case-F/);
  modal.close();
  click('cases-clear');
  click('cases-filter',{dataset:{filter:'busy'}});
  assert.match(list.innerHTML,/建模中/);
  assert.doesNotMatch(list.innerHTML,/case-B/);
  click('cases-manual',item('case-A'));
  assert.match(modal.innerHTML,/textarea name="detail"[^>]*required/);
  const form=element('#form');
  form.dataset.op='manual';form.elements={detail:{required:true}};
  context.form=form;
  await vm.runInNewContext('caseDesk.submit(form,"核对作业")',context);
  assert.deepEqual(requests,[{action:'manual',id:'case-A',caseId:'case-A',revision:3,detail:'核对作业'}]);
  await click('cases-open',item('case-A'));
  assert.deepEqual(requests[1],{action:'select',id:'case-A',revision:51});
  console.log('ok')
});
"""
