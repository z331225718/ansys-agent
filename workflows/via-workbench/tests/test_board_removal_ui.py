"""在隔离的客户端内核对首页、确认范围及实际发送的删除请求。"""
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
class BoardRemovalUiTests(unittest.TestCase):
    def test_removal_dialog_and_actions(self):
        result = subprocess.run(["node", "-"], cwd=ROOT, input=CLIENT_BASE + REMOVAL_CHECK,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


REMOVAL_CHECK = r"""
const project='样板 "<A>"', other='样板 "<a>"';
const one={id:'brd1',name:'<b>R1</b>',filename:'R1.brd',status:'ready',project};
const two={...one,id:'brd2',name:'R2',status:'failed'};
const legacy={id:'old',name:'旧板',filename:'old.mcm',status:'failed'};
Object.assign(state,{boards:[one,two,legacy],phases:['初始建模'],tasks:[
  {...a,boardId:'brd1',name:'<script>'},{...b,project,boardId:'brd2'},
  {...task,project,id:'standalone',name:'独立案例'},
  {...task,project:other,id:'other',name:'另一项目'},
  {...task,id:'unnamed',name:'旧任务'}
]});
const modal=element('#modal'),form=element('#form'),warn={};
let focused=false;
element('#form [data-action=close]').focus=()=>{focused=true};
modal.querySelector=()=>warn;
modal.addEventListener=(event,fn)=>{if(event==='submit')modal.submit=fn};
context.document.querySelector=s=>['#mi-root','#diagram','#root .source-plot'].includes(s)?null:element(s);
context.FormData=class {constructor(form){return form.entries}};
const fetchBase=context.fetch;
context.fetch=async(...args)=>{
  const res=await fetchBase(...args);
  return args[0]==='api/action'?{ok:true,json:async()=>state}:res
};
delete context.boards;
vm.runInNewContext(fs.readFileSync('web/boards.js','utf8')+'\n'+fs.readFileSync('web/app.js','utf8'),context);
setImmediate(async()=>{
  const html=element('#root').innerHTML;
  assert.equal(html.match(/data-action="boards-delete-project"/g).length,2);
  assert.equal(html.match(/data-action="boards-delete-board"/g).length,3);
  assert.equal(html.match(/data-action="boards-task"/g).length,3);
  assert.match(html,/旧任务/);
  assert.match(html,/data-project="样板 &quot;&lt;A&gt;&quot;"/);
  assert.doesNotMatch(html,/<button\b(?:(?!<\/button>)[^])*<button\b|<b>R1|<A>/);
  function open(project,id){
    focused=false;
    const op=id?'boards-delete-board':'boards-delete-project';
    context.click(op,{dataset:{project,id}});
    assert.ok(focused&&modal.open);
    assert.ok(modal.innerHTML.includes('data-op="'+op+'"'));
    assert.match(modal.innerHTML,/保留磁盘上的全部文件/);
    assert.doesNotMatch(modal.innerHTML,/<script>|<b>R1|<A>|removeFiles|\bchecked\b/);
    form.dataset.op=op;
    return modal.innerHTML
  }
  function submit(acknowledge=false){
    form.entries=acknowledge?[['acknowledge','on']]:[];
    return modal.submit({target:form,preventDefault(){}})
  }
  const first=open(project,'brd1');
  assert.match(first,/1 个板次 · 1 个优化目标[^]*&lt;script&gt;[^]*name="acknowledge" required/);
  assert.doesNotMatch(first,/brd2|独立案例|另一项目/);
  context.click('close');
  assert.deepEqual(requests,[]);
  open(project,'brd1');
  await submit();
  assert.match(warn.textContent,/确认关联任务/);
  assert.deepEqual(requests,[]);
  await submit(true);
  assert.deepEqual(requests.pop(),{action:'deleteBoard',revision:50,project,boardId:'brd1',
    boardIds:['brd1'],taskIds:['case-A'],confirmDelete:true});

  const all=open(project);
  assert.match(all,/2 个板次 · 2 个优化目标 · 1 个独立任务[^]*brd1[^]*brd2[^]*独立案例/);
  assert.doesNotMatch(all,/另一项目|旧任务/);
  await submit(true);
  assert.deepEqual(requests.pop(),{action:'deleteProject',revision:50,project,boardIds:['brd1','brd2'],
    taskIds:['case-A','case-B','standalone'],confirmDelete:true});

  assert.match(open(other),/0 个板次 · 0 个优化目标 · 1 个独立任务/);
  await submit(true);
  assert.deepEqual(requests.pop(),{action:'deleteProject',revision:50,project:other,boardIds:[],
    taskIds:['other'],confirmDelete:true});

  state.board=legacy;
  await context.request();
  assert.match(element('#root').innerHTML,/data-action="boards-delete-board" data-project="" data-id="old"/);
  assert.doesNotMatch(open('','old'),/acknowledge|旧任务/);
  await submit();
  assert.deepEqual(requests.pop(),{action:'deleteBoard',revision:50,project:'',boardId:'old',
    boardIds:['old'],taskIds:[],confirmDelete:true});

  open('','old');
  state.revision++;
  await submit();
  assert.deepEqual(requests,[]);
  assert.match(warn.textContent,/记录已变化/);
  console.log('ok')
});
"""
