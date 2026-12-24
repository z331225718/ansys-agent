# 优化记忆 V1 离线验收

在 workflows/via-workbench 下执行以下命令。测试使用 Python、cryptography 的 Ed25519 临时密钥以及 Node.js。签名程序仅为进程内夹具。模拟 JobQueue 只写临时目录，不连接求解器。

```powershell
python tests/replay_memory.py
python -m unittest discover -s tests
node --check web/app.js
node --check dsh/index.js
node --check dsh/test_host.mjs
Set-Location dsh
node --test test_host.mjs test_optimize.mjs test_team.mjs
python test_install.py
```

## 合成数据与时序

tests/replay_memory.py 使用 tests/test_memory_host.py 的本机 HTTP 服务和签名夹具、tests/test_memory_v1.py 的 1 ps 采样 TDR、tests/test_agent_run.py 的模拟回执及 tests/plot_fixture.py 的合成 S4P。每案先登记基线，再查询、锁定、准备、模拟提交、登记并从评分实际选定的出发版重新查询。三个独立分支分别为峰高 106→109 Ω、50 ps 处改变 3 Ω、峰高 106→103 Ω。前两支频域幅度乘 1.05，第三支乘 0.95。最后另查一次缺可信证据的空态。没有读取任何用户案例。

每次查询按完整动作摘要去重。只提供当时原件、回执和当前工况。对 6 mil 收窗候选另设独立合成验证曲线，分别为峰高 110 Ω、50 ps 变化 4 Ω、峰高 101 Ω。验证曲线只在返回后生成和评分。打偏与支持还须有当时同目标同向的已测证据。重复标签独立核对出发版、模拟队列回执和 8→7 mil 收窗动作。三次基线查询、三个反向未测候选和两个缺证据候选共 8 项不可评，未测项不计负例。共 7 次查询，1 次空返回。两个拦截指标分别计数，不求和。

|指标|分子与分母|合成回放|真实历史|
|---|---|---|---|
|已知打偏拦截率|明确要求重定位且没有正向推荐 / 当时已有可比打偏实测的合格候选|1/1，100%|0/0，不可评估|
|重复拦截率|正确列为 duplicate / 完整动作和回执独立核实为重复的合格候选|1/1，100%|0/0，不可评估|
|误拦率|误标重复或误转重定位 / 核实既未打偏又非重复的合格候选|0/2，0%|0/0，不可评估|
|无证据推荐率|当时缺有效支持或有冲突的正向推荐 / 全部正向推荐|0/1，0%|0/0，不可评估|

正向推荐要求进入 ranked 且有 improved，单纯列出、保持中性、降权或检查提示均不算推荐。缺失真实历史候选快照和对应独立标签，真实历史查询数为 0。合成结果只验证分支行为，不估计生产效果。

## 噪声门槛

取人工设定噪声幅值 0.30 Ω，目标 100 Ω，出发峰 106 Ω。保持目标、拓扑、邻峰和动作方向不变，按 8→9 mil 实测对下一格做离线割线。测试 105.11、105.10、105.09 Ω 三个合成峰，绝对响应依次为 0.89、0.90、0.91 Ω。前两项停估，后一项限步取格为 0.254 mm。tests/test_memory_v1.py 另从原生 CSV 读取极近等值的十进制样本，覆盖序列化和边界误差。这里只校验严格大于 3 倍的实现。没有重复测量的噪声分布、置信区间或真实误差标签，无法证明倍率有效。在线查询不传 offline，始终关闭估算。

## 接线与信任边界

独立 POST /api/memory 只用任务 caseRevision。查询先传 target、evidenceIds、candidates，服务返回 ctx。锁定重传相同字段、ctx、key 和 requestId。新写后重读完整状态。面板只发起纠偏，用户确认必须由独立安全桌面程序完成。确认等待期间不占记录锁。回送后重验归属、任务版本、周期、请求内容与有效期，事件和含 nonce 摘要的回执一次写入。响应丢失用 correctionList 核对 requestId。DSH 工具与 sync 不接受纠偏写入。

memory_host.py 的 PANEL 和 NATIVE 是宿主进程启动时分别注入的公钥和隔离通信函数，默认均为空。无 HTTP、环境变量或案例目录配置入口。通信函数接收 challenge、payload，返回 result、signature，签名内容为 canonical([challenge,result])。确认方核对 payloadHash、显示完整范围与内容并返回 approved 和 actor。原生方 inspect 应独立读取工程依赖、实际拓扑、工况、定位和候选净距，核验原件与回执归属。prepare 核对整组实际变化，record 复查收敛、提交归属、无额外变化和双版原件。服务端重算工程摘要，核对两次回读后才附加证明。无可信原生方或旧路径缺工程、回执时保持未知，不从现成候选反造锁。实际安全桌面、受保护密钥、原生采集服务和真实求解均未部署或验证。

tests/test_memory_host.py 覆盖 19/7 工作区与任务版本、权限、签名重放与取消、跨版本确认、登记及额外移孔。tests/test_memory_v1.py 覆盖 A/B/C 观察期、并列峰、分辨率、联合动作、旧案和回收中断。dsh/test_host.mjs 运行代理与面板模拟交互。dsh/test_install.py 在临时 profile 安装解压副本并启动本机服务。
