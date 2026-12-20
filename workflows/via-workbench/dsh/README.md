# 在 DeepSeek Harness 中使用过孔优化工作台

**2.1.15 · 任务内直连智能体对话（免 handoff 绑定）**　在任务页顶部直接输入消息发送或点「打开本任务对话」，自动创建/打开该任务的专属 DSH 对话并在右侧停靠本任务工作台。会话与任务持久绑定且自动注入任务上下文，调用工作台工具不再需要每次复制 `handoff` 令牌；也可将已打开的对话一键绑定到当前任务。升级插件后请重启 DSH，保留原记录目录。

**2.1.14 · 实际工程自动提取反焊盘预览与全阶段展示**　普通与手改签收任务会自动从工程配套 `.aedb` 只读临时副本后台提取各层反焊盘几何并落盘缓存，不再只限示例任务。任务页在人工审模、配置预检、第 0 轮基线、逐轮优化和归档全阶段均显示「反焊盘预览」，并对已完成的旧轮次自动按层名与调整链还原逐层尺寸图，供「逐轮曲线」和「导出优化报告」使用。升级插件后请重启 DSH，保留原记录目录。

**2.1.13 · 反焊盘逐轮尺寸图与 GND 引脚预览**　裁剪预览新增框内及框外 0.5 mm 内的 GND 引脚（BGA / Bump，青色菱形）。每轮登记冻结各层带半径尺寸线的反焊盘尺寸图；「查看曲线」可逐轮查看和下载 SVG，离线报告在逐轮详情与最佳组摘要给出逐层尺寸图，便于 Layout 修改。升级插件后请重启 DSH，保留原记录目录。

**2.1.12 · 反焊盘预览**　任务页几何预览正式更名为「反焊盘预览」，模式组改为「反焊盘形状」，保留逐层切换、原避空与拟加桥展示。升级插件后请重启 DSH，保留原记录目录。

**2.1.11 · [建模优先与预算实时生效](../README.md#建模优先与预算实时生效)**　求解申报的 CPU / 内存峰值不再阻挡建模；并发数与许可仍共享，求解继续按全部申报核对。修改本机预算即时用于后续准入且不终止在途作业。升级插件后请重启 DSH，保留原记录目录与账本，无需清空账本或重投。

**2.1.10 · 修复工作台加载卡在读取记录**　提升本机服务并发监听队列、优化 Windows 文件锁短退避、为 DSH 代理只读 `GET` 增加瞬时建连重试，并在页面脚本未启动时自动重连与提示。升级插件后请重启 DSH，保留原记录目录。

**2.1.9 · [入口低阻与双层开窗](../README.md#入口低阻与双层开窗)**　Agent 优先检查 BGA 或 Bump 下方两层，再看走线 Pad 上下相邻层。升级插件和技能时保留原工作记录。使用 JobQueue 时同步[更新主控并核对旧单](../JOBQUEUE.md#工作台回执与旧作业)。

**2.1.8 · [自主选择调整量](../README.md#自主选择调整量)**　Agent 根据每轮响应和实际余量调整开窗半径或 NFP 直径。请同步更新插件和技能，保留原记录目录与在途任务的配置文件。

**2.1.7 · [多任务交接与状态回写](../README.md#多任务交接与状态回写)**　交接后可以切页或新建任务。工作进度和结果写回原任务，各窗口显示各自选中的任务。请同步更新插件与技能。

**2.1.6 · [本轮出发版和几何约束](../README.md#本轮出发版和几何约束)**　试调时按本轮记录显示出发版和几何改动，历史建议留在「查看判定」。NFP 最小直径取目标孔功能 Pad 外径，无需增加配置项。更新插件和技能时保留原记录目录。

**2.1.5 · [逐轮曲线标记](../OPTIMIZATION.md#逐轮曲线)**　频域图显示 26.56 GHz 双轴读数，TDR 标记最高、最低阻抗与时间。优化技能、自动优化草稿和状态回执强调负 dB 回损越小越好。升级请同时更新工作台和技能，沿用原记录目录。

**2.1.4 · [自定义任务名称](../README.md#自定义任务名称)**　新建时可直接填写名称，已有任务可在「任务总控」点「改名」。自定义名称下方显示系统名称，清空后保存即可恢复。升级时沿用原记录目录。

**2.1.3 · [一键解除中断](../README.md#一键解除中断)**　升级时保留原记录目录。若本机求解进程已退出而第 0 轮或试调仍在途，可在当前任务直接解除。保留原文件、签收版和已用预算，不会自动重新派发。

**2.1.2 · [复核旧版 Freq 取数失败](../README.md#本机原单核验)**　保留原工作台记录、整个项目和测量目录，退出 DSH 并按[桌面版安装](#桌面版安装)更新。核对 `installedVersion` 为 2.1.2、`service.dataDir` 未变，重开原任务。仅在原单返回 `canReprobe=true` 时可追加一次 `--reprobe`，禁止重复派发。

**2.1.1 · [本机求解完成后原单核验](../README.md#本机原单核验)**　遇到旧版 `Setup3DLayout` 缺少 `post` 的回读异常时，保留任务和原求解目录，升级后只核验原单，切勿重新派发。

**2.1.1 · [同板跨层复用](../README.md#211--同板跨层复用)**　试调时可参考同板、同器件其它出线层的已归档最佳版。按目标案实际孔心距、叠层与 TDR 验证。没有可靠参考时自动沿用原试调流程。

**2.1.0 · [单案自动优化](../README.md#210--单案自动优化)**　审模并确认配置后，选本机或已配置的真实 JobQueue，将授权草稿发送一次。保持当前 DSH 会话运行，第 4 步至第 6 步由 Agent 连续完成。可随时暂停后续动作或接手，已派发的作业先按原编号核对。

**2.0.0 · [裁剪前阻抗综合](../README.md#裁剪前设置线宽)**　选中 P/N 即读取几何和叠层，默认 10 GHz。填写目标阻抗后按固定中心距综合单根线宽。保留完整解压目录，包含 `native/bin/impedance_engine_bridge.exe`。计算调用本机 AEDT 自带的阻抗引擎。已有板次可在调整范围时直接测算。

**1.9.1 · [逐轮双图](../OPTIMIZATION.md#逐轮曲线)**　在单案或总控详情点「查看曲线」。新登记须同时提供 S4P、已核实的单端端口顺序和 Diff1 阶跃阻抗 CSV。工作台保存轻量图线，落选轮回收后仍可看图和导出。

**1.9.0 · [最佳结果与过程报告](../OPTIMIZATION.md#优化结果与报告)**　新优化计划回收本机非最佳轮的结果副本。打开单案或「任务总控 → 多案例优化 → 详情」，点击「导出优化报告」。同版升级后才可加载新增的报告脚本。服务器暂存默认保留，按计划单独授权清理。

**1.8.0 · [裁剪前设置线宽](../README.md#裁剪前设置线宽)与[人工签收](../README.md#签收手工修改的模型)**　创建或调整目标时，可用 mm 或 mil 指定 P/N 每根线的目标宽度。快速建模后可自行删线、精简叠层。原位保存并关闭，点「审模通过」签收当前版本，后续使用手改版。

**1.7.4 · [叠层导入预检](../README.md#叠层导入预检)**　第 2 步显示源板和 XML 的导体层数。叠层预检和导入各限时 60 秒，DSH 对两个阶段各有 75 秒后备时限。收到 AEDT 意外退出通知后，DSH 最多再等 12 秒。需同时更新工作台和 DSH 插件。已经启动的旧调用请先[只读诊断](../README.md#建模中断诊断)。

**1.7.3 · [走线端口选边](../README.md#走线端口选边)**　旧版提示「出线轮廓复杂」时，先检查 P/N 在裁剪边处的直段。内侧弯折或焊盘圆弧不再要求重新裁剪。升级后从原任务重新生成交接草稿。

**1.7.2 · [建模中断诊断](../README.md#建模中断诊断)**　AEDT 提前退出或建模进程无响应时，先查本次进程、阶段和工程锁。若旧版仍在等待，可从新包直接运行只读诊断。升级前请先核对旧进程和工程状态。

**1.7.1 · [器件端口](../README.md#器件端口)**　连接器可直接选 BGA 焊球或 Bump 凸点。旧任务若选了「连接器」作为端口形式，请在第 5 步重选。叠层 XML 材料名查找忽略大小写。

**1.7.0 · [JobQueue 配置](../JOBQUEUE.md#使用配置面板)**　在「过孔优化 → 任务总控」点「JobQueue 配置」，输入 Master 地址与令牌，测试连接后查看在线 Worker。保存服务器、队列、版本和并发预算后可单独启动优化调度。只有得到逐案授权且已分派的优化计划才会被执行。请在面板中输入令牌，勿发到对话。

**1.6.2 · [切板预览中的地孔](../README.md#裁剪预览中的地孔)**　新建目标或调整范围时，工作台默认显示裁剪框内和框外 0.5 mm 内的 GND 孔位。旧板索引不全时可从原整板只读补查，需使用装有 PyEDB 的 Python 环境。

**1.6.1 · 旧版任务与项目管理**　在「项目与源板」点[删除板子或删除项目](../README.md#删除板子和项目)，确认后仅移除工作台记录。升级前退出 DSH，在新解压的目录使用原 Python 环境按下方命令安装并检查。省略 `--data-dir` 时沿用旧记录目录，核对 `service.dataDir`、`installedVersion` 和 `current` 后重开 DSH。

**1.6.0 · 多案例优化**　工程师按[优化说明](../OPTIMIZATION.md)在本机逐案授权后，打开「过孔优化 → 任务总控 → 多案例优化」，勾选 1–3 项待分派计划。每项使用计划起始版本。核对 ID、版本和模拟或真实模式，点「追加到草稿」或「复制给 DSH」，在根会话自行发送一次。

- **单会话串行**（`serial`）由根会话逐案执行，无需开启团队协作。本次实测范围限于此模式和一个 JobQueue Worker。
- **子 Agent 并发**（`parallel`）需在根会话开启「智能体团队协作」。由插件分派独立子会话，每案一个。原生并发优化待第二台机器上线后再验证。

根会话不得另建子会话、改派或重试。按 ID 核对工作台的每案详情、保留版和交付清单。若回执未确认，后续可在原根会话使用原 `mode` 和 `cases`，仅将 `action` 改为 `"status"` 查询。模拟记录只供演练。

**1.5.0 · 资源与 JobQueue**　在「过孔优化 → 任务总控 → 资源与队列」查看快速建模与托管求解的配额、等待原因及最近作业。共用同一记录目录的宿主共享并发、CPU、内存和许可预算。团队每批可分派的会话数不能用来推算许可余量。

可对根会话说「请用 `via_workbench_queue({})` 按任务 ID 汇报占用、排队原因、模拟或真实模式和待核对项，只查状态」。该工具只读本机记录。工程师在本机另行授权和运行队列工具，需更新远端状态时可用 `sync` 对账。不要把令牌交给会话。详见[队列配置、授权与恢复](../JOBQUEUE.md)。

**1.4.0 · 团队建模**　在 DSH 根会话开启「智能体团队协作」，进入「过孔优化 → 任务总控」，勾选 1–3 项，点「交给 DSH 团队」。核对草稿后自行发送。每项建模到 Validate 即停，回到原根会话[核对全部结果](#多任务分工)后交人工审模。保留「手动分派」。

适用于本机运行的 DeepSeek Harness（DSH）。此前在 Windows 的 DSH `0.3.0-rc.3` 上验证了工作台 Web 界面、单案工具和会话草稿。桌面版与 Web 版使用独立的 profile，请为实际使用的入口安装。需要 Python 3.10 或更新版本，记录、预检只需 Python 标准库和 DSH 自带的运行时。导入与裁剪另需[板图原生环境](../BOARD-NATIVE.md)。

## 桌面版安装

1. 启动一次 DeepSeek Harness 以初始化桌面版配置，然后完全退出。请保留已有的 DSH 工作区、账号和模型设置。
2. 下载并完整解压分发包，在含 `.agents` 和 `workflows` 的目录打开 PowerShell。也可直接只克隆发布分支。

```powershell
git clone --single-branch --branch codex/si-channel-skill https://github.com/z331225718/ansys-agent.git hfss-via
Set-Location hfss-via
```

3. 在分发包或分支根目录执行以下命令。安装器会记下当前 Python 和源码目录的绝对路径。请保留该目录和 Python 环境。要从 BRD/MCM 开始，请先激活配好 PyEDB 的环境，用同一个 Python 执行安装。可用 `python -c "import pyedb; print(pyedb.__version__)"` 核对。本版实测 Windows、PyEDB 0.80.2、Ansys 2026 R1 与 Cadence 数据提取环境。

```powershell
python --version
python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop
python -X utf8 workflows/via-workbench/dsh/install.py check --profile desktop
```

4. 看到 `installed`、`linked`、`current` 都为 `true` 后启动桌面版。在左栏打开 **过孔优化**。在聊天界面也可选 **打开右侧边栏 → 过孔优化**。进入「项目与源板」，选择「导入源板」或已有板次，然后「新建优化目标」。从任务页点「项目首页」可返回。已有局部工程或已审模型可直接继续。详见[从源板开始](../README.md#从源板开始)。

## 项目文件放在哪里

从 1.2.2 起，首次导入板图、登记局部工程或已审模型时，先填写项目名和本机绝对项目目录（`projectPath`）。选择空间充足的目录，例如 `D:\SI\BoardA`，同一项目自动复用。工作台直接在这里创建 `boards/` 和 `tasks/`，存放板图、AEDB、索引、作业及配置。建议把外部 AEDT 建模副本放在 `tasks/<id>/modeling/`，避免在 `.dsh` 中建模。

## 继续现有任务

桌面版全局记录目录（`service.dataDir`）默认为 `~/.dsh/hfss-via-workbench/desktop`，保留 `workbench.json`、少量路径映射和旧项目。升级不自动移动旧数据，原来占用的磁盘空间仍会保留。已使用独立版时，先退出旧版服务。确认原记录目录含 `workbench.json`，备份该目录、各项目目录及外部工程，再用 `--data-dir` 指向原记录目录。以下示例适用于在同一份分发包中双击 `start.cmd` 创建的任务。

```powershell
$records = (Resolve-Path .\workflows\via-workbench\.via-workbench).Path
python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop --data-dir "$records"
```

同一台机器上，这一版独立工作台和 DSH 可以共用同一个本地记录目录。两个入口各自使用独立端口。页面约每五秒同步变更，填写弹窗时暂停刷新。遇到「记录已更新」先刷新并核对任务，避免重复登记。不要将不同版本或多台电脑指向同一份记录库。

## 可选的工程目录授权

默认由工程师手动选择优化 XML。安装参数 `--project-root` 仅授权工作台在可信范围内检查已审工程同目录的 `config.xml`，项目存储位置仍由 `projectPath` 指定。启用时在工作台填写授权目录内的工程绝对路径。请勿指定整个磁盘。已导入的任务 XML 优先。授权会在更新时沿用。需要撤回时单独执行第二条命令并重启 DSH。

```powershell
python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop --project-root "D:\Projects\BoardA"
python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop --clear-project-root
```

## 多任务分工

### 交给 DSH 团队

1. 从你直接发起的 DSH 对话（根会话）开启「智能体团队协作」，确认 [Team 任务板](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/team/tool-agent-team/README.zh.md)可用。团队建模还需宿主提供独立子会话服务。
2. 在「任务总控」勾选 1–3 个不同的可分派目标，点「交给 DSH 团队」。核对清单中的完整 ID 和各自的任务版本（`revision`），包括被筛选隐藏的项目。指令只包含 ID、版本和协作要求。
3. 在会话右侧点「追加到草稿」，或从完整页点「复制给 DSH」并粘贴到根会话。检查原有文字，确认只有一份分派指令，再自行发送。请保留这条消息里的 `cases`，重启后仍用它查询。
4. 根会话按清单调用一次 `via_workbench_team({action:"dispatch",cases})`。插件检查版本、就绪状态、既有分工和子会话容量。每个获派的子会话只调用一次 `via_workbench_worker({})`，由插件认领指定副本、核对输入、建模、重开回读、Validate 并交还。总控无需手动创建子会话或代交回执。

### 查进度和重启后核对

在**原根会话**中用原来的 `cases` 调用 `via_workbench_team({action:"status",cases})`。重启 DSH 后先打开原对话，确认团队协作仍已开启。可直接发送下面这句话。

> 请取上一条团队分派指令中完整的 cases，保留原 ID 和版本，只用 via_workbench_team 的 status 查询。按原清单逐项列出任务 ID、Team 任务号、负责人、工程回执及是否确认交还。指出缺失和异常项，不派发、不签收、不求解。

核对返回的数量和每个 ID。工作台会返回当前版本，认领、登记和交还都会推进版本。请将 Team 任务标题中的 ID、起始版本与原清单对应起来。

| 看到的结果 | 处理方式 |
|---|---|
| `confirmed=true` | 核对该项的 `nativeValidated=true`、`taskStatus=completed` 和工作台「待审模」。工程师打开对应版本，复核端口、回读报告与 Validate 证据，再决定通过或退回。 |
| 仅有子会话回复、Team 显示完成或工具调用成功 | 仍需工作台原生回执、实际交还及匹配的 Team 分工。若 `confirmed=false` 或返回缺项，列为待核对。 |
| 容量不足、版本变化或未就绪 | 保留其他已完成项。刷新工作台，确认该项未分派、无负责人且无在途作业后，再由工程师选择并发送新指令。 |
| 仅创建了 Team 任务，子会话启动未确认 | 在原根会话用原清单查 `status`。仅在 `resumeAvailable=true`、人工确认无认领、无进程、无在途写入后，明确要求 `action="resume"` 并只传该项的原 ID 和起始版本。插件复用原 Team 任务并重新绑定一个子会话。普通 `dispatch` 不重复创建。 |
| 已分派、超时、中断或回执不明 | 只查状态，核对任务目录、`modeling/build.lock`、原生进程和工程报告。由工程师判断是否暂停或接手。不得自动重派、强行清锁或用旧凭据续写。 |

工作台的「暂停」「接手」会撤销认领，已启动的进程仍可能写盘。原根会话不可用时，先在工作台和本机核查，不要在新会话补发旧指令。团队流程不代签收、不提交求解。

### 手动分派

宿主缺少团队接口时，先确认没有已启动的团队作业，再在「任务总控」点「手动分派」。核对并复制指令给总控。此入口不受团队每批 3 项的限制。请先核实各子会话可用下表中的认领、状态和建模工具。每个子 Agent 使用自己的会话完成以下步骤。

1. 调用 `via_workbench_cases({action:"list"})`，核对分派 ID、行版本、负责人及可用性。用 `via_workbench_cases({action:"claim",id,revision,owner})` 认领。名称只用于显示，宿主为每个会话保存独立的认领凭据。
2. 认领后立刻用 `via_workbench_status({id})` 重新读取该项。核对 `ownsClaim`、目标、版本、输入摘要及授权。建模就绪时，使用这次返回的值调用一次 `via_workbench_build({id,revision,modelInputHash})`。页面切到别的任务不会改变这个 ID。
3. 重新读取本案状态，核对本案的工程路径、回读报告和待审模状态。已核实完成时，以最新本案版本调用 `via_workbench_cases({action:"release",id,revision})` 交还。暂停或接手会撤销原认领，遇到冲突或回执不明先停下核查。

领取、释放和实际写入都会改变本案版本。按 ID 读取后只能写入本会话已认领的目标。总控切勿代子 Agent 交回执。

逐步登记时，`via_workbench_update` 仍使用字符串事件。多任务的 `step` 另带执行该步时的 `stepId`，取自当时的 `dag.currentStep`。手工送审须在该任务目录内实际保存工程。不要给同一证据改写步骤名重发。确认配置和求解授权由工程师分别处理。

## 确认进度与交接

单案点「交给 DSH」后，根会话按草稿中的 `handoff` 调用 `via_workbench_status`，后续用 `via_workbench_status({})` 复查原任务。每次核对 `revisionScope=task`、任务编号和顶层 `revision`。建模还要核对 `modelInputHash`。工作区版本 `workspaceRevision` 会随其他任务推进，不用于单案写入。

单独按 ID 查询返回 `revisionScope=case`，未认领时只读。团队分派仍走认领流程。没有交接的旧会话用空对象读到的 `revisionScope=workspace` 只代表工作区默认位置。插件重启或交接失效后先检查原任务进度和已有回执，需要续办时从原任务生成新草稿，避免重复启动。

- 看任务顶部的 **DAG**。它标出当前阶段、轮次、子步骤和待处理项。绿色连线显示经过的节点，跳过审模时能看到「沿用签收版」。点击已完成节点可复核记录。
- 左栏完整页面的「交给 DSH」可复制指令。右侧栏还能选择「追加到草稿」。核对已有文字和任务编号后自行发送。也可在会话中输入下面这句。

> 请调用 via_workbench_status，告诉我当前任务在哪个 DAG 节点、缺哪些资料。暂不改模型，不求解。

插件注册 [初始建模](../../../.agents/skills/hfss-via-opt-initial-modeling/SKILL.md) 与 [过孔优化](../../../.agents/skills/hfss-via-optimization/SKILL.md) 两项 Skill。支持按项目配置 [Windows 原生作业目录](../README.md#windows-原生作业目录)。新建模型默认应用[112G SerDes 预设](../README.md#求解设置)，无需填写求解参数或提供脚本。其他项可[按步骤填建模参数](../README.md#填写建模参数)，或修改[示例](../model-inputs.example.xml)后另存为 `model-inputs.xml`，点「导入建模配置」。点「导入叠层 XML」另选对应板厂文件。审模后再用独立的[优化配置](../../../.agents/skills/hfss-via-optimization/config.example.xml) `config.xml`。

例如，只想做到背钻时，可在「交给 DSH」里发送以下指令。

> 先核对任务和已保存的参数。在副本上核实叠层、信号与地孔主钻、背钻层和残桩，缺项先问我。按授权执行，逐步重开回读并登记实际结果，做到孔径与背钻这一步就停，不求解。

| DSH 原生工具 | 使用方式 |
|---|---|
| `via_workbench_optimize` | 根会话按选定的 `mode` 和 `cases` 调用一次 `dispatch`，仅执行已授权优化计划。另行查询用 `status`。 |
| `via_workbench_opt_worker` | 仅并发优化指定的子会话调用一次，参数为空对象。 |
| `via_workbench_team` | 原生团队的根会话用 dispatch 分派一次，随后用原清单和 status 逐项核对。 |
| `via_workbench_worker` | 原生团队指定的子会话只调用一次，参数为空对象。目标由插件绑定。 |
| `via_workbench_queue({})` | 只读本机配额、占用、等待原因及 JobQueue 最近对账状态。无参数，不连接远端，不派发作业。 |
| `via_workbench_cases` | 手动分派时总控用 list 列出任务。子 Agent 使用 claim 认领，核对回执后用 release 交还。 |
| `via_workbench_status` | 读取当前任务的 `id`、`revision`、`dag.currentStep`、配置、出发版、保留版、最近可比结果、在途作业和余下观察轮数。空记录库只返回任务列表和版本号。 |
| `via_workbench_build` | 用户要求完成初始建模且 `nativePlan.available` 为真时，在同一会话传入状态中的 `id`、`revision`、`modelInputHash`。一次调用，核对返回的 `model`、`report` 和 DAG。只到 Validate。遇到异常先重读状态。 |
| `via_workbench_update` | 同一 Agent 先读取，核对授权和工程证据，再把含 `id`、`revision`、`action` 等字段的 JSON **字符串**传给 `event`。可登记 `note`、`step`、`prepare`、`submit`、`abort`、`record`。详见[事件字段](../README.md#工作台与-codex-共用记录)。 |

助手以当前建模步骤为准，读取 `modelInputs` 与 `stackupFile`，按 `modelPlan.issues` 核对缺项。已填写参数时，登记建模 `step` 必须附状态返回的 `modelInputHash`。输入就绪只表示资料齐全。实际进度以原生回读记录为准。旧任务无建模输入时仍可登记已有回读。

裁剪重开回读和摘要校验通过后自动完成第 1 步，直接进入叠层。刚裁完可点「调整裁剪范围与线宽」，重新确认后再裁。第 7 步登记最终 `.aedt` 路径、版本和 Validate 通过证据后才交人工审模。工程师打开该版本检查，点击「审模通过」即可，无需填写姓名或签字。已审模型可直接登记进入配置预检，无需签收依据。确认配置和求解授权仍分别办理。旧版本升级前先在原版登记已发出的外部作业，备份数据目录。

已验证的历史基线可直接登记。新作业先点「准备新基线」或「登记派发计划」，记录授权、版本和依据。恢复会话时先核对计划、实际队列和回执。基线不扣试调预算，试调在绑定回执时扣一轮。取数、重评和中断均不重复扣。

- **JobQueue 托管**　由本机队列工具绑定回执。DSH 不代为授权、绑定、撤回或中断。不明状态只查不重发。结果包取回后交工程师核对，仅成功的真实作业可在复核后登记指标。模拟、失败或取消的作业由工程师核实终态后在工作台记录中断。
- **手动流程**　确已发出才点「登记已提交」，填写外部编号和依据。撤回计划需核实未发出。工作台页面不代为提交或取消外部作业。

试调时登记实铜净变化、层、尺寸、最小间距、上限、Validate 和回读证据。换会话先核对审模周期、保留版与出发版。通过「原判定与重评」核对历史依据。

任务变更、暂停、接手或归档后工具会拒绝旧写入。审模、返工、配置确认、退回和删除任务均由工程师在工作台操作，助手不得代办。团队建模和单案快速建模会打开后台 AEDT 副本，停在 Validate。多案例优化中的真实计划可按授权启动求解。DSH 会话所用模型可以收到工具返回的工程路径、网络名和记录，请按项目要求选择模型及会话。

**[上一步与删除任务](../README.md#返回上一步或删除任务)**　「上一步」「下一步」可切换建模表单。确认退回已完成步骤后从该步重做，保留原参数和历史，AEDT 工程不自动回滚。源板任务退回第 1 步后重新选框。审模、尚未建立基线的优化配置和未派发的试调子步骤也可返回，既有仿真记录和已用预算不变。

任务内点「更多 → 删除任务」，已归档任务也可删除。在途作业须先收尾。默认只删记录，勾选「同时删除本任务目录」还会清理专属 `tasks/<id>/`。共用源板和目录外原件保留。**删除不可撤销**，请先备份。

## Web 版

已使用桌面版的用户可跳过本节。需要命令行 Web 版时，先初始化 `web` profile，再在分发包根目录执行安装。默认使用单独的 `~/.dsh/hfss-via-workbench/web` 记录目录。

```powershell
dsh --version
dsh --profile web --help
python -X utf8 workflows/via-workbench/dsh/install.py install --profile web
python -X utf8 workflows/via-workbench/dsh/install.py check --profile web
dsh --profile web --host 127.0.0.1
```

插件限本机回环地址使用。工作台在首次打开面板或调用原生工具时启动，DSH 退出后子进程随之关闭。无需另启 `start.cmd`。

## 跨机器核对版本

在两台机器上点「过孔优化工作台」旁的版本号，点「复制版本信息」对比。复制内容不含工程名和路径。

| 现象 | 操作 |
|---|---|
| 只有已打开的页面与服务资源不同 | 先保存表单，点「重新加载页面」。 |
| 运行服务与磁盘版本不同 | 完全退出 DSH 再启动。独立版重启启动窗口中的 Python 服务。 |
| 插件与磁盘版本不同、没有版本按钮或没有建模工具 | 先核对实际 profile 和安装器输出，再从目标版本重新安装插件。 |
| 两边各自一致但版本或指纹不同 | 两台机器安装来源不同。在同一分支或同一分发包上更新。 |
| 页面、服务与插件全部一致 | 对比窗口尺寸、左栏或右侧栏、当前项目、任务和 DAG 节点。不同机器的任务记录独立。 |

插件安装时复制 DSH 入口与脚本，另外记下源码路径。请保留完整源码或解压目录。安装器会检查 `serdes_112g.json` 是否存在，后端指纹包含该预设。Git 更新后在原分支根目录执行以下命令，使用配好 PyAEDT 和 PyEDB 的解释器。Web 版改用 `--profile web`。

```powershell
git pull --ff-only
python -X utf8 workflows/via-workbench/dsh/install.py check --profile desktop
python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop
python -X utf8 workflows/via-workbench/dsh/install.py check --profile desktop
```

第一次检查便于定位差异。`installedRoot` 和 `installedPython` 是已安装的实际路径，`service` 是本次安装器的目标配置。安装后确认 `sourceVersion` 与 `installedVersion` 相同、`current` 为真，重新启动 DSH。无需删除 `.dsh` 或清空工作台记录。随后按[快速建模](../README.md#快速建模)操作。

## 更新、卸载与排查

- 升级时先退出 DSH。Git 用户在原目录执行 `git pull --ff-only`，压缩包用户完整解压到新目录。用目标目录的安装器重新执行 `install` 和 `check`。默认沿用已有的记录目录。移动文件、换 Python 环境或缺少插件链接时也可用此方法修复。
- 安装器使用 `DSH_HOME`，未设置时使用 `~/.dsh`。自定义路径时，所有安装、检查和卸载命令都可加 `--home "D:\DSH"`。检测到额外 Skill、同名插件或手工修改时会停止。请先核对发布目录和对应 profile，避免覆盖自定义内容。
- 没看到入口时，确认当前使用的是 `desktop` 还是 `web`，检查 `check` 结果并完全退出再启动。只在本机使用。工作台连接失败时可先点「重新连接」，并核对 `check` 中的 Python 路径、源码位置和记录目录。
- 插件登记在相应 profile 的 `package.json`，安装目录为 `hfss-via-workbench-bundle`。卸载会清理本插件的注册和链接，保留任务记录及其他插件。关掉对应 DSH 实例后运行以下命令，Web 版将 `desktop` 换成 `web`。

```powershell
python -X utf8 workflows/via-workbench/dsh/install.py uninstall --profile desktop
```

开发者可以用 `python -B workflows/via-workbench/dsh/test_install.py` 和 `node --test workflows/via-workbench/dsh/test_host.mjs` 跑临时目录测试。后者需要本机 Node.js，日常使用无需单独安装 Node.js。
