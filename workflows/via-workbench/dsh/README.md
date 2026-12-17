# 在 DeepSeek Harness 中使用过孔优化工作台

适用于本机运行的 DeepSeek Harness（DSH）。在 Windows 的 DSH `0.3.0-rc.3` 上验证了 Web 界面、原生工具和会话草稿。桌面版与 Web 版使用独立的 profile，请为实际使用的入口安装。需要 Python 3.10 或更新版本，记录、预检只需 Python 标准库和 DSH 自带的运行时。导入与裁剪另需[板图原生环境](../BOARD-NATIVE.md)。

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

4. 看到 `installed`、`linked`、`current` 都为 `true` 后启动桌面版。在左栏打开 **过孔优化**。在聊天界面也可选 **打开右侧边栏 → 过孔优化**。进入「项目与源板」，选择「导入源板」或已有板次，然后「新建优化目标」。从任务页点「项目首页」可返回。已有局部工程或已签收模型可直接继续。详见[从源板开始](../README.md#从源板开始)。

## 继续现有任务

默认记录目录是 `~/.dsh/hfss-via-workbench/desktop`。已使用独立版时，先退出旧版服务。确认原记录目录含 `workbench.json` 和已有的 `tasks` 子目录，备份后用 `--data-dir` 指向该目录。以下示例适用于在同一份分发包中双击 `start.cmd` 创建的任务。

```powershell
$records = (Resolve-Path .\workflows\via-workbench\.via-workbench).Path
python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop --data-dir "$records"
```

同一台机器上，这一版独立工作台和 DSH 可以共用同一个本地记录目录。两个入口各自使用独立端口。页面约每五秒同步变更，填写弹窗时暂停刷新。遇到「记录已更新」先刷新并核对任务，避免重复登记。不要将不同版本或多台电脑指向同一份记录库。

## 可选的工程目录授权

默认由工程师手动选择优化 XML。若希望对签收工程自动检查同目录的 `config.xml`，可在安装或升级时指定一个可信的本机项目目录，并在工作台填写其中的工程绝对路径。请勿指定整个磁盘。已导入的任务 XML 优先。授权会在更新时沿用。需要撤回时单独执行第二条命令并重启 DSH。

```powershell
python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop --project-root "D:\Projects\BoardA"
python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop --clear-project-root
```

## 确认进度与交接

- 看任务顶部的 **DAG**。它标出当前阶段、轮次、子步骤和待处理项。绿色连线显示经过的节点，跳过审模时能看到「沿用签收版」。点击已完成节点可复核记录。
- 左栏完整页面的「交给 DSH」可复制指令。右侧栏还能选择「追加到草稿」。核对已有文字和任务编号后自行发送。也可在会话中输入下面这句。

> 请调用 via_workbench_status，告诉我当前任务在哪个 DAG 节点、缺哪些资料。暂不改模型，不求解。

插件注册 [初始建模](../../../.agents/skills/hfss-via-opt-initial-modeling/SKILL.md) 与 [过孔优化](../../../.agents/skills/hfss-via-optimization/SKILL.md) 两项 Skill。签收后使用独立的 [优化配置 XML](../../../.agents/skills/hfss-via-optimization/config.example.xml)。板厂叠层 XML 仍用于建模。

| DSH 原生工具 | 使用方式 |
|---|---|
| `via_workbench_status` | 读取当前任务的 `id`、`revision`、`dag.currentStep`、配置、出发版、保留版、最近可比结果、在途作业和余下观察轮数。空记录库只返回任务列表和版本号。 |
| `via_workbench_update` | 同一 Agent 先读取，核对授权和工程证据，再把含 `id`、`revision`、`action` 等字段的 JSON **字符串**传给 `event`。可登记 `note`、`step`、`prepare`、`submit`、`abort`、`record`。详见[事件字段](../README.md#工作台与-codex-共用记录)。 |

复核局部裁剪时，由工程师在工作台核对副本，填写复核人和证据。助手不能用普通步骤代签。旧版本升级前先在原版登记已发出的外部作业，备份数据目录。

已验证的历史基线可直接登记。新作业先点「准备新基线」或「登记派发计划」，记录授权、版本和依据。恢复会话时先核对计划、实际队列和回执。确已发出才点「登记已提交」，填写外部编号和依据。基线不扣试调预算，试调在绑定回执时扣一轮。撤回计划需核实未发出。取数、重评和中断均不重复扣。工作台不代为提交或取消外部作业。

试调时登记实铜净变化、层、尺寸、最小间距、上限、Validate 和回读证据。换会话先核对审模周期、保留版与出发版。通过「原判定与重评」核对历史依据。

任务变更、暂停、接手或归档后工具会拒绝旧写入。签收、返工、配置确认等由工程师在工作台完成。工具只同步记录，不连接 AEDT，也不会发起仿真。DSH 会话所用模型可以收到工具返回的工程路径、网络名和记录，请按项目要求选择模型及会话。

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

## 更新、卸载与排查

- 升级时先退出 DSH。Git 用户在原目录执行 `git pull --ff-only`，压缩包用户完整解压到新目录。用目标目录的安装器重新执行 `install` 和 `check`。默认沿用已有的记录目录。移动文件、换 Python 环境或缺少插件链接时也可用此方法修复。
- 安装器使用 `DSH_HOME`，未设置时使用 `~/.dsh`。自定义路径时，所有安装、检查和卸载命令都可加 `--home "D:\DSH"`。检测到额外 Skill、同名插件或手工修改时会停止。请先核对发布目录和对应 profile，避免覆盖自定义内容。
- 没看到入口时，确认当前使用的是 `desktop` 还是 `web`，检查 `check` 结果并完全退出再启动。只在本机使用。工作台连接失败时可先点「重新连接」，并核对 `check` 中的 Python 路径、源码位置和记录目录。
- 插件登记在相应 profile 的 `package.json`，安装目录为 `hfss-via-workbench-bundle`。卸载会清理本插件的注册和链接，保留任务记录及其他插件。关掉对应 DSH 实例后运行以下命令，Web 版将 `desktop` 换成 `web`。

```powershell
python -X utf8 workflows/via-workbench/dsh/install.py uninstall --profile desktop
```

开发者可以用 `python -B workflows/via-workbench/dsh/test_install.py` 和 `node --test workflows/via-workbench/dsh/test_host.mjs` 跑临时目录测试。后者需要本机 Node.js，日常使用无需单独安装 Node.js。
