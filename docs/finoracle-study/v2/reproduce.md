# 复现、验收与 Swarm 协作记录

[主报告](README.md) · [回放时点与口径](replay.md) · [预算审计](audit.md) · [真实浏览器](browser.md)

## 运行边界

本地 macOS、Python 3.11.15、Node 26.9.0、Chromium 156.0.8078.4。沿用已有虚拟环境、前端依赖、DSH 本地依赖、Git 历史与 `data/regulations`，不需启动生产 API、Redis、索引、真实 DSH 或数据库。以下命令从仓库根目录开始，脚本采用 zsh 或 bash。基线提交 `6991ff5` 保存本轮开始前的研究、测试与实现；请保留 Git 历史，不使用浅克隆。

所有真实推理均由协调者独占的[固定输入脚本](../../../backend/eval/v2_live.py)经过原有[加锁预占出口](../../../backend/eval/study_live.py)执行。默认只重建请求体指纹；51 次封账后即使误传发送参数，也应拒绝重跑。不要清空、回退或复制可写账本以获取额度。四次真实调用顺序固定；没有自动后续工具、SDK 重试、Embedding、Reranker、图谱、视觉模型或模型裁判。研究用本地测试和 Swarm 开发协作不是 FinOracle 推理调用。没有引入生产全局限流器或更改现网配置。

## 一键离线回归及核账

```sh
set -eo pipefail
unset FIN_STUDY_JOINT
export PYTHON_DOTENV_DISABLED=1 DSH_TELEMETRY_DISABLED=1
(
  cd backend
  .venv/bin/python -B -m eval.v2_regression
  .venv/bin/python -B -m eval.v2_live                  # 仅打印四份请求摘要
  .venv/bin/python -B -m eval.v2_audit --ledger
  .venv/bin/python -B -m eval.v2_replay_compare
  .venv/bin/python -B -m eval.v2_live_replay | cmp - ../docs/finoracle-study/v2/live-after.json
  .venv/bin/python -B -m eval.v2_audit | cmp - ../docs/finoracle-study/v2/audit-after.json
  .venv/bin/python -B -m eval.v2_audit --edges | cmp - ../docs/finoracle-study/v2/audit-edges.json
  .venv/bin/python -B -m eval.v2_evidence | cmp - ../docs/finoracle-study/v2/evidence-after.json
  .venv/bin/python -B -m eval.v2_tools | cmp - ../docs/finoracle-study/v2/tools.json
  .venv/bin/python -B -m eval.study_update | cmp - ../docs/finoracle-study/update.json
  .venv/bin/python -B -m eval.study_match raw | cmp - ../docs/finoracle-study/match-raw.jsonl
  node --test dsh/bridge.test.mjs
)
(
  cd frontend
  npm test
  node_modules/.bin/vitest run --config study/vite.config.ts
  npm run build
  node study/v2-browser.mjs
)
```

[离线入口](../../../backend/eval/v2_regression.py)清除真实联合试验开关，在 pytest 主进程禁止 IP 连接。包含项目 `tests`、历史预算/联合/匹配/性能实验、独立评审、终态故障与真稿交叉复放。完整验收保留覆盖率 80% 门槛。它不是通用沙箱；另外的 DSH 测试使用本地模拟提供方，浏览器脚本使用本地 HTTP 夹具。特别注意：历史 `study_totals` 和 `study_audit_cross` 记录的是当时 47 次、旧提示和旧工具 schema，不是本轮核账命令。现账本用上面新版审计，保留并验证旧 94 行完整前缀，不将 102 行当作 102 次请求。

|项目|最终结果|
|---|---|
|完整 Python 回归（含独立审计）|1,965 通过，1 跳过（未安装可选 `rapidocr`），7 个依赖弃用警告；覆盖率 93.49%|
|前端应用 / 历史研究|207 / 7 通过；TypeScript 和 Vite 构建通过|
|DSH 真实桥接、本机模拟提供方|3 通过；生产推理 0|
|工作台 Chromium|原有聊天 E2E 11 通过；新版专项与旧版同 3 场景 × 两个尺寸，12/12，另验新版清单与交互试算|
|独立复核|旧快照还原后两端源码指纹、22 题非计时结果与 A 臂一致；当前两端指纹与 B、C 臂一致。账本前缀、4 份请求体摘要、历史匹配结果及上次实施快照全部复算通过。子集之间有重叠，不合计为新增测试数。|

第一次用 Python 标准输入临时运行时，macOS 多进程不能重新导入 `<stdin>`，并发预算测试失败。改为可导入模块重跑，未改并发、断言或覆盖率门槛。按题局部运行 `--no-cov` 只用于定向或计时，不用它替代全量验收。

## 还原旧应用与重复实验

[文件摘要](baseline.json)列出本轮改变或新增的前后端应用和桥接文件。[恢复器](../../../backend/eval/v2_baseline.py)先校验现文件摘要，再从基线提交 `6991ff5` 读取变更前的文件并验证摘要，只写入仓库外新目录，不切换分支、不修改索引。恢复供回放所需的源代码和资料，链接原始公开法规目录与前端依赖，复制当前账本为只读输入，不复制 `.env` 或真实实验入口，不是可部署环境。若路径已存在或文件改变应停止，不能对用户工作树强制覆盖。示例：

```sh
set -eo pipefail
unset FIN_STUDY_JOINT
export PYTHON_DOTENV_DISABLED=1
export BASE="$PWD/../FinOracle-v2-baseline-$(date +%Y%m%d%H%M%S)"
export OUT="${BASE}-results"
PY="$PWD/backend/.venv/bin/python"
"$PY" -B backend/eval/v2_baseline.py "$BASE"
(cd "$BASE/backend" && "$PY" -B -m eval.v2_live_replay) | cmp - docs/finoracle-study/v2/live-before.json
PYTHONPATH="$BASE/backend" "$PY" -B backend/eval/v2_evidence.py --baseline | cmp - docs/finoracle-study/v2/evidence-before.json
(cd frontend && SIDE=before APP_ROOT="$BASE/frontend" node study/v2-browser.mjs)
```

接着按[三臂复跑](replay.md#复跑)用相同 `BASE` 和 `OUT`，跳过已经执行的恢复命令。重复 12 次会重新测量本机时延，不能要求时钟与原 JSON 一致；看非计时字段、分母、各臂执行顺序和源码摘要。其他单独步骤见[路由](route.md#复现)、[工具](tools.md#复现)、[证据](evidence.md#复现)、[Markdown](stream.md)、[组件](visual.md)、[浏览器](browser.md)及[独立审计](audit.md)。本次额外的浏览器会话在本地测试登录弹窗暂停，没有使用真实用户凭据，也未将该会话记为一次验收。

## 原生 Swarm 分工与交叉检查

开工基线 `269100f89e26f978b79ea2cbd42d3819690f7240`，含 22 个已有跟踪文件修改及既有未跟踪研究、测试和代码。以实际内容冻结而非将已有改动算作新增。所有成员在同一工作区按文件分工；均为 GPT-6.3 Astra 路由组，表中为实际选择的推理档位。本地历史实验的 `deepseek-flash` 是被测产品模型，不是 Swarm 成员。验收后按要求拆为基线与 2.0 两次本地提交，未推送、上线或新增业务模块。

|所有者 / 档位|主要写入及复核对象|
|---|---|
|协调者 · High|[交付与表格绑定](../../../backend/app/agent/delivery.py)、[日期](../../../backend/app/agent/report_calendar.py)、[段落协议](../../../backend/app/schemas/chat.py)、[SSE 提交](../../../backend/app/api/v1/endpoints/chat.py)、日历/协议回归、基线与真稿交叉测试、全局账本和总报告|
|evidence · XHigh|[负向检查](../../../backend/app/agent/explicit_conflicts.py)、[比例与运算符](../../../backend/app/agent/rate_bindings.py)、[版本锁](../../../backend/app/agent/regulatory_evidence.py)、20 对与历史回归|
|routing · High|[原文直达与批查](../../../backend/app/agent/verified_lookup.py)、路由测试、SQLite 及 ASGI 三臂消融|
|llm · High|[工具网关](../../../backend/app/agent/tools.py)、[模型提示](../../../backend/app/agent/context.py)、[桥接](../../../backend/dsh/bridge.mjs)及其测试、回执与工具消融|
|stream · XHigh|[增量组件](../../../frontend/src/components/ChatPreview.tsx)、[SSE 解析](../../../frontend/src/lib/chat-stream.ts)、[工作台](../../../frontend/src/pages/WorkspacePage.tsx)、请求客户端、类型、停止和滚动测试|
|visual · High|[回答](../../../frontend/src/components/ChatAnswer.tsx)、[组件](../../../frontend/src/components/ChatWidgets.tsx)、[投影](../../../frontend/src/lib/chat-presentation.ts)、样式、复制和导出测试|
|bench · High|[固定面板](../../../backend/eval/v2_replay_cases.py)、[ASGI](../../../backend/eval/v2_replay.py)、[SSR](../../../backend/eval/v2_replay_ui.mjs)、[回归门禁](../../../backend/tests/test_v2_replay.py)及三臂统计|
|browserqa · Medium|[浏览器工程回放](../../../frontend/study/v2-browser.mjs)、宽窄屏截图及交互断言|
|audit · XHigh|仅[独立审计](../../../backend/eval/v2_audit.py)、[故障测试](../../../backend/eval/v2_audit_stream.py)及审计结果，未写产品实现或发真实请求|

任务板证据链：#1–8 派工；#13、#25–26 核对基线原本有真实增量并协商新头；#30、#32 在实现前冻结两组不同反例；#47–53 表格与错条号复核；#56–57、#63、#72、#76 纠正断线夹具和中断提示；#65–67、#73–74、#80 失效日与真实推理审计；#85 清单及改数；#86、#94 新困难样本保留失败；#91–98 指纹不符重采 B/C、保留首测并独立复算。首次重测和最终数据都保留，不挑选更快一轮。
