# 原生接口和验收点

以下是本地 AEDT 2026.1、PyAEDT 与 PyEDB .NET 工作流中可定位的接口。不同版本先核对实际方法签名、属性和单位。优先复用已连接的官方 PyAEDT-MCP 会话。所在环境没有对应接口时明确说缺哪项，仍可离线读配置、测算和判已有结果。

## 读取、修改和回读

| 目的 | 使用入口 | 要保存的证据 |
|---|---|---|
| 锁定工作对象 | 官方 PyAEDT-MCP 的 `check_aedt_status`、`connect_to_aedt`、`list_projects`、`list_designs`、`open_project`。必要时用 `run_python_code` 或 `run_python_script` 访问原生对象 | 路径、版本、设计、工作副本与基线分离，核对当前活动设计。不得同时让 AEDT 和独立 EDB 写同一份数据库 |
| 配对及网络 | `design.GetModule("Excitations")` 的 `GetAllPortsList()` 与 `SaveDiffPairsToFile(path)`。`design.SetActiveEditor("Layout").GetPropertyValue("BaseElementTab", object_name, property_name)` | 名称、正负端、网络、观察方向、差分阻抗及原始端口映射。排序后的列表不表示 S4P 顺序 |
| 读层和中心 | 用 `Edb(edbpath=…, version=…, isreadonly=True, grpc=False)` 读独立 AEDB 副本。查 `db.stackup.signal_layers`、`db.active_layout.PadstackInstances`、`GetPositionAndRotationValue()` | 采用原生局部坐标时检查器件 `GetTransform().TransformPoint`，已是全局坐标不重复转换。记录单位、层跨度、焊盘偏移和旋转 |
| 读实际铜 | `db.padstacks.definitions[name].pad_by_layer`、`antipad_by_layer`、`db.layout.filter_primitives`、`p.voids`、`p.polygon_data.core.GetArcData()` | 定义、实际铜与隐式避空同时检查。有效孔壁、抑制状态和背钻按层核对。不要由显示选项推断有效铜 |
| 核实 GND Via | 按目标地孔实例逐层核对网络、实际铜外轮廓、相邻铺铜及连通关系。若允许移孔，使用已核实的原生实例定位接口，只在独立副本修改 | 记录原孔号、层跨度、原坐标、候选坐标和单位。验证地孔完整、信号孔未动，所有跨越层的地连接、异网净距、回流、DRC 与 Validate 均满足要求 |
| 建跑道 | 用 `db.modeler.create_circle`、`create_rectangle` 或 `create_polygon` 构造候选轮廓。用原生 `PolygonData.Unite`、`Subtract`、`Intersect` 在几何副本上算并集及差集，再用当前后端支持的 `add_void` 或布尔接口写入指定父铜面 | 检查全部返回的多边形、孔洞、边缘、铜岛和网络。轴对齐桥宽 2r，斜桥同样是 2r。不得留下游离的正铜图元。原图元经布尔操作后可能被替换，保存重开要重新定位 |
| 补参考地 Shape | [预演和写入](ground-patch.md)使用 PyEDB 在独立候选中创建原地网正铜 | 扣除既有铜与 void，回读走线覆盖、搭接、实铜增量、净距及原生连通，再做 DRC 和 Validate |
| 加 NFP | `db.modeler.create_circle(layer, x, y, diameter/2, net_name=net)`，分别用 P 和 N 的真实网络。数字统一换成后端接受的长度单位 | 初值和下限取功能 Pad 外径，后续直径由 Agent 在净距和 `nfp.maxDiameterMil` 限制内选择。接口取实际目标直径的一半。避免改共享定义。核实实际增加的面积和各自孔壁连通性 |
| 验证与求解 | 完成写入后保存并关闭独立数据库，重开工作工程。用 `validate_design` 或原生 Layout `ValidateCircuit` 查消息。仅获准后对指定 Setup 求解，确认目标 Sweep 完成 | 前后铜差、端口与受保护参数、保存路径、验证消息、收敛和解的来源。若接口只提供全工程 Analyze，改用可指定设计与 Setup 的原生调用 |

对每个目标铜面，实铜按父铜扣除全部 void 的并集计算，再核隐式避空和重叠铜。比较修改前减修改后、修改后减修改前，并与预期去铜或加铜区域相互做差。只有层名、参数名或图元个数不同不能证明几何生效。必要时用 `PointInPolygon` 核实桥中点、功能焊盘和切面附近铜。几何容差按当前数据库精度记录。

联合开窗时对两层分别完成上述回读。入口各层核实限制点，尤其检查挖到 GND Via 外缘时的实际接地铜和余铜。走线 Pad 上下两侧分别核对端圆与 Pad 投影的关系、起始直段的参考铜。层间投影量、同网留铜和同层异网最小净距分开记录。

## 原生报告

1. 用 `app.post.available_report_quantities` 按目标解和差分上下文查询可用表达式。核对源、目的、参考和极性后取差分反射与传输。通过原生报告或网络数据导出保存复数 S4P 和对应端口表。检查导出所选的参数组合。
2. `design.GetModule("ReportSetup").CreateReport` 可建 `Standard` 时间域报告，按当前版本录制的上下文设置 `Domain=Time`、`Step=True`、`RiseTime=1/(2*fmax_Hz)`，时间轴 `Time`，曲线如 `TDRZ(Diff1)`。取已确认的实际对名，选定 `Setup : Sweep`。单独设置 `StepTime` 和 `MaximumTime` 使过孔及相邻走线窗可分辨。
3. 选择 **Hamming**。本机 PyAEDT `Standard.time_windowing` 中 3 对应 Hamming，4 对应 Hanning。不要把 PyAEDT 枚举直接套给其他后端的 `WindowType`，或沿用旧录制脚本。返回原生报告设置核对窗名、阶跃、上升时间、观察端、参考阻抗和实际带宽后导出。无法核实时记录缺口。
4. 补导出应使用原有解及相同工况。用数据头、频点数、首末频率、端口映射、时间单位和阻抗单位复查结果。参考[取数与判定](measurement.md)。
