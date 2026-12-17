# hfss-via-opt-initial-modeling · HFSS 3D Layout 过孔优化初始模型建立

这套中文 Codex Skill 为高速差分过孔优化建立初始模型（initial model），供工程师在第 0 轮基线求解前检查。可以从 BRD 或封装开始，也可以继续修改已有 AEDT 副本。本阶段交付可打开的工程、逐项回读和校验记录，停在 **Validate**。

## 开始使用

本分支将项目级 Skill 放在 [`.agents/skills/hfss-via-opt-initial-modeling/`](.agents/skills/hfss-via-opt-initial-modeling/SKILL.md)。在此检出目录中使用，或把整个 `hfss-via-opt-initial-modeling` 文件夹复制到目标项目的 `.agents/skills/` 中。保留参考文件和目录层级。

实际操作工程需要可用的 AEDT、官方 PyAEDT-MCP、PyAEDT 和 PyEDB。工程、叠层 XML、制造钻表和项目脚本由使用者按任务提供。请将本地板图和生成的工程保存在发布目录之外。

### 示例请求

> 用 $hfss-via-opt-initial-modeling 从板图建立 SERDES0_P 和 SERDES0_N 的过孔优化初始模型。这对信号从 U1 的 BGA 接到 J1 连接器。本次只切 J1 端，先给这个区域的候选裁剪框，做到 Validate 即停。

> 用 $hfss-via-opt-initial-modeling 为这对差分过孔建立优化用的初始模型。沿用已有工程的裁剪范围，在副本上核对主钻孔径、背钻、焊球和两端端口。缺少的制造参数先问我。保存后重开回读并 Validate，到这里停下，不求解。

## 建模与审模

| 任务 | 查阅 |
|---|---|
| 确认 P/N 网络、目标器件端、裁剪范围、XML、主钻和背钻、封装尺寸 | [Skill 入口](.agents/skills/hfss-via-opt-initial-modeling/SKILL.md) |
| 建模、创建端口、配对并校验 | [七步建模指南](.agents/skills/hfss-via-opt-initial-modeling/初始建模.md) |
| 检查共享定义、写入孔径、逐孔复核 | [PyEDB 与 AEDT API](.agents/skills/hfss-via-opt-initial-modeling/references/主钻孔径-API.md) |
| 核对网格、自适应和扫频 | [SerDes 设置示例](.agents/skills/hfss-via-opt-initial-modeling/SerDes仿真设置脚本说明.md) |
| 记录证据、人工签收与返工 | [工作记录模板](.agents/skills/hfss-via-opt-initial-modeling/记录模板.md) · [协作流程](.agents/skills/hfss-via-opt-initial-modeling/WORKFLOW.md) |

**范围**　示例参数只用于确认，信号机械孔与地机械孔要分别核对主钻直径。工程师签收当前版本后，后续基线求解和优化仍需对应授权。流程中的后续阶段说明仅供规划，本分支不包含求解结果或仿真工程。
