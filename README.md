# HFSS 3D Layout 过孔优化工作台

**2.1.20 · 本案优化记忆与走线补铜**　[下载 2.1.20 离线包](downloads/HFSS-Via-Workbench-2.1.20.zip?raw=true) · [记忆核对流程](.agents/skills/hfss-via-optimization/WORKFLOW.md#本案优化记忆与改模前核对) · [离线回放](workflows/via-workbench/MEMORY-REPLAY.md)

- 接入优化记忆 V1，保留同案试调的原始曲线和回执。证据齐全时可为开窗和 NFP 候选排序、提示重复和打偏。缺少可信读取通道时按原流程人工核对。
- 保留 2.1.19 的单侧和双侧补铜。逐层记录与本轮曲线一起归档，补铜不能套用开窗或 NFP 的尺寸响应。

**2.1.19 · 走线参考地补铜**　[下载 2.1.19 离线包](downloads/HFSS-Via-Workbench-2.1.19.zip?raw=true) · [补铜规则和示例](.agents/skills/hfss-via-optimization/references/ground-patch.md) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

- 当走线段 Diff1 TDR 超过配置上界，且走线投影和实铜确认相邻层挖空使参考地变远时，Agent 可在受影响的一侧或两侧各补一小块接地 Shape。双侧一起补铜计一轮。
- 预演检查搭接、走线覆盖和异网间距。保存重开后核对净增铜、连通与 Validate。旧 XML 默认沿用 Anti-pad 开关，可通过 `geometry.groundPatch` 单独设置。

**2.1.18 · 切换对话时保留编辑内容**　[下载 2.1.18 离线包](downloads/HFSS-Via-Workbench-2.1.18.zip?raw=true) · [工作台操作说明](workflows/via-workbench/README.md#工作台布局与草稿) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

- 项目首页、源板页和任务总控使用整个面板。打开任务后自动分栏，窗口较窄时可在任务和对话之间切换。工作台与对话同步跟随 DSH 深浅主题。
- 收起对话、调整宽度或短暂断线时，保留当前表单及弹窗。快捷输入的草稿按任务分别保留在当前页面内，关闭或重新加载页面会清除草稿。
- 任务页直接显示器件、出线层与 P/N 网络。点击「收起流程」可腾出空间继续编辑，当前步骤和操作提示仍然可见。

**2.1.17 · 双栏工作站深浅主题适配**　[下载 2.1.17 离线包](downloads/HFSS-Via-Workbench-2.1.17.zip?raw=true) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

- 右侧原生对话、任务绑定条和操作按钮随 DSH 主题切换，修复深色模式下的白底浅字。
- 点击 DSH 左侧「过孔优化」进入工作站时，自动收起 DSH 外层导航侧栏与右栏，腾出完整窗口空间；顶栏提供「DSH 导航」「返回 DSH」「收起/展开对话」一键切换。
- 工作站内部采用左右可拖动分屏（默认左 60% / 右 40%）：**左侧**为完整任务主界面（DAG、反焊盘预览、逐轮曲线、优化配置），**右侧**直接嵌入 DSH 原生全高智能体对话面板（流式输出、工具卡片、审批、模型切换、附件等完整能力）。
- 左侧打开或切换任意过孔任务时，右侧自动加载并切换到该任务的专属对话（自动持久化绑定与注入任务上下文，完全免手动绑定、免 `handoff` 令牌）。

**2.1.15 · 任务内直连智能体对话（免 handoff 绑定）**　[下载 2.1.15 离线包](downloads/HFSS-Via-Workbench-2.1.15.zip?raw=true) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

- 在 DSH 中打开任意过孔任务，任务页顶部直接提供「本任务智能体对话」快捷输入框与「打开本任务对话」按钮：输入问题或指令直接发送，自动为该任务创建/复用专属 DSH 对话并左右分屏停靠本任务工作台。
- 插件在本地持久化 `任务 ID ↔ DSH 会话 ID` 映射（重启 DSH 不丢失），并通过 DSH `systemPrompt` 自动注入当前任务上下文；专属会话内调用 `via_workbench_*` 工具自动锁定本任务可写作用域，无需每次复制 `handoff` 令牌或手动重新绑定。
- 已有手工对话也可点击「绑定当前对话」一键归属到当前任务；「交给 DSH」弹窗新增「直接发给本任务对话」一键发送，同时保留原有复制/草稿回退路径。

**2.1.14 · 实际工程自动提取反焊盘预览与全阶段展示**　[下载 2.1.14 离线包](downloads/HFSS-Via-Workbench-2.1.14.zip?raw=true) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

- 普通建模与手改签收任务现会自动从工程配套 `.aedb`（只读临时副本，不锁原工程）后台提取各层反焊盘几何并按摘要落盘缓存；支持叠孔去重、连接器 PTH 通孔引脚、隐式反焊盘以及水平 / 纵向 / 斜向孔对自适应构图。
- 任务页在 **人工审模、配置预检、第 0 轮基线、逐轮优化、交付归档** 全阶段均展示「反焊盘预览」面板（提取中与离线无许可时给出状态与重试按钮）。
- 升级前已完成的旧轮次同样按 `L4` ↔ `L04_GND` 等层名匹配和调整链自动还原逐层尺寸图，「逐轮曲线」与「导出优化报告」（含最佳组施工图）立即可见。

**2.1.13 · 反焊盘逐轮尺寸图与 GND 引脚预览**　[下载 2.1.13 离线包](downloads/HFSS-Via-Workbench-2.1.13.zip?raw=true) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

- 初始建模的局部裁剪预览除 GND 孔外，现同时显示框内及框外 0.5 mm 内的 **GND 引脚（BGA 焊球 / Bump 凸点）**：青色菱形区分，悬停可查器件引脚号、层别和网名。
- 每一轮登记时自动冻结各层「反焊盘逐层尺寸图」：沿用该轮出发版的调整链，标出本轮修改层、有效半径、原半径、可达上限、最小净距及原避空 / 拟加桥形状。黄色尺寸线直接画在图上。
- 「查看曲线」可逐轮查看并下载各层 SVG；导出的离线优化报告在每个轮次详情中保留对应尺寸图，并在 **最佳组** 摘要中集中给出最终各层尺寸图，供 Layout 工程师按图修改。

**2.1.12 · 反焊盘预览**　[下载 2.1.12 离线包](downloads/HFSS-Via-Workbench-2.1.12.zip?raw=true) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

把任务页中的 Anti-pad 几何预览正式命名为「反焊盘预览」，同模块的「开窗形状」改为「反焊盘形状」。支持逐层切换 L2 / L4 等物理层、查看原避空与拟加桥俯视图及孔型、原半径、相切半径和限制物；仅为几何预估，不修改工程。

**2.1.11 · 建模优先与预算实时生效**　[下载 2.1.11 离线包](downloads/HFSS-Via-Workbench-2.1.11.zip?raw=true) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

解除求解申报峰值对建模的阻塞：CPU、内存申报按同类核算，求解申报的 64 核 / 1381 GB 不再阻挡 2 核 / 4 GB 的建模；并发数与许可证仍跨类共享，求解继续核算在途建模与求解的申报。预算修改不再固化且无需等在途作业结束，后续准入即时生效，在途作业保持运行。请更新桌面插件并重启 DSH，原账本与记录目录保留。

**2.1.10 · 修复页面加载卡在读取记录**　[下载 2.1.10 离线包](downloads/HFSS-Via-Workbench-2.1.10.zip?raw=true) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

扩大本机工作台 TCP 监听队列并优化 Windows 文件锁退避，DSH 代理层对只读 `GET` 瞬时建连拒绝做短重试，并在 iframe 脚本未完成启动时自动重连一次与显式提示，修复打开或刷新工作台偶发卡在「正在读取本机工作记录…」的问题。请同步更新桌面插件并重启 DSH，保留原记录目录。

**2.1.9 · 入口低阻与双层开窗**　[下载 2.1.9 离线包](downloads/HFSS-Via-Workbench-2.1.9.zip?raw=true) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

[入口低阻优先处理 BGA 或 Bump 下方两层](workflows/via-workbench/README.md#入口低阻与双层开窗)，其次检查走线 Pad 上下相邻层。联合开窗逐层回读，一次求解计一轮。远端仿真请同步升级 [JobQueue](https://github.com/z331225718/jobqueue)，详见[队列回执与旧作业](workflows/via-workbench/JOBQUEUE.md#工作台回执与旧作业)。

**2.1.8 · 自主选择调整量**　[下载 2.1.8 离线包](downloads/HFSS-Via-Workbench-2.1.8.zip?raw=true) · [桌面版安装与升级](workflows/via-workbench/dsh/README.md#桌面版安装)

Agent 根据分段回损、Diff1 TDR 和本层几何余量[自主选择每轮的 Anti-pad 半径或 NFP 直径](workflows/via-workbench/README.md#自主选择调整量)。旧 XML 中的 `stepMil` 自动忽略，无需改动在途任务的配置文件。功能 Pad 直径下限、铜间距、尺寸上限和试调预算继续生效。

**2.1.7 · 多任务交接与状态回写**　[下载 2.1.7 离线包](downloads/HFSS-Via-Workbench-2.1.7.zip?raw=true)

交给 DSH 后可以切到其他任务或新建任务。建模排队、Validate、自动优化和回执都[跟随原任务](workflows/via-workbench/README.md#多任务交接与状态回写)。本版一并包含[本轮出发版和几何约束](workflows/via-workbench/README.md#本轮出发版和几何约束)，NFP 下限取功能 Pad 外径。

**2.1.5 · 逐轮曲线标记与回损比较**　[下载 2.1.5 离线包](downloads/HFSS-Via-Workbench-2.1.5.zip?raw=true)

[逐轮曲线](workflows/via-workbench/OPTIMIZATION.md#逐轮曲线)标出 26.56 GHz 的 SDD11、SDD21 和 Diff1 TDR 的最高、最低阻抗及时间。工作台按原始分段指标计算变化。回损采用带符号的反射 dB 值，越负越好。

**2.1.4 · 自定义任务名称**　[下载 2.1.4 离线包](downloads/HFSS-Via-Workbench-2.1.4.zip?raw=true)

新建任务时可以直接命名，已有任务在「任务总控」点[改名](workflows/via-workbench/README.md#自定义任务名称)。自定义名称下方保留系统生成的网络名和器件位号。两种名称都能搜索。

**2.1.3 · 一键解除中断**　[下载 2.1.3 离线包](downloads/HFSS-Via-Workbench-2.1.3.zip?raw=true)

本机求解进程和 AEDT 已退出，工作台仍显示作业在途时，可以在基线或试调页面点[一键解除中断](workflows/via-workbench/README.md#一键解除中断)。工作台会释放该作业的名额，保留原文件、配置和已用预算，不会自动重投。若要找回已有结果，请先核对原单。

**2.1.2 · 本机扫频取数与原单复核**　[下载 2.1.2 离线包](downloads/HFSS-Via-Workbench-2.1.2.zip?raw=true)

如果 2.1.1 核验时报「未返回可核对的 Freq 频率轴」，保留原单、失败回执和日志。升级后按[原单复核步骤](workflows/via-workbench/README.md#本机原单核验)检查指定扫频的四端口数据。符合条件的旧单可复核一次，不重新求解。

**2.1.1 · 本机原单核验与同板跨层复用**　[下载 2.1.1 离线包](downloads/HFSS-Via-Workbench-2.1.1.zip?raw=true)

修复 PyAEDT 读取 3D Layout 扫频时出现的 `Setup3DLayout` 缺少 `post` 异常。已在旧版完成求解的任务，先保留原目录，升级后按[原单核验步骤](workflows/via-workbench/README.md#本机原单核验)读取原解，不要重新派发。

同板、同器件的其它出线层已有归档最佳版时，Agent 可核对实际 P/N 孔距，沿用入口窗口、映射出线口挖空并按有效孔深推断 NFP 候选。仍按目标案的实铜和仿真结果选版。[查看映射规则与算例](.agents/skills/hfss-via-optimization/references/reuse.md)

**2.1.0 · 单案自动优化**　[下载 2.1.0 离线包](downloads/HFSS-Via-Workbench-2.1.0.zip?raw=true)

第 3 步确认配置时，选择本机或 JobQueue，发送一次授权草稿。保持当前 Agent 会话运行，工作台会从第 4 步自动跑第 0 轮、登记基线，再逐轮试调、选出最佳版并归档。已有基线可直接继续，第 0 轮不占试调预算。中途可以暂停或接手，恢复时先核对原作业。[查看第 4 至 6 步操作说明](workflows/via-workbench/README.md#210--单案自动优化)

**2.0.0 · 裁剪前自动计算差分线宽**　[下载 2.0.0 离线包](downloads/HFSS-Via-Workbench-2.0.0.zip?raw=true)

选中 P/N 后，工作台读取走线层、单根线宽、中心距和叠层，默认在 **10 GHz** 测算。输入目标差分阻抗后，保持中心线不动，综合线宽并复算。确认裁剪时先在整板副本改宽，保存、重开核对后再切板。[查看操作和适用范围](workflows/via-workbench/README.md#裁剪前设置线宽)

配置出线层、背钻目标层和走线参考层时可用[层名简写](workflows/via-workbench/README.md#层名简写)。例如输入 `L3` 可找到 `L03_SIG`，多个候选可直接选择全名。

每轮保存 [SDD11 / SDD21 双轴图和 Diff1 阶跃阻抗图](workflows/via-workbench/OPTIMIZATION.md#逐轮曲线)。可在工作台查看并下载独立 SVG，离线报告也附每轮两张图。

新的 JobQueue 优化按案例保留最佳轮的完整输入包和结果。其余已评轮次只留指标、调整记录和回执。在任务或总控详情点「导出优化报告」可离线查看选版依据与逐轮趋势。[查看回收范围和服务器选项](workflows/via-workbench/OPTIMIZATION.md#优化结果与报告)。

在目标页输入[单根走线宽度](workflows/via-workbench/README.md#裁剪前设置线宽)，裁剪前只调整副本里的目标 P/N 走线。手工删线或精简叠层后，原位保存并关闭工程，点击[审模通过](workflows/via-workbench/README.md#签收手工修改的模型)。配置、优化和 JobQueue 将使用签收时的版本。

**1.7.4 · 叠层导入预检**

上传 XML 时按任务所属板次比对导体层数，快速建模还会在启动 AEDT 前只读检查裁剪副本。旧附件自动复核。导入无响应和 AEDT 意外退出均有独立等待上限。详见[叠层导入预检](workflows/via-workbench/README.md#叠层导入预检)。

**1.7.3 · 走线端口选边**

旧版提示「出线轮廓复杂」时，先检查[裁剪边上的 P/N 出口](workflows/via-workbench/README.md#走线端口选边)。只要切口符合要求，走线在板内转弯、倒角或接入圆弧焊盘时也可沿用原裁剪。

**1.7.2 · 建模中断诊断**

快速建模跟踪本次启动的 AEDT 进程，异常退出时报告失败阶段。旧版工具调用卡住时，可在出问题的电脑上直接用新包[只读诊断](workflows/via-workbench/README.md#建模中断诊断)，无需先升级或重新启动建模。

**1.7.1 · 器件端口独立选择**

[第 5 步](workflows/via-workbench/README.md#器件端口)按接触结构选 BGA 焊球或 Bump 凸点。例子中的 J13 可保留「连接器」并按图纸选 BGA。叠层 XML 材料名查找也已支持忽略大小写。

**1.7.0 · [JobQueue 配置面板](workflows/via-workbench/JOBQUEUE.md#使用配置面板)**

打开「任务总控 → JobQueue 配置」，输入 Master 地址与 API Token，即可测试连接、查看在线 Worker 和设置并发预算。令牌可由 Windows 当前用户加密保存。保存不会上传工程或启动求解。在面板另行确认「启动调度」后，工作台才会推进已授权且由 DSH 分派的优化计划。

**1.6.2 · [切板前查看 GND 孔](workflows/via-workbench/README.md#裁剪预览中的地孔)**

新建优化目标或调整裁剪框时，「显示 GND 孔」默认开启。金色实线环标出框内孔位，虚线环标出框外 0.5 mm 内的孔位，红环表示孔心压线。悬停查看网名、坐标和跨层。同一位置的叠孔合并计数。

**1.6.1 · [项目与源板](workflows/via-workbench/README.md#删除板子和项目)**　在项目标题旁点「删除项目」，或在板次行右侧点「删除板子」。核对关联任务后，仅删除工作台记录，磁盘上的源板、工程和结果保留。若旧任务建模提示版本不一致，请先重新生成「交给 DSH」草稿，在普通根会话用 `via_workbench_status({})` 核对当前任务，无需先删板。

本分支包含 DSH 插件、独立工作台和两项 Skill。每个任务对应一对差分网络和一个器件区域。从[项目与源板](workflows/via-workbench/README.md#从源板开始)导入 PCB BRD 或封装 MCM，在同一板次下选择真实 P/N 网络和器件端，确认范围后为每个优化目标独立裁剪。已有局部工程或已审模型可直接继续。

**1.6.0 · 多案例优化**　在「任务总控 → 多案例优化」勾选 1–3 项已授权计划，选「单会话串行」或「子 Agent 并发」。核对任务 ID、计划起始版本和模拟或真实模式，再把草稿发给 DSH 根会话。展开各项查看进度、保留版和交付清单。真实计划可按授权启动求解，模拟结果只供演练。详见[计划授权、两种执行方式与结果核对](workflows/via-workbench/OPTIMIZATION.md)。

**[图解教程 · 用一个 DSH 会话依次优化两案](docs/tutorials/README.md)**　跟着 13 张截图勾选 C、D，发送一次串行指令，观察 JobQueue 自动接续，再核对四个作业和保留版。使用合成算例，无需开启团队协作。

[在线逐步看图](docs/tutorials/README.md) · [阅读 PDF](docs/tutorials/DSH-1.6.0-serial.pdf) · [下载完整图包](docs/tutorials/DSH-1.6.0-serial.zip?raw=true) · [演练准备与恢复](docs/tutorials/setup.md)

**串行验收**　原桌面 DSH 标准模式、High 根会话执行了一次串行分派和一次只读核对。两份合成案例通过本机 JobQueue Master 和一个 Worker，依次完成 C 基线、C 候选、D 基线、D 候选。D 在 C 最后一项作业结束 1.811 秒后才提交。两案均由同一根会话执行，均已确认收尾，各计一轮并模拟保留 R2。参数化模拟曲线仅用于检查调度、取数和选版，不代表真实 HFSS 性能。

验收发现模拟候选没有正式评分基线时，状态页会短暂报错。修正后用无 Team 接口的插件宿主重跑串行实验，171 次状态读取全部成功。解压包通过 274 项 Python、11 项安装器和 38 项 Node 测试。多 Agent 并发优化仅覆盖替身测试，跨机验收待第二台机器上线。

**1.5.0 · 资源与 JobQueue**　在「任务总控 → 资源与队列」查看快速建模和托管求解共用的预算、排队原因和作业状态。DSH 可用 `via_workbench_queue({})` 只读查询本机记录。未配置 JobQueue 也可建模到 Validate。

托管求解由工程师在本机逐项授权并运行队列工具。远端状态需同步，结果取回后交人工核对，模拟作业不能用于评分。详见[配额、授权与恢复](workflows/via-workbench/JOBQUEUE.md)。

**1.4.0 · DSH 原生团队建模**　在 DSH 根会话开启「智能体团队协作」。打开[任务总控](workflows/via-workbench/README.md#任务总控)，勾选 1–3 个可分派的目标，点「交给 DSH 团队」。核对全部 ID、版本和草稿后自行发送。每个子会话只在一个副本上建模到 Validate，随后交工程师审模。也可选「手动分派」。

重启后回到原根会话，按原任务清单[逐项核对结果](workflows/via-workbench/dsh/README.md#多任务分工)。发现缺项、超时或回执不明时，先查工作台和本机作业，勿重复发送。团队分派不授权签收或求解。

[桌面 DSH 实测记录](workflows/via-workbench/TEAM-VERIFICATION.md)包含两案并行、重启续派和三份工程的回读结果。

[1.4 实施计划](workflows/via-workbench/PLAN-1.4.md) · [多任务路线](workflows/via-workbench/PLAN-MULTI-CASE.md) · [1.3 验收结果与限制](workflows/via-workbench/MULTI-CASE-VERIFICATION.md)

导入或建模遇到本机目录只读时，可按项目配置 [Windows 原生作业目录](workflows/via-workbench/README.md#windows-原生作业目录)。

### 从源板建立初始模型

初始模型默认使用[内置 112G SerDes 设置](workflows/via-workbench/README.md#求解设置)，无需填写 Setup、Sweep 或提供脚本。支持[一次建模至 Validate](workflows/via-workbench/README.md#快速建模)，[核对两台机器的工作台版本](workflows/via-workbench/dsh/README.md#跨机器核对版本)。[按步骤填写建模参数](workflows/via-workbench/README.md#填写建模参数)，也可修改[建模示例](workflows/via-workbench/model-inputs.example.xml)后另存为 `model-inputs.xml` 导入。板厂叠层 XML 单独上传。保存参数后可交给 DSH 在副本上执行，实际完成进度以原生回读记录为准。

首次导入源板或登记局部、已审工程时，填写项目名和[本机绝对项目目录](workflows/via-workbench/README.md#先指定项目目录)，例如 `D:\SI\BoardA`。同一项目沿用该目录，源板和任务文件分别存入其下的 `boards/` 和 `tasks/`。旧项目保留原位置和记录，不自动迁移。

裁剪重开回读和摘要校验通过后直接进入叠层，刚裁完仍可调框重裁。第七步登记最终 `.aedt`、版本和 Validate 通过证据后才交人工审模。工程师打开模型核对，点击一次即可通过，无需姓名或签字。已审模型可直接登记，无需填写签收依据。

[工程约定与验收](workflows/via-workbench/ENGINEERING.md) 记录了两项 Skill 和 DSH 共同遵循的调整规则、分段选版次序与交接场景。原生调用可查[建模接口](.agents/skills/hfss-via-opt-initial-modeling/references/建模接口.md)和[优化接口](.agents/skills/hfss-via-optimization/references/优化接口.md)。

此前[建模验收](workflows/via-workbench/PLAN-1.3.md)的[本机验证范围](workflows/via-workbench/ENGINEERING.md#本轮验收边界)包括真实 BRD 裁剪、独立建模、重开与 Validate。未运行求解。升级前请先登记旧版已提交的作业，再备份全局记录目录、项目目录和外部工程。

## 在 DeepSeek Harness 中使用

此前的工作台界面在 DSH `0.3.0-rc.3` 上验证。团队建模还需要原生任务板与独立子会话服务。任务顶部的 DAG 标出当前阶段、轮次、子步骤和待处理项。左栏可打开完整工作台，也可在会话右侧查看进度、将指令追加到草稿。

启动过一次 DSH 桌面版后完全退出。在仓库根目录执行以下命令，再启动 DSH 并打开「过孔优化」。需要 Python 3.10 或更新版本。请保留安装目录。

```powershell
python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop
python -X utf8 workflows/via-workbench/dsh/install.py check --profile desktop
```

[DSH 安装与卸载指南](workflows/via-workbench/dsh/README.md) 包含 Web 版安装、沿用已有任务、原生工具及更新步骤。插件和独立版都能在本机导入、裁剪和回读，这些建模操作不会启动求解。原生操作需用装有 PyEDB 的 Python 安装插件，并配好 [Ansys 与 Cadence 转换环境](workflows/via-workbench/BOARD-NATIVE.md)。已在真实 BRD 验证，MCM 尚待真实样本验证。

## 独立启动工作台

1. 完整检出本分支，保留 `.agents/skills`。日常记录和配置预检只需要 Python 3.10 或更新版本和浏览器。在 Windows 上双击根目录的 [start.cmd](start.cmd)。默认地址为 [本机工作台](http://127.0.0.1:8770/)，端口占用时可在 PowerShell 运行 `.\start.cmd --port 8771`。
2. 选择导入源板、已有板次、局部工程或已审模型入口。建模使用独立的叠层 XML。审模通过后，按[优化配置模板](.agents/skills/hfss-via-optimization/config.example.xml)填写优化约束，以 UTF-8 保存为 `config.xml` 并导入。
3. 用 Codex 打开仓库根目录，选择工作台的「交给 Codex」复制任务指令。工作台提供预检、记录和逐轮对比。确认配置不会修改模型或提交求解。

| 入口 | 用途 |
|---|---|
| [工作台使用说明](workflows/via-workbench/README.md) | 暂停、接手、返工、配置快照与结果归档 |
| [初始建模 Skill](.agents/skills/hfss-via-opt-initial-modeling/SKILL.md) | 建立局部差分过孔模型，校验并送审 |
| [过孔优化 Skill](.agents/skills/hfss-via-optimization/SKILL.md) | 检查 XML 配置，依据 TDR 调整 Anti-pad 和 NFP，按分段回损选版 |

在仓库根目录运行 `python -B workflows/via-workbench/bundle.py HFSS-Via-Workbench.zip` 可生成独立分发包。请指定尚未使用的文件名。打包脚本只收录工作台和两个 Skill 的发布文件，排除本机任务与工程。

## 初始建模

这套中文 Skill 为高速差分过孔优化建立初始模型（initial model），供工程师在第 0 轮基线求解前检查。可以从 BRD 或封装开始，也可以继续修改已有 AEDT 副本。本阶段交付可打开的工程、逐项回读和校验记录，停在 **Validate**。

### 开始使用

本分支将项目级 Skill 放在 [`.agents/skills/hfss-via-opt-initial-modeling/`](.agents/skills/hfss-via-opt-initial-modeling/SKILL.md)。在此检出目录中使用，或把整个 `hfss-via-opt-initial-modeling` 文件夹复制到目标项目的 `.agents/skills/` 中。保留参考文件和目录层级。

快速建模使用本机的 AEDT、PyAEDT 和 PyEDB。分步核查时也可使用官方 PyAEDT-MCP。工程、叠层 XML 和制造钻表由使用者按任务提供。请将本地板图和生成的工程保存在发布目录之外。

### 示例请求

> 用 $hfss-via-opt-initial-modeling 从板图建立 SERDES0_P 和 SERDES0_N 的过孔优化初始模型。这对信号从 U1 的 BGA 接到 J1 连接器。本次只切 J1 端，先给这个区域的候选裁剪框，做到 Validate 即停。

> 用 $hfss-via-opt-initial-modeling 为这对差分过孔建立优化用的初始模型。沿用已有工程的裁剪范围，在副本上核对主钻孔径、背钻、焊球和两端端口。缺少的制造参数先问我。保存后重开回读并 Validate，到这里停下，不求解。

### 建模与审模

| 任务 | 查阅 |
|---|---|
| 确认 P/N 网络、目标器件端、裁剪范围、XML、主钻和背钻、封装尺寸 | [Skill 入口](.agents/skills/hfss-via-opt-initial-modeling/SKILL.md) |
| 建模、创建端口、配对并校验 | [七步建模指南](.agents/skills/hfss-via-opt-initial-modeling/初始建模.md) |
| 检查共享定义、写入孔径、逐孔复核 | [PyEDB 与 AEDT API](.agents/skills/hfss-via-opt-initial-modeling/references/主钻孔径-API.md) |
| 核对网格、自适应和扫频 | [112G SerDes 预设与回读](.agents/skills/hfss-via-opt-initial-modeling/SerDes仿真设置脚本说明.md) |
| 记录证据、人工审模与返工 | [工作记录模板](.agents/skills/hfss-via-opt-initial-modeling/记录模板.md) · [协作流程](.agents/skills/hfss-via-opt-initial-modeling/WORKFLOW.md) |

**范围**　示例参数只用于确认，信号机械孔与地机械孔要分别核对主钻直径。工程师确认当前模型后，后续基线求解和优化仍需对应授权。本分支不包含求解结果或仿真工程。
