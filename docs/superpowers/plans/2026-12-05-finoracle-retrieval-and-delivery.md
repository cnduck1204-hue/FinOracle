# FinOracle 检索与问答交付修改计划

> 按任务逐项执行。每项先用现有测试或最小复现固定问题，再做改动和验证。以独立变更提交，便于回滚。

**目标**：恢复两层检索缓存，确保现行法规检索遵守生效日边界，建立可复现的评测基线，再按证据优化图谱和 Agent 延迟。

**方案**：沿用现有检索、索引、版本和 DSH 接口。先处理可确认的问题，再用四组消融和全量问答决定排序变更。Agent 并发以实际工具耗时为启动条件。

**环境**：Python、FastAPI、SQLAlchemy AsyncSession、MySQL、Redis、向量库、DSH、Docker Compose。依据为当前源码、`docs/roadmap.md`、`docs/evaluation-report.md` 和 `backend/eval/` 的存档结果。

## 范围与约定

- 执行顺序为 0 → 1/2 → 3 → 4 → 5 → 7。任务 1、2 可分别验收。任务 6 由重新采集的性能数据决定，做完后再更新最终报告。
- 时效计算拟使用 `Asia/Shanghai` 的业务日期，且每次请求只取一次日期。日期为空、状态未知或日期与登记状态冲突时，答复须体现证据的不确定性。涉及现行有效的肯定结论按更保守的证据处理。
- 公开检索 API 继续使用现有 `include_not_yet_effective` 参数及其默认值。Agent 搜索默认按现行口径，明确查询未来新规时允许显式纳入。历史版本查询继续走现有版本对比能力。
- 前后对照固定数据、模型、请求参数和输出证据上限。线上默认变更要有独立回滚路径。测试使用隔离账号和环境。

## 0. 固化复现和部署基线

文件与入口为 `backend/compose.yaml`、`backend/app/api/v1/endpoints/chat.py`、`backend/scripts/eval_finoracle_bench.py` 和现有评测 JSON。

- [ ] 记录代码提交、知识库版本或数据快照、模型配置、部署生效超时及缓存开关。另存本次基线，保留已提交结果。
- [ ] 固定三类样例。重复检索同一查询以观察两层缓存，修改已发布版本的时效元数据后重复查询，以及发起一道必经检索工具的问答并记录原始 SSE。
- [ ] 把接口阶段耗时、工具开始与结束、首个非空增量和最终响应与服务端日志对照。现有存档中的零工具次数、TTFT 等于总耗时只作为复现线索。

**验收**：可以定位观测数据来自哪次运行；能够判断 SSE 是未产生、未传到客户端、被缓冲，还是被脚本漏计。部署环境无法取得时，记录本地默认值和待核对项。

## 1. 恢复 Redis 缓存并覆盖失效路径

涉及 `backend/app/rag/indexing/embedding.py`、`backend/app/rag/retrieval/hybrid.py`、`backend/app/services/search.py`、`backend/app/cache/search_cache.py`、`backend/app/services/document_library.py`、`backend/app/services/document_publishing.py`。先排查有公开检索影响的图谱变更入口。

- [ ] 用 `backend/tests/test_phase3_perf_and_cache.py` 补默认 provider 路径的复现。现有显式注入缓存的用例继续覆盖两层行为。
- [ ] 为默认 DashScope provider 开启缓存。让显式传入的 `SearchCache` 从搜索服务经检索协议传到查询向量路径，并同步图谱、视觉及测试替身的接口，禁用实例同时绕过两层缓存。复用现有模型标识、知识库版本号和可见版本集合。
- [ ] 在成功提交会影响已发布检索结果的元数据更新后失效结果缓存。核对发布、下架、已发布图谱关系变更等写路径；仅给实际会改变检索内容的入口补失效。失败或回滚的数据库事务不推进缓存版本。
- [ ] 验证 Redis 故障时请求能回退。记录失效失败。在恢复场景验证旧条目处于 TTL 边界内的行为；如果旧规则或证据可见性会受影响，则先通过关闭开关或对对应结果绕过缓存来控制影响，再启用结果缓存。

**验收**：相同请求第二次命中结果缓存；改变 Top-K 等结果键但保留查询时命中向量缓存；修改已发布元数据或图谱后首查重算；下架内容不会出现在缓存响应中；Redis 不可用、显式禁用和事务回滚都通过。回滚开关为 `SEARCH_CACHE_ENABLED=false`，发布前确认目标环境的注入方式。

## 2. 统一问答默认超时

涉及 `backend/.env.example`、`backend/compose.yaml` 和 `backend/app/core/config.py`。

- [ ] 将示例和 Compose 回落值与 Python 默认值对齐为 30 秒。保留显式环境覆盖和现有全轮 deadline。
- [ ] 在无覆盖值与显式设值两种条件下解析 Compose 配置。对已有环境另查实际注入值，示例文件变更不会改写既有部署配置。
- [ ] 跑 `test_chat_stream_deadline_survives_slow_delivery`，核对超时后流和工具更新正常结束。

**验收**：默认环境解析为 30 秒，显式覆盖仍生效，超时路径仍受控。发布后记录超时率和长尾延迟；需要回滚时用部署环境变量恢复原值。

## 3. 给现行法规检索加生效日边界

涉及 `backend/app/repositories/documents.py`、`backend/app/services/search.py`、`backend/app/cache/search_cache.py`、`backend/app/agent/tools.py`、`backend/app/agent/context.py`。核对 `regulations.py`、`citations.py` 和历史证据复用路径是否能绕过现行语义。

- [ ] 在 `published_ids()` 支持由调用方传入仅供内部使用的业务日期。当 `include_not_yet_effective=False` 时，沿用已废止和登记为未生效的过滤，并排除 `effective_date > 日期` 的记录。日期缺失沿用登记状态，状态未知时在答复中标明待核验。
- [ ] Agent 的 `search_knowledge` 参数及工具说明默认排除未来规则；明确查新规可显式纳入。核查直查条文、引用交付和历史证据复用：允许展示明确请求的未来规则，现行结论不得把这些规则当依据。
- [ ] 现行检索结果缓存键加入本次业务日期，查询向量键继续复用。在图谱一跳扩展和二次召回上断言使用同一可见版本集合。
- [ ] 用固定日期验证生效日前一天、生效日当天、未知日期、未来日期与状态冲突、显式查询未来新规、跨午夜缓存、历史证据复用。登记仍为未生效的条目不自动改为有效，日期与状态冲突的样例应能被识别。

**验收**：现在与未来的搜索意图均有端到端样例；有日期的未来条文无法进入现行证据；跨午夜不复用前一天的结果缓存。覆盖 `test_document_repositories.py`、`test_search_api.py` 和 `test_chat_api.py`。

## 4. 修评测口径并重跑基线

涉及 `backend/scripts/eval_finoracle_bench.py`、`backend/tests/test_eval_pipelines.py`、`backend/tests/test_delivery_benchmark.py` 和 `docs/evaluation-report.md`。

- [ ] 用任务 0 的原始 SSE 建立固定输入。TTFT 定义为首个非空 `answer_delta` 到达时间；缺少时记录空值和样本数。工具次数按唯一工具 ID 的结束帧计数，区分缺失观测和确认没有调用。把未收到 `done` 的请求计为协议或运行失败。
- [ ] 拒答分开报告结构化状态、正文行为和人工复核结果。覆盖带引用的实质拒答与包含拒答短语却给出实质结论两种情形。可答题分别报告事实、引用命中和证据支持。每类公布样本数及分母；置信度按答复类型报告样本分布。缺少人工判定时，将规则评分标识为自动估算。
- [ ] 增加四组检索对照：`structured-hybrid` 和 `graph-hybrid` 各自显式设置 `rerank=False/True`，保持相同的题目与 Top-K。校验启用精排的组实际执行精排，记录失败及降级。冷查在两层缓存都禁用时测量；热查在隔离环境预热后报告命中率与延迟。按题交替组别并轮换组内顺序，减小固定执行顺序的影响。
- [ ] 增加显式的 `--all` 全量模式，保留现有抽样参数。用 42 道可检索题跑四组，用 60 道题跑 E2E。为每组输出按题记录、分类分母、Doc Recall、Article Recall、TTFT 覆盖率、总时延和工具次数；排序分析同时保留线上常用 Top-K 和报告中既有的 @8。
- [ ] 在 `backend` 下执行 `uv run python scripts/eval_finoracle_bench.py --mode retrieval --out eval/results_retrieval.json` 和 `uv run python scripts/eval_finoracle_bench.py --mode e2e --all --out eval/results_e2e.json`。确认运行环境已隔离、基线已归档。优先人工检查拒答、时效问题和所有标记为关键回归的题。

**验收**：已知工具轨迹在日志与脚本中计数一致；没有首个增量时看得出缺测；四组配置可追溯，冷、热耗时可复跑；全量 60 题均有记录。准确率用新旧口径各报一次，旧的 96.67% 仅作为原 30 题历史记录。

## 5. 改进图谱证据保留与排序

涉及 `backend/app/rag/models.py`、`backend/app/rag/retrieval/hybrid.py`、`backend/app/rag/pipelines/graph_hybrid.py`、`backend/app/services/search.py`、`backend/app/schemas/search.py` 和 `backend/app/agent/context.py`。

- [ ] 先记录正确条文在主召回、图谱合并、精排截断各阶段的去留。保留来源、关系类型和种子分块 ID；对缺字段的旧缓存响应兼容，并覆盖同一条文同时由主召回和图谱命中的情况。
- [ ] 最小变更优先保护主召回的高位结果。仅给已验证的直接援引一个小的保底配额。补充图谱召回与主候选一起竞争，合并后去重，遵守同一版本过滤和 Top-K。用 `test_graph_hybrid.py` 和 `test_phase2_rerank_and_diff.py` 覆盖候选挤占、同条去重及精排降级。
- [ ] 复跑任务 4，对每道退化题定位丢失阶段，复查直接援引是否改善引用证据。若同一套排序很难兼顾跨制度与单制度，再试用现有 pipeline 选择做有限路由，最后才考虑给 Agent 暴露 `auto / hybrid / graph` 策略。

**验收**：对比任务 4 的同配置基线，多条文题 Article Recall@8 高于基线，跨制度 Article Recall@8 达到或高于基线，时效、错误拒答、引用和文档范围回归用例通过。未达到门槛时保留可验证的来源信息改动，排序继续作为实验。

## 6. 按性能数据决定是否并行 Agent 工具

涉及 `backend/app/agent/dsh.py`、`backend/app/agent/tools.py`、`backend/app/agent/delivery.py`、`backend/dsh/bridge.mjs` 和 `backend/tests/test_chat_api.py`。

- [ ] 从任务 4 筛选同轮多个独立工具的请求，比较串行工具耗时占比、整体 P95 和无工具或单工具对照。工具等待有可量化的压缩空间时才实施本阶段。
- [ ] 主协程先按既有规则检查参数、去重并扣预算，获准的独立工具用独立短 Session 执行。沿用 DSH 单步最多 3 个工具的上限。共享证据的登记、回传和完成事件由主协程收口，依赖既有证据状态的调用保留顺序。
- [ ] 测试一成一败、超预算、重复调用、客户端断开、全轮超时、工具结果乱序和证据完整性。确保所有未完成任务都会取消并释放 Session。

**验收**：多工具样本的整轮 P95 相对串行基线下降；单工具延迟、工具次数、答案质量、引用与 streaming checkpoint 行为无回归。能够按独立变更恢复串行。

## 7. 评估附加索引存量并更新交付材料

涉及 `backend/app/services/document_publishing.py`、`backend/app/services/document_imports.py`、`backend/app/rag/pipelines/base.py`、`docs/evaluation-report.md`、`docs/roadmap.md` 及现有系统架构资料。

- [ ] 单独核对归档版本的附加 `VersionIndex` 记录和向量生命周期。验证它们能否被检索、现有用例是否依赖保留、是否已有可测的存储压力。如果需要清理，复用现有按 ingest 清理路径，保护重新入库时的并发一致性，并同步记录与重建状态。覆盖替换发布、下架、多模态查询及重新入库。
- [ ] 用最终运行结果更新评测报告和路线图对应状态。同步架构图中的两层缓存、显式关系与语义关系边界、条文引用、SSE 预览、完稿校验和评测链路。若图源在外部画板，先核实可编辑来源再安排同步。
- [ ] 在 `backend` 运行 `uv run ruff check .`、`uv run ruff format --check .`、`uv run pytest -q`。在隔离 Compose 环境跑 `uv run python -m tests.integration`，补做冷/热检索、现行与未来规则、证据交付和超时冒烟。评测报告引用实际结果和运行配置。

**验收**：静态检查、单测、集成验证均有结果；实现、评测报告、图示和部署配置能对上。旧对象仍可供历史引用和版本对比；归档索引是否需要继续清理有验证结论。

## 后续候选

历史 `as_of` 若立项，先确定历史版本的可见范围、版本选择和证据访问语义，再评估历史向量索引。Transactional Outbox 等实际跨存储补偿场景明确后评估。多模态直连问答、会话工作记忆状态机、LLM 关系抽取留在后续候选。
