# 复现与 Swarm 协作记录

[总报告](README.md) · [联合设计](joint.md) · [预算审计表及逐次复算](audit.md#5-计量与联合实验结案) · [请求流水](requests.jsonl)

## 基线与分工

2026-12-21，`main`，`269100f89e26f978b79ea2cbd42d3819690f7240`。初始即有 9 个已修改文件，涉及 `delivery`、聊天 schema、SSE 读取、回答、样式、测试，以及未跟踪的 DSH 本地依赖。开始与结束 `git diff | shasum -a 256` 均为 `69e2d731da6af0f1963274a3c943cba4b5a8f4df3d8ad2f6fd1ecff92ed76f84`。这是跟踪文件的未暂存差异指纹，不覆盖依赖。先前交付回放、旧版搜索改分、历史压缩提示词试错见[交付](../agent-delivery-review.md)、[匹配](../search-match-replay.md)和[核验](../answer-checks-replay.md)。不重置工作区；只用这次的同一工作树重放。若只 checkout HEAD，前端和交付断言未必相同。

原生 Swarm 共享同一工作区，按新增路径分配写权限。开工前的模型清单为 GPT-6.3 Astra 路由组与怀宇两个入口，各有 Low、Medium、High、XHigh、Max，没有可核实的剩余额度、时限或独立推理旋钮。下表均为路由组实际档，不是被测的产品模型。成员额度指可自行发起的真实推理次数。任务板初始派工 #1–6、#34；协调者是唯一允许操作实验出口的人。没有把代理代码研究、独立标注、浏览器操作当成 FinOracle 评测模型调用；也没有另开模型裁判。

|成员 / 档位|复杂度与选择原因|新增范围、成果与验收|独立复核 / 实验额度|
|---|---|---|---|
|coordinator · High|极高，当前会话档位；架构和预算裁决|`study_live/panel/joint/totals/explain/fallback`、主报告及关联输出；并发预算、真实请求、三臂、搜索展示、完整回归|audit、blind 复算；全局≤400，实用47|
|match · XHigh|极高；跨分布误判、版本和统计风险|`study_match*`、[评分报告](match.md)；固定73组265对、阈值和候选函数，逐条理由、去重、分桶和成本|blind、signal、audit；0|
|blind · High|高；法律条件与独立命题|`study_blind*`、[新题](blind.md)；8份法源、26题78对，来源、拒绝理由与评分复核|候选和标签先分别锁定；0|
|signal · High|高；历史片段截断和错版风险|`study_signal*`、[原信号组](signal.md)；去分乱序的39片全部核对本地原文|match 逐 key 联接；0|
|latency · High|高；跨运行时、故障与持久化|`study_perf*`、[性能](perf.md)；历史249行、固定回放125行、4种恢复注入及可跑原型|audit 复跑，协调者真实联合；0|
|mechanism · Medium|中；公开实现溯源与确定性清点|`study_funnel*`、[机制](mechanism.md)；140题、14组件、归档与失败探针|audit 复现错卡；0|
|widgets · High|高；兼容未提交改动、跨端回退|[独立前端](../../frontend/study/)及[报告](ui.md)；固定样本、真实稿、SSE、交互计时、回退和7项测试|协调者委派浏览器、audit 反例；0|
|audit · High|高；错答、隐性收费、统计误报|`study_audit*`、[独立意见](audit.md)；16构造反例、逐稿、流水、联合与断连重验|协调者复跑，另有盲标复算；0|

辅助任务非额外 Swarm 成员：浏览器交互代理（flash）、独立图片评审代理（flash）和仅看匿名参考图的浏览器评审代理（flash）；均无产品推理额度，未提供独立思考档。**两个图片评审上下文都无法读取 PNG，未得到盲评分**，不把 DOM 断言或实现者偏好冒充盲评。原生 Swarm 本身已成功运行，视觉盲评局部受限。

### 协作与争议记录（对应任务板号）

- #12–23、#30–45：先定体裁与问题面板，按 `[生效日,失效首日)` 统一日期，制止把失效日也算有效；历史已看过的题只算回归。独立命题组曾见被剔除制度的部分旧标签，未见候选分。#40 新题数据摘要 `d258188a…` 与 #44 规则 `b6c01f68…` 分别冻结才交换；历史原信号由另一个成员核签。非人工专家双盲金标。
- #24、#46、#52、#55–57、#61、#66：两处独立复现 8% 正文配 9% 卡仍通过；H08、H10 的展示夹具不能替代实际交付材料；前端加入真实 OBS 与实际段落读取测试。禁止用 `linked`、单一状态或高匹配分作为许可。
- #36、#63、#67–79、#84：账本通过模拟失败和并发压力后才发请求；联合请求增量再次审查。首次提案不满足固定计划就停，保留失败；其后加规划约束，独立复建所有请求的摘要，不追补旧成功率。
- #60、#65、#78、#82：审核指出未校验返回 False，早期 PSR 还未真正执行合段；修订后显式核实 4 段与 2 段，并分别复测写异常和返回 False。否决合段，保留提交边界反例。
- #59、#68、#80–89：盲题规则收益在历史逐路信号中逆转；窄路提速但跨题集没有新增覆盖。拒绝全量换分、专题正则和硬性意图门槛。#88、#91–92 促成显示日期与片段号、辅助原文别名双向检查；后者不作全元数据绑定或通用审核器。

## 封账与复跑边界

|方向|计划|成功传输|传输失败 / 其中手动复试|计费口径请求|分项未用|阶段后全局余量|
|---|---:|---:|---:|---:|---:|---:|
|基线|60|1|0 / 0|1|59|399|
|可视化|90|27|0 / 0|27|63|372|
|延迟先导|100|1|0 / 0|1|99|371|
|检索|60|0|0 / 0|0|60|371|
|联合|60|18|0 / 1|18|42|353|
|预留|30|0|0 / 0|0|30|353|
|合计|400|47|0 / 1|47|353|353|

传输成功≠作答成功。闭账 `2281e969e0c05165a963ec5c418d62805ba7b0ecf07b24918500970127c82b30`；47 对 reserve/finish，无悬挂、无自动重试或未计量实验。38 stop、9 tool_calls；其中 n17–18 没有正文，n29 先导在工具计划校验失败。其余规划实际追加 6 次模型生成，已包括在内。仅 `deepseek-flash`，输入 175,606（命中142,975、未命中32,631），输出 6,168，合计 181,774。无可确认结算价，不报金额。若三种每百万 token 的实际单价分别为 h、m、o，等价 token 费用为 `(142975h+32631m+6168o)/1000000`，未计任何其他收费项。独立对账见[复算快照](../../backend/eval/study_audit_cross.json)。

单机只允许一个固定账本；排他锁、校验阶段余额/总余额/实验号、预占落盘并同步、再发送。HTTPX 默认连接重试为 0、禁重定向，不经 DSH、嵌入、重排或后台服务。失败不退。此机制不是跨机器限流，也不约束另起的生产服务。**研究已经结束，勿删除、重建、编辑或续写账本；复现只用下列离线入口**。真实执行参数留在代码中便于审计，不能把换密钥、换进程视为新额度。

## 可直接复跑

本节原始命令对应实施前的冻结数据。后续实现已变更交付守卫和故障恢复，**不要覆盖原快照**。现行回归入口与历史重放区别见[更新说明](update.md)。

macOS arm64、Python 3.11.15、Node 26.9.0，使用项目现有开发依赖；未安装额外包。以下从仓库根目录执行，未设置线上开关。扩展命令见[机制](mechanism.md)、[前端](ui.md)、[性能](perf.md)、[评分](match.md)各自末节。使用 zsh 或 bash，`cmp` 无输出为逐字一致。

```bash
set -eo pipefail
unset FIN_STUDY_JOINT STUDY_PERF_OUT STUDY_PERF_MIN STUDY_PERF_RECOVERY STUDY_EXPORT
cd backend
py=.venv/bin/python
d=../docs/finoracle-study
$py -m eval.study_live                         # 临时模拟账本，非真实调用
$py -m eval.study_panel                        # 全文哈希与内存交付
$py -m eval.study_audit_cross          # 校验原账本，按当前交付代码复评
$py -m eval.study_totals | cmp - "$d/totals.json"
$py -m eval.study_fallback             # 当前输出，内置原文辅助一致性断言
$py -m eval.study_match summary       # 原评分；模块导入指纹有变
$py -m eval.study_match raw | cmp - "$d/match-raw.jsonl"
$py -m eval.study_update | cmp - "$d/update.json"
$py -m eval.study_explain | cmp - "$d/search.html"
$py eval/study_perf.py | cmp - "$d/perf-data.json"
$py -m pytest -q --no-cov eval/study_joint.py eval/study_audit_budget.py eval/study_match_test.py eval/study_perf_lab.py
.venv/bin/ruff check eval/study*.py
cd ../frontend
node_modules/.bin/tsc --noEmit -p study/tsconfig.json
node_modules/.bin/vitest run --config study/vite.config.ts
npm test
node_modules/.bin/vite build --config study/vite.config.ts
node_modules/.bin/vite preview --config study/vite.config.ts
```

静态入口只监听回环地址，[固定对照](http://127.0.0.1:4197/?gallery)、[真实生成回放](http://127.0.0.1:4197/?mode=A&case=OBS)、[紧凑候选](http://127.0.0.1:4197/?mode=D)、[故障](http://127.0.0.1:4197/?mode=D&fault=broken)。`Ctrl+C` 停止，无业务开关或数据迁移。检索原型直接打开[离线页面](search.html)。

协调者验收：额外运行原仓库 `tests` 全集（保留 80% 门槛，覆盖率文件另放、进程内拒绝网络 socket 连接），**1,755 通过、1 跳过、7 个弃用警告，覆盖率 93.23%**。另有 358 项含研究脚本的定向断言通过，与全集重叠，不相加；该批不计覆盖。前端现有 169 项与独立 7 项通过，两个 TypeScript 检查通过。复核者早期只跑子集导致的全局覆盖率失败仍保留在审计报告中。未跑生产 Docker、向量服务、完整浏览器自动化、真实用户盲测或收费账单核验。
