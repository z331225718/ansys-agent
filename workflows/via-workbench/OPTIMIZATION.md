# 多案例优化

在 DSH 打开「过孔优化 → 任务总控 → 多案例优化」。每批选择 1 至 3 项已授权计划，按勾选顺序生成草稿，核对任务 ID、起始版本与模式后由根会话发送一次。

| 入口 | Agent 占用 | 实际执行 |
| --- | --- | --- |
| 单会话串行 | 一个根会话，不访问 Team 服务或创建子会话 | 依次执行各案。完整核对上一个案例的所有作业，确认安全收尾后再启动下一个。适用于只有一个 Agent 名额的服务器 |
| 子 Agent 并发 | 一个根会话，每案一个原生子会话 | 要求启用 DSH Team 且容量足够。并发上限还受本机预算与 JobQueue 调度约束。名额不足时不自动改派，可核对就绪清单后改用串行 |

单会话串行只限制本批任务。若整台工作台也只允许一个远端作业，在所有在途作业收尾后将记录目录的 `capacity.local.json` 设置为 `{"limits":{"solve":1}}`。多个独立记录目录、旧版服务和其他用户各自的预算不能相互约束。

## 在隔离工作台演练

以下示例在发布包的 `workflows/via-workbench` 目录执行。需要已装好虚拟环境的 JobQueue 源码。示例只读该源码，创建独立的临时 Master、单个 Worker 和全新合成工程目录。不要指向生产库。

```powershell
$jq = 'D:\code\jobqueue'
$lab = Join-Path $env:TEMP ("via-" + [guid]::NewGuid())
& "$jq\.venv\Scripts\python.exe" -B -X utf8 tests/optimization_lab.py --repo $jq --dir $lab --serial-only
```

1. 看到 `ready` 后，保持实验进程运行。用另一窗口在 DSH 退出时按[安装说明](dsh/README.md)把插件的 `--data-dir` 指向 `$lab/workbench`，保留原安装路径和参数以便恢复。验收库内是 C 和 D 两项模拟计划。
2. 打开新的 DSH 根会话。勾选 C、D，点「单会话串行」，核对草稿只用一次 `via_workbench_optimize` 和 `mode:"serial"`。不需要打开智能体团队。发送后观察 DSH 工具回执与资源面板。只在原根会话用同一清单、相同模式和 `action:"status"` 复查。超时、会话取消或回执不明时不要再次 dispatch。
3. `lab-report.json` 核查执行者与根会话相等、四个工程与曲线的摘要互异、C 收尾后才提交 D、每案仅扣一轮、候选优于基线及资源释放。指令发起端另由桌面工具回执核对。生成空文件 `$lab/stop` 正常关闭实验，退出 DSH 后恢复正式目录。
4. 如只测试后端，可加 `--auto`。这种模式自行驱动请求，不证明 DSH 会话已执行。去掉 `--serial-only` 的本机实验另含两个逻辑节点与并发组，不能证明跨机链路。本轮只安排串行桌面验收。

实验引擎为 `PROTOTYPE_MOCK`。测试 Worker 依输入半径和孔距生成合成 Touchstone 文件，仍走 JobQueue 上传、派单、执行、回传和清理。模拟计划仅接受带 `synthetic:true` 的配对 JSON 测试文件，不登记正式结果或替代真实工程。

## 准备真实案例

先按 [JobQueue 配置](JOBQUEUE.md#使用配置面板)连接受信任服务。可由当前 Windows 用户在本机加密保存令牌。DSH 不提供逐案授权、任意工程路径或任意求解命令入口。各案应在新一轮的第 0 轮之前，具备已签收且已关闭的工程、冻结配置、完整 P/N 和验证过的端口顺序，无认领、试调或在途意图。已进入试调的历史工程继续使用原工作流，禁止直接重置预算。

工程师在本机准备独立候选副本与计划文件。下例仅示意字段，尺寸、限值、方向和证据须来自实际回读。每个 `entry` 必须位于本案 `candidates/<版号>/`，具有同名 .aedb。每项标明基于哪个可恢复版本，候选按顺序筛选，只执行出发版匹配的下一项。工作台不会自行创建未经验证的几何。设计和 Setup 需与工作台一致。实际作业须在返回包中包含唯一一份可核验的 .s4p。

```json
{
  "mode":"real", "design":"Design1", "setup":"Setup1", "reviewed":true,
  "ports":[1,2,3,4],
  "candidates":[{
    "version":"R2", "baseVersion":"R1",
    "entry":"D:/ViaProject/tasks/本案ID/candidates/R2/model.aedt",
    "kind":"antiPad", "layer":"L2", "beforeMil":8, "afterMil":9,
    "limitMil":10, "gapMil":4, "netChanged":true, "validated":true,
    "direction":"替换为本案方向依据", "preview":"替换为几何预览记录",
    "detail":"替换为具体修改依据", "readback":"替换为实铜回读和校验记录"
  }]
}
```

依次核对签收版、冻结 XML、工程文件清单、频率覆盖以及本轮预算。CLI 参数使用任务列表里的完整 ID 和当前任务版本。真实求解要求本机 `allowReal:true`，并在每案确认后显式传入 `--authorize-solve`。只有授权的工程包可发送至已确认的队列地址。若启用外部工程配置，在子命令前同时传与工作台一致的 `--project-root`。

```powershell
$root = 'D:\ViaRecords'
python -X utf8 optimizer.py --root $root authorize --id $id --revision $revision --plan plan.json --authorize-solve
python -X utf8 optimizer.py --root $root watch
```

`watch` 每两秒推进已由 DSH 请求的计划，按 Ctrl+C 仅停止轮询。也可以在「任务总控 → JobQueue 配置」中启动或停止优化调度，二者选一种即可。重新启动可继续对账。单次推进用 `tick`。未发出的任务不占试调预算，基线免费，候选在绑定远端作业号时计入一次。每个意图先保存外发状态再提交，回执丢失不自动重发。

## 优化结果与报告

从 1.9.0 起，工作台按案例、审模周期和可比较的轮次保留最佳结果。合成计划独立比较，不能用于工程交付。旧计划、升级前的作业和外部手工保存的仿真文件不追溯清理。

1. 新计划及新入队的手工托管真实作业先取回并校验完整结果。工程师复核、登记真实作业后，工作台先保存本轮判定和回执，再回收本机落选轮的 `jobqueue/<intentId>/input.zip` 和 `result/`。新版本胜出时回收原最佳轮。最佳版保留两部分，可据此核对完整输入和输出。
2. 签收模型、候选工程和源板保持原样。观察轮即使落选，仍可从候选源工程继续。待复核、提交状态不明、取数失败和中断作业保留现场。**峰值空间**仍须容纳最佳版、在途作业、待复核副本和解包临时文件，并发时按作业数预留。
3. 在「任务总控 → 多案例优化 → 详情」查看各轮保留状态。被占用的文件会在后续轮询重试。结果被修改、目录含链接、无法核实最佳版时保留现场。可用 `optimizer.py --root $root tick` 继续已有计划的轮询，手工队列可用 `via_queue.py --root $root sync`。清理异常不会重投作业。
4. 在单案的「更多」菜单或总控计划详情点击「导出优化报告」。离线 HTML 汇总最佳版、相对基线的变化、分段回损趋势、逐轮调参和判定、已登记的 TDR、重评、中断及回收统计。可在浏览器按 Ctrl+P 另存为 PDF。报告含任务、网络名和人工说明，外发前请检查。原「导出记录」仍可下载 JSON。
5. 报告可在优化途中导出，只统计当时已评分的轮次。已回收轮次可凭指标和摘要复核判定，无法从报告还原原始曲线或场数据。门限重评若选中已回收的轮次，交付前请核对已有备份或另行授权重新取得结果。

### 可选的 JobQueue 服务器暂存回收

默认仅清本机。如需服务器也只保留最佳轮结果，在**新计划授权时**追加 `--purge-nonbest-staging`。例如，在已明确允许本案真实求解和服务端清理后使用下列命令。

```powershell
python -X utf8 optimizer.py --root $root authorize --id $id --revision $revision --plan plan.json --authorize-solve --purge-nonbest-staging
```

这会在本机回收成功后，核对原服务器、提交账号、作业号、创建时间、输入及输出清单，再调用 `ack_return` 确认交付并删除该轮服务器暂存的 `result.zip`。**此操作不可撤销。** 只适用于本计划的上传作业。不会触碰其他用户作业、最佳轮或服务器其他工程。旧服务缺少必要字段、网络中断或回执不完整时显示「待核对」，请按原作业号核查交付记录，不自动重复请求。

## 复核、交付与恢复

- 本机 `status` 查看清单，`details --id <ID>` 查看计划、原始意图、曲线摘要、工程摘要和待人工核对项。按 `resultStorage` 核对文件是否仍保留。最佳版证据位于记录目录 `jobqueue/<intentId>/input.zip` 和 `result/`，勿覆盖签收版。
- 顺序为输入 P、输入 N、输出 P、输出 N。逐频取两端差分回损 SDD11、SDD22 中较差值，按冻结配置取两段最大 dB 值。分界频点同时计入两段。两端最差值与人工指定单一观察端口的结果不能直接比较。检查扫频间隔、窄峰、差分端口、收敛与参考阻抗。选版先主段再高段，两段达标、预算用尽或没有匹配候选时停止。保留改动、工程、曲线、条件、决策和停止原因。未达标的完成状态只表示本次计划已收尾。
- 真实作业每轮停在「等待工程师复核」。按 `details` 核对 `awaitReview`，准备本次 JSON 证据，填写 `runId`、整数 `jobId`、`curveHash`、布尔 `verified`、`converged`、`dip`、`tdrWindow`、数值 `tdrOffset` 和 `tdrRipple`（Ω）、`evidence`、`result`、`direction`。确认后用 `review --id <ID> --run-id <计划编号> --evidence review.json`。若有插损异常须查谐振与回流。未收回有效曲线、摘要不符或证据不全不会自动记为通过。
- 任务暂停后停止新派发，对已发作业继续查询，恢复前不进入下一轮。尚未启动的计划在人工介入后撤销，按最新版本重新授权。对已阻塞的计划先按[队列恢复说明](JOBQUEUE.md)核实远端和工程，排除原因后用 `retry --id <ID> --run-id <计划编号>` 续查同一意图。未收尾作业不得强制释放或重派。
- 必须放弃时，先核实并收尾在途作业，再用 `stop --id <ID> --run-id <计划编号> --reason <依据>`。原预算不退。DSH 等待上限为每案 60 分钟。发生超时、中断或原生 Team 任务不一致时只核对原会话和工作台，不补发已提交的任务。串行批次中尚未启动的后续项可在前案安全收尾后单独选择。

另见 [1.6 计划](PLAN-1.6.md)。
