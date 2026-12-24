"""只打包工作台源码和两个 Skill 的发布文件。"""
from pathlib import Path
import argparse
from zipfile import ZipFile, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
WORKBENCH = """README.md ENGINEERING.md PLAN-1.3.md BOARD-PLAN.md BOARD-NATIVE.md .gitignore evidence.py scoring.py start.cmd serve.py workflow.py sync.py configs.py bundle.py
    task_removal.py tests/test_task_removal.py case_control.py PLAN-MULTI-CASE.md MULTI-CASE-VERIFICATION.md
    tests/test_case_parallel.py tests/test_case_ui.py tests/test_board_removal.py tests/test_board_removal_ui.py PLAN-1.4.md TEAM-VERIFICATION.md
    tests/test_team_status.py dsh/test_team.mjs
    PLAN-1.5.md JOBQUEUE.md capacity.py via_queue.py jq_client.py
    queue_config.py queue_vault.py queue_runner.py web/queue-settings.js web/queue-settings.css
    tests/test_queue_config.py tests/test_queue_vault.py tests/test_queue_runner.py tests/test_queue_panel.py
    PLAN-1.6.md OPTIMIZATION.md optimizer.py opt_curves.py dsh/test_optimize.mjs
    result_storage.py queue_staging.py web/report.js tests/test_result_storage.py tests/test_queue_staging.py tests/test_report_ui.py
    tests/replay_memory.py MEMORY-REPLAY.md
    memory_v1.py memory_candidates.py memory_host.py tests/test_memory_v1.py tests/test_memory_host.py
    round_curves.py round_plots.py antipad_extract.py antipad_plots.py tests/test_round_curves.py tests/test_round_plots.py tests/plot_fixture.py tests/test_antipad_extract.py tests/test_antipad_plots.py
    agent_run.py ground_patch.py ground_patch_edb.py tests/test_ground_patch.py
    tdr_flatness.py tests/test_tdr_flatness.py
    final_report.py tests/test_final_report.py tests/test_quantization.py tests/test_tdr_locate.py
    local_solve.py tests/test_agent_run.py tests/test_local_solve.py tests/test_reuse_layers.py
    solve_probe.py tests/test_solve_probe.py
    tests/test_optimizer.py tests/test_opt_curves.py tests/optimization_lab.py tests/test_optimization_lab.py
    tests/test_capacity.py tests/test_via_queue.py tests/test_jq_client.py tests/test_queue_workflow.py tests/jobqueue_cluster.py
    legacy_receipt.py tests/test_legacy_receipt.py
    fast_model.py fast_edb.py fast_ports.py fast_setup.py serdes_112g.json
    build_watch.py build_diagnostics.py tests/test_build_watch.py tests/test_build_diagnostics.py
    tests/test_fast_model.py tests/test_fast_edb.py tests/test_fast_ports.py tests/test_fast_setup.py
    model_inputs.py model-inputs.example.xml web/model-inputs.js web/model-inputs.css
    tests/test_model_inputs.py tests/test_model_flow.py
    boards.py project_paths.py board_jobs.py board_native.py board_ground.py web/boards.js web/boards.css
    board_impedance.py stackup_source.py pair_geometry.py impedance_match.py layer_names.py tests/test_layer_names.py
    impedance_calc/__init__.py impedance_calc/stackup.py impedance_calc/units.py impedance_calc/engine.py
    native/build.ps1 native/engine_bridge.cpp native/bin/impedance_engine_bridge.exe
    tests/test_board_impedance.py tests/test_stackup_source.py tests/test_pair_geometry.py
    tests/test_impedance_match.py
    tests/test_board_ground.py tests/test_ground_ui.py tests/test_trace_width_ui.py
    web/index.html web/app.js web/style.css web/geometry.js web/geometry.css
    dag.py web/dag.js web/dag.css
    dsh/README.md dsh/package.json dsh/cordis.patch.yml dsh/client.js dsh/index.js
    dsh/install.py dsh/test_install.py dsh/test_host.mjs
    tests/test_boards.py tests/test_project_paths.py tests/test_board_jobs.py tests/test_board_native.py tests/test_radius_limit.py
    tests/test_handoff.py tests/test_scoring.py tests/test_server.py tests/test_workflow.py tests/test_configs.py tests/test_dag.py
    tests/test_geometry_ui.py tests/test_task_chat_ui.py""".split()
SKILLS = {
    "hfss-via-opt-initial-modeling": """SKILL.md WORKFLOW.md 初始建模.md 记录模板.md
        references/源板与裁剪.md references/建模接口.md references/主钻孔径-API.md SerDes仿真设置脚本说明.md""".split(),
    "hfss-via-optimization": """SKILL.md WORKFLOW.md agents/openai.yaml check_config.py
        quantize.py tdr_locate.py references/tdr-location.md
        config.example.xml radius_limit.py reuse_layers.py references/reuse.md references/geometry.md references/measurement.md
        references/优化接口.md references/native.md references/record.md references/ground-patch.md""".split(),
}
ROOT = "HFSS-Via-Workbench/"
WELCOME = """# HFSS 3D Layout 过孔优化工作台

**2.1.23 · [单页报告](workflows/via-workbench/README.md#单页报告)**　每个出线层一页，左侧为最终逐层尺寸和地孔坐标，右侧为回损与插损合图、TDR 图。支持横向打印。

**2.1.22 · 按任务名建目录**　创建时填写[任务名称](workflows/via-workbench/README.md#自定义任务名称)，文件保存在项目的 `tasks/任务名/`。创建后锁定名称，同项目重名时提示换名。旧任务沿用原目录。

**2.1.21 · 压峰抬谷**　[工作台](workflows/via-workbench/README.md#tdr-平坦度)从实际出发版原始 TDR 定位带内外峰谷，逐轮显示局部响应和整窗起伏。沿用分段回损选版规则。

**2.1.20 · 本案优化记忆与走线补铜**　保留原始曲线和试调回执，支持同案候选核对与离线回放。补铜按独立的走线窗和实铜证据登记。[查看使用条件](workflows/via-workbench/README.md#本案优化记忆) · [离线回放](workflows/via-workbench/MEMORY-REPLAY.md)

**2.1.19 · 走线参考地补铜**　确认挖空使出线参考地变远并造成高阻后，可在上、下紧邻导体层各补一小块接地 Shape。支持单侧或双侧试调。[查看补铜规则和回读示例](.agents/skills/hfss-via-optimization/references/ground-patch.md)

**2.1.18 · 切换对话时保留编辑内容**　项目首页、源板页和任务总控使用整个面板。窄窗可在任务和对话间切换。两栏同步跟随 DSH 深浅主题。开合对话保留表单及弹窗，快捷草稿按任务暂存在页面内。升级后重启 DSH，保留原记录目录。[查看布局和草稿说明](workflows/via-workbench/README.md#工作台布局与草稿)

**2.1.17 · 双栏工作站跟随 DSH 主题**　右侧对话、任务绑定条、占位提示、分隔条和告警随深浅主题切换。只有任务目录、尚未加入 DSH 工作区的空会话可直接输入。切回项目首页时清空右栏，保留任务的会话记录。升级后请重启 DSH，保留原记录目录。

**2.1.16 · 全屏双栏工作站（左任务 · 右对话）**　打开「过孔优化」自动隐藏 DSH 外层导航栏，左侧展示任务主界面，右侧全高嵌入当前任务的原生 DSH 智能体对话（可拖动调宽、自动随任务切换、免 `handoff` 绑定）。升级请更新桌面插件并重启 DSH，保留原记录目录。

**2.1.15 · 任务内直连智能体对话（免绑定）**　任务页顶部新增快捷对话栏与「打开本任务对话」按钮，自动为每个任务创建/复用专属 DSH 会话并左右分屏停靠本任务；会话与任务持久绑定、自动注入上下文，不再需要每次复制 `handoff` 令牌。升级请更新桌面插件并重启 DSH，保留原记录目录。

**2.1.14 · 实际工程自动提取反焊盘预览与全阶段展示**　非示例任务会自动从工程配套 `.aedb` 只读临时副本提取各层反焊盘几何并落盘缓存；任务页在审模、配置、基线、逐轮优化与归档全阶段显示「反焊盘预览」，并自动为已完成的旧轮次补齐逐层尺寸图与最佳组报告。升级请更新桌面插件并重启 DSH，保留原记录目录。

**2.1.13 · 反焊盘逐轮尺寸图与 GND 引脚预览**　[裁剪预览](workflows/via-workbench/README.md#裁剪预览中的地孔)新增 GND 引脚（BGA / Bump，青色菱形）。每轮登记冻结各层带尺寸线的反焊盘逐层尺寸图；「查看曲线」可逐轮查看、下载 SVG，离线报告在逐轮详情及最佳组摘要给出最终逐层尺寸图。升级请更新桌面插件并重启 DSH，保留原记录目录。

**2.1.12 · 反焊盘预览**　任务页几何预览正式更名为「反焊盘预览」，模式组改为「反焊盘形状」，保留逐层切换、原避空与拟加桥展示。升级请更新桌面插件并重启 DSH，保留原记录目录。

**2.1.11 · [建模优先与预算实时生效](workflows/via-workbench/README.md#建模优先与预算实时生效)**　求解申报的 CPU / 内存峰值不再阻挡建模；并发数与许可仍共享，求解继续按全部申报核对。修改本机预算即时用于后续准入且不终止在途作业。升级请更新桌面插件并重启 DSH，保留原记录目录与账本。

**2.1.10 · 修复工作台加载卡在读取记录**　扩大本机服务 TCP 监听队列并优化 Windows 锁退避，DSH 代理对只读 `GET` 瞬时建连错误做短重试，iframe 脚本未完成启动时自动重连一次并给出提示。升级请更新桌面插件并重启 DSH，保留原记录目录。

**2.1.9 · [入口低阻与双层开窗](workflows/via-workbench/README.md#入口低阻与双层开窗)**　优先处理 BGA 或 Bump 下方两层，再检查走线 Pad 两侧。两层分别回读，一起求解只计一轮。使用队列时请一并[升级 JobQueue 主控](workflows/via-workbench/JOBQUEUE.md#工作台回执与旧作业)。

**2.1.8 · [自主选择调整量](workflows/via-workbench/README.md#自主选择调整量)**　Agent 依据回损、TDR 和几何余量选择 Anti-pad 半径或 NFP 直径。旧 XML 中的几何步长仅提示非阻断警告、不写入有效快照，运行时统一由 `0.5 mil` / `0.01 mm` 工程步进接管。

**2.1.7 · [多任务交接与状态回写](workflows/via-workbench/README.md#多任务交接与状态回写)**　交接后可切页和新建任务。建模和自动优化回执写回原任务，切回原任务可查看进度。升级后重新生成待发送的草稿，在途作业先核对原单。

**2.1.6 · [本轮出发版和几何约束](workflows/via-workbench/README.md#本轮出发版和几何约束)**　试调时显示本轮出发版、候选版和实际改动。配置页说明同层铜间距，NFP 以功能 Pad 外径为下限。原 XML 无需修改。

**2.1.5 · [逐轮曲线标记与回损比较](workflows/via-workbench/OPTIMIZATION.md#逐轮曲线)**　频域图标出 26.56 GHz 的 SDD11 与 SDD21，TDR 标出最高、最低阻抗和时间。负 dB 回损越小越好，改善与达标分别判断。

**2.1.4 · 任务名称**　引入自定义名称。2.1.22 起创建之后名称固定。

**2.1.3 · [一键解除中断](workflows/via-workbench/README.md#一键解除中断)**　确认本机求解进程已退出后，点一次即可收尾旧单、释放求解名额。原文件与预算保留，不自动重投。需要找回结果时，请先核对原单。

**2.1.2 · [复核旧版 Freq 取数失败](workflows/via-workbench/README.md#本机原单核验)**　保留原单、两次失败回执和日志。升级后仅当原单返回 canReprobe=true 时追加一次 --reprobe。工作台优先验证指定扫频的四端口数据，复核不会重新求解。

**2.1.1 · [本机原单核验](workflows/via-workbench/README.md#本机原单核验)**　修复 PyAEDT 对 3D Layout 扫频状态的回读错误。遇到旧版 Setup3DLayout 缺少 post 时，可核验同一作业已保存的解，禁止重复求解。

**2.1.1 · [同板跨层复用](.agents/skills/hfss-via-optimization/references/reuse.md)**　单案试调时，Agent 可只读参考同板同器件其它出线层的最佳版，核实孔距后沿用入口窗口、映射出线口挖空并推断 NFP 位置。

**2.1.0 · [单案自动优化](workflows/via-workbench/README.md#210--单案自动优化)**　确认配置后发送一次自动优化草稿，Agent 通过本机或 JobQueue 自动执行第 0 轮、试调、选版和归档。每轮保留双图，中途可以暂停或接手。

**2.0.0** [裁剪前根据阻抗计算线宽](workflows/via-workbench/README.md#裁剪前设置线宽)。选定 P/N，核对走线层、参考层、中心距和材料，默认按 10 GHz 测算。输入差分目标后固定中心距综合并复算，确认裁剪时应用。也可手动指定线宽或留空沿用原宽。计算需本机安装兼容的 Ansys Electronics Desktop，解压时请保留内置桥接程序和源码。

**1.9.1** [逐轮曲线与报告](workflows/via-workbench/OPTIMIZATION.md#逐轮曲线)保留每一轮 SDD11 / SDD21 双轴图和 Diff1 TDR，可下载单图或导出整份离线报告。每案保留最佳轮的完整结果。裁剪前可手填 P/N 线宽或沿用原宽。人工编辑并保存关闭工程后，可直接签收当前版本。

**1.7.4** [叠层导入预检](workflows/via-workbench/README.md#叠层导入预检)核对源板、裁剪副本与 XML 的导体层数。DSH 收到明确失败会立即返回。预检、导入或崩溃后等待超时，请先核对进程和工程锁。请完整升级桌面插件并重启 DSH。

**1.7.3** [走线端口选边](workflows/via-workbench/README.md#走线端口选边)按裁剪边上的局部直段判断，支持板内转弯、倒角与焊盘圆弧。切口不合适时，先根据报错核对网络和图层，再调整裁剪框。

**1.7.2** 快速建模独立监视 AEDT 启动、进程退出和回执，异常时报告阶段并保留诊断。旧版本卡住时可在本包运行[只读诊断](workflows/via-workbench/README.md#建模中断诊断)，无需先安装或重新建模。

**1.7.1** [第 5 步器件端口](workflows/via-workbench/README.md#器件端口)按实际结构选 BGA 焊球或 Bump 凸点。连接器可保留原器件类型。叠层回读查找材料名时忽略大小写。

**1.7.0** 在「任务总控 → JobQueue 配置」设置服务器和并发预算，测试连接后可查看在线 Worker。Windows 支持加密保存 API 令牌。保存不上传工程，只有在另行确认启动优化调度后，面板调度器才会推进已授权且由 DSH 分派的优化计划。参见[连接服务器与启停调度](workflows/via-workbench/JOBQUEUE.md#使用配置面板)。

**1.6.2** 在[裁剪预览](workflows/via-workbench/README.md#裁剪预览中的地孔)中查看框内和框外 0.5 mm 内的 GND 孔。旧板地孔索引不全时，工作台会尝试用 PyEDB 只读补查整板。原有[删除板子和项目](workflows/via-workbench/README.md#删除板子和项目)功能保留。

在[任务总控](workflows/via-workbench/README.md#任务总控)中打开[多案例优化](workflows/via-workbench/OPTIMIZATION.md)，对预授权目标选择单会话串行或子 Agent 并发。单会话串行不需要开启 Team。另可在根会话开启「智能体团队协作」，选择「交给 DSH 团队」建模到 Validate。参见[并发资源与 JobQueue](workflows/via-workbench/JOBQUEUE.md)及[多任务分工](workflows/via-workbench/dsh/README.md#多任务分工)。

完整解压并保留 .agents 目录，安装 Python 3.10 或更新版本。若要导入 BRD/MCM 或执行 Cutout，请使用已配好 PyEDB 与本机 AEDT 转换器的 Python 环境。

**DeepSeek Harness** 首次运行桌面版后完全退出。在解压根目录的 PowerShell 中运行 `python -X utf8 workflows/via-workbench/dsh/install.py install --profile desktop`，重新启动 DSH，在左栏打开「过孔优化」。保留解压目录。详见 [DSH 安装与使用](workflows/via-workbench/dsh/README.md)。

**独立模式** 在 Windows 上双击根目录的 start.cmd。已经有其他工作台使用 8770 端口时，在本目录的 PowerShell 中运行 `.\\start.cmd --port 8771`。

首次创建项目时指定独立的本机项目目录，后续板次复用此目录。从首页导入 BRD/MCM 或打开已有源板，在同一板次下按真实 P/N、器件和引脚建立多个独立目标。确认范围后，工作台在本机生成局部 AEDB。自动回读通过后直接进入叠层。最终生成 .aedt 并 Validate 后，打开模型检查切边、扇出、回流和端口，点「审模通过」即可。已有局部或已签收模型可直接继续。建模到 Validate 为止。确认优化配置并发送单案授权后，Agent 才启动求解。

- [导入和裁剪说明](workflows/via-workbench/BOARD-NATIVE.md)
- [稳定性与建模验收计划](workflows/via-workbench/PLAN-1.3.md)
- [源板与多目标计划](workflows/via-workbench/BOARD-PLAN.md)
- [工程约定与验收](workflows/via-workbench/ENGINEERING.md)
- [工作台使用说明](workflows/via-workbench/README.md)
- [初始建模 Skill](.agents/skills/hfss-via-opt-initial-modeling/SKILL.md)
- [过孔优化 Skill](.agents/skills/hfss-via-optimization/SKILL.md)
- [建模配置示例](workflows/via-workbench/model-inputs.example.xml)
- [优化配置示例](.agents/skills/hfss-via-optimization/config.example.xml)

建模时可直接填写各步表单，也可修改示例并另存为 `model-inputs.xml`，点击「导入建模配置」。应用阻抗计算结果后，「叠层与材料」会沿用计算时的叠层。若源板的材料参数不完整，请先选用真实叠层 XML。新建模型默认使用内置 112G SerDes 求解设置，无需填写扫频或提供脚本。参数就绪后，将指令交给助手在工作副本中执行并回读。审模通过后再用 `config.xml` 指定优化门限。

独立模式的记录存放在 `workflows/via-workbench/.via-workbench`。DSH 默认将记录保存在对应 profile 的独立数据目录。新项目的源板、整板及局部副本、任务配置存入所选项目目录下的 boards/ 和 tasks/。旧数据不自动搬迁。对外分享请使用未使用过的原始分发包。
"""


def pack(output, skills):
    sources = {f"workflows/via-workbench/{name}": HERE / name for name in WORKBENCH}
    for skill, files in SKILLS.items():
        for name in files:
            sources[f".agents/skills/{skill}/{name}"] = skills / skill / name
    payload = {key: path.read_bytes() for key, path in sources.items()}
    payload["start.cmd"] = b'@echo off\r\ncall "%~dp0workflows\\via-workbench\\start.cmd" %*\r\n'
    payload["README.md"] = WELCOME.encode("utf-8")
    with ZipFile(output, "x", ZIP_DEFLATED) as archive:
        for key, data in payload.items():
            archive.writestr(ROOT + key, data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="新建的 zip 文件路径")
    parser.add_argument("--skills", type=Path, default=HERE.parents[1] / ".agents/skills",
                        help="包含两个完整 Skill 的目录")
    args = parser.parse_args()
    pack(args.output, args.skills)
