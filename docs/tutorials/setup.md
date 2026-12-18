# DSH 1.6 系列单会话串行演练准备与恢复

只看图解可以跳过本附录。复现演练需要 Windows、已安装 1.6.0、1.6.1、1.6.2、1.7.0、1.7.1、1.7.2、1.7.3、1.7.4、1.8.0、1.9.0、1.9.1 或 2.0.0 过孔优化插件的桌面 DSH、原安装目录和已配置好 `.venv` 的 JobQueue 源码。两案均使用本机合成数据和一个 Worker，无需真实 HFSS 求解或 Team 服务。演练脚本自带调度，请勿另开面板调度。

先确认正式任务已收尾，保存工作并完全退出 DSH。打开两个 PowerShell 窗口，**两边都进入原来安装当前版本时的发布目录**，该目录应包含 `.agents` 和 `workflows`。在窗口 B 激活原来安装插件时的 Python 环境。以下命令针对桌面 profile，若安装时自定义过 `--home`，请在窗口 B 的 `$opts` 里也加上同一参数和路径。

## 窗口 A · 启动隔离队列

把第一行改为本机 JobQueue 源码目录。脚本会生成全新目录，准备两个模拟计划并等候桌面派发。

```powershell
$jq = 'D:\code\jobqueue'
$lab = Join-Path $env:TEMP ("via-" + [guid]::NewGuid())
Write-Output $lab
& "$jq\.venv\Scripts\python.exe" -B -X utf8 workflows/via-workbench/tests/optimization_lab.py --repo $jq --dir $lab --serial-only
```

看到 `ready …\cases.json` 后，复制上方单独输出的目录路径，不含 `cases.json`。保持窗口 A 运行，实验限时 45 分钟。不加 `--auto`，以便由桌面会话实际派发。

## 窗口 B · 记录原配置，再接入演练库

先检查安装状态。记录原目录、Python、端口和工程授权，便于演练后恢复。

```powershell
$installer = '.\workflows\via-workbench\dsh\install.py'
$opts = @('--profile','desktop')
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$before = python -B -X utf8 $installer check @opts | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$before.installed -or !$before.linked -or !$before.current -or
    $before.installedVersion -notin @('1.6.0','1.6.1','1.6.2','1.7.0','1.7.1','1.7.2','1.7.3','1.7.4','1.8.0','1.9.0','1.9.1','2.0.0')) { throw '请先核对原插件版本、目录和 Python 环境' }
$original = $before.service
$original
```

单独执行下一行，粘贴窗口 A 的实验目录并回车。

```powershell
$lab = Read-Host '窗口 A 的实验目录（不加引号）'
```

执行下方整段。切换前会把原设置保存到演练目录下的 `original-service.json`。本机演练使用自动端口，临时关闭对正式工程目录的自动查找。出现报错就停止操作，若已切换则按文末步骤恢复。

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if (Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue) { throw '请完全退出 DSH' }
    if (!$before.current -or !$original -or $before.installedVersion -notin @('1.6.0','1.6.1','1.6.2','1.7.0','1.7.1','1.7.2','1.7.3','1.7.4','1.8.0','1.9.0','1.9.1','2.0.0')) { throw '先记录原配置' }
    if ((Split-Path $lab -Leaf) -notmatch '^via-[0-9a-f-]{36}$') { throw '请核对实验目录' }
    $cases = Get-Content -LiteralPath "$lab\cases.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    $queue = Get-Content -LiteralPath "$lab\workbench\jobqueue.local.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    if (($cases.label -join ',') -ne 'C,D' -or $queue.allowReal -ne $false -or
        $queue.server -notmatch '^http://127\.0\.0\.1:\d+/?$') { throw '应为本机 C、D 模拟实验' }
    $cases | Format-Table label,id,revision
    $original | ConvertTo-Json | Out-File -LiteralPath "$lab\original-service.json" -Encoding utf8 -NoClobber
    python -B -X utf8 $installer install @opts --data-dir "$lab\workbench" --port 0 --clear-project-root
    if ($LASTEXITCODE -ne 0) { throw '接入失败' }
    python -B -X utf8 $installer check @opts --data-dir "$lab\workbench" --port 0 --clear-project-root
    if ($LASTEXITCODE -ne 0) { throw '请先恢复原目录' }
}
```

确认最后一次 `check` 的 `installed`、`linked`、`current` 均为 `true`，`service.dataDir` 指向本次实验的 `workbench` 子目录。保留窗口 B，重开原桌面 DSH。

## 跟着图解操作

**第 01 步**　新建根会话，选标准模式和 High。可发送这句话。

> 仅使用当前根会话，等我从面板发送两案合成模拟计划。请只回复「串行就绪」，本条不要使用任何工具，不要创建子会话，不要操作工程。

**第 03–08 步**　打开「过孔优化 → 任务总控 → 多案例优化」。只选「模拟 · mock」的 C、D，核对窗口 B 输出的 ID 和版本。每次演练 ID 都会变化。若显示「暂无授权计划」、真实计划或其他项目，先停下核对目录。选「单会话串行」，核对草稿后只发送一次。

**第 13 步**　在原根会话发送下方只读查询。超时、断开或回执不明也只查状态，不重复派发。

> 请沿用刚才两案的完整 cases、原始版本和 mode="serial"，仅把 action 改成 "status"，调用一次 via_workbench_optimize。逐案列出 ID、作业号、confirmed、settled、used、best，以及 ownerId 是否等于 rootId。禁止 dispatch、重试或调用其他工具。

## 窗口 B · 核对并恢复

窗口 A 显示 `verified 4 mock jobs` 后，在窗口 B 查看报告。

```powershell
$report = Get-Content -LiteralPath "$lab\lab-report.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$report | Select-Object engine,requestSource,cleanupVerified,serialGapSeconds
$report.jobs | Format-Table label,version,jobId,passed
```

预期为 `PROTOTYPE_MOCK`、`external`、`cleanupVerified=True`。先完成 C 的 R1、R2，再执行 D 的 R1、R2。两案均为合成基线未达标、候选达标。

确认没有在途作业后，完全退出 DSH。在窗口 B 执行下行，等窗口 A 返回命令提示符。若尚未派发，也可这样结束。若窗口 A 已退出，直接恢复原配置。

```powershell
New-Item -ItemType File -Path "$lab\stop"
```

**恢复原记录目录**　若窗口 B 已关闭，请先回到原目录，按前文重新设置 `$opts` 和 `$lab`。核实 `original-service.json` 中的路径与演练前记录一致。不要从他人提供的文件恢复。

```powershell
& {
    if (Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue) { throw '请完全退出 DSH' }
    $ErrorActionPreference = 'Stop'
    if (!$lab -or !$opts) { throw '请核对演练目录和原 profile' }
    $orig = Get-Content -LiteralPath "$lab\original-service.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    $installer = Join-Path $orig.root 'workflows\via-workbench\dsh\install.py'
    $restore = @('--data-dir',$orig.dataDir,'--port',[string]$orig.port)
    if ($orig.projectRoot) { $restore += @('--project-root',$orig.projectRoot) }
    else { $restore += '--clear-project-root' }
    & $orig.python -B -X utf8 $installer install @opts @restore
    if ($LASTEXITCODE -ne 0) { throw '恢复失败，请保留现场' }
    & $orig.python -B -X utf8 $installer check @opts @restore
    if ($LASTEXITCODE -ne 0) { throw '原配置核验失败' }
}
```

核对 `current=true` 且 `service.dataDir` 与另存的原路径一致，再启动 DSH。若中途出错，保留演练目录和报错，确认无在途作业后也要完成恢复。
