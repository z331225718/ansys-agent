# HFSS 3D Layout 112G SerDes 预设与回读

**112G SerDes · PCB / 封装局部过孔 · 第 7 步**

这份指南用于检查一条差分通道的求解设置。前六步已经确定了几何、材料、回流和两端端口。现在要确认的是 **选对了设计、网格保留了要研究的结构、扫频能交付需要的数据**。本步结束时把模型交给工程师，停在 Analyze 之前。

## 第一次使用，先看这一页

**新任务无需填写第 7 步。** 工作台内置来自 AEDT 2026.1 录制文件 `setup_3dlayout_112G_serdes.py` 的[设置参数](../../../workflows/via-workbench/serdes_112g.json)。完成端口与差分配对后，工作台对已核实的目标设计依次设置设计选项、边界、`Setup1` 和 `Sweep1`，然后保存、重开并 Validate。无需提供路径或执行录制脚本。

建模 XML 可省略 `setup`，也可显式写 `<setup mode="serdes112g"/>`。更新旧任务时，省略该组保留原有设置。使用其他频段时选择 `custom`。预设仅用于无 Setup 的设计，如需沿用已有设置则选择 `existing` 后核实指定的 Setup 和 Sweep。

| 按顺序检查 | 112G 示例中应看到什么 | 不符合时怎么做 |
|---|---|---|
| ① 工程树 | 正确的工作副本和活动设计。目标 Setup 已启用，Sweep 挂在它下面且已启用 | 应用预设前若已有任何 Setup，停止写入并核对。若上次只写入一部分，先查清已改范围，别重复运行 |
| ② 边界与材料 | Radiation，介质水平外扩 0.1 mm，空气盒水平、上方、下方各 3 mm。因果材料开关开启 | 显示空气盒并核对实际覆盖范围。材料开关若改变，返回第 2 步核对 Dk/Df 输入方式 |
| ③ 网格与几何 | 设计级 Phi Plus。过孔默认按 3D、12 边处理。信号避空、铜桥和回流连接仍符合建模意图 | 先查目标过孔的单独设置和几何简化，再判断是否要改全局设置 |
| ④ 自适应 | Broadband 5–67 GHz，最多 20 次，Maximum Delta S 为 0.02 | 查当前选中的自适应模式。单频或多频页保留的值不能代替当前设置 |
| ⑤ 扫频 | Interpolating，0–67 GHz，步长 0.05 GHz。Preview 显示 1341 个输出点 | 若从 5 GHz 开始，先检查是否沿用了自适应下限。若需场图，先确定保存频点和方式 |
| ⑥ 交审 | 两端 P/N 和参考面已核对。Validate 的错误已修正，警告有原文和处置意见 | 带着未决问题交给工程师，等待明确签收。这里不点 Analyze |

**录入位置**　在[工作记录](记录模板.md)第 7 步附设置截图或回读记录，只展开差异与未核实项。不必再抄一份参数清单。项目考核频段、阻抗和交付物按任务填写。PCIe Gen5 / Gen6 需要独立的设置依据。

## 1　区分内置预设和历史配置

内置预设使用设计级 `PhiPlus` 和 Setup 级 `Auto`，`SmallVoidArea=0um2`。下面两份历史记录仅供旧项目复核。同一版本的不同录制也可能有不同参数和写入顺序。

| 核对项 | 历史 A · AEDT 2024.2 | 历史 B · AEDT 2026.1 |
|---|---|---|
| 写入顺序 | 边界 → Setup → Sweep → 设计选项 | 设计选项 → Setup → Sweep → 连续两次写入相同的边界参数 |
| 初始网格记录 | 设计级 `PhiPlus`，Setup 级 `Phi` | 设计级 `PhiPlus`，Setup 级 `Auto` |
| 小避空 | 删除开关未勾选，`SmallVoidArea` 记录为 `-6E-11` | 记录为 `0um2`。检查界面开关与实际几何，单看写法不足以判断差异 |

这两份记录可以互相对照。**复现时以本次所用文件和目标设计为准。** 如果任务要求严格复现 2024.2 版，先取得对应脚本或经确认的原工程设置。两版都记录了设计级备用网格方法和相交检查开启。若实际触发了备用方法，在求解记录中注明。

1. **导入前**　核对工程路径、活动设计和 AEDT 版本。留存工作副本及原有 Setup、Sweep、边界和材料开关。设计级设置也可能影响同一设计下已有的其他 Setup。
2. **选择路径**　优先用内置预设。沿用已有设置时逐项复核。需要手动配置时按界面核对，来源写“手工配置”。
3. **导入后**　重新展开 Analysis，打开实际的 Setup 和 Sweep，回看设计设置及边界。若报错，按实际写入顺序检查哪些设置已改变。恢复工作副本或修复缺项后重新核对。

## 2　边界和材料会改变什么

在活动设计打开 [HFSS Extents](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/HFSS3DModelExtents.htm)。对照剖面查看介质范围，再用 Layout → Draw HFSS Air Box 查看空气盒。一张图里标出板边、走线端口、焊球和空气盒边界。

| 界面位置 | 内置预设 | 工程判断 |
|---|---|---|
| Open Region | Radiation | `OperFreq=5GHz` 和 `RadLvl=0` 出现在录制文本中。官方帮助把这两个控件列在 PML 下，当前应检查选中的边界类型 |
| Dielectric | Bounding Box，`DielExt=0.1mm`，`Dim=True`，Honor primitives 开启 | 复查生成范围。旧记录的 `0.005` 配合 `Dim=False` 表示无量纲比例，不能自行补成 0.005 mm |
| Airbox | Bounding Box，水平、+Z、−Z 各 3 mm，Sync 开启，Truncate at ground 关闭 | 根据裁剪尺寸和端口位置复核各方向的余量。不要把介质外扩与空气盒外扩混用 |
| 3D 子设计 | `Include3D=False` | 如涉及 PCB 与封装联合模型，确认放置的子设计是否计入边界以及实际覆盖范围 |

3 mm 是预设的空气盒外扩值。若关注的结构靠近边界，在审模时标出最近位置。仅凭最高频率的自由空间波长无法证明全频段结果对边界不敏感。

**回查材料。** 在 Design Settings → [Lossy Dielectrics](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/LossyDielectricsTab.htm) 查看实际开关。把它和第 2 步的材料模型、Dk/Df 数据频率放在一起检查。记录中的 `CausalMaterials=True` 不能代替材料数据来源。

## 3　过孔、反焊盘和铜桥是否按预期保留

**先查目标对象。** 打开 Setup → [Advanced](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/HFSSSetupAdvancedTab.htm)，再检查 P、N 两颗信号孔和邻近回流孔的单独属性。单孔属性可覆盖 Setup 的过孔默认值。若出现仅适用于无负载过孔（no-load vias）的提示，或负载情况不明，记录实际建模方式，交工程师判断。

| 检查对象 | 示例设置 | 现场怎样核对 |
|---|---|---|
| 过孔本体 | Mesh as a 3D via，12 边，默认铜，`ViaMeshPlating=False` | 分别看孔径、背钻、镀层定义和网格开关。关闭单独镀层网格不能推导出物理镀层厚度为零 |
| 小避空和窄铜桥 | 示例中的小避空删除关闭，浮铜自动删除关闭。多边形简化开启，比值 `1e-6`，几何吸附开启 | 放大最窄铜桥、最小间隙和回流连接。小避空删除关闭时，仍需检查简化与吸附的影响 |
| 圆弧近似 | Arc step size 10°，起始角 0°，Maximum number of arc points 12 | 角度步长、每段圆弧点数上限、过孔边数分别设置。单按 10° 等分整圆是 36 段，实际离散还受其他设置限制 |
| 跨层级对齐 | `LayerSnapTol=1e-5`，导体零厚度与介质合并阈值均为 0 mm | 对齐容差按总叠层高度的比例解释。总高若为 2 mm，对应 0.02 µm。这个值用于层高对齐，不能当作平面铜间距 |

[Advanced Meshing 帮助](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/HFSSSetupAdvancedMeshingTab.htm)区分了圆弧近似和层级对齐。交审时分清两类证据。求解前能核对设计几何和网格设置。实际网格尚未生成时，写“网格效果待核实”，不要写成已验证。

**一个判断示例**　若目标是比较两孔之间的铜桥，回读发现其中一颗孔设置了单独的网格属性，就在对照图里标出该孔及其取值。先确认两版比较是否保持相同的网格条件，再决定是否保留该覆盖。

## 4　分清自适应、扫频和考核频段

**为什么 Setup 从 5 GHz 开始，Sweep 却从 0 GHz 开始？** 前者指定在哪个频带改进网格，后者指定希望导出哪些频率的数据。项目考核哪些频率由通道要求决定。

| 要回答的问题 | 本例的值 | 应在哪里看 |
|---|---|---|
| 用哪个频率合成匹配线宽 | 10 GHz | 建模第 6 步的 Layer Stackup Wizard |
| 在哪个频带进行网格自适应 | 5–67 GHz | Setup1 → General → Broadband |
| 需要哪些输出采样点 | 0–67 GHz，每 50 MHz 一点 | Sweep1 → Linear Step → Preview |
| 用哪些频率判定回波与插损合格 | 由项目给出 | 工作记录中的考核频段和限值 |

### 自适应怎样判定完成

- 在 [General](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/HFSSSetupGeneralTab.htm) 查当前模式和范围。示例选了 Broadband。5 和 67 GHz 表示上下限，求解器会在区间内选取自适应频点。Design Settings → [HFSS Adaptive Mesh](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/HFSSAdaptiveMeshTab.htm) 选 Auto 时，不把灰显的 5 当作指定频点数。
- 本例最多 20 次，Maximum Delta S 为 0.02，每次加密比例 30%。[Options](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/HFSSSetupOptionsTab.htm) 中最少迭代次数和最少收敛次数均为 1。后者表示至少满足一次收敛判据，不能据此要求收敛后再跑一次。
- 签收并获准求解后，查看最后几次迭代的 ΔS、停止原因和最终收敛状态。[宽带自适应](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/HFSS/AdaptiveMeshingMethodsInHFSS.htm)按多个频率的 ΔS 加权判断。若只知道已到第 20 次，收敛状态仍待核实。不能把 0.02 解释成回波损耗合格线。

### 扫频怎样判定配置正确

打开目标 Setup 下的 [Sweep1](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/AddingaFrequencySweepHFSS3DLayout.htm)，确认已启用且类型为 Interpolating。点 Preview 检查首点、末点和点数。含两端时，输出点数为 `(67 − 0) ÷ 0.05 + 1 = 1341`。这项检查能发现起点或单位填错，不能证明插值已收敛。

| 控件或字段 | 示例值 | 它约束什么 |
|---|---|---|
| [Max Solutions](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/HFSS/SettingtheMaximumNumberofSolutions.htm) | 2500 | 插值过程中允许求解的数量上限。不能从输出点数推算实际用量 |
| Error Tolerance / `SAbsError` | 界面 0.1%，脚本 0.001 | S 参数插值误差设置 |
| `ZoPercentError` | 1，表示 1% | 端口阻抗的百分比误差设置 |
| `EnforcePassivity` / `PassivityTolerance` | 开启 / 0.0001 | 无源性处理及容差。仍需按项目要求检查交付文件 |

**常见偏差**　若 Preview 显示 1241 点，先看起点。5–67 GHz 按同样步长恰好是 1241 点。若项目要求从 0 GHz 开始，只需先查 Sweep 的频率定义，保留已确认的自适应频段。

## 5　交付前先问清要哪些数据

### 需要 S4P 和 TDR

在 Sweep 中查 `Use Q3D to solve DC point`，再到 Design Settings → [DC Extrapolation](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/DCExtrapolationTab.htm) 查外推模式。预设关闭 Q3D 求 DC 和高级 DC 外推。按此配置记录为标准外推，实际情况以当前工程为准。

**不要把 10 MHz 写成已确认的最低实算频率。** 录制文本中保存了 `MinSolvedFreq=0.01GHz`，标准外推由软件自动计算相关值。只有高级模式允许指定最低求解频率。如果没有实际求解记录，最低实算频率填“未核实”。同理，S-Matrix Only Solve 选 Auto 时，保留的手动阈值 1 MHz 不能作为实际切换点。

若 TDR 对低频处理敏感，在第 0 轮和后续各轮都记录 DC 来源、频率网格、参考阻抗、窗函数、带宽、上升时间和时间零点。条件变更后先判断是否还可直接比较。

### 还要看指定频点的电流或电场

示例以网络参数为目标，`SaveFields=False`。例如要求查看 28 GHz 的回流分布，即使 Preview 含 28 GHz，也不能保证存在该点的场解。**在交审前**列明所需物理量、频点和激励，按当前版本核对[离散扫频与场保存](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/SelectingTheSweepType.htm)，确认所需频点会保留完整场数据。将额外的求解开销计入预算。

### 求解后要交付原始网络数据

预设使用 `ExportAfterSolve=False`。求解后从指定设计、Setup、Sweep 和工况取得原始 Touchstone。按 [Export S-Parameters](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/ExportSParametersTab.htm) 核实原始导出与拟合导出的区别。对本流程的四个单端口，保留原始 S4P，核实端口顺序、参考阻抗、复数数据和实际频率网格。混模、重归一化或拟合产生的文件另存。

## 6　什么时候可以交审

回到[初始建模指南](初始建模.md)完成差分配对和 Validate。错误修正后重新校验。警告按“对象、影响、处置”记录，不能只写总数。提交本次版本和[工作记录](记录模板.md)，停下等待工程师判断。

> **交审示例 · 假设情形**<br>
> **当前**　建模 7/7，等待工程师判断，尚未求解。<br>
> **发现**　项目要求交付 S4P 和 28 GHz 回流图。现有插值扫频包含 28 GHz，未配置该频点的场保存。<br>
> **建议**　保留当前宽带扫频，补充 28 GHz 场解和保存设置，再复核预算并交审。<br>

工程师确认版本后，按[主工作流](WORKFLOW.md)进入第 0 轮。实际求解仍按授权范围进行。**设置符合预期、求解达到收敛、通道满足指标**是三个不同结论，分别需要设置回读、求解记录和指标对比支撑。

---

## 附录　常用字段速查

帮助链接对应 Ansys 2024 R2。实际操作请核对安装版本和当前设计。

| 界面或动作 | 重点字段 |
|---|---|
| 当前工程和设计 | `GetActiveProject`、`GetActiveDesign` |
| HFSS Model Extents | `DielExt`、`AirHorExt`、`AirPosZExt`、`AirNegZExt` |
| [Design Settings](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS3DLayout/Content/3DLayout/HFSSMeshingMethodTab.htm) | `MeshingMethod`、`CausalMaterials`、`ExportAfterSolve` |
| Setup | `ViaNumSides`、`CurveApproximation`、`AdaptType`、`BroadbandFrequencyDataList` |
| Sweep | `Data`、`SAbsError`、`UseQ3DForDC`、`AdvDCExtrapolation` |

实际核数和分布式任务数以本次 HPC 配置及求解日志为准。
