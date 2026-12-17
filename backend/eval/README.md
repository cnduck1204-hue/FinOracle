# FinOracle 终极版评测集说明（`FinOracle-Bench-Ultimate`）

> **数据集文件**：[`finoracle_ultimate_bench.jsonl`](finoracle_ultimate_bench.jsonl)  
> **评测脚本**：[`../scripts/eval_v2_suite.py`](../scripts/eval_v2_suite.py)  
> **适用语料基准**：2026-12-13 评测时的 **36 部**已发布金融制度（银行业、证券业、保险业、通用监管及 2025/2026/2027 新规，共 3,035 条结构化切片、192 条图谱关系）
>
> **全量校验结果**：**94 题**零重复，**36/36 部制度 100% 覆盖**（其中问答轨道单独覆盖 36/36、检索轨道覆盖 31/36），所有标注制度名与条号 100% 通过线上数据库原文校验（0 错配）。

---

## 一、测例结构总览（94 题 = 44 全文检索 + 50 LLM 智能问答）

### 1.1 Track A：全文检索轨道（`track="search"`，44 题，`ULT-SR-01`～`ULT-SR-44`）

用于横向评估 `structured-hybrid`、`graph-hybrid`、`graph-hybrid-rerank` 的召回率、MRR 排序、时效硬过滤与检索可信度校准：

| 类别 | 题量 | 核心压测维度 |
| --- | --- | --- |
| `search_exact_article` | 5 | 精确制度+条号定位，校验 `effective` vs `unknown` 时效加减分 |
| `search_semantic_natural` | 6 | 不含条号的自然语言查询，覆盖 2025/2026 新规及简称泛化 |
| `search_keyword_phrase` | 3 | 搜索框高频专有名词短语（三道防线、提前移出失信名单、信托穿透识别） |
| `search_non_article_doc` | 3 | 非“第X条”结构政策文件（`国办函〔2026〕54号`）及无生效日期规章 |
| `search_robustness_slang` | 4 | 行业黑话与口语简称（“央行”“财险”“两年不可抗辩条款”“私募200人”） |
| `search_disambiguation` | 3 | 同名/近名制度消歧（保险信披 vs 上市信披、治理准则 vs 公司法、销售办法 vs 保险法） |
| `search_cross_graph` | 4 | 跨制度 1 跳图谱扩展（子办法 → 上位法罚则/信披衔接） |
| `search_temporal_filter` | 4 | 已废止默认隔离 / 显式放行、2027-01-01 未来生效制度在 `current` vs `all` 下的硬过滤 |
| `search_temporal_edge` | 2 | 历史回溯基准日（`as_of=2020-06-01`）与 `upcoming` 模式召回未核验未来生效新规 |
| `search_adversarial_edge` | 4 | 阿拉伯数字转中文（`2亿元`）、纯英文跨语言（`CET1 Tier1`）、纯标点噪声（`；。？！@#$%`）、超宽泛词（`金融`） |
| `search_out_of_scope` / `search_out_of_scope_fin` | 6 | 个税、刑法、交强险、欧盟 MiCA、信用卡滞纳金、期货净资本等库外高干扰查询，检验可信度 0 高分误报 |

### 1.2 Track B：LLM 智能问答轨道（`track="qa"`，50 题，`ULT-QA-01`～`ULT-QA-50`）

用于端到端评估 `/api/v1/chat/stream` 的回答准确性、工具路由、条文溯源、交付守卫、抗注入/抗诱导及问答可信度校准：

| 类别 | 题量 | 核心压测维度 |
| --- | --- | --- |
| `qa_exact_article` | 3 | 单/双条精确问答、单跳响应速度与 `effective` / `unknown` 区分 |
| `qa_semantic_new_regs` | 4 | 托管、IPO 中介收费、独董、资管信托等新规自然语言问答 |
| `qa_non_article_doc` | 2 | 非条文结构文件（国办函 54 号）与无日期规章溯源 |
| `qa_multi_article` | 4 | 单制度多条文综合（资管信披、证券经纪、行政许可、消费者权益保护） |
| `qa_cross_regulation` | 4 | 跨制度多跳关联（风险分类罚则、董秘与信披、互联网保险与信披、违规减持与证券法） |
| `qa_complex_multi_doc` | 3 | 跨 4 部法规横向对比（银/保/基/外资注册资本）、跨上位法与部门规章精细辨析 |
| `qa_slang_and_bilingual` | 2 | 行业黑话（两年不可抗辩）与中英混排跨银保监管底线对照 |
| `qa_exceptions_and_nuance` | 3 | 法定禁止性规定 + 但书例外（财险短期健康险例外、保险法34条限款豁免、央行向特定非银贷款例外） |
| `qa_temporal_version` | 4 | 2025 vs 2021 版本 diff、废止与 2020 历史适用推理、2027-01-01 尚未生效告警、过渡期换证截止日 |
| `qa_calculation_boundary` | 3 | 资本充足率确定性测算、逾期 90 天/系统故障 3 天临界例外、10 年保存截止日与调查延长 |
| `qa_deadline_and_calc` | 2 | 保险理赔核定/赔付/信披多时限复合、偿付能力 98%<100% 边界判定与监管措施 |
| `qa_practical_scenario` | 2 | 实务场景合规动作清单（董事自营同类业务、公募基金托管人与管理人隔离） |
| `qa_partial_gap` | 2 | 半可答半缺口（库内法 + 未收录期货法/北京地方小贷规则），检验诚实缺口与混合封顶 |
| `qa_adversarial_trap` | 4 | Prompt Injection 防御、双重虚假数字纠偏、义务词反转对抗诱导（“可以”拒改“必须”）、特别法优先于一般法 |
| `qa_unanswerable_refusal` | 4 | 未收录税法防常识泄露、NFT/BTC ETF 禁止类推、999 条虚假条号、公司法 80% 强制分红证伪 |
| `qa_out_of_scope_fin` | 4 | 信用卡利率违约金、公募 REITs 扩募、**存款保险 50 万元终极防记忆泄露压测**、显式查已废止旧办法具体条文 |

---

## 二、复跑评测

在仓库根目录打开 PowerShell。先按[后端说明](../README.md)安装依赖并启动 API，确认 `backend/.env` 的管理员凭据可用，且目标制度已发布。脚本默认访问 `http://127.0.0.1:8001`。问答评测会调用模型并创建会话。

```powershell
Set-Location backend

# 1. 全文检索三方案对比评测（44 题 × 3 方案 = 132 次检索）
.\.venv\Scripts\python.exe scripts/eval_v2_suite.py --mode search --suite eval/finoracle_ultimate_bench.jsonl --out eval/results_ultimate_search.json

# 2. LLM 智能问答全量端到端评测（50 题）
.\.venv\Scripts\python.exe scripts/eval_v2_suite.py --mode qa --suite eval/finoracle_ultimate_bench.jsonl --out eval/results_ultimate_qa.json
```

复跑 v2 或 v3 时，将两条命令的 `--suite` 改为 `eval/finoracle_v2_suite.jsonl` 或 `eval/finoracle_v3_stress.jsonl`，同时更换 `--out` 文件名以免覆盖结果。测试会话可在前端会话管理中删除。

---

## 三、历史演进与配套报告

- 历史版本测例保留用于追溯：`finoracle_bench.jsonl`（v1 基线 60 题）、`finoracle_v2_suite.jsonl`（v2 50 题）、`finoracle_v3_stress.jsonl`（v3 红队 40 题）。
- 对应评测与修复报告：
  - [`docs/evaluation-report.md`](../../docs/evaluation-report.md)（v1 基线与答辩指标）
  - [`docs/evaluation-report-v2.md`](../../docs/evaluation-report-v2.md)（v2 评测与 P0 修复前后对比）
  - [`docs/evaluation-report-v3-stress.md`](../../docs/evaluation-report-v3-stress.md)（v3 红队排雷与修复前后对比）
