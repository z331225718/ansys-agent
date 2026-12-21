# TDR 峰谷定位与试调反校

## 1　锁定本轮出发版和时间轴

1. 对照作业号、版号、设计、解和导出路径，按[取数规则](measurement.md)核实激励侧与 P/N 端口映射。沿激励方向查端口参考层、校准参考面和去嵌量。已去嵌的长度不再计入。记录参考面在曲线上的读数 zero_ps，不默认首点或 0。
2. 核实时间单位和单程或往返口径。脚本默认 axis 为 roundtrip（往返），只有已确认单程轴才填 oneway。目标峰谷的 target_ps 和 zero_ps 都填原轴绝对读数换算成的 ps，不先相减、不再倍乘。先固定目标容差 tolerance_ps，记录有效时间分辨率 resolution_ps 的依据，勿用采样间隔冒充。
3. 从对应版 AEDB 分别沿 P/N 实际中心线量参考面以内的完整入线、弯折、扇出和出线，按实际叠层厚度逐层量孔段。分段记录长度单位和有效 Dk 上下限及来源（如同结构传播延时提取）。端口直段不能代替全长，静态材料 Dk 不能冒充实测有效 Dk。两极路径不同就分别计算，保留差异。缺少路径、参考面或传播依据时先补证，不猜层。

## 2　选层和改模前运行定位

主路 path 按 A 到 B 连续排列，source 取激励端 A 或 B，反向时脚本自动倒序。每行依次填起点、终点、类型、长度、有效 Dk 下限和上限。全案共用 mm、um、mil 或 in 之一。残桩从实际分叉节点起单列在 stubs，父段在前，已核实无残桩写 []。不要把残桩串入主路。

从仓库根目录运行以下 PowerShell。**这是独立模拟数据，仅演示接口**，不用于工程登记。实际使用时替换 JSON 和两份 CSV 路径。

```powershell
$tool = '.agents/skills/hfss-via-optimization/tdr_locate.py'
$d = New-Item -ItemType Directory (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
@'
{"unit":"mm","source":"A","zero_ps":0,"target_ps":44,"tolerance_ps":2,"resolution_ps":1,
 "path":[["A","TOP","line",0.2,3,3.5],["TOP","L2","via",0.5,3.4,4],
         ["L2","L3","via",0.6,3.4,4],["L3","B","line",2.5,3,3.6]],
 "stubs":[["L3","tip","stub",0.3,3.4,4]]}
'@ | Set-Content "$d/case.json" -Encoding utf8
python -B -X utf8 $tool "$d/case.json"
```

每段延时为 轴系数 × 长度(mm) × √有效Dk / 0.299792458，往返系数 2，单程 1。从零点分别累计上下限。查 rows 的 start_ps、delay_ps、end_ps 和与目标容差窗相交的 candidates。样例仅匹配“出线 L3 → B”。仅定位时 delta 显示证据不足。区间重叠保留多个候选，空集复查全长、零点、Dk 和多次反射。时间只筛选区域，不能直接证明缺铜。

| 候选区域 | 回到对应版本 AEDB 核实后再决定 |
|---|---|
| 过孔本体 | 核对有效孔跨、功能 Pad、反焊盘与真实地铜。仅在配置和净距允许的层调整 Anti-pad 或 NFP。残桩疑点单列，背钻变更转初始建模。 |
| 换层与出线过渡参考区 | 沿走线 Pad 和扇出投影逐层查上下相邻 GND 实铜连续性、反焊盘是否连成缺口、回流地孔连接和端口参考层。仅对证实相关且获准的局部开窗试调，缺铜时勿继续盲挖。 |
| 入线或出线走线 | 沿全段检查参考平面断裂、线宽、间距及端口附近变化。改线、补参考铜、改端口或叠层超出常规孔优化范围，报告证据并转相应处理，禁止靠远层 NFP 补偿。 |

## 3　试调后立即反校

取本轮实际出发版（核对 baseVersion，勿误用最佳版或第 0 轮）与试调版原始 Diff1 阻抗 CSV。对照原解导出点数、首尾、逐点时间和版本，排除抽点图、插值、错版。确认激励、极性、参考面、去嵌、零点、时间轴、参考阻抗、扫频、DC、阶跃、窗函数与观察窗一致才加 --same-condition。该开关是人工确认，脚本不能识别两份同样抽点的曲线。

接上例运行以下模拟反校。

```powershell
$header = 'Time [ps],TDRZ(Diff1) [ohm]'
@($header; 0..60 | ForEach-Object { if ($_ -eq 44) { '44,106' } else { "$_,100" } }) | Set-Content "$d/base.csv" -Encoding utf8
@($header; 0..60 | ForEach-Object { if ($_ -eq 8) { '8,90' } elseif ($_ -eq 44) { '44,105' } else { "$_,100" } }) | Set-Content "$d/trial.csv" -Encoding utf8
python -B -X utf8 $tool "$d/case.json" --base "$d/base.csv" --trial "$d/trial.csv" --same-condition
```

退出码 2 先查 error，0 仍须读取 delta.verdict。逐点 ΔZ = 试调 − 出发版，记录最大绝对变化 max_abs_ohm、对应时刻 anchors_ps、有符号 delta_ohm、相对目标的 offset_ps 和 uncertainty_ps。上例最大变化 10 Ω 在 8 ps，偏移 −36 ps，判打偏。

- **打偏**立即记本次针对原目标的试验无效，按实际响应时刻重新定位，修正路径或结构假设，再核实原目标。不得继续按原假设外推或否定整类手段。真实回损、版号和已用轮次照实保留。
- **证据不足**查 reason，补齐同工况证据或检查窗边、并列、分辨率。未给分辨率时只能判断采样点。
- **命中**再查目标改善与否、相邻峰谷和分段回损，按既有规则选版。

## 用户案例复盘（与上面模拟数据分开）

44 ps 主峰 106.352 Ω。L3 加 NFP 后，8 ps 出现 84.88 Ω 低谷，主峰反升至 106.602 Ω，主段回损恶化 1.806 dB。对 44 ps 目标记打偏，停止盲加 L3，不能因此否定 NFP。

本案 TOP 到 L8/L9 往返约 15–17 ps，17 ps 肩部 93.394 Ω。L9 出线 2.24 mm 再增加约 24–28 ps，累计约 39–45 ps。44 ps 应先沿 L9 下方核查 L8 地铜是否不连续，并对照相邻参考铜、反焊盘与端口参考层查回流证据。该时间估算不能单独确认成因。
