---
name: hfss-via-optimization
description: 在 HFSS 3D Layout 中优化已审模的 PCB 或封装局部差分过孔。适用于检查优化配置、计算 Anti-pad 上限、用原生 TDR 指导跑道和 NFP 试调、按分段差分回损选版或从历史结果继续。需要从 BRD 选网、裁剪、补孔或建端口时先做初始建模。
---

# HFSS 3D Layout 差分过孔优化

一次处理已确认的一对 P/N、一个器件端和一个局部模型。**TDR 指导下一步，分段回损决定保留版，插损用于查异常。** 用中文报告。先读[工作流](WORKFLOW.md)，从有证据的最近一步继续。

## 1.9.1 · 每轮双图

按[逐轮曲线](../../../workflows/via-workbench/OPTIMIZATION.md#逐轮曲线)核实入射端和单端端口映射。基线、试调都要保留 SDD11 和 SDD21 双轴图、原生 Diff1 TDR。手工 `record` 时，将队列未提供的文件放在本任务 `directory/measurements/<本轮子目录>/` 下，使用 `channel.s4p` 和 `Diff1_TDR.csv`，随事件传 `plotInputs`，含 `ports` 数组和 `folder` 子目录名。不得用 TDR 标量推造曲线。缺图时从同一已有解补导出，不重投。

## 1.9.0 · 结果与报告

新托管优化按案保留最佳轮的完整作业副本。`storageState=removed` 的轮次只剩记录，不能把曲线摘要当成仍可打开的原文件。待核对的回收不触发重投。TDR 观察轮可从原候选工程继续。工程师可在任务或总控详情点击「导出优化报告」。服务端暂存回收须由工程师在本机授权，助手不得自行删除。

## 1.8.0 · 使用签收工程

以工程师点击「审模通过」时保存的工程和同名 AEDB 为起点。`verification=reviewed` 时，手改版可能已删除网络或精简叠层。按当前签收版核对实际层序、网络、端口、参考面和设置，勿根据旧建模回读恢复删减的内容。原 Validate 记录仅描述生成版。签收后文件再次更改时，先由工程师重新签收。

## 1.6.0 · 多案例优化

用户在「任务总控 → 多案例优化」勾选 1–3 项已授权计划，按[优化说明](../../../workflows/via-workbench/OPTIMIZATION.md)选择「单会话串行」或「子 Agent 并发」。各案独立使用自己的已审模型、候选、授权和预算。本次实测限于单会话串行和一个 JobQueue Worker，原生并发优化待第二台机器上线后再验证。

- **根会话**　收到优化分派指令后，仅调用一次 `via_workbench_optimize({action:"dispatch",mode,cases})`。`cases` 使用草稿中的 ID 和计划起始版本。`serial` 逐案执行，`parallel` 由插件使用原生团队分工。禁止另建子会话、改派、重试、代为签收或授权。工具不可用时停止并报告。
- **指定优化子会话**　仅调用一次 `via_workbench_opt_worker({})`，回报本案结果后停止。两种模式均不追加下方的单案工具调用或手工登记。
- **核对交付**　逐案按 ID 报告模式、回执、试调轮数、保留版、交付证据及异常。模拟结果不可作真实交付。未确认时停止推进。如另行要求查状态，原根会话沿用原 `mode` 和 `cases`，仅将 `action` 改为 `"status"`。

## 1.5.0 · JobQueue 托管

在「任务总控 → 资源与队列」或用 DSH 的 `via_workbench_queue({})` 只读核对本机配额、等待原因、任务 ID、版号、作业号及模式。快速建模与托管求解共用 CPU、内存和许可预算。远端状态以最近一次对账为准。

工程师签收、冻结配置、登记派发意图并确认任务已交还后，按[队列说明](../../../workflows/via-workbench/JOBQUEUE.md)在本机逐项授权、派发和同步。候选版需独立副本及试调回读。助手不读取令牌、不代为授权。用 `via_workbench_status({id})` 核对 `intent` 或 `submission`，发现 `queueManaged=true` 时，不用 `submit` 或 `abort` 代替队列操作。失联先核对，禁止重派，`RECONCILING` 仍占名额。

结果取回后交工程师核对。仅 `queueMode=real` 且 `queueTerminal=SUCCEEDED` 的托管作业可在人工复核后登记指标。模拟、失败、取消均不得评分，核实终态后由工程师在工作台记录中断。不要据队列状态启动下一轮。

## 1.4.0 · DSH 团队交接

「交给 DSH 团队」只做初始建模。用户从根会话开启「智能体团队协作」，在「任务总控」勾选 1–3 项，核对 ID、版本和草稿后自行发送。按 `$hfss-via-opt-initial-modeling` 处理，根会话仅按选定清单调用一次 `via_workbench_team({action:"dispatch",cases})`，指定子会话仅调用一次 `via_workbench_worker({})`，建模到 Validate 即停。

分派后或重启后，回到原根会话用原 `cases` 调用 `via_workbench_team({action:"status",cases})`。逐项核对，只有 `confirmed=true`、原生回执有效且已交还的目标才报待人工审模。缺项、超时或作业未明时只查状态并回报，不重派。原生团队不可用时保留「手动分派」。两种分派都不授权签收、确认配置或启动求解。仅在工程师审模并另行授权后进入对应优化步骤。

## 先看用户要做到哪一步

- 只讨论、检查 XML 配置、计算几何上限或分析已有结果时，按要求交付并停止。没有实际结果时只给待验证的判断。
- 初始模型未经工程师确认或需重裁、改叠层、孔径、背钻、球、端口时，转回初始建模。可用 `$hfss-via-opt-initial-modeling`。工程师已在工作台点击「审模通过」或登记已审模型时，核对版本即可，不再索取签字或签收依据。已有有效授权无需重复索取。
- 修改和求解分别遵循本次授权。只修改副本，仅调 Anti-pad 和 NFP。Validate 通过、配置有效和有剩余轮数都不能单独授权求解。用户暂停时停止派发后续动作。

## 执行顺序

1. **先查配置，再问缺项。** 用 [check_config.py](check_config.py) 检查用户指定的文件。未指定时依次查任务目录、初始工程目录的 `config.xml`。缺少配置时将[示例](config.example.xml)复制到任务目录，命名为 `config.xml`，用文本编辑器填入已确认的值，按 UTF-8 保存。核对模型、端口和工艺后一次问清缺项。每轮重读同一文件，接受中途修改。
2. **求解前先看实际几何。** 按[几何与选层](references/geometry.md)建立候选清单，核实铺铜和有效孔段。由助手提取障碍物，用 [radius_limit.py](radius_limit.py) 分层计算上限。换层处两组 P/N 各画一条跑道再求并集。不要让用户量最大半径。
3. **建立或复用第 0 轮。** 按[取数和判定](references/measurement.md)统一观察端、频率覆盖、原生 Hamming 阶跃 TDR 和时间窗。优先检查主频段最差回损，再处理高频段硬门限。两段都通过后继续看全带。
4. **逐轮试调。** 每轮一个可验证的改动，回读实际差异、Validate、按授权求解。保护回损最佳版，TDR 改善可在试调版上有限续调。使用[工作记录](references/record.md)区分基线、出发版、试调版和保留版。
5. **交付可恢复的版本。** 给出改动、结果、下一步三行简报，附几何尺寸、曲线和证据。说明仍超限的频段与未验证项。插损若有凹陷，提示排查谐振及地孔回流，另列加地孔建议。

随附脚本只做离线预检和距离计算。联系 AEDT、读取结果、改几何时使用官方 PyAEDT-MCP、PyAEDT、PyEDB 或 AEDT 原生接口，按[接口与回读](references/native.md)核实当前版本和实际对象。

## 接口与工作台交接

**手动分派**　每个子 Agent 在 `via_workbench_cases({action:"list"})` 中核对分配的任务 ID 和版本，使用 `via_workbench_cases({action:"claim",id,revision,owner})` 认领一项。之后每次调用 `via_workbench_status({id})` 都显式传 ID，核对 `ownsClaim`、本任务版本、授权和在途回执。手工登记 step 时附执行时的 `stepId=dag.currentStep`。只在本任务副本操作，各案分别核对预算和配置。确认已完成交接后按最新版本调用 `via_workbench_cases({action:"release",id,revision})`。分派不代表审模、配置或求解授权。对状态未明的外部作业停止推进并回报。

首次登记已审模型时，先指定项目名和本机绝对项目目录 `projectPath`，同一项目复用该路径。按当前任务记录的实际目录查配置和保存副本，新任务位于项目下的 `tasks/<id>/`。旧任务沿用原位置，避免在 `.dsh` 里新建 AEDT 工程。

动手前按需查看[优化接口](references/优化接口.md)，区分历史回读和只核对过 SDK 的调用示例。使用 DSH 工作台时，先调用 via_workbench_status 核对当前任务、版本、DAG 节点、暂停状态和授权。仅在证据齐全后用 via_workbench_update 登记。任务或修订号变化时重读，工程师接手或暂停时停止推进。

恢复时区分保留版 best、上一试调版 lastTrial 与本轮出发版 resumeVersion。先核对审模周期 cycleId、当前基线、派发计划 intent、在途 submission 和冻结快照。返工或重建基线后，不能凭同一版号沿用旧重评。

1. 已有可比基线直接 record。试调按方向、预览、回读分别登记 step。第三次除 detail 外带 kind（antiPad 半径或 nfp 直径）、layer、beforeMil、afterMil、limitMil、gapMil、readback、netChanged=true 和 validated=true。尺寸、实测上限和最小铜间距用 mil。首次添加 NFP 的原直径填 0，同半径双圆加桥用 bridge=true 并核实桥下净距。
2. 需要派发时先核实授权，用 prepare(version, detail) 记录计划。发现已有计划或作业时，先查外部队列，禁止重派。基线不扣试调预算，试调绑定回执时只扣一轮。托管作业按上文处理。仅在手动流程中，实际提交后立即用 submit(intentId, version, jobId, detail) 绑定回执。试调取数再用 step，结果用 record。中断用 abort 说明原因，已扣轮数保留。只有核实未派发才可用 notSubmitted=true 撤回计划。按原快照收尾后再确认变更。
3. 以 TDR 续调时，出发版和当前版要有相同 tdrWindow、完整 tdrOffset 和 tdrRipple（Ω），曲线更平坦且偏移受控才标 flatter=true。两版均达标后，换版要有针对当前保留版的 bandEvidence，核对全带、高段和求解波动。最差值不得变差，单段改善、持平或取舍时还需 bandBetter=true。
