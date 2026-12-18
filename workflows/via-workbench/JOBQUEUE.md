# 1.5 · 并发资源与 JobQueue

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

- `limits` 是工作台准入上限。每项快速建模或托管求解占一个对应类别的名额，并按权重占用共享核数、内存和许可预算。两项求解在默认配置下合计申请 8 核、24 GB、2 个许可单位。额度为调度预算，不代表许可证服务器余量，也不会限制建模进程的实际内存峰值。
- `capacity.sqlite3` 用短事务协调不同宿主。首次排队锁定整批配置，等待及在途项清空后才应用新配置。排队次序供查看，按实际可用资源准入，不保证严格先到先得。快速建模最多等待 5 分钟，获得名额后再次核对归属和参数。
- JobQueue 另做主机和求解器版本选择、节点资源复检及作业调度。当前配额从外发准备至远端终态持续占用，包含远端排队和 `RECONCILING`。远端排队期间不会为同一个意图另找一台机器重复提交。

## 2. 连接已有 JobQueue Master

在同一记录目录创建 `jobqueue.local.json`。将地址替换为实际受信任的服务，局域网可使用受保护的 HTTPS 入口。主机或端口改变后先核实旧实例的未决作业。

```json
{
  "server": "http://127.0.0.1:8000",
  "queue": "normal",
  "solverVersion": "2026.1",
  "timeoutSec": 3600,
  "allowReal": false
}
```

队列可选 `normal`、`high`、`batch`。执行时限为 60 至 86400 秒，不包含排队。默认关闭真实求解。把本人 JobQueue API 令牌通过本机可信方式提供给运行调度命令的进程环境变量 `VIA_JOBQUEUE_TOKEN`。不要放在配置文件、工作台记录、DSH 消息或命令行参数中。只读本机状态无需令牌。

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
- `SUCCEEDED` 后检查退出码、输出文件清单及大小、作业 ID、结果引擎和运行摘要。结果已存在时须与重新取回的内容逐文件一致。只接受预期的 `PROTOTYPE_MOCK` 或 `REAL`。保留远端数据，不调用清除接口。完成后仍需工程师核查实际设计、Sweep、收敛和结果来源，按冻结快照登记指标。没有自动优化循环。

## 5. 恢复和异常

| 现场 | 处理 |
| --- | --- |
| 等待中，尚未发出 | 排除配置、输入或占用问题后再运行。需要撤回时使用 `withdraw --intent <意图>` |
| `DISPATCHING`、`UNKNOWN` 或网络中断 | 重启后先 `sync`。Master 当前无幂等键，找不到作业也不能重投。按唯一名称查最近 500 条 Ansys 作业，超出窗口可用 `sync --intent <意图> --job-id <作业号>`。人工核实所有提交端与原队列均未发出后，才可加 `--confirmed-unsent` 撤回 |
| `RECONCILING` | 保留占用，由队列管理员核对原 Worker，等原作业恢复或确认终态 |
| 已成功但结果包损坏或缺失 | 保留现场，先恢复原包再 `sync`。若确认无法恢复，工程师可用 `abandon --intent <意图> --job-id <编号> --reason <核查依据>` 再查远端终态并放弃取数，不退预算 |
| 远端失败、取消，或模拟演练已完成 | 核对终态和现场后由工程师在工作台记录中断。DSH 不代办 |
| 建模失联或原生退出不明 | 先核实 Python、AEDT、工程锁和回读。确认已停后使用 `python capacity.py --root <记录目录> --recover-build build-<批次> --id <任务ID> --confirmed-stopped`。只释放该名额，不删工程锁，不杀进程。再依据现场证据处置原任务 |

## 验收范围

本机使用 JobQueue 源码 `0f13f70`、独立数据库、临时回环 Master 和两名 Worker，给两进程分配不同测试主机名。两份合成工程各申请 1 核、1 GB，实际 HTTP 提交两次。故意丢弃一次 POST 返回后重建调度器，通过查询找回同一作业，两个作业执行区间交叠约 4.6 秒，取回两份独立结果，Worker 清理和资源归还通过。此项验证使用显式模拟引擎，未测试跨物理主机网络、实际许可余量或真实电磁求解。

在独立工作目录用 JobQueue 自带的虚拟环境运行以下联测。脚本使用临时数据目录和随机端口，不要求生产令牌。

```powershell
& "$jobqueue\.venv\Scripts\python.exe" -B -X utf8 tests/jobqueue_cluster.py --repo $jobqueue
```

另见 [1.5 实施计划](PLAN-1.5.md) 和 [DSH 团队验收](TEAM-VERIFICATION.md)。
