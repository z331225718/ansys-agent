# 出线高阻时局部补参考地

## 判断原因

1. 从本轮出发版核对 Diff1 入射端、去嵌、走线方向及时间分辨率。把走线起始段单独标窗，核对高于目标阻抗的局部峰值。已有 `tdrPlan` 时，将该峰的 `key` 作为 `tdrFocus` 同时传给预演、候选写入和试调登记。带内峰必须有该编号和完整原件。旧版只有抽稀图时沿用超上界校验。有挖空前的可比版时，叠加同窗曲线，检查峰值或高阻平台是否随开窗抬高。
2. 从当前设计读取全部**导体层**原名和顺序。在出线层紧邻的上、下各一层，把两极实际走线轮廓投到扣除 void 和隐式避空后的地铜上。标出缺口、原地网、可搭接铜面和最近连续参考面。紧邻地铜退让、回流被迫绕远，且位置与走线窗高阻吻合，才考虑 `groundPatch`。
3. 分不清走线与孔身、线宽或叠层有误、端口映射未确认、走线下的地铜仍连续时先复核。孔身感性高阻另评 NFP。局部低阻仍按开窗规则处理。单凭一次挖空、全图最高点或回损不达标，不能判定需要补地。

## 怎么补

- 沿缺少参考的短直段画一小块矩形正铜，地网取原参考面实际网名。中轴与局部走线平行，斜线随走向旋转。按 P/N 投影和同层障碍分别量可用长宽，从靠近现有地铜的一端向缺口内少量延伸，保证有面积搭接且满足最小铜桥。优先均衡覆盖 P/N，单极受影响时说明不对称原因。两侧均缺参考且可安全搭接时各补一块，作为同一假设试一轮。单侧受影响或另一侧受限时只补可行层，写明原因。
- 保留信号孔和 Pad 必需的避空，避开背钻、其他网络、工艺禁布和板边。不要整体填回跑道、改线宽、加地孔、改共享 Padstack 或在同一轮再调 NFP。不要把别的出线层补铜位置直接搬过来。无法接回既有地网就跳过，禁止只赋网名而留下浮铜。
- 在独立副本做布尔预演。新增实铜等于拟补区域扣除该层**全部**同地网实铜。检查新增区确实覆盖失参走线，实铜净增加且原铜不减少。重开后检查两极未短接、同层异网最窄净距、地网回流、原孔与端口、DRC 和 Validate。通过后按已有授权求解。对比同窗峰值、高阻持续时间和邻近低谷，仍用分段回损选版，关注过补造成的新低阻及插损凹陷。

## 预演和回读

下面是**合成**的两层预演参数，坐标为全局 mm，起点和终点分别为两端边的中点。长宽上限由本层局部可补范围按当前方向、搭接及净距实测得出。登记时只列实际改动层。

```json
{
  "baseVersion": "R1", "version": "R2",
  "kind": "groundPatch", "cause": "routeReferenceLoss",
  "routeLayer": "L7", "signalLayers": ["TOP", "L06_GND", "L7", "L8", "BOTTOM"],
  "groundNet": "GND", "routeWindowPs": [40, 60], "routePeakOhm": 98,
  "referenceEvidence": "Diff1 从器件端入射。两侧开窗切入 P/N 起始直段投影，同窗峰值随开窗抬高。附铜差图和 TDR 位置。",
  "perLayer": [
    {"layer": "L06_GND", "startMm": [0.508, 0], "endMm": [1.143, 0], "widthMil": 20, "maxLengthMil": 26, "maxWidthMil": 24},
    {"layer": "L8", "startMm": [0.508, 0], "endMm": [1.143, 0], "widthMil": 22, "maxLengthMil": 26, "maxWidthMil": 24}
  ]
}
```

单案自动流程在 `workflows/via-workbench` 中可调用 [ground_patch_edb.py](../../../../workflows/via-workbench/ground_patch_edb.py)。`status` 为最新任务摘要，`proposal` 为上述结构的实际提案。核对 `autoNext.action=autoTrial`、任务版本和授权。只读检查时执行前两行。原生写入仅在获准并复核当前状态后执行第三行，函数自行新建候选目录。

```python
from ground_patch_edb import candidate
preview = candidate(status, proposal)
result = candidate(status, proposal, apply=True)
```

手工工作台在逐轮优化阶段另传 `base_entry` 为已核对的出发版绝对路径。先用 `candidate(status, proposal, base_entry=path)` 预演，获准后加 `apply=True`。没有自动曲线归档的旧工作台需要助手在原生结果上自行核对走线时间窗和峰值。

助手检查 `autoNext.groundPatch.peaksPsOhm` 中的峰值线索，结合原始曲线确认归因。该工具使用 PyEDB .NET 的 `create_polygon`、实铜布尔运算和连通 ID，限已辨认的 GND / VSS 类地网、正片和可核实的图元。焊盘栈包围盒只作保守预检。遇到异形或不确定边界时回到原生几何核实。手动流程按相同约束在独立副本预演并用 `db.modeler.create_polygon(points=ground_patch.rectangle(part), layer_name=part["layer"], net_name=plan["groundNet"])` 写入，保存关闭后只读重开核对。失败的候选不得派发。

回读结果保留 `validated=false`，待完成实际验收后再登记。每层补充 `gapMil`（实测同层异网铜边最小净距）、`addedAreaMil2`（净增面积）、`groundConnected=true`、`netChanged=true`、`validated=true` 和 `readback`（图元 ID、接地对象、极性覆盖、限距对象和依据）。顶层另附 `netChanged=true`、`validated=true` 和总 `readback`。自动试调同时带上本轮任务、授权、版号、工程路径及方向、预览、修改说明。手工 `step` 在修改与回读阶段附 `detail`。本操作不用半径、直径或加桥字段。
