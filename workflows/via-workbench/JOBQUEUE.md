# 并发资源与 JobQueue

## 使用配置面板

1.7.0 起，进入「过孔优化 → 任务总控 → JobQueue 配置」，或展开「资源与队列 → 配置与测试」。尚未创建任务时也能配置。

1. **连接服务器**。填写 JobQueue Master 的完整地址，例如 `https://queue.example.com:8443`。地址只含协议、主机和端口，不带 `/api`、账号或参数。远端部署请换成工作台能访问的服务器地址。优先使用 HTTPS，HTTP 会明文传输令牌。将令牌填进面板的 API Token 输入框，切勿粘贴到 DSH 对话中。
2. **测试连接**。工作台向当前地址发送一次带令牌的 `GET /api/workers`，不保存输入、不提交工程。列表按在线优先显示最多 50 台，列出调度核数、总内存及可识别的 Ansys 版本。在线台数统计全部 Worker。在线不保证资源或许可证当前空闲。若收到 401 或 403，核对令牌和查看 Worker 的权限。
3. **保存配置**。选择队列、Ansys 版本和时限，展开「本机并发预算」可编辑建模与求解并发、共享容量和每项需求。默认关闭真实求解，即使启用也仍须工程师逐案授权。保存只更新当前工作台记录目录。配置已被其他窗口修改时，重新打开面板再操作。
4. **按需启动优化调度**。保存令牌后点「启动调度」，核对目标服务器再点「确认启动」。这一步相当于 `optimizer.py watch`，每两秒推进本记录目录内已授权且已由 DSH 分派的优化计划，包括后续分派项。模拟也会上传工程副本。工程师仍需先按[优化计划说明](OPTIMIZATION.md)授权。普通手工入队的作业仍由 `via_queue.py` 管理。
5. **停止调度**。点「停止调度」后等待当前轮询收尾，已发出的远端作业会继续。关闭配置面板不会停止调度，退出工作台服务后需手动重新开启。调度期间请先停再修改配置。有未收尾作业或未结算优化授权时只能更新原服务器的令牌，另有资源占用时也无法更改预算。

### 凭据与旧版兼容

- 保存时使用 Windows 当前用户 DPAPI 加密，密文文件 `jobqueue.token.local.dpapi` 绑定记录目录及服务器地址。面板只显示是否已保存。原地址留空沿用令牌，勾选「清除已存令牌」并保存即可移除。更换服务器会清除旧令牌，请重新输入。换电脑、换用户或迁移记录目录后也应重新输入。不能加密时可临时测试连接，不支持明文保存。
- 面板测试连接和内置优化调度不会读取环境令牌。命令行优先使用同一服务器的已存凭据。旧手写配置仍可用 `VIA_JOBQUEUE_TOKEN`。首次用面板设置服务器、更换地址或清除已存令牌后，若命令行继续用环境令牌，须同时设置 `VIA_JOBQUEUE_SERVER` 为对应 Master 完整地址。不要将凭据文件和环境变量提交到仓库。

在 DSH 中打开「过孔优化 → 任务总控 → 资源与队列」。面板显示本机预算、当前占用、等待原因、未收尾作业和最近 20 条已结束记录。总控也可以调用 `via_workbench_queue({})`。面板每 5 秒同步本机记录，远端状态以队列工具最近一次对账为准。

例如有三份可建模的任务，DSH 可以为三项分别创建子会话。按默认预算同时最多两项进入原生建模，第三项等待容量。求解需要单独授权。没有 JobQueue 配置时，仍可完成建模、重开和 Validate。

## 1. 共用一份记录和预算

在含有 `workbench.json` 的记录目录放置以下可选文件。独立版和 DSH 若要共享预算，须使用同一个记录目录，并都升级到 1.5。升级前停派并保存记录目录副本。不同记录目录有独立账本，旧服务、手工启动的 AEDT 和其他用户的作业不受本池限制。

`capacity.local.json` 的默认值如下。可以只覆盖需要调整的正整数字段。先核对本机内存、实际许可和调度节点条件。

```json
{
  "limits": {"build": 2, "solve": 2, "cores": 8, "memoryGB": 24, "licenses": 2},
  "build": {"cores": 2, "memoryGB": 4, "licenses": 1},
  "solve": {"cores": 4, "memoryGB": 12, "licenses": 1}
}
```

- `limits` 是工作台准入上限。每项快速建模或托管求解占一个对应类别的名额；**建模优先**：CPU、内存申报按同类核算，求解申报的峰值不阻挡建模（例如求解申报 64 核 / 1381 GB 时，2 核 / 4 GB 建模仍可准入）；并发数、许可跨类共享，求解仍按在途建模与求解的全部申报核对。两项求解在默认配置下合计申请 8 核、24 GB、2 个许可单位。额度为调度预算，不代表许可证服务器余量，也不会限制建模进程的实际内存峰值。
- `capacity.sqlite3` 用短事务协调不同宿主。自 2.1.11 起预算不再随首批请求固化：修改 `capacity.local.json` 或配置面板即时用于后续准入和状态显示，有排队/占用时也可调整且不会终止在途作业。旧账本行继续沿用，无需清空。排队次序供查看，按实际准入资源计算，不保证严格先到先得。快速建模最多等待 5 分钟，获得名额后再次核对归属和参数。
- JobQueue 另做主机和求解器版本选择、节点资源复检及作业调度。当前配额从外发准备至远端终态持续占用，包含远端排队和 `RECONCILING`。远端排队期间不会为同一个意图另找一台机器重复提交。

## 2. 连接已有 JobQueue Master

也可在同一记录目录手工创建 `jobqueue.local.json`。将地址替换为实际受信任的服务，局域网可使用受保护的 HTTPS 入口。主机或端口改变后先核实旧实例的未决作业。

```json
{
  "server": "http://127.0.0.1:8000",
  "queue": "normal",
  "solverVersion": "2026.1",
  "timeoutSec": 3600,
  "allowReal": false
}
```

队列可选 `normal`、`high`、`batch`。执行时限为 60 至 86400 秒，不包含排队。默认关闭真实求解。按[凭据与旧版兼容](#凭据与旧版兼容)提供令牌。不要把明文令牌放在配置文件、工作台记录、DSH 消息或命令行参数中。只读本机状态无需令牌。

## 3. 先确认，再逐案入队

1. 由工程师审模、确认设计和 Setup、冻结正式配置。候选需先按工作流完成方向、预览、修改与 Validate 回读。在工作台或原有 DSH 工具登记 `prepare`，只生成派发意图。若子会话持有任务，先交还。
2. 进入分发包的 `workflows/via-workbench`。用下列命令核对 `prepared` 内的本案 `id`、`revision`、`intentId` 和 `version`。交还会改变本案版本，请使用交还后的值。若使用外部工程同目录的配置，在子命令前传与工作台一致的 `--project-root`。
3. 基线必须选签收原版。候选工程须位于该任务的 `candidates/<版号>/` 目录。先关闭工程，给出 .aedt 绝对路径。只封包该文件和同名 .aedb，不能含链接、锁或队列保留文件。每个意图独立存放 `jobqueue/<intentId>/input.zip` 和 `result/`。使用 upload 模式，运行调度时会向指定 Master 传输工程副本，模拟模式也会上传。不要拿未获准的工程做演示。

```powershell
$root = 'D:\ViaRecords'
python -X utf8 via_queue.py --root $root status
```

只用隔离测试库和合成输入演练时，下面的 `$id` 等参数取自上一步。模拟作业也会登记到当前工作台，候选会扣预算，模拟结果不能评分。

```powershell
python -X utf8 via_queue.py --root $root enqueue --id $id --revision $revision --intent $intent --version $version --entry $entry --mode mock
```

真实作业另需工程师将 `allowReal` 开启，逐项确认后使用 `--mode real --authorize-solve --design <已确认设计> --setup <已确认设置>` 替换上一行的 `--mode mock`。不得传任意命令或用全工程求解代替指定设置。设计和 Setup 仅支持字母、数字、下划线及内部点号和连字符。插件按 [AEDT 2026 R1 批处理语法](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v261/en/PDFs/Twin%20Builder.pdf#page=147) 构造单一 `设计:Nominal:Setup` 选择器，需与工作台已有名称相符。超出范围时先人工核对。

## 4. 执行和对账

```powershell
python -X utf8 via_queue.py --root $root run --watch
```

`enqueue` 只在本机准备。上面的 `run --watch` 才开始派发本目录内**全部已授权的等待作业**，包括运行期间新入队的项。每轮后等待 3 秒，直至全部收尾。按 Ctrl+C 停止轮询不会取消远端作业。只推进一轮可用 `run`。只需查询及取回已发出作业的结果时使用 `sync`，不会提交新作业。命令的非零退出码表示仍有操作错误或待核对项，远端成功与否须逐项查看状态。

- 每个意图的作业名固定为 `via-<intentId>`。发起 POST 前先持久化 `DISPATCHING`。匹配队列地址、名称、输入清单及 SHA-256、设计设置、资源和时限后，才把外部编号与本案绑定。同一实例与作业号只能登记一次。基线不扣试调轮数，候选在绑定提交回执时扣一轮，远端失败也不退回。
- `SUCCEEDED` 后检查退出码、输出文件清单及大小、作业 ID、结果引擎和运行摘要。结果已存在时须与重新取回的内容逐文件一致。只接受预期的 `PROTOTYPE_MOCK` 或 `REAL`。工程师核查实际设计、Sweep、收敛与结果来源，按冻结快照登记指标。手工入队不会自动推进下一轮。
- 1.9.0 起新入队的真实作业在登记评分后按案例保留最佳轮，原始输入包和输出仅在本机工作台托管目录内回收。服务端默认保留。通过 `optimizer.py authorize` 授权的计划另有逐案回收服务端暂存的选项，见[优化结果与报告](OPTIMIZATION.md#优化结果与报告)。

## 5. 恢复和异常

| 现场 | 处理 |
| --- | --- |
| 等待中，尚未发出 | 排除配置、输入或占用问题后再运行。需要撤回时使用 `withdraw --intent <意图>` |
| `DISPATCHING`、`UNKNOWN` 或网络中断 | 重启后先 `sync`。Master 当前无幂等键，找不到作业也不能重投。新版 Master 按 `job_name` 精确过滤后再 `limit`，不再受最近 500 条全局窗口限制；旧版 Master 仍可能只返回最近 500 条 Ansys 作业，未找到时可用 `sync --intent <意图> --job-id <作业号>`。人工核实所有提交端与原队列均未发出后，才可加 `--confirmed-unsent` 撤回 |
| `RECONCILING` | 保留占用，由队列管理员核对原 Worker，等原作业恢复或确认终态 |
| 已成功但结果包损坏或缺失 | 保留现场，先恢复原包再 `sync`。若确认无法恢复，工程师可用 `abandon --intent <意图> --job-id <编号> --reason <核查依据>` 再查远端终态并放弃取数，不退预算 |
| 远端失败、取消，或模拟演练已完成 | 核对终态和现场后由工程师在工作台记录中断。DSH 不代办 |
| 建模失联或原生退出不明 | 先核实 Python、AEDT、工程锁和回读。确认已停后使用 `python capacity.py --root <记录目录> --recover-build build-<批次> --id <任务ID> --confirmed-stopped`。只释放该名额，不删工程锁，不杀进程。再依据现场证据处置原任务 |

## 工作台回执与旧作业

2.1.9 起，工作台与新版 JobQueue Master 共同核验作业提交字段和完成回执。升级工作台前，请**先升级 JobQueue Master** 并完成健康检查，再派发新任务。

### 1. 派发前预检与旧 Master 兼容

- **先查上传接口，再占位派发**　派发前工作台会只读检查 Master 的 `/openapi.json`。若明确发现 `/api/jobs/submit_upload` 缺少 `solver_version`（如旧版 `8274fbf`、`e274d34`），该作业停留在 `WAITING`，不发出 POST、不占用本机名额，并提示升级 Master。
- **禁用 OpenAPI 的实例**　若服务器关闭了 OpenAPI 或代理裁剪了文档，预检不会阻断上传，也不会跳过对账；工作台仍严格按远端实际回执核验全部字段。
- **不推断旧单版本**　旧版 `8274fbf`、`e274d34` 的上传回执缺少 `solver_version`（仅有 13/14 项字段），升级 Master 数据库后历史行的 `solver_version` 仍为空。工作台不会用本机申请版本替远端补值。

### 2. 严格成功回执与异常释放

- **Master 端核验**　新版 Master 对 `solver=ansys`、`submit_mode=upload` 且名称符合 `via-<32位小写十六进制>` 的工作台作业执行严格成功核验：标记 `SUCCEEDED` 前须满足整数 `exit_code=0`、已完成 `STAGE_OUT` 且 `return_status=READY_FOR_DOWNLOAD`、暂存 `result.zip` 完整且路径与大小合法、与 `returned_files` 清单一致、根目录含有效 `_jobqueue_run_summary.json`（作业号、求解器、执行引擎、状态、退出码匹配）且至少含一份非空非 `_jobqueue_` 的求解输出。
- **证据不足即失败并释放算力**　任一核验未通过时，Master 直接记为终态 `FAILED`、释放算力节点的核数与内存，并记录固定错误码 `VIA_RECEIPT_INVALID[<字段>]`（含 `exit_code`、`stage_out`、`archive`、`returned_files`、`summary`、`job_id`、`solver`、`execution_engine`、`status`、`summary_exit_code`、`outputs`）。同一次 `execution_id` 断线重报保持幂等，不重复累计清理计数。工作台按固定错误码展示说明并归还本机名额，禁止重投。
- **结果文件范围**　单案流程允许在 `SUCCEEDED` 后从回传的原生求解结果补导曲线，不强制所有成功作业当场包含 `.s4p`；多案托管 `optimizer.py` 才要求结果包中含唯一 `.s4p`。

### 3. 旧单预览与人工核实（`legacy_receipt.py`）

仅用于**升级前已发出、尚未绑定、远端已成功且仅缺 `solver_version` 的真实旧作业**。工具只读远端，不修改远端状态、不重投、不自动代签。查看帮助：

```powershell
python -X utf8 legacy_receipt.py --help
```

第一步：默认**只预览**，不下载结果、不改写工作台记录：

```powershell
python -X utf8 legacy_receipt.py --root D:\ViaRecords --id <任务ID> --intent <意图ID> --job-id <原作业号>
```

第二步：由工程师查阅原作业 Worker 的原始 AEDT 运行日志确认实际求解器版本后，再追加 `--confirm` 取回并原子登记（`--created-at` 原样取自预览输出，`--evidence` 须同时包含日志来源与实测版本号，且不含凭据；本机申请版本不能代替实测日志）：

```powershell
python -X utf8 legacy_receipt.py --root D:\ViaRecords --id <任务ID> --intent <意图ID> --job-id <原作业号> `
  --confirm --created-at <预览原时间戳> --solver-version 2026.1 `
  --evidence "原作业 Worker 的 AEDT 批处理日志显示 2026.1"
```

## 验收范围

本机使用最新 JobQueue 主控与 2.1.9 工作台，在独立数据库、临时回环 Master 和两名模拟 Worker 上执行隔离联测：

- **并发、丢回执找回与零残留**：两份合成工程各申请 1 核、1 GB，实际 HTTP 提交两次并故意丢弃一次 POST 回执；重建调度器后通过 `job_name` 精确过滤找回原单，两作业并发交叠执行、取回独立结果、Worker 清理及本机/远端资源归还全部通过。
- **异常回执拒绝与释放**：向实启 Master 上报缺退出码及空输出成功回执时，Master 记 `FAILED` 并返回 `VIA_RECEIPT_INVALID[exit_code]` / `VIA_RECEIPT_INVALID[outputs]`，立即释放 Worker 算力；工作台同步后关闭记录、释放本机求解名额并显示明确原因，禁止重投。
- **旧版兼容与人工签收**：隔离测试覆盖旧 Master 缺 `solver_version` 预检拦截（保持 `WAITING` 不发送）、禁用 OpenAPI 时按实际回执核验，以及 `legacy_receipt.py` 预览/确认原子取回与失败回滚。

以上验证均使用显式模拟引擎或隔离测试夹具，未连接生产服务器，未启动真实 AEDT 求解。

在独立工作目录用 JobQueue 自带的虚拟环境运行以下联测。脚本使用临时数据目录和随机端口，不要求生产令牌。

```powershell
& "$jobqueue\.venv\Scripts\python.exe" -B -X utf8 tests/jobqueue_cluster.py --repo $jobqueue
```

另见 [1.5 实施计划](PLAN-1.5.md) 和 [DSH 团队验收](TEAM-VERIFICATION.md)。
