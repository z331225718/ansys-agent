"""反焊盘几何提取、缓存、历史轮次还原与全阶段展示测试。"""
from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import antipad_extract
import antipad_plots
from workflow import Workbench


def _circle_arcs_mm(cx_mil, cy_mil, r_mil, steps=16):
    m = antipad_extract.MM_PER_MIL
    pts = [
        [round((cx_mil + r_mil * math.cos(math.tau * i / steps)) * m, 6),
         round((cy_mil + r_mil * math.sin(math.tau * i / steps)) * m, 6)]
        for i in range(steps)
    ]
    return [[pts[i], pts[(i + 1) % steps], 0.0] for i in range(steps)]


def _rect_arcs_mm(x1, y1, x2, y2):
    m = antipad_extract.MM_PER_MIL
    pts = [[x1 * m, y1 * m], [x2 * m, y1 * m], [x2 * m, y2 * m], [x1 * m, y2 * m]]
    return [[pts[i], pts[(i + 1) % 4], 0.0] for i in range(4)]


class AntipadExtractTests(unittest.TestCase):
    def setUp(self):
        antipad_extract._CACHE.clear()

    def tearDown(self):
        antipad_extract._CACHE.clear()

    def test_final_layer_includes_no_void_and_distinguishes_nfp_pad_and_drill(self):
        m = antipad_extract.MM_PER_MIL
        raw = dict(layers=["TOP", "L2", "L3", "L4", "L5", "L6", "BOTTOM"],
                   signalCopper={"P": ["L5"], "N": ["L5"]}, geometry=[],
                   pads={"D": dict(drill_mm=6*m, pads={"TOP": [1, [14*m]], "L2": [1, [12*m]],
                             "L3": [0, []], "L5": [1, [14*m]], "L6": [1, [14*m]]},
                             antipads={"L2": [1, [28*m]]})},
                   via=[dict(id=i, net=net, xy=[40*m*i if i<3 else -30*m, 0],
                             start="TOP", stop="BOTTOM", pad="D", pin=i==3)
                        for i, net in enumerate(["P", "N", "GND", "GND"])])
        self.assertEqual(antipad_extract.build_layers(raw, "P", "N", route="L6"), [])
        layers = antipad_extract.build_layers(raw, "P", "N", route="L6", final=True)
        self.assertEqual([l["name"] for l in layers], raw["layers"])
        self.assertEqual([l["axes"][0]["nfpMil"] for l in layers], [None, 12, 0, None, None, None, None])
        self.assertTrue(layers[1]["pads"][-1]["pin"])
        self.assertEqual(layers[1]["axes"][0]["r"], 14)
        self.assertIsNone(layers[2]["axes"][0]["r"])
        from final_report import _layer_rows
        rows = _layer_rows(layers, {}, set(), set(), native=True)
        self.assertEqual(rows[1]["shape"], "双圆")
        self.assertEqual(rows[1]["grounds"], [(80, 0)])
        self.assertEqual(rows[2]["shape"], "—")

    def test_build_layers_deduplicates_stacked_microvias_and_computes_cap(self):
        m = antipad_extract.MM_PER_MIL
        # 叠孔微孔 L1-L2 + L2-L3 位于同一 (0, 14) / (35, 14)，深孔 L2-L6 位于 (0, 0) / (35, 0)
        raw = {
            "layers": ["L01_TOP", "L02_GND", "L03_SIG", "L04_GND", "L05_SIG", "L06_GND"],
            "pads": {
                "MICRO": {"drill_mm": 4 * m, "pads": {"L02_GND": [1, [10 * m]], "L04_GND": [1, [10 * m]]}, "antipads": {}},
                "DEEP": {"drill_mm": 8 * m, "pads": {"L02_GND": [1, [14 * m]], "L04_GND": [1, [14 * m]]}, "antipads": {}},
                "GND_VIA": {"drill_mm": 10 * m, "pads": {"L02_GND": [1, [16 * m]], "L04_GND": [1, [16 * m]]}, "antipads": {}},
            },
            "via": [
                {"id": 1, "xy": [0, 14 * m], "net": "DP0", "start": "L01_TOP", "stop": "L02_GND", "pad": "MICRO", "pin": False},
                {"id": 2, "xy": [35 * m, 14 * m], "net": "DN0", "start": "L01_TOP", "stop": "L02_GND", "pad": "MICRO", "pin": False},
                {"id": 3, "xy": [0, 14 * m], "net": "DP0", "start": "L02_GND", "stop": "L03_SIG", "pad": "MICRO", "pin": False},
                {"id": 4, "xy": [35 * m, 14 * m], "net": "DN0", "start": "L02_GND", "stop": "L03_SIG", "pad": "MICRO", "pin": False},
                {"id": 5, "xy": [0, 0], "net": "DP0", "start": "L02_GND", "stop": "L06_GND", "pad": "DEEP", "pin": False, "bd_bottom": "L03_SIG"},
                {"id": 6, "xy": [35 * m, 0], "net": "DN0", "start": "L02_GND", "stop": "L06_GND", "pad": "DEEP", "pin": False, "bd_bottom": "L03_SIG"},
                {"id": 9, "xy": [0, 38 * m], "net": "GND", "start": "L01_TOP", "stop": "L06_GND", "pad": "GND_VIA", "pin": False},
                {"id": 10, "xy": [0, -28 * m], "net": "GND", "start": "L01_TOP", "stop": "L06_GND", "pad": "GND_VIA", "pin": False},
            ],
            "geometry": [
                {
                    "id": 100, "net": "GND", "kind": "polygon", "layer": "L02_GND",
                    "b": [-60 * m, -60 * m, 95 * m, 95 * m], "arcs": [],
                    "voids": [
                        {"id": 101, "b": [-12 * m, 2 * m, 12 * m, 26 * m], "arcs": _circle_arcs_mm(0, 14, 11)},
                        {"id": 102, "b": [23 * m, 2 * m, 47 * m, 26 * m], "arcs": _circle_arcs_mm(35, 14, 11)},
                        {"id": 103, "b": [-13 * m, -13 * m, 13 * m, 13 * m], "arcs": _circle_arcs_mm(0, 0, 12)},
                        {"id": 104, "b": [22 * m, -13 * m, 48 * m, 13 * m], "arcs": _circle_arcs_mm(35, 0, 12)},
                    ],
                },
                {
                    "id": 200, "net": "GND", "kind": "polygon", "layer": "L04_GND",
                    "b": [-60 * m, -60 * m, 95 * m, 95 * m], "arcs": [],
                    "voids": [
                        {"id": 201, "b": [-13 * m, -13 * m, 13 * m, 13 * m], "arcs": _circle_arcs_mm(0, 0, 12.5)},
                        {"id": 202, "b": [22 * m, -13 * m, 48 * m, 13 * m], "arcs": _circle_arcs_mm(35, 0, 12.5)},
                    ],
                },
                {
                    "id": 300, "net": "GND", "kind": "polygon", "layer": "L06_GND",
                    "b": [-60 * m, -60 * m, 95 * m, 95 * m], "arcs": [],
                    "voids": [
                        {"id": 301, "b": [-13 * m, -13 * m, 13 * m, 13 * m], "arcs": _circle_arcs_mm(0, 0, 12.5)},
                        {"id": 302, "b": [22 * m, -13 * m, 48 * m, 13 * m], "arcs": _circle_arcs_mm(35, 0, 12.5)},
                    ],
                },
            ],
        }
        layers = antipad_extract.build_layers(raw, "DP0", "DN0", route="L03_SIG")
        # 背钻止于 L03_SIG，应包含 L02_GND 和 L04_GND（背钻下方紧邻参考层），跳过背钻以下无意义层 L06_GND
        self.assertEqual([l["name"] for l in layers], ["L02_GND", "L04_GND"])
        # L02_GND 的叠孔微孔必须合并去重（只保留 1 条微孔轴 + 1 条深孔轴）
        l2 = layers[0]
        self.assertEqual([a["label"] for a in l2["axes"]], ["微孔", "深孔"])
        micro = l2["axes"][0]
        # 距微孔 (0,14) 最近地孔 (0,38)，中心距 24 mil，地孔焊盘半径 8 mil -> 相切上限 16 mil
        self.assertAlmostEqual(micro["cap"], 16.0, places=3)
        self.assertAlmostEqual(micro["r"], 11.0 * math.cos(math.pi / 16), places=2)
        deep = l2["axes"][1]
        # 距深孔 (0,0) 最近地孔 (0,-28)，中心距 28 mil，地孔焊盘半径 8 mil -> 相切上限 20 mil
        self.assertAlmostEqual(deep["cap"], 20.0, places=3)

    def test_vertical_connector_pth_pins_and_implicit_antipad(self):
        m = antipad_extract.MM_PER_MIL
        # 纵向排列的 MEZZ 连接器通孔引脚（is_pin=True）+ 隐式反焊盘（无显式 void）
        raw = {
            "layers": ["L01_TOP", "L02_GND", "L04_GND", "L09_SIG"],
            "pads": {
                "PTH_SIG": {
                    "drill_mm": 12 * m,
                    "pads": {"L01_TOP": [1, [20 * m]], "L04_GND": [0, []]},
                    "antipads": {"L04_GND": [1, [28 * m]]},
                },
                "PTH_GND": {
                    "drill_mm": 12 * m,
                    "pads": {"L04_GND": [1, [20 * m]]},
                    "antipads": {},
                },
            },
            "via": [
                {"id": 1, "xy": [0, 0], "net": "MEZZ_P", "start": "L01_TOP", "stop": "L09_SIG", "pad": "PTH_SIG", "pin": True},
                {"id": 2, "xy": [0, 40 * m], "net": "MEZZ_N", "start": "L01_TOP", "stop": "L09_SIG", "pad": "PTH_SIG", "pin": True},
                {"id": 3, "xy": [-30 * m, 20 * m], "net": "GND", "start": "L01_TOP", "stop": "L09_SIG", "pad": "PTH_GND", "pin": True},
            ],
            "geometry": [
                {
                    "id": 50, "net": "GND", "kind": "polygon", "layer": "L04_GND",
                    "b": [-60 * m, -30 * m, 60 * m, 70 * m], "arcs": [], "voids": [],
                },
            ],
        }
        layers = antipad_extract.build_layers(raw, "MEZZ_P", "MEZZ_N", route="L09_SIG")
        self.assertEqual([l["name"] for l in layers], ["L04_GND"])
        axis = layers[0]["axes"][0]
        self.assertEqual(axis["label"], "引脚孔")
        self.assertEqual(axis["r"], 14.0)
        # 地孔 (-30, 20) 焊盘半径 10 -> 距纵向段 (0,0)-(0,40) 净相切 30 - 10 = 20 mil
        self.assertAlmostEqual(axis["cap"], 20.0, places=3)
        self.assertEqual(len(layers[0]["voids"]), 2)

        # 用 L4 调整匹配 L04_GND，验证历史轮次即时还原与纵向自适应 SVG
        task = {
            "id": "mezz",
            "layers": [],
            "rounds": [
                {"number": 0, "cycleId": 1, "version": "T00", "decision": "基线"},
                {
                    "number": 1, "cycleId": 1, "version": "T01", "baseVersion": "T00", "decision": "保留",
                    "submission": {
                        "adjustment": {
                            "kind": "antiPad", "layer": "L4",
                            "beforeMil": 14.0, "afterMil": 12.0, "limitMil": 20.0, "gapMil": 6.0, "bridge": True,
                        }
                    },
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            viewed = antipad_plots.view(Path(td), task, layers=layers)
            k0 = antipad_plots.row_key(task["rounds"][0])
            k1 = antipad_plots.row_key(task["rounds"][1])
            self.assertIn(k0, viewed)
            self.assertIn(k1, viewed)
            snap1 = viewed[k1]
            self.assertEqual(snap1["layers"][0]["layer"], "L04_GND")
            self.assertTrue(snap1["layers"][0]["changed"])
            self.assertEqual(snap1["layers"][0]["axes"][0]["afterMil"], 12.0)
            self.assertIn("引脚孔 · R 12 mil", snap1["layers"][0]["svg"])
            self.assertIn("拟加桥", snap1["layers"][0]["svg"])

    def test_workbench_antipad_preview_action_cache_and_historical_restore(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "wb"
            proj = Path(td) / "proj"
            proj.mkdir()
            aedt = proj / "Initial.aedt"
            aedb = proj / "Initial.aedb"
            aedb.mkdir()
            aedt.write_text("dummy", encoding="utf-8")
            (aedb / "edb.def").write_bytes(b"fake-edb-content")

            wb = Workbench(root)
            st = wb.act({
                "action": "new", "revision": wb.state()["revision"],
                "project": "GR86_mainboard", "projectPath": str(proj),
                "name": "MEZZ_L9", "refdes": "J1", "interface": "连接器",
                "p": "MEZZ_P", "n": "MEZZ_N", "pins": "A1 / A2", "route": "L09_SIG",
                "model": str(aedt), "design": "board", "version": "Build-1",
            })
            tid = st["task"]["id"]
            db = wb.read()
            task = db["tasks"][tid]
            task["phase"] = 4
            task["signed"] = "Build-1"
            task["frozen"] = "eadcd109"
            task["frozenValues"] = {"最大试调轮数": 15, "最小铜间距": 4}
            task["rounds"] = [
                {"number": 0, "cycleId": 1, "version": "T00", "decision": "基线", "main": -15, "high": -10, "change": "基线", "result": "", "reason": "", "evidence": "", "direction": ""},
                {
                    "number": 1, "cycleId": 1, "version": "T01", "baseVersion": "T00", "decision": "保留",
                    "main": -20, "high": -12, "change": "L4 缩窗", "result": "", "reason": "", "evidence": "", "direction": "",
                    "submission": {"adjustment": {"kind": "antiPad", "layer": "L4", "beforeMil": 14, "afterMil": 12, "limitMil": 20, "gapMil": 6, "bridge": True}},
                },
            ]
            task["best"] = task["rounds"][1]
            wb.write(db)

            # 未提取前：state() 报告 pending，且不启动子进程
            s0 = wb.state()
            self.assertEqual(s0["antipadPreview"]["state"], "pending")
            self.assertEqual(s0["antipadLayers"], [])
            self.assertEqual(s0["antipadPlots"], {})

            sample_layers = [{
                "name": "L04_GND",
                "axes": [{"label": "深孔", "p": [0, 0], "n": [0, 40], "r": 14, "cap": 20,
                          "hits": [{"id": 3, "hit": [-20, 20], "obstacle": "地引脚焊盘"}],
                          "hit": [-20, 20], "obstacle": "地引脚焊盘"}],
                "pads": [], "paths": [], "voids": [],
            }]

            def fake_sub(r, aedb_p, edb_sha, key, p_n, n_n, route, project_path):
                antipad_extract._write_disk(r, key, sample_layers, edb_sha)
                return sample_layers

            with patch.object(antipad_extract, "_run_subprocess", side_effect=fake_sub) as mock_sub:
                res1 = wb.act({"action": "antipadPreview", "id": tid})
                self.assertIn(res1["state"], ("loading", "ready"))
                # 等待后台 future 完成
                for fut, _ in list(antipad_extract._CACHE.values()):
                    fut.result(timeout=5)
                res2 = wb.act({"action": "antipadPreview", "id": tid})
                self.assertEqual(res2["state"], "ready")
                self.assertEqual(len(res2["layers"]), 1)
                # 历史轮次 T00 / T01 立刻出现在 antipadPlots 中
                self.assertIn(antipad_plots.row_key(task["rounds"][1]), res2["antipadPlots"])
                self.assertEqual(mock_sub.call_count, 1)

            # 清空内存缓存后，直接走磁盘缓存，不需再次调用子进程
            antipad_extract._CACHE.clear()
            s1 = wb.state()
            self.assertEqual(s1["antipadPreview"]["state"], "ready")
            self.assertEqual(len(s1["antipadLayers"]), 1)
            self.assertIn(antipad_plots.row_key(task["rounds"][1]), s1["antipadPlots"])
            # 确认 workbench.json 未被 state() 改动，任务原始 layers 仍保持空数组
            self.assertEqual(wb.read()["tasks"][tid]["layers"], [])

    @unittest.skipUnless(shutil.which("node"), "Node.js required for web client tests")
    def test_app_renders_diagram_in_trial_and_polls_antipad_preview(self):
        script = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const elements=new Map();
function element(selector){
  if(selector==='#case-center'&&!element('#root').innerHTML.includes('id="case-center"'))return null;
  if(selector==='#diagram'&&!element('#root').innerHTML.includes('id="diagram"'))return null;
  if(!elements.has(selector))elements.set(selector,{
    value:'',innerHTML:'',dataset:{},classList:{toggle(){},add(){},remove(){}},
    showModal(){this.open=true},close(){this.open=false},
    querySelector:()=>null,querySelectorAll:()=>[],closest:()=>null,
    addEventListener(){},replaceChildren(){},setAttribute(){},getAttribute(){return null}
  });
  return elements.get(selector);
}
const rendered=[],statuses=[],actions=[];
const state={
  revision:10,cases:[],tasks:[{id:'case-1',name:'MEZZ_L9',phase:4,mode:'active',version:'Build-1',nameVersion:1}],
  boards:[],optimizations:[],resultStorage:{},roundPlots:{},antipadPlots:{},antipadLayers:[],
  antipadPreview:{state:'pending',available:true,message:'等待从签收模型提取反焊盘逐层几何…'},
  phases:['建模','审模','配置','基线','优化','归档'],modeling:[],trialSteps:[],
  dag:{current:'trial',headline:'逐轮优化',detail:'',status:'ready',nodes:[{id:'trial',steps:[]}]},
  config:{ready:true,errors:{},values:{'最大试调轮数':15,'最小铜间距':4,'调整 Anti-pad':'是','开窗形状':'跑道形','Anti-pad 最大半径':'自动','调整 NFP':'否'},hash:'h1',snapshot:'s1'},
  task:{
    id:'case-1',name:'MEZZ_L9',systemName:'MEZZ_L9',nameVersion:1,phase:4,mode:'active',
    version:'Build-1',signed:'Build-1',frozen:'eadcd109',frozenValues:{'最大试调轮数':15,'最小铜间距':4,'调整 Anti-pad':'是','开窗形状':'跑道形'},
    model:'D:\\proj\\Initial.aedt',design:'board',refdes:'J1',interface:'连接器',
    p:'MEZZ_P',n:'MEZZ_N',pins:'A1/A2',route:'L09_SIG',used:9,cycleId:1,roundStart:0,
    steps:[],trial:[],checks:[],layers:[],history:[],rounds:[{number:0,cycleId:1,version:'T00',decision:'基线',main:-15,high:-10,change:'',result:'',reason:'',evidence:'',direction:''}],
    best:{number:0,cycleId:1,version:'T00',decision:'基线',main:-15,high:-10}
  }
};
const sampleLayer={name:'L04_GND',axes:[{label:'引脚孔',p:[0,0],n:[0,40],r:14,cap:20,hits:[],hit:null,obstacle:'地引脚焊盘'}],pads:[],paths:[],voids:[]};
const context={
  console,URL,URLSearchParams,Blob,AbortController,setTimeout,clearTimeout,setInterval:()=>0,clearInterval(){},
  location:{origin:'http://127.0.0.1',port:'8765',search:''},
  history:{state:null,replaceState(s){this.state=s}},
  navigator:{},
  document:{hidden:false,body:element('body'),querySelector:element,querySelectorAll:()=>[],addEventListener(){},createElement:()=>element('tmp')},
  window:{
    addEventListener(){},scrollTo(){},viaDag:()=>'',
    renderViaGeometry(host,layers){rendered.push(layers)},
    renderViaGeometryStatus(host,st){statuses.push(st.state)}
  },
  boards:{bind(){},taskLabel:t=>t.name,origin:()=>'',details:()=>'',headline:()=>''},
  modelInputs:{bind(){},render:()=>'',dirty:()=>false},
  viaDag:()=>'',
  fetch:async(path,opts)=>{
    if(path==='api/version')return {ok:true,json:async()=>({running:{version:'2.1.14',backend:'a'},disk:{version:'2.1.14',backend:'a'},ui:'u'})};
    if(path==='api/action'){
      const body=JSON.parse(opts.body);
      actions.push(body.action);
      if(body.action==='antipadPreview'){
        return {ok:true,json:async()=>({
          revision:10,id:'case-1',state:'ready',available:true,count:1,message:'',
          layers:[sampleLayer],
          antipadPlots:{'auto:1:0:T00':{version:'T00',number:0,layers:[{layer:'L04_GND',changed:false,axes:[],svg:'<svg/>'}]}}
        })};
      }
    }
    return {ok:true,json:async()=>state};
  }
};
context.window.window=context.window;
vm.runInNewContext(fs.readFileSync('web/report.js','utf8')+'\n'+fs.readFileSync('web/app.js','utf8'),context);
setTimeout(()=>{
  assert.match(element('#root').innerHTML,/id="diagram"/);
  assert.ok(statuses.includes('pending'));
  assert.ok(actions.includes('antipadPreview'));
  assert.equal(rendered.length,1);
  assert.equal(rendered[0][0].name,'L04_GND');
  // 历史轮次无需 antipadKey 也可在报告里展示反焊盘逐层尺寸图
  const html=context.viaReport(vm.runInNewContext('db',context));
  assert.match(html,/反焊盘逐层尺寸图 基线 · T00/);
  assert.match(html,/最终报告 · 最佳组/);
  console.log('ok');
},80);
"""
        result = subprocess.run(["node", "-"], cwd=ROOT, input=script,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
