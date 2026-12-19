"""反焊盘预览：逐层切换、原避空与拟加桥模式，不修改工程数据。"""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node.js required for web client tests")
class GeometryUiTests(unittest.TestCase):
    def test_antipad_preview_labels_and_layer_mode_toggle(self):
        source = (ROOT / "web/geometry.js").read_text(encoding="utf-8")
        self.assertIn("反焊盘预览", source)
        self.assertNotIn("开窗预览", source)
        script = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
class Node {
  constructor(tag){this.tag=tag;this.children=[];this.attrs={};this.listeners={};this._text='';this.className='';}
  append(...nodes){for(const n of nodes)this.children.push(typeof n==='string'?{tag:'#text',text:n,children:[],textContent:n}:n)}
  replaceChildren(...nodes){this.children=[];this.append(...nodes)}
  setAttribute(k,v){this.attrs[k]=String(v)}
  addEventListener(k,fn){(this.listeners[k]??=[]).push(fn)}
  get textContent(){return this._text || this.children.map(c=>c.textContent??'').join('')}
  set textContent(v){this._text=String(v);this.children=[]}
}
const document={createElement:t=>new Node(t),createElementNS:(ns,t)=>new Node(t)};
const context={window:{},document,Math,String,Array,Object};
vm.runInNewContext(fs.readFileSync('web/geometry.js','utf8'),context);
const host=new Node('section');
const layers=[
  {name:'L2',axes:[{label:'微孔',p:[0,14.37],n:[35.43,14.37],r:10.53,cap:29.92,
    hits:[{id:1,hit:[0,-15.55],obstacle:'地微孔焊盘'}],hit:[0,-15.55],obstacle:'地微孔焊盘'}],
   pads:[],paths:[],voids:[]},
  {name:'L4',axes:[{label:'深孔',p:[0,0],n:[12,0],r:8,cap:10,
    hits:[{id:2,hit:[0,1],obstacle:'地焊盘'}],hit:[0,1],obstacle:'地焊盘'}],
   pads:[],paths:[],voids:[]}
];
context.window.renderViaGeometry(host,layers);
const texts=node=>[node.textContent??'',...(node.children||[]).map(texts)].join('\n');
const panel=host.children[0];
assert.equal(panel.className,'vg-panel');
const header=panel.children[0];
assert.equal(header.children[0].textContent,'反焊盘预览');
const tabs=header.children[1];
assert.equal(tabs.attrs['aria-label'],'预览层');
assert.equal(tabs.children.length,2);
const canvas=panel.children[1];
const modes=canvas.children[1];
assert.equal(modes.attrs['aria-label'],'反焊盘形状');
assert.deepEqual(modes.children.map(c=>c.textContent),['原避空','拟加桥']);
assert.equal(canvas.children[2].textContent,'几何预估 · 未修改工程');
assert.ok(canvas.children[0].children.some(n=>n.tag==='svg'));
assert.match(texts(canvas),/深孔 · R 8 mil/);
assert.match(texts(canvas),/原 8 · 上限 10 mil/);
const readout=panel.children[2];
assert.ok(readout.children.some(c=>c.textContent==='深孔'));
modes.children[1].listeners.click[0]();
assert.equal(modes.children[1].attrs['aria-pressed'],'true');
assert.equal(readout.children.filter(c=>c.className==='vg-kind').length,1);
tabs.children[0].listeners.click[0]();
assert.equal(tabs.children[0].attrs['aria-pressed'],'true');
assert.ok(readout.children.some(c=>c.textContent==='微孔'));
assert.match(texts(canvas),/微孔 · R 10\.53 mil/);
console.log('ok');
"""
        result = subprocess.run(["node", "-"], cwd=ROOT, input=script,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
