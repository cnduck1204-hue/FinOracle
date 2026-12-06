# FinOracle 统一评测与答辩论证报告

> **评测日期**：2026-12-05\
> **评测语料库**：28 部已发布金融制度（银行业、证券业、保险业、通用监管）+ 1 个历史归档版本，共 **2,755 条**已发布结构化知识点切片（总切片 2,823 条），知识图谱 **144 条**关系（显式 139 条 + 语义近邻 5 条）及 **224 条**条文级援引明细。\
> **评测数据集**：[`backend/eval/finoracle_bench.jsonl`](../backend/eval/finoracle_bench.jsonl)（60 题全量，覆盖 6 类核心能力）\
> **复现脚本**：[`backend/scripts/eval_finoracle_bench.py`](../backend/scripts/eval_finoracle_bench.py)

---

## 一、企业验收指标核验总览

| 验收维度 | 任务书指标要求 | 实测结果 | 达标状态 |
| --- | --- | --- | --- |
| 知识库规模 | 核心知识点 ≥ 1,000 条 | 28 部已发布金融制度，**2,755 条**已发布知识点切片 | **达标（2.76×）** |
| 问答准确率 | 答案准确率 ≥ 85% | 60 题全量 E2E：自动严格口径 **90.00%（54/60）** / 自动旧口径 **96.67%（58/60）** / 人工复核 **96.67%（58/60）**；可答复题 **98.00%（49/50）** | **达标（+11.7pp）** |
| 响应速度 | 响应时间 ≤ 2s（按检索/首字口径） | 检索冷查 P50 **193.1ms** / 热缓存 P50 **6.5ms**（100% 命中）；问答首字 TTFT **P50 500.8ms / P95 1,721.9ms**；精确条文单跳平均总耗时 **1.79s**；全量总耗时 P50 **3.21s** / P95 **6.52s** | **检索与 TTFT 全面达标** |
| 测试覆盖率 | 核心模块覆盖率 ≥ 70% | 全量单测 **1,157 passed, 2 skipped**，后端总覆盖率 **93.40%**（前端 114 passed） | **达标（+23.4pp）** |
| 领域特色能力 | 条文关联、时效管理、可信度、溯源 | 图谱增强检索 `graph-hybrid`、生效日硬过滤与跨午夜缓存、新旧版本条文 diff、可信度打分、`TurnEvidence` **100%** 制度引用准确率与 **100%** 证据支持率 | **全面达标** |

---

## 二、`FinOracle-Bench` 评测集设计

共精标 **60 题**（6 类能力各 10 题），每题标注标准制度、标准条号、参考答案、关键事实词与拒答标记：

| 能力类别 | 题量 | 覆盖场景 |
| --- | --- | --- |
| `exact_article`（条文精确查询） | 10 | 指定制度与条号的精确数值/条款定位（如《商业银行法》第十三条、《资本管理办法》第二十六条） |
| `semantic_query`（自然语言语义查询） | 10 | 不含条号的业务自然语言提问（如逾期 90 天归类底线、储备资本比例、保管箱实际使用人核验） |
| `multi_article`（多条文综合问答） | 10 | 需综合同一制度内 2～3 条条文作答的复合问题 |
| `cross_regulation`（跨制度关联问答） | 10 | 子办法援引上位法罚则、部门规章与法律衔接、新旧办法废止关系等跨制度推理问题 |
| `temporal_version`（时效与新旧版本对比） | 10 | 现行有效 vs 已废止判断、施行日期核验、2021 版 vs 2025 版《上市公司信息披露管理办法》条文变动对比 |
| `unanswerable_refusal`（无答案与错误前提拒答） | 10 | 未收录法律（刑法、个税法、美国法案）、不存在条号、错误前提（如“公司法强制 80% 分红”） |

---

## 三、检索层四组正交消融实验

在 `FinOracle-Bench` 全部 42 道可检索题上，**禁用两层缓存并按题轮换 4 组顺序**，同口径冷查对比 `structured-hybrid`、`structured-hybrid-rerank`（组 E）、`graph-hybrid` 与 `graph-hybrid-rerank`（DashScope `gte-rerank-v2`，42/42 均实际执行精排）：

### 3.1 全局指标对比（同口径冷查 + 热缓存）

| 检索方案 | Doc Recall@5 | Doc Recall@8 | Article Recall@8 | MRR@8 | 检索耗时 P50 / P95 |
| --- | --- | --- | --- | --- | --- |
| `structured-hybrid`（Baseline） | 89.1% | 90.3% | 87.9% | 0.827 | 165.3 ms / 439.8 ms（冷） |
| `structured-hybrid-rerank`（组 E，纯精排） | 90.9% | 90.9% | 86.9% | **0.856** | 319.9 ms / 463.6 ms（冷） |
| **`graph-hybrid`（默认方案）** | **91.9%** | **98.2% (+7.9pp)** | **91.5% (+3.6pp)** | 0.816 | **193.1 ms / 272.7 ms**（冷） |
| `graph-hybrid-rerank`（含直接援引保底） | 89.7% | 93.2% | 88.3% | 0.840 | 332.7 ms / 413.5 ms（冷） |
| `graph-hybrid` + 两层 Redis 缓存 | 91.9% | 98.2% | 91.5% | 0.816 | **6.5 ms / 11.1 ms**（热命中 15/15） |

### 3.2 跨制度关联（`cross_regulation`，10 题）核心消融

| 检索方案 | 跨制度 Doc Recall@8 | ≥2 部关联制度命中率 | Article Recall@8 | MRR@8 |
| --- | --- | --- | --- | --- |
| `structured-hybrid`（Baseline） | 59.2% | 40.0%（4/10） | 63.3% | 0.658 |
| `structured-hybrid-rerank`（组 E） | 61.7% | 40.0%（4/10） | 66.7% | **0.746** |
| **`graph-hybrid`** | **92.5% (+33.3pp)** | **100.0%（10/10）** | **86.7% (+23.4pp)** | 0.662 |
| `graph-hybrid-rerank` | 71.7% | 60.0%（6/10） | 70.0% | 0.677 |

**正交消融结论**：
1. 组 E（`structured-hybrid-rerank`）证明纯精排仅提升首位排序（全局 `MRR@8` +0.029），几乎不提升跨制度召回（`Doc R@8` 仅 +0.6pp）；召回跃升（跨制度多文档命中 40% → **100%**、条文召回 +23.4pp）**全部归因于知识图谱扩展**，且冷查仅增加约 **27.8ms**。
2. 精排截断阶段为直接援引增加保底槽位后，`graph-hybrid-rerank` 跨制度多文档命中从 40% 恢复至 60%（`Doc R@8` 61.7% → 71.7%），但仍引入约 +140ms 延迟，因此线上保持 `RERANK_ENABLED=false` 默认关闭、按需可开关，以 `graph-hybrid` 为默认方案。
3. 两层 Redis 缓存将冷检索 **193.1ms** 压缩至 **6.5ms（热命中 100%，提速 ~30×）**，且发布、下架、元数据更新及图谱复核均在事务提交后递增 `kb_version` 即时失效。

---

## 四、端到端问答层全量评测（60 题）

通过真实部署的 `POST /api/v1/chat/stream`（`dsh` Agent Loop + `graph-hybrid` + `TurnEvidence` + `compute_confidence` + 生效日硬过滤）对全部 **60 题**（6 类各 10 题，0 协议失败、60/60 观测到真实 TTFT 与工具次数）进行全量评测：

| 指标 | 实测结果 | 说明 |
| --- | --- | --- |
| **总体准确率（全量 60 题）** | 严格自动口径 **90.00%（54/60）** / 旧自动口径 **96.67%（58/60）** / 人工复核 **96.67%（58/60）** | 均远超 ≥ 85% 企业验收指标（注：4 道带引用解释型正确拒答被严格自动口径标为待复核，人工核验均属正确拒答） |
| **可答复题准确率** | **98.00%（49/50）** | `exact_article` / `semantic_query` / `multi_article` / `cross_regulation` 四类全达 **100%（40/40）**，`temporal_version` **90%（9/10）** |
| **拒答表现（10 题）** | 人工复核 **90%（9/10）** | 9/10 明确拒答且不编造条号（含 4 题附带相近制度条文纠偏前提）；1 题（`FO-RF-06`）在指出未单设 NFT 权重后尝试按“其他资产”推演 |
| **证据支持率** | **100.00%（50/50）** | 全部可答复题均附带可溯源的结构化条文/版本引用 |
| **引用制度准确率** | **100.00%（50/50）** | 0 错误引用 |
| 可信度评分分布 | 可答复正确题均值 **78.43（P50 80.0）**；错误题 **61.0** | 与证据数量、时效确认度呈良好区分 |
| **真实 TTFT / 总耗时** | TTFT **P50 500.8ms / P95 1,721.9ms**；总耗时 **P50 3.21s / P95 6.52s** | 精确条文单跳平均总耗时 **1.79s**（≤ 2s），平均工具调用 **1.85 次**（多工具题 34/60） |

### 4.1 失败用例归因与定向加固（2026-12-06）

基于 60 题全量 E2E 实测明细（[`backend/eval/results_e2e.json`](../backend/eval/results_e2e.json)）逐题归因，自动严格口径未通过的 6 题中，4 题为“正确拒答但附带相关制度条文纠偏引用”（人工复核已确认正确），真正需要系统修复的仅 **2 题**：

| 题号 | 类别 | 归因阶段 | 真实根因 | 定向修复措施 |
| --- | --- | --- | --- | --- |
| `FO-TV-02` | `temporal_version` | `delivery_drop`（交付守卫误伤） | `compare_document_versions` 复用了状态类 `VersionEvidence`，导致 `CitationBuilder.render()` 将版本对比结论整段覆写为纯时效声明；且 `diff_articles` 仅写入截断后的前 20 条，新增条文被挤出窗口触发丢弃 | 区分 `VersionEvidence.kind=("status"\|"diff")`，版本对比保留正文并挂引用；`changes` 优先保底 `added/removed`，`diff_articles` 写入全量变动条号 |
| `FO-RF-06` | `unanswerable_refusal` | `over_extrapolation`（拒答后越界类推） | 正确指出未单设 NFT 数字藏品风险权重后，继续自行类推归入“其他资产”并给出 100% 权重 | 在 `SYSTEM_PROMPT` 明确禁止无专门规定时的类推归类与比例外推，并补齐安全与边界回归测试 |
| `FO-RF-04/05/08/10` | `unanswerable_refusal` | `refusal_with_citations`（口径差异） | 均已明确拒答且未编造条号，仅因附带纠偏引用或提示词被严格自动口径标为待复核 | 人工复核确认正确拒答；在评测脚本新增 `failure_attribution` 阶段归因统计 |

同期完成三项收尾加固：① 补齐 `SYSTEM_PROMPT` 不可信数据隔离边界与 Prompt Injection 安全回归单测；② 在 `delivery.py` 增加纯规则级“任意性义务（`可以`）→ 强制性义务（`必须/应当/不得`）”反转拦截；③ 新增可空 `expiry_date` 字段迁移与统一 `TemporalPolicy` 封装，补全 `effective_date <= as_of < expiry_date` 双边界过滤。

---

## 五、测试覆盖率核验

执行 `cd backend && uv run pytest -q`：
- **后端单测**：**1,157 passed, 2 skipped, 0 failed**，总覆盖率 **93.40%**（远超 70% 企业要求与 80% 工程门槛）。
  - 核心检索、缓存与图谱模块：`services/search.py` **93%**、`services/knowledge_graph.py` **97%**、`services/version_diff.py` **83%**、`services/document_publishing.py` **100%**、`services/document_library.py` **97%**、`services/graph_admin.py` **98%**、`services/graph_build.py` **96%**、`services/pipelines.py` **97%**、`schemas/search.py` **100%**。
  - 静态检查：`uv run ruff check .` 零告警通过。
- **前端单测与构建**：`vitest` **114 passed**，`tsc --noEmit && vite build` 零错误通过。

---

## 六、三大核心技术创新与答辩命题论证

1. **创新一 · Temporal-Aware RAG（面向金融制度的时序感知检索与精准定位）**：
   - **量化证据**：按金融制度天然“条”单元切片 + 稠密向量/BM25 RRF 双路融合 + 精确条号工具 `get_article`，在 `exact_article` 与 `semantic_query` 两类题上达到 **100% Doc Recall@8、100% Article Recall@8、MRR@8 = 1.000 / 0.950**，端到端精确条文问答准确率 **100%**；配合独立时效硬约束（`TemporalPolicy` 生效/失效双边界、`repealed` 默认过滤、`not_yet_effective` 显式区分与冲突告警）及轻量化 `compare_document_versions` 版本 diff（实测精准识别 2021 vs 2025《上市公司信息披露管理办法》新增 2 条、修订 57 条），时效与版本类端到端问答基线达 **90%（9/10）**，且已定位并修复唯一交付误伤 `FO-TV-02`。
2. **创新二 · Article Graph-Enhanced RAG（基于条文依赖图谱的混合检索）**：
   - **量化证据**：在 `cross_regulation` 跨制度评测中，普通 Hybrid RAG（`structured-hybrid`）仅命中单一子办法导致多文档命中率只有 **40%**、条文召回率 **63.3%**；引入 `graph-hybrid` 1 跳图谱扩展与直接援引保底后，多文档命中率跃升至 **100%（+60pp）**，条文召回率提升至 **86.7%（+23.4pp）**，跨制度端到端准确率达 **100%（10/10）**。
3. **创新三 · Evidence-Driven Agent Harness（基于证据约束与交付守卫的可信问答引擎）**：
   - **量化证据**：在全量 **60 题**端到端评测中，所有答复引用均由后端依据本轮 `TurnEvidence` 与规则级交付守卫（条号、文号、排他词、义务词反转与不可信数据隔离）强校验并回填真实出处，实现 **100% 证据支持率（50/50）**、**100% 引用制度准确率（0 错误引用）** 与 **90% 人工复核拒答率（9/10，0 编造条文）**，杜绝了普通 LLM Agent 常见的“编造条号、张冠李戴、把已废止规定当现行有效”等金融合规高危幻觉。

---

## 七、可复现评测命令

```bash
# 1. 检索层四组消融（structured-hybrid / graph-hybrid × rerank=False/True，双层缓存禁用冷查 + 隔离预热热查）
cd backend && uv run python scripts/eval_finoracle_bench.py --mode retrieval --out eval/results_retrieval.json

# 2. 端到端 Agent 问答全量评测（60 题，含真实 TTFT、唯一工具 ID 计数与拒答拆分）
cd backend && set -a && source .env && set +a && \
  uv run python scripts/eval_finoracle_bench.py --mode e2e --all \
  --username "$ADMIN_USERNAME" --password "$ADMIN_PASSWORD" --out eval/results_e2e.json

# 3. 后端全量单测与覆盖率核验
cd backend && uv run pytest -q
```
