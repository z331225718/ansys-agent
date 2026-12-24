---
name: hfss-via-optimization
description: 在 HFSS 3D Layout 中优化已审模的 PCB 或封装局部差分过孔。适用于检查优化配置、计算 Anti-pad 上限、借鉴同板同器件不同出线层的最佳版、用原生 TDR 指导跑道、出线参考地补铜和 NFP 试调、按分段差分回损选版或从历史结果继续。需要从 BRD 选网、裁剪、补孔或建端口时先做初始建模。
---

# HFSS 3D Layout 差分过孔优化

一次处理已确认的一对 P/N、一个器件端和一个局部模型。**TDR 指导下一步，分段回损决定保留版，插损用于查异常。** 用中文报告。先读[工作流](WORKFLOW.md)，从有证据的最近一步继续。

## 选层前定位，试调后反校

先读当前 `autoNext.tdrPlan` 或人工流程的 `tdrPlan`。取实际出发版，优先处理可定位、偏差和起伏大的峰谷，带内也要检查。改模前选定一处，按 `targets[].key` 提交 `tdrFocus`，跳过更突出目标时写明依据。高峰向下调，低谷向上调，禁止用扩窗压峰。未定位或缺原件时先查证据。

每轮读 `lastTrial`，对照本轮目标的前后极值、峰谷差、起伏、平均偏移及另一侧变化。打偏、过补、效果不明或插损凹陷时不按本轮继续同向加量。即使回损使该版获选，也要从实际出发版重新定位。

开窗和 NFP 先按[本案优化记忆与改模前核对](WORKFLOW.md)查候选、锁定目标与整组动作，拿到新任务版本再改模。补参考地按下方走线高阻流程独立核实。缺可信证据按原流程人工核查，禁止事后补锁。纠偏仅由用户独立确认。

**每轮选层或改模前必须运行 [tdr_locate.py](tdr_locate.py) 定位目标峰谷**，包括自动优化和跨层借鉴。先核实激励侧、P/N、参考面、去嵌、零点、时间轴和单位，再按[定位操作与样例](references/tdr-location.md)累计真实路径，用对应版 AEDB 实铜验证候选。缺证不猜层。下列优先级只适用于已定位的低阻。

**试调后必须用同工况出发版与试调版原始全采样曲线反校最大 |ΔZ| 时刻。** 打偏立即记该目标试验无效，修正定位后再选层，不能据此否定整类手段。回损仍按实登记。

## 低阻先调哪里

1. **BGA / Bump 入口低阻，先挖正下方两层。** 从焊盘面向板内或封装内部取紧邻的两个导体层。两层一起做一个候选。按低谷偏差、邻峰和实测响应选步长，邻峰已高时先小步验证。明显低谷且无邻峰风险时可试各自实际可达的最大半径。若最近的同网 GND Via 限制开窗，工艺和回流允许时可挖到该层地孔铜外缘。保护地孔焊盘、孔壁和地连接。地孔确实挡住开窗且工程允许移孔时，可评估小幅外移，按[几何与选层](references/geometry.md)核对整个孔跨。
2. **其次看走线 Pad。** 出线焊盘附近低阻时，在出线层紧邻的上、下各一层优先做跑道，端圆半径比走线 Pad 半径略大，满足实际净距即可。避免两侧直接挖到最大。按配置核对允许的开窗形状。
3. **不要为零点几 dB 的收益持续挖远层。** 入口低谷未改善时，先回查上述位置。转向远层要写明近处已试、已空或受限的证据，以及指向远层的 TDR 和结构依据。小幅回损改善仍按实登记，下一轮方向单独判断。

## 出线高阻先查参考地

每次调整走线 Pad 上下开窗后，对照出发版原生 Diff1 同窗 TDR 和 P/N 的出线投影。**确认出线段高阻来自相邻层挖空使参考地变远时，优先试 [局部补地 Shape](references/ground-patch.md)**。在出线层紧邻的上、下导体层按缺口各补一小块正铜，接回原参考地网。只有一侧缺少参考时只补该侧，双侧一起补铜算一轮。保留孔周必要避空，保护 P/N 和回流，防止浮铜。依据不清先补证据，孔身高阻另评 NFP。

按 `kind=groundPatch` 登记，使用 `perLayer` 分别回读位置、长宽、净增面积、最小间距及接地连通。先保存重开并 Validate，再按授权求解。检查高阻有无回落及是否过补，按分段回损决定保留版。

## 先核对回损正负号

**本工作台的回损用带符号的 SDD11、SDD22 表示，通常为负 dB，数值越小、越负越好。** 各段最差值取最大值，即最接近 0 dB 的反射峰。自动评分先逐频取两端较差值，再取各段最大值。

- 每段先算 `Δ = 本轮最差值 − 对照版最差值`。**Δ < 0 改善，Δ > 0 变差，Δ = 0 持平**。例如 −7.1 → −7.8 dB 改善 0.7 dB，反向才是变差。禁止取绝对值后比较，禁止套用正数回波损耗的方向。
- 改善和达标分开报告。若门限为 ≤ −15 dB，上例虽改善，仍未达标。SDD21 是传输量，不能套用回损的判据。26.56 GHz 标记只供读图，不能代替分段最差值。
- 先写实测现象与调参建议。登记后回读工作台的判定、保留版和下轮出发版，核对与文字是否一致。不得凭预判写死回退或覆盖选版。

## 确认出发版和几何限制

**每轮由 Agent 自主选择调整量，并按工程步进量化下发。** 根据分段回损、同一时间窗内的 Diff1 TDR、前轮响应和各层可用空间，决定改哪里、改什么、改到多少，并说明依据。Anti-pad 调半径，已有 NFP 调直径。参数按原单位自动对齐工程步进：`mil` 对齐 `0.5 mil`，`mm` 对齐 `0.01 mm`（`1 mil = 0.0254 mm` 精确换算校验配置上限与铜间距）；普通提议值用 `ROUND_HALF_UP` 对齐最近网格，安全上限/几何净限用 `ROUND_FLOOR` 向内对齐（绝不向上越界），NFP 功能 Pad 下界用 `ROUND_CEILING` 向内对齐。旧配置含 `stepMil` 时仅输出非阻断 `warnings`（`ready=true`），不拦截旧配置、不写入有效配置快照，运行时统一由 `0.5 mil` / `0.01 mm` 工程步进接管。响应可靠时可按灵敏度预测，临近目标、响应反转或证据不足时缩小改动或换方向。

- 在途作业以本轮 `submission.baseVersion` 或 `intent.baseVersion` 为准。下一轮读最新 `resumeVersion`，观察期内它可以与最佳版不同。上一轮的方向文字只作历史建议，不能据此回退或换版。
- **NFP 最小直径和首次加盘直径均取目标信号孔的功能 Pad 外径。** 从目标工程回读，不能用钻孔直径、旧 NFP 直径或其他案例的尺寸代替，不要求用户填写下限。实测上限或配置上限小于该外径时跳过该候选。
- 最小铜间距量同一物理层上异网铜边之间的最短距离。用实际铜形核对，另查开窗对邻近对象的影响、同网留铜和回流。见[几何与选层](references/geometry.md)。

## 同板跨出线层借鉴

选层前按[同板跨层复用](references/reuse.md)主动查同一板次、器件和界面的历史最佳版。核实对应孔段 P/N 孔心距、拓扑和真实铜形。入口窗口保留物理层，出线挖空保持相对侧别，孔身 NFP 按有效孔深和本案 TDR 推断。用 [reuse_layers.py](reuse_layers.py) 提出候选（保留 `sourceRadiusMil`/`sourceDiameterMil` 原值并附 `gridRadiusMil`/`gridDiameterMil` 网格参考）。照常建立目标案基线，不能借用其它层的结果。没有可靠参考时按原流程继续。

## 登记几何改动

单案 `autoTrial` 调整 NFP 时，随回读证据必填 `padDiameterMil`（功能 Pad 外径按 `ROUND_CEILING` 作为安全下界），取自本次出发版中对应信号孔的功能 Pad 外径。**单位约定**：`unit` 缺省按 `"mil"` 解释与校验（步进 `0.5 mil`）；若参数采用毫米（步进 `0.01 mm`），**必须显式传入 `unit: "mm"`**，切勿漏传——若漏传 `unit`，系统会默认按 `mil` 校验，可能使实际超限的 `mm` 数值被误当作 `mil` 放行并产生错误物理签名。显式传入 `unit: "mm"` 时，同层全部 `*Mil` 数值字段（`beforeMil`、`afterMil`、`proposedMil`、`limitMil`、`gapMil`、`padDiameterMil`）均按 `mm` 解释。XML 冻结配置的上限与最小铜间距仍固定使用 `mil`，运行时自动按 `1 mil = 0.0254 mm` 精确换算校验。先核对 P/N 各自的 Pad。如两极外径不同而拟使用同一直径，须同时满足两极下限和净距。无法核实外径时跳过该候选，不填猜测值。`beforeMil=0` 仅表示原层无 NFP。

改模前先用 [quantize.py](quantize.py) 或 `workflow.quantize_proposal()` 算出合法网格目标（`mil` 按 `0.5 mil`、`mm` 按 `0.01 mm`），按该网格值修改实铜并保存重开回读后，再通过工作台登记 `afterMil`（须与量化目标一致；若用 `mm` 须显式传 `unit: "mm"`），可选留痕原始连续提议 `proposedMil`。实测回读 `beforeMil`/`limitMil`/`gapMil` 保持原精度不篡改；允许非网格 `beforeMil` 首步过渡到最近合法网格点。每轮完整记录 `proposedMil`、`afterMil`、`limitGridMil` 与精确物理 `mm` 签名 `geometrySignature`，防止不同连续提议落入同一网格点重复仿真。历史纯旧记录向后兼容，不重做量化。

### 两层联合开窗怎样登记

`autoTrial`、手工回读 `step` 和候选计划沿用各自原有的任务、版本和证据字段。**两层实际都有改动时**，几何部分按以下方式登记一次。参见[联合开窗示例](references/record.md#联合开窗示例)。

- 顶层传 `kind="antiPad"`、`netChanged=true`、`validated=true`、`readback` 和 `perLayer`。总回读说明入口或出线部位、联合意图和整体验收。若移过地孔，写明孔号、前后坐标与单位、可动范围、各层连通、回流和 DRC 结果。
- `perLayer` 传两个不同实际层的对象。每项均传 `layer`、`beforeMil`、`afterMil`、`limitMil`、`gapMil`、`readback`、`netChanged=true`、`validated=true`，有加桥再传 `bridge=true`，可选传 `proposedMil`（并记录 `limitGridMil` 与精确物理 `mm` 的 `geometrySignature`）。两层分别按工程步进（`mil -> 0.5 mil`、`mm -> 0.01 mm`）先量化后改模，各层分别用实际原半径、重开回读半径、可达上限和异网最小铜间距；`beforeMil`/`limitMil`/`gapMil` 保持原精度不篡改。**单位继承与混用**：`unit` 缺省按 `"mil"` 解释与校验，用 `mm` 时必须显式传 `unit: "mm"`（切勿漏传，否则会被默认按 `mil` 校验并可能误放行且产生错误物理签名；同层全部 `*Mil` 字段均按该单位解释，XML 冻结配置的上限与最小铜间距仍固定为 `mil` 并按 `1 mil = 0.0254 mm` 自动换算）；两层同单位时可在顶层写 `unit` 由省略 `unit` 的子层继承；若两层混用 `mil` 与 `mm`，**必须省略顶层 `unit` 并逐层显式声明 `unit`**（其中 `mm` 子层必传 `unit: "mm"`，`mil` 子层运行时虽可缺省但调用约定要求显式声明以防歧义；顶层与子层 `unit` 冲突会被拒绝）。层名、尺寸、净距和加桥标记只在各层对象内填写，禁止在顶层重复填写或取均值。
- 只有一层产生实铜变化时按单层登记，注明另一层跳过原因。Anti-pad 原半径取该面实际有效避空的正值，显式 void 缺失时核实隐式避空。无法核实时先补证据，不能填零或虚构数值。

## 2.1.0 · 单案连续自动优化

**2.1.3 本机中断**　派发、核验或复核分别用独立短命令执行，返回后结束本次工具调用。不要把派发与长时间等待、轮询循环放在同一命令。运行中分次查询原单。取消聊天或 `UNKNOWN` 只能说明状态需核对。原单进程已退出且工作台提示中断时，若要找回已有结果先按下文核验。若工程师决定结束原单，提示在当前任务点「一键解除中断」。不要代点、清锁或重投。解除后原授权结束，等待新的授权草稿。

**2.1.2 本机原单核验**　仅在本案恢复或连续优化授权内，确认原提交仍在途、`autoNext.action=check`，原样运行 `autoNext.argv`。若返回 `FAILED`，只按返回字段选择一个参数追加一次。`canRecover=true` 用 `--recover`，2.1.1 核验出现 Freq 错误且 `canReprobe=true` 用 `--reprobe`。二者互斥。后续只用原命令查原单。没有许可字段或再次失败时停下，保留回执和日志，复核诊断见 `local-reprobe.log`。禁止 `--dispatch`、重建意图、改回执或重新分析。工程摘要相同无法证明结果已丢失。`SUCCEEDED` 仅表示有可读解，临时 S4P 不用于登记。仅要求核验时报告结果并停止。继续优化须核实收敛、覆盖、端口和同一解的正式曲线。

收到工程师从工作台发送的第 4 至 6 步自动优化授权后，保持同一会话循环至归档，沿用签收版和冻结配置，不逐轮询问。仅查看状态、初始建模和多案例总控不适用此授权。

1. 工作台点击“交接”已绑定的会话直接调用 `via_workbench_status({})`，省略 `handoff`，严禁传 `"{}"` 或空串。仅未绑定且草稿含令牌时，首次按草稿原样传 `handoff`，后续用 `via_workbench_status({})` 复查原任务。单案 `revisionScope=task` 时顶层 `revision` 是任务级 `caseRevision`，不可替换为工作区级 `workspaceRevision`。每次核对 `revisionScope=task`、原任务编号和最新顶层 revision。工程师可以切页或新建任务。交接失效时停止，禁止跟随页面换案、改用 workspaceRevision 或自行认领。事件通过 `via_workbench_update({event:JSON字符串})` 提交，带最新顶层 id、revision。独立模式用草稿指定的 sync.py。执行前和回执后均回读，核对签收版本、冻结配置、周期、模式和权限。先在独立副本核实实际 design、setup、sweep，按授权草稿补齐并发送一次 `autoStart`。已有自动流程只续办原 runId。收到重复请求、超时或意外断开时先查状态，禁止重发旧事件。
2. 只按 `autoNext` 操作。dispatch / check 时核实参数指向本机安装的 local_solve.py 或 via_queue.py 和本案，按 argv 参数数组执行，不拼接 shell 命令。首次先查，只有 PREPARED 或 WAITING 且本轮仍授权时追加 `--dispatch`。提交由脚本绑定，不另做 submit。对运行中作业每隔 15–60 秒查询原单，直至明确终态。不得全局调度、复制令牌或切换求解端。失败、状态不明、暂停、接手或授权变化即停下，保留作业与证据。
3. SUCCEEDED 后先核实指定解与收敛，队列还须 fetched。按[原生取数](references/measurement.md)在同一解核实端口顺序、扫频、TDR 工况和时间窗，检查插损凹陷与回流。仅读求解副本，避免重新保存或改动结果文件。队列缺少的曲线或本机曲线导出到 autoNext.measurements 下的 channel.s4p 和 Diff1_TDR.csv。试调轮先按上文完成反校，再用 `autoRecord` 提交 autoNext 指定的实际依据。回损和 TDR 值由工作台从曲线计算。缺证据先从原解补取，禁止重新派发或用模拟曲线填补。
4. autoTrial 时先看 `autoNext.references` 中的同板历史线索，按上面的跨层规则核验，再对照本案最佳版、出发版和最近轮次，运行 tdr_locate.py 并核实实铜后选方向。补参考地时先查 `autoNext.groundPatch`，按补铜规则调用 `ground_patch_edb.candidate` 创建副本，勿提前占用版号目录。其他操作仅复制本案 baseEntry 的 .aedt 和同名 .aedb 到 candidates/新版号 下，版号用英文字母、数字、下划线或短横线。用官方原生接口验证一个假设，逐层量实铜和间距、保存重开并 Validate，关闭后按 autoNext 字段登记 `autoTrial`。两层联合开窗按上文的 `perLayer` 一次登记。确认新意图后回到第 2 项。达标或用尽预算后自动归档。仅在确认无可行调整时才可用 `autoFinish` 提交实测限制和停止原因，缺数据或工具报错不能作为提前归档理由。
5. done 时汇报最佳版、指标、与目标的差距和证据位置。stop 时停止派发。此流程不用下文的逐项手动授权、prepare、submit 或手填 record。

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

## 1.5.0 · 手动流程的 JobQueue 托管

在「任务总控 → 资源与队列」或用 DSH 的 `via_workbench_queue({})` 只读核对本机配额、等待原因、任务 ID、版号、作业号及模式。快速建模与托管求解共用 CPU、内存和许可预算。远端状态以最近一次对账为准。

工程师签收、冻结配置、登记派发意图并确认任务已交还后，按[队列说明](../../../workflows/via-workbench/JOBQUEUE.md)在本机逐项授权、派发和同步。候选版需独立副本及试调回读。助手不读取令牌、不代为授权。用 `via_workbench_status({id})` 核对 `intent` 或 `submission`，发现 `queueManaged=true` 时，不用 `submit` 或 `abort` 代替队列操作。失联先核对，禁止重派，`RECONCILING` 仍占名额。

结果取回后交工程师核对。仅 `queueMode=real` 且 `queueTerminal=SUCCEEDED` 的托管作业可在人工复核后登记指标。模拟、失败、取消均不得评分，核实终态后由工程师在工作台记录中断。不要据队列状态启动下一轮。

## 1.4.0 · DSH 团队交接

「交给 DSH 团队」只做初始建模。用户从根会话开启「智能体团队协作」，在「任务总控」勾选 1–3 项，核对 ID、版本和草稿后自行发送。按 `$hfss-via-opt-initial-modeling` 处理，根会话仅按选定清单调用一次 `via_workbench_team({action:"dispatch",cases})`，指定子会话仅调用一次 `via_workbench_worker({})`，建模到 Validate 即停。

分派后或重启后，回到原根会话用原 `cases` 调用 `via_workbench_team({action:"status",cases})`。逐项核对，只有 `confirmed=true`、原生回执有效且已交还的目标才报待人工审模。缺项、超时或作业未明时只查状态并回报，不重派。原生团队不可用时保留「手动分派」。两种分派都不授权签收、确认配置或启动求解。仅在工程师审模并另行授权后进入对应优化步骤。

## 先看用户要做到哪一步

- 只讨论、检查 XML 配置、计算几何上限或分析已有结果时，按要求交付并停止。没有实际结果时只给待验证的判断。
- 初始模型未经工程师确认或需重裁、改叠层、孔径、背钻、球、端口时，转回初始建模。可用 `$hfss-via-opt-initial-modeling`。工程师已在工作台点击「审模通过」或登记已审模型时，核对版本即可，不再索取签字或签收依据。已有有效授权无需重复索取。
- 修改和求解分别遵循本次授权。只修改副本，按配置调整 Anti-pad、NFP 或出线参考地补铜。移动地孔须在工程允许的范围内，信号孔固定。Validate 通过、配置有效和有剩余轮数都不能单独授权求解。用户暂停时停止派发后续动作。

## 执行顺序

1. **先查配置，再问缺项。** 用 [check_config.py](check_config.py) 检查用户指定的文件。未指定时依次查任务目录、初始工程目录的 `config.xml`。缺少配置时将[示例](config.example.xml)复制到任务目录，命名为 `config.xml`，用文本编辑器填入已确认的值，按 UTF-8 保存。核对模型、端口和工艺后一次问清缺项。每轮重读同一文件，接受中途修改。
2. **求解前先看实际几何。** 按[几何与选层](references/geometry.md)建立候选清单，核实铺铜和有效孔段。由助手提取障碍物，用 [radius_limit.py](radius_limit.py) 分层计算上限。换层处两组 P/N 各画一条跑道再求并集。不要让用户量最大半径。
3. **建立或复用第 0 轮。** 按[取数和判定](references/measurement.md)统一观察端、频率覆盖、原生 Hamming 阶跃 TDR 和时间窗。优先检查主频段最差回损，再处理高频段硬门限。两段都通过后继续看全带。
4. **逐轮试调。** 每轮验证一个假设。入口两层联合开窗或走线 Pad 上下两层联合开窗各算一个假设，分轮验证。回读实际差异、Validate、按授权求解。保护回损最佳版，TDR 改善可在试调版上有限续调。使用[工作记录](references/record.md)区分基线、出发版、试调版和保留版。
5. **交付可恢复的版本。** 给出改动、结果、下一步三行简报，附几何尺寸、曲线和证据。说明仍超限的频段与未验证项。插损若有凹陷，提示排查谐振及地孔回流，另列加地孔建议。

随附脚本只做离线预检、距离计算、TDR 定位与反校、跨层候选映射。联系 AEDT、读取结果、改几何时使用官方 PyAEDT-MCP、PyAEDT、PyEDB 或 AEDT 原生接口，按[接口与回读](references/native.md)核实当前版本和实际对象。

## 手动流程的接口与工作台交接

**手动分派**　每个子 Agent 在 `via_workbench_cases({action:"list"})` 中核对分配的任务 ID 和版本，使用 `via_workbench_cases({action:"claim",id,revision,owner})` 认领一项。之后每次调用 `via_workbench_status({id})` 都显式传 ID，核对 `ownsClaim`、本任务版本、授权和在途回执。手工登记 step 时附执行时的 `stepId=dag.currentStep`。只在本任务副本操作，各案分别核对预算和配置。确认已完成交接后按最新版本调用 `via_workbench_cases({action:"release",id,revision})`。分派不代表审模、配置或求解授权。对状态未明的外部作业停止推进并回报。

首次登记已审模型时，先指定项目名和本机绝对项目目录 `projectPath`，新任务必须使用用户填写的任务名，创建后不能修改。同一项目复用该路径。按当前任务记录的实际目录查配置和保存副本，新任务位于项目下的 `tasks/<任务名称>/`。旧任务沿用原位置，避免在 `.dsh` 里新建 AEDT 工程。

动手前按需查看[优化接口](references/优化接口.md)，区分历史回读和只核对过 SDK 的调用示例。使用 DSH 工作台时，先调用 via_workbench_status 核对当前任务、版本、DAG 节点、暂停状态和授权。仅在证据齐全后用 via_workbench_update 登记。任务或修订号变化时重读，工程师接手或暂停时停止推进。

恢复时区分保留版 best、上一试调版 lastTrial 与本轮出发版 resumeVersion。先核对审模周期 cycleId、当前基线、派发计划 intent、在途 submission 和冻结快照。返工或重建基线后，不能凭同一版号沿用旧重评。

1. 已有可比基线直接 record。试调按方向、预览、回读分别登记 step。第三次带 detail，联合开窗按上文传 perLayer。补铜按[专用字段](references/ground-patch.md)登记，坐标用 mm，长宽和净距用 mil。单层开窗或加盘带 kind（antiPad 半径或 nfp 直径）、layer、beforeMil、afterMil、limitMil、gapMil、readback、netChanged=true 和 validated=true（新 NFP 必填 padDiameterMil）。`unit` 缺省按 `"mil"` 解释与校验（步进 `0.5 mil`）；若采用毫米（步进 `0.01 mm`），必须显式传 `unit: "mm"`，切勿漏传（否则会默认按 `mil` 校验，可能使实际超限的 `mm` 数值被误当作 `mil` 放行并产生错误物理签名），此时同层全部 `*Mil` 字段（`beforeMil`/`afterMil`/`proposedMil`/`limitMil`/`gapMil`/`padDiameterMil`）均按 `mm` 解释；联合开窗同单位时可在顶层声明 `unit` 由缺省子层继承，混用 `mil` 与 `mm` 时必须省略顶层 `unit` 并逐层显式声明 `unit`（`mm` 子层必传 `unit: "mm"`，`mil` 子层运行时虽可缺省但调用约定要求显式声明以防歧义，顶层与子层 `unit` 冲突则拒绝）；XML 冻结配置的上限与最小铜间距固定为 `mil`，运行时自动按 `1 mil = 0.0254 mm` 精确换算。实测回读（beforeMil/limitMil/gapMil）保留原精度不篡改，允许非网格 beforeMil 首步过渡到最近合法网格点。先用 quantize.py / workflow.quantize_proposal() 按原单位对齐工程步进（mil→0.5 mil、mm→0.01 mm；普通提议 ROUND_HALF_UP，上限净限 ROUND_FLOOR，下界 ROUND_CEILING），改模回读后再登记与量化目标一致的 afterMil，可选传 proposedMil 留痕原始提议，工作台记录 limitGridMil 与精确物理 mm 签名 geometrySignature 用于去重。历史旧记录向后兼容，不重做量化。首次添加 NFP 的原直径填 0，同半径双圆加桥用 bridge=true 并核实桥下净距。
2. 需要派发时先核实授权，用 prepare(version, detail) 记录计划。发现已有计划或作业时，先查外部队列，禁止重派。基线不扣试调预算，试调绑定回执时只扣一轮。托管作业按上文处理。仅在手动流程中，实际提交后立即用 submit(intentId, version, jobId, detail) 绑定回执。试调取数再用 step，结果用 record。中断用 abort 说明原因，已扣轮数保留。只有核实未派发才可用 notSubmitted=true 撤回计划。按原快照收尾后再确认变更。
3. 以 TDR 续调时，出发版和当前版要有相同 tdrWindow、完整 tdrOffset 和 tdrRipple（Ω），曲线更平坦且偏移受控才标 flatter=true。两版均达标后，换版要有针对当前保留版的 bandEvidence，核对全带、高段和求解波动。最差值不得变差，单段改善、持平或取舍时还需 bandBetter=true。
