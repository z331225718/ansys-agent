# 优化记忆 V1 · 阶段 0 设计

基线 `2e4fb8d197b2eff6fbe5fba4ea98ffdd02790528`，重大架构，待 Carbon 只读专审。下述新增字段、接口、规则均为提案。路径相对本目录，S 指仓库 `.agents/skills/hfss-via-optimization/`。唯一目的为 Flash 改模前少走错一步。

## 1. 权限与源码边界

- `scoring.py:current_rounds/record/_prefer/regrade` 独占选版、观察期和 resumeVersion。记忆只给已通过工程检查的候选排序、标记已验证重复、提示检查。不得改模型、代替 Validate、改变冻结配置、放宽任何约束、扣预算、提交、派发或影响 `agent_run.py:_decide/_archive`。重复拦截仅从本次候选展示队列移出，有原因可查，不阻断人工工作流。
- 保留 `agent_run.py:_references/_best_reference` 的同 boardId、sourceSha256、project、refdes、interface、异出线层、归档签收、组件兼容及真实最佳链验证。保留 `S/reuse_layers.py:propose/_pitch/_span/_nfp` 的同板器件接口、入口、孔距、层序方向、可调铜与目标 TDR 等限制。仅沿原通道给同板方向参考，禁止从最佳版抽因果、跨板推荐或抄尺寸与灵敏度。无向量库、全局晋升或跨案学习。
- `workflow.py:adjustment/_single_adjustment/_verify_quantized_adjustment` 仍负责实物回读。原 `_find_duplicate_adjustment/_annotate_duplicate` 连 submitted、collected 也提示，仅是几何提醒，不能成为求解证据。查询须纯读，禁止调用会写 log 的路径。

## 2. 存储与身份

沿用 `workflow.py:read/write/_save_records/replace_record` 的任务记录与记录锁，新增可选 `task.memoryV1={schema:1,locks:{},samples:{},receipts:{},legacyGaps:[]}` 和独立 `task.correctionsV1={schema:1,events:[]}`。三个字典按下述 ID 索引。legacyGaps 元素为 {cycleId:i,roundStart:i,number:i,version:s,missing:s[]}。纠偏与轮次、direction 分离，同案原子写入并由 `case_control.py:reconcile` 推进任务 revision。禁止把内部记录整体透传给客户端。类型 s 为字符串，i 为非负整数，n 为有限数，b 为布尔，H 为小写 SHA-256 十六进制串，? 可空，时间为带时区 ISO 8601。以下摘要用短名示意。

|对象|字段、类型与例值|
|---|---|
|上下文 ctx|id:s=abc123456789ab，cycleId:i=2，roundStart:i=6，baseVersion:s=B，baseHash:H=HB，frozenHash:H=F，conditionHash:H=Q，locationHash:H=L。查询及锁另带 caseRevision:i=17，查询缺实物摘要时只补证，锁须完整。样本缺实物、工况或定位时对应摘要可空。|
|锁 locks[lockId:s]|ctx，createdAt:s，status:s=open/bound/closed/void，intentId:s?，target:{windowPs:[n,n]=[30,50], feature:s=peak 或 valley, targetPs:n=40, zeroPs:n=0, tolerancePs:n=4, resolutionPs:n=2, targetOhm:n=100, noiseOhm:n?=0.3}，冻结工况与定位输入快照 object，算法 rule:s=v1。|
|样本 samples[sampleId:H]|ctx，lockId:s?，version:s=C，number:i=2，intentId:s?，receiptHash:H?，payloadHash:H，origin:s=manual/auto/plan，coverage:s=baseline/paired/legacyGap，recordedAt:s，verified:b，actionHash:H?，parts:object[]，joint:b，raw:{baseTdr:H?,trialTdr:H?,baseS4p:H?,trialS4p:H?}，下述三轴及 reason:s。基线 parts=[]、无物理前版，只存自身证据与评分。|
|动作 parts[]|kind:s=antiPad/nfp，layer:s=L03，objectId:s=P1-N1，role:s=exit，unit:s=mm，beforeMil:n=0.38，afterMil:n=0.40，beforeMm:s="0.38"，afterMm:s="0.4"，bridge:b=false，topologyBefore:H?、topologyAfter:H?（仅登记审计），其他变化参数 object。保留原回读与单位供审计。|
|幂等 receipts[requestId:s]|op:s，payloadHash:H，resultId:s，committedAt:s。登记键见下文。|
|纠偏 events[]|eventId:s，requestId:s?，correctionId:s，at:s，actor:s、source:s=trustedPanel（服务端取），scope:{id:s,cycleId:i,roundStart:i}，trigger:{feature:s,role:s}，kind:s=hypothesis/constraint，check:s=verifyExitCopper，op:s=create/disable/expire/revoke，reason:s，confirmed:b，expiresAt:s?。例如“出口峰出现时核查参考铜”，只存结构化条件与检查码。|

摘要由服务端复算，采用带版本的规范 JSON、排序键、物理层序、无歧义十进制文本。baseHash 必须绑定实际出发工程内容、相关依赖与拓扑，不能用版号或 modelInputHash 替代。conditionHash 含端口顺序、频点网格、参考阻抗、求解设置、激励、上升时间、参考面、TDR 网格与观察窗、目标阻抗和频段边界。纯评分门限另随 frozenHash 保存。locationHash 绑定 `S/tdr_locate.py:locate` 的输入、层段、参考面、目标与证据。身份不全即降级，禁止凭文本猜测。

登记唯一键 sampleId = H([id,cycleId,roundStart,标签,值])。有 intentId 用 ["intent",intentId]，没有则基线用 ["baseline",0]、旧试调用 ["round",[number,version]]，均取评分轮的稳定槽位（scoring.py:157–185 record，workflow.py:735,1601 重置 roundStart）。另约束同段同轮槽只能登记一次，禁止换键补回执。payloadHash 覆盖原业务字段、锁关联、端口与上传内容摘要，排除时间、请求号和传输路径。无回执保持 null，绝不生成虚拟 intent。无 requestId 的旧入口重放仍先遵守原版本、阶段校验，可能返回原过期错误，内部恢复按已存槽与载荷核对，同值跳过，异值冲突，不用当前 used 重建已提交轮。

## 3. 试前锁定与登记反校

1. `agent_run.py:_source/next_action/_trial` 中 autoTrial 已接收修改后工程。新增独立 memoryLock 写操作，只有要获得定位判定的试调必须在改模前、手工首个试调 step 或 autoTrial 之前。限定 phase=4、空 trial、无在途提交，按当前 resumeVersion 与实物校验 ctx，目标窗在原观察窗内，目标在窗内，容差和有效分辨率为正。每案至多一个有效锁，有锁时改模回读和 prepare 绑定 lockId，提交绑定 intentId。换版、重建基线、换配置、退步或中止使未完成锁作废，不能事后补锁。已绑定锁由服务端沿步骤传递，显式错锁、跨案或失效锁拒绝，不能以漏传绕过绑定。
2. `agent_run.py:_record` 的 autoRecord、`workflow.py:change/_save_action` 的手工 record、`optimizer.py:_collect/_score` 的 real 路径共享登记钩子，mock 隔离。试调按 `scoring.record` 落下的 baseVersion 在当前段唯一定位实际出发轮，有提交时核对提交、锁关联和归属。以 `round_plots.py:_read_curves/_pair/manual/automatic/queued` 核对文件来源，在上传临时目录销毁前取原件。使用 `opt_curves.py:141,184 evaluate/compare` 和 `round_curves.py:112,140 _samples/measure_tdr` 取全样本，有足够输入才重算，按下表分流。严禁使用 `_points/_compact` 后的图线或 plotHash 代替原件。

|兼容入口与依据|登记行为|
|---|---|
|workflow.py:1635–1658 change，web/app.js:1187–1197,1598–1608，tests/test_round_plots.py:95–110|phase=3 可直接 record R1，无 submission、intentId、lockId 或数值窗。保留评分的 signed 或自身版号，样本无物理前版，coverage=baseline，仅存自身原件哈希和 grade，定位 unknown。既有 verified、双曲线、端口和路径校验照旧。|
|round_plots.py:62–89 _pair、152 manual，tests/test_workflow.py:328,362,924|measurement=None 时照旧绘图，缺数值窗不调用 measure_tdr，不从描述构造窗。提交 main=-14 即使原生重算为 −14.02 也按提交值评分，另存 submittedDb/recomputedDb（各为两段 n? 数组）与差异。未证明舍入规则一致时标 metricMismatch，不加权、不拦截。物理 ΔdB 只用双方同口径原生重算值，缺项为 null。|
|optimizer.py:554–568 _prepare、674–688 _score，agent_run.py:338,364，tests/test_agent_run.py:140,171|计划可直接填 trial 后 prepare，手工 step、autoTrial 与旧在途均允许从未绑定锁。保留原登记和预算，能配对仍存两版摘要与可证物理量。无事前锁、无可信提交链或缺工况均记 unknown，禁推、禁拦、禁割线。计划不得从现成候选反造锁。|

3. 仅试前绑定、回执和同条件双原件均核验通过才判定位。按 `S/tdr_locate.py:130 compare` 逐点对齐（误差 ≤ 1e-6 ps），在完整同工况记录内找唯一最大 |试调−出发| 锚点，不能先裁目标窗。误差 u 为目标和锚点处各自 max(局部步长,有效分辨率) 的半和。距离 d 满足 d+u≤容差为 hit，d−u>容差为 miss，其余 unknown。缺数值窗、缺分辨率、零变化、并列、窗边、参考面前、不同网格或工况均 unknown，保存原因。三轴独立，不以改善反推命中。

|轴|字段与解释|
|---|---|
|定位|location:{verdict:s=hit/miss/unknown, anchorsPs:n[], offsetPs:n?, uncertaintyPs:n?, deltaOhm:n?}，例 [41]、+1、2、+3。|
|物理响应|response:{mainDb:n?,highDb:n?,featureBeforeOhm:n?,featureAfterOhm:n?,errorBeforeOhm:n?,errorAfterOhm:n?,neighbors:object[],dip:b?,dipSource:s}。两段各取 `scoring.metrics` 同口径最差值，均为试调减实际出发，负为改善。锁窗同一峰取最大、谷取最小，e=Z−目标，用绝对偏差判断恶化。左右最近同身份相邻极值各记 side:s、feature:s、before/after:[ps,Ω]、deltaOhm:n。缺失或换位标空并停估。dip 仅采提交布尔值，来源 submitted，缺失为 null/unknown，不能从图或 decision 推断。|
|选版|grade:{comparedVersion:s=A,decision:s,bestVersion:s=A,resumeVersion:s=B,observation:i?}，取登记后快照。保留 `scoring.annotate_reflections` 的对照版展示，另标物理出发版。落选照存，重评只关联当前 `regrades[].results/gaps`，保留原判与证据，不追加样本、不改物理基准。|

## 4. 持久化、回收与恢复

- 在任务受控目录 `memory-v1/raw/<H>` 常驻保存每一轮全采样原生 TDR 与 S4P，拒绝链接、任意路径与摘要错配。基线即存。先同卷临时写、刷盘、校验、原子替换，再锁内提交轮次、完整反校摘要、按下述覆盖类型可得的 TDR 和频域哈希、登记键及可选请求回执和保护引用（事务 A）。原有缺必需曲线、回执冲突、文件变化或写失败仍报错，禁止排回收。历史缺原件只记 unknown 和缺项，绝不填假哈希。
- `workflow.py:1144–1147 _save_action`、`agent_run.py:405 _record`、`optimizer.py:688 _score` 三处登记都可能在保存前调用 `result_storage.py:schedule`。V1 真实任务改为 A 成功后重新持锁读盘，按 `result_storage.py:52,80,103 _selection/_local_selection/schedule` 现有可信回执及 winner 限制，逐项再验摘要已提交，才允许 kept→pending 并写盘（事务 B）。保护最佳版、实际 resumeVersion、开放锁和在途对照所引用原件，观察期 B 即使落选也保护。B 仅回收现有策略授权的大场文件或求解副本，绝不回收已登记轻量曲线。`scoring.py:217–267 regrade` 可在 V1 胜出且 V0 大场已释放后重选 V0，下一轮仍按 V0 原件反校。即使换段、归档或无活动引用也保留，直到 `task_removal.py:156–170,210–241 _stage/remove/rollback/finish` 确认 removeFiles=true、任务空闲且专属目录通过检查，隔离后提交，失败回滚，成功清理。仅删记录保留目录。
- `result_storage.py:234,156,212,255 sweep/_release/_release_local/drain` 删除前重验保护集合、回执及文件清单，已 pending 重新受保护则撤回，异常 protected，锁占用待重试。远端 staging 仍须原授权，发送前复核并保持 unconfirmed 不自动重发。只可另清理确认未提交且无写者的临时孤件，不删原上传目录。
- 回收按被回收轮逐项设门。新基线需自身两文件摘要，新试调 paired 需完整反校摘要（可为 unknown）和两版 TDR、S4P 哈希并验存档。升级首次写前固定旧轮清单（轮段、槽位、版本和原件缺项），旧轮仅双图且确实从未留存原件时持久化 legacyGap 与原因，旧轮按原回收条件走。直接从该旧版出发的新轮须 A 存自身双原件、旧版缺项引用及 unknown 摘要后才可按原条件排大场回收，下一轮以该新轮出发恢复 paired。此例外只认清单内缺口，不能递推豁免。新案缺件、曾存后丢失、篡改或无法判定来源均不适用，暂停相关释放并报修，不阻塞无关轮。
- A 前崩溃按同请求重试，悬空副本核验后复用或清理。A 后 B 前启动或下次轮询补排，B 后按 pending 幂等续扫，删除后未记账按原清单核对缺失，不猜成功。新接口写入先验身份权限（纠偏签名重放按第 6 节拒绝），再查回执，同请求同载荷返回原结果，异载荷拒绝，新请求检查 caseRevision 和上下文。相同 sampleId 禁止二次记轮或扣预算。旧任务缺容器按空只读，首次合法写懒建，不回填历史标签。未知 schema、损坏或缺失保护依据时关闭推荐与相关回收，保留原评分和证据供核对。

## 5. 改模前只读查询

1. 从当前实物和定位证据核对层序、参考实铜、回流连续性、可调层、铜间距、上限与净余量，沿用 `workflow.py:adjustment/_single_adjustment` 的冻结限制和网格规则。回读证据须绑定 ctx，不接受仅传“合格”。缺证据返回空候选和补证据或核查出线参考铜。拟议候选不能冒充改后回读。
2. 单位按 workflow.py:456–510 adjustment 和 S/quantize.py:42,97–143,227,267 逐层解析全部长度（含 proposedMil、limitMil、gapMil、padDiameterMil），冻结 XML 限值仍为 mil。缺字段继承顶层，再缺按旧契约 mil（tests/test_reuse_layers.py:16 载入 S/references/reuse.md:39–42，11 仍为 11 mil）。新混合请求省顶层、逐层明示。旧记录按原默认值解释。显式未知、空串、null、冲突在新增入口拒绝，历史歧义项 held，不改变旧登记校验。S/reuse_layers.py:77,107,122–128 propose 在读取 afterMil 前补解析，保留源值和单位，输出原始换算 mil 与目标网格值分列。
   - 原始十进制按 to_decimal 边界解析，实测不量化。规范键用精确有限 mm 文本（mil 整数系数乘 254 再移四位，去尾零、负零归零），相等用 lengths_equal 交叉整数相乘，无 epsilon。0.508 mm 与 20 mil 物理等价，不表示前者可作 0.01 mm 网格下发值。
   - mm→mil 以整数比保留至取格，展示按 convert_length 的 max(64,有效位数+24) 位有效精度、ROUND_HALF_EVEN，浮点展示不回流。1 mm=5000/127 mil，不能用显示的 39.370079 mil 做身份。按目标步长 0.5 mil 或 0.01 mm 用整数商余数实现 half_up（上限 floor、下限 ceil），1 mm 在 mil 网格为 39.5 mil。复用仍用 mil 网格，不能精确判断边界则 held。
3. actionHash 只覆盖改模前可知的规范动作（对象、层、种类、前值、量化目标、形状、桥、孔位置、预定拓扑操作及全部联动项），按物理顺序稳定序列化，排除原始单位、未量化提议与 topologyAfter。登记用实际回读按同一结构复算，另存改后拓扑验证无额外变化，缺项或不符不作重复证据。perLayer 整组一次。手工缺 entryHash 且没有等价的服务端改前工程及依赖快照时 baseHash=null，只提示补证，禁止用版号、改后文件或 geometrySignature 补齐（对照 agent_run.py:338–351 _trial）。仅同 id、cycleId、roundStart、baseHash、conditionHash、actionHash 且第 3 节链路完整、真实成功、已核验收敛和回执、曲线归属完整才标 duplicate。换实物或工况、失败或未完成均不拦。
4. `S/WORKFLOW.md:66` 的割线限本案本轮段、同目标同工况同拓扑、已命中且可追溯到当前实物的两个实测点，仅一个连续尺寸不同。用锁窗同特征 e，要求 x₁≠x₂、|e₂−e₁|>3×已证实噪声幅值（3 倍仅为待阶段 2 离线标定的假设，未标定前只作离线评估，噪声未知停用）。预测 x₂−e₂(x₂−x₁)/(e₂−e₁)，先限在几何可行域及 x₂±min(最近实测步长,工程允许步长)，再按目标单位 half_up，边界向内取格并复核，越界、无变化或无可行格放弃。首次加 NFP、换层、联合开窗、加桥、移孔、联动、峰谷换位、响应反转或方向不明均停用。仅在合格候选内标记与预测相符项，不自动生成改模指令。
5. 先按工程资格过滤，再按匹配证据排序。以出发实物、完整动作、工况和曲线哈希去同源，重评或多入口不重复加权。同目标同方向命中且偏差减小、两段无恶化、无凹陷可加一档，命中恶化降一档，冲突不推，打偏提示重定位，dip=true 优先核查回流，未知不加权，同档保持输入顺序。纠偏假设只能提示待验，明确约束提示人工核对，均不能替代工程规则或实测证据。

## 6. 最小接线契约（拟新增）

**旧协议保持不变。** serve.py:237–274 _state、360–405 _action 继续处理 POST /api/action。web/app.js:110–138 apiAction/request 普通路径 body.revision=db.revision，选中任务可另传 X-Via-Revision，成功仍返回完整 state（过滤新增私有容器），控制案路径保持原局部响应再读状态。sync.py:74–98 summary、199–211 main 继续用 current.revision 校验 --event，保留白名单。DSH 定向交接保留顶层任务 revision 和 workspaceRevision。旧 ValueError 仍为 400（dsh/test_host.mjs:93–96 过期面板请求），旧 step/autoTrial 可选传 lockId，无锁走第 3 节。

**独立新增 POST /api/memory。** 单独解析并复用本机、来源、大小和 JSON 防护。请求 action:s、id:s、caseRevision:i（从 cases 对应行或定向任务读取），写另带 requestId:s。服务端按绑定构造 caseId=id、revision=caseRevision，按 case_control.py:53,74 lookup/authorize 等价校验任务与认领，凭据由宿主绑定，禁止跟随页面切案。只读会话不能锁定。参数错误 400、越权 403、版本或幂等冲突 409，仅适用新接口。独立客户端处理投影，写后刷新完整状态，不将投影传给 showState。

|action|入参与响应|
|---|---|
|memoryQuery|ctx、target、证据引用 evidenceIds:s[]、candidates:[{key:s,parts:object[]}]。返回 {caseRevision:i,ranked:s[],duplicates:s[],checks:s[],matches:[{key:s,sampleId:H,reason:s}],estimateMm:s?}。只读，无锁定目标、日志、写盘、清理或调度副作用。|
|memoryLock|ctx、target、evidenceIds，服务端复验并存快照，返回 {lockId:s,caseRevision:i}。后续 step/autoTrial 传 lockId，登记从冻结回执取锁，拒绝事后覆盖。|
|correctionList|按案返回有效与失效事件投影及 caseRevision。|
|correctionCreate / correctionDisable / correctionRevoke|新增传 scope、trigger、kind、check、expiresAt，停用或撤销传 correctionId、reason。返回 {correctionId:s,caseRevision:i}。仅下述独立用户确认通道可提交。默认本案本周期本轮段，扩大仅限本案且需显式确认范围，禁止全局。过期、条件失配或换周期默认不生效，过期读时计算、下次合法写追加 expire，停用与撤销留痕不删史。|

**确认边界。** serve.py:308–315 _from_panel 在 --dsh 下信任 X-Via-Host，dsh/index.js:28–31,202 localRequest 和 723–743 update 工具共用宿主转发。该头、Origin、claimKey、confirmed 或普通页面点击均不能证明人已确认。拟由独立受信本机确认程序在工具不可操作的安全桌面展示案号、周期、范围、动作与完整内容，用户在场确认后用预注册且工具不可访问的系统密钥签署服务端一次性挑战（随机 nonce、会话、id、caseRevision、op、requestId、payloadHash、到期时间）。面板仅发起，确认程序直接回送签名，服务端验签、核对当前授权及载荷，锁内消费 nonce 并与事件、回执同写，actor/source/confirmed 由服务端生成。挑战短时有效、重启失效，取消、超时、签名缺失、改包或重放拒绝，无事件。已提交但响应丢失用 correctionList 核对事件 requestId，不重放签名。无可信隔离或未配置密钥时面板禁写并说明原因，服务端拒绝写入。该能力是阶段 2 接线依赖，当前宿主未证明具备。工具只可提示用户打开面板，不提供签发或代确认工具。

`dsh/index.js:localRequest/via_workbench_status/via_workbench_update` 旁新增 via_workbench_memory 白名单仅映射 memoryQuery、memoryLock、correctionList，旧 update、sync --event 和普通 action 均拒绝纠偏写入，沿用会话绑定与 readOnly 限制。S/WORKFLOW.md 明确先查后锁再改模。`agent_run.py:next_action` 的 autoNext.memoryHints 可缺或为 0–2 个 {check:s,basis:s}，如 {"check":"核查回流","basis":"本轮提交标记凹陷"}。只用受控检查语句，不含失败操作、尺寸或聊天原文。`sync.py:summary` 仅透出投影，`web/app.js:apiAction/request/directionBanner/manualActions` 展示候选依据、命中与证据不足、纠偏录入/查看/禁用/撤销，检查建议与评分 direction 分栏。

## 7. 离线验收与阶段门槛

下表为后续测试映射，文件名相对 tests/，均用离线夹具，不调用求解器。

|测试落点|反例与预期|
|---|---|
|test_scoring.py、test_agent_run.py|主段 A=−14、观察 B=−12、C=−13 dB，C 从 B 出发较 B 为 −1，较保留 A 为 +1。落选仍记，重评不增样本，回退 A 不能套 B 的重复键。|
|test_tdr_locate.py、test_round_curves.py、test_round_plots.py|目标 100 Ω，106→109 Ω 可 hit 但绝对偏差增 3，应降权。d=3、u=2、容差 4 ps 为 unknown，并列峰、错网格、旧案仅双图均不得判命中。手工临时上传与自动原件同判。|
|test_quantization.py、test_reuse_layers.py、test_workflow.py|混合 20 mil 与 0.508 mm 等量，单位冲突拒绝，跨板拒绝，联合动作只一条响应。仅签名相同不拦，完整重复才拦。割线覆盖噪声、反转、首次 NFP、联动和量化越界。|
|test_result_storage.py、test_optimizer.py|本机和队列分别注入 A 前、A 后 B 前、删除中断，验证先有两哈希和摘要、观察 B 可供 C 反校、解保护后才回收、重复请求不二次登记，mock 不污染。|
|test_server.py、test_case_ui.py、dsh/test_host.mjs（本目录下）|查询前后状态逐字节一致，越权、旧 revision、跨案拒绝。纠偏失效撤销、direction 覆盖后仍可查，提示至多两条且脱敏。|

Carbon 12ed8766-ff4 返工验收补充（行号按本基线）：

|项与章节|离线输入 → 断言|
|---|---|
|1 · §6，test_server.py、dsh/test_host.mjs:93–96、test_case_ui.py|DSH 带正确 X-Via-Host 和 confirmed=true 直接创建、禁用或撤销 → 403 且状态不变。受信签名原包一次成功，改 scope 或重放无新增事件。工作区 19、任务 7 → 旧普通页面及 sync 发 19 得完整 state，旧面板任务头过期为 400，新查询发 caseRevision=7 得投影，6 为 409。|
|2 · §2/3/6，test_round_plots.py:95–110、test_workflow.py:328、test_agent_run.py:171、test_optimizer.py|无回执 R1、无窗、舍入 dB 或无锁计划 → 原评分可继续，重启重试仍一槽一条，改内容冲突，无 hit。传其他案 lockId → 拒绝。|
|3 · §4，test_result_storage.py、test_scoring.py、test_task_removal.py|V0 大场已释放后重评重选 → 用常驻 V0 对 V2。旧 V0 仅双图 → V1 unknown、自身留存后可按策略回收大场，V2 从 V1 有双哈希。新 V0 哈希丢失 → 禁放。removeFiles=false 不删原件。|
|4 · §2/5，test_reuse_layers.py:16、test_quantization.py、test_workflow.py|省略单位 11 → 11 mil，unit=inch → held，1 mm 循环小数按精确比取格。候选无改后拓扑仍可匹配已验动作，改后额外移孔或手工缺出发证明 → 不拦。响应等于 3 倍噪声 → 不估。|

回放按事件提交顺序逐案重建，冻结每次改模前可见的候选集、工况、原件、锁、当时评分与有效纠偏，屏蔽未来轮次、重评、归档结果及事后补录。每个查询内按规范完整动作去重，重试不重复计数。标签独立核验，未来实测只用于评估，不能输入查询。缺候选快照或标签单列不可评数，禁止以未求解当负例。

- 已知打偏拦截率 = 被明确转重定位且未推荐的已知打偏项 / 当时已有可比实测打偏证据的合格候选数。
- 重复拦截率 = 正确标 duplicate 数 / 独立回执核验为完整重复的合格候选数。两类重叠分报，合并时分子分母均按候选取并集去重。
- 误拦率 = 被上述任一机制误拦的已核实负例 / 已核实既非打偏也非重复的合格候选数。仅未加权不算拦截。
- 无证据推荐率 = 缺当时有效支持或存在冲突仍获正向推荐的项数 / 全部正向推荐项数。中性列表和纯检查不算推荐。各项报分子、分母、比例，零分母记 N/A，另报查询数、空返回与不可评数。

阶段 0 Carbon PASS 后直接进入阶段 1 核心实现及 Astra 只读专审。阶段 2 接线、反例回放和全量离线回归（本目录 Python unittest discover -s tests、dsh 下 Node 全部 test_*.mjs 与 Python test_install.py、涉及 JS 的 node --check），相同环境对照基线零新增失败，另一个轻量模型单轮复核。阶段 3 逐文件本地提交与独立复核，排除 start.cmd、debug.log 和临时文件，不动 main，不推送。终验汇总审查编号、指标、文件与本地 SHA。
