# FinOracle 系统总体架构与分模块实现说明

> 架构图画板（ExcaliDash）：[FinOracle · LLM、知识图谱与 RAG 系统架构 · 默认黑色](http://111.229.21.163:6767/editor/dcf54212-7e3d-4216-8bc0-a348069dc781)

本文基于当前 FinOracle 代码库，从系统分层、容器拓扑与数据流出发，按模块详细说明各子系统的职责边界、核心文件与具体实现机制。

---

## 1. 总体架构与部署拓扑

FinOracle 是面向金融合规场景的知识问答与条文溯源工作台，整体采用**在线/离线解耦的四层架构**：

1. **前端工作台与接入层**：Nginx 托管 React + TypeScript + Vite 静态资源，并将 `/api/v1`（含 SSE 长连接）反向代理至 FastAPI；浏览器不直连对象存储或外部模型。
2. **FastAPI 在线服务层**：统一承载认证鉴权、制度库与版本管理、5 路可插拔 RAG 混合检索、知识图谱查询，以及由 DeepSeek Harness（`dsh`）驱动的流式问答编排与引用守卫。
3. **异步后台 Worker 层**：独立进程（`python -m app.worker`）承载 CPU/I/O 密集型长任务，包含文档格式转换/解析/OCR/切片、规则+LLM 知识图谱双路抽取、向量化与多模态索引，以及监管网站增量采集调度。
4. **数据存储与外部模型层**：MySQL 8.4（业务与任务主库）、Redis 7.4（会话与两层检索热点缓存）、S3 兼容对象存储（Silo/MinIO）、Milvus 2.6 + 独立 etcd（稠密向量 + BM25 稀疏索引 + 可选视觉多向量）、Gotenberg（LibreOffice 转 PDF）、可选 Visual Service（ColPali/ColSmol）以及外部 DeepSeek / DashScope API。

### Compose 服务拓扑（`compose.yaml` + `backend/compose.yaml`）

| 服务 | 镜像 / 构建来源 | 端口（本机默认） | 核心职责 |
| --- | --- | --- | --- |
| `web` | `./frontend` (Nginx + Vite) | `127.0.0.1:8080 -> 8080` | 前端 SPA 静态托管与 `/api/v1` 反向代理 |
| `api` | `./backend` (`finoracle-api:local`) | `127.0.0.1:8001 -> 8000` | FastAPI 在线接口；启动时自动执行 Alembic 迁移与管理员初始化 |
| `dsh` | `./backend/dsh` (`finoracle-dsh:local`) | 内网 `:8091`（不暴露宿主机） | DeepSeek Harness 问答运行时，根文件系统 `read_only`，`/var/lib/finoracle-dsh` 挂载 `tmpfs` |
| `worker` | `finoracle-api:local` (`python -m app.worker`) | 无暴露端口 | 后台消费 `import_jobs` 与 `crawl_sources`，优雅停机宽限 30s |
| `mysql` | `mysql:8.4` | `127.0.0.1:3306` | `utf8mb4` 主关系数据库，持久卷 `mysql_data` |
| `redis` | `redis:7.4` (`--appendonly yes`) | `127.0.0.1:6379` | JWT 刷新会话、登录锁定、`kb_version` 与两层检索缓存 |
| `minio` | `pgsty/silo` (MinIO 维护分支) | `:9000` (S3) / `:9001` (控制台) | 原始文档、转换 PDF 与渲染页图对象存储 |
| `milvus` + `etcd` | `milvusdb/milvus:v2.6.23` + `etcd:v3.5.23` | `127.0.0.1:19530` | 切片稠密向量、BM25 稀疏索引与视觉多向量存储 |
| `gotenberg` | `gotenberg/gotenberg:8.39.0-libreoffice` | `127.0.0.1:3000` | `.doc/.rtf/.odt` 转 PDF（含中日韩字体，超时 110s） |
| `visual`（可选） | `./backend/visual_service` (`profile: visual`) | `127.0.0.1:8100` | 独立页面/查询视觉编码服务（默认 `vidore/colSmol-500M`） |

---

## 2. 模块一：前端工作台与接入层（`frontend/`）

### 2.1 路由与权限组织（`frontend/src/App.tsx`）
- **核心工作区（`WorkspacePage` 懒加载）**：
  - `/chat`、`/history`：流式问答工作台与历史会话切换。
  - `/library`：制度库浏览、条文级阅读、被引用下钻与“列表 / 关系图”视图切换。
  - `/search`：5 路 RAG 检索方案切换与效果对照。
  - `/graph`：全库关系图谱总览、高频枢纽与未收录制度清单。
  - `/favorites`、`/account`：个人收藏夹与账号安全设置。
- **管理员路由（`RequireAdmin` 守卫）**：
  - `/admin/imports`、`/admin/imports/new`、`/admin/imports/:jobId`：文档上传、解析进度与重试。
  - `/admin/documents/:documentId/versions`：版本生命周期管理（批准、发布、下架、归档、新旧版本比对）。
  - `/admin/graph`：关系复核（待复核 / 需关注 / 未连接制度，支持确认、驳回、修改与手工新增）。
  - `/admin/crawler`：监管站点采集源配置、手动触发与运行记录查看。
  - `/admin/users`：用户列表与角色/状态管理。

### 2.2 认证状态与流式交互
- **认证与跨标签页协同**：`src/auth/AuthProvider.tsx` 负责启动期会话恢复与失败重试界面；`src/lib/api.ts` 统一封装 Access Token 注入与 401 自动刷新；`src/lib/tab-lease.ts` 协调多标签页会话状态。
- **SSE 流式消费**：`src/lib/chat-stream.ts` 与 `src/components/ChatAnswer.tsx` 解析后端 SSE 事件流（`progress`、`model`、`tool`、`answer_delta`、`paragraph`、`done`），实时渲染正文与工具执行进度，点击正文 `[1][2]` 引用编号弹出条文原文溯源卡片。
- **知识图谱可视化**：`src/components/KnowledgeGraph.tsx` 与 `src/lib/forceLayout.ts` 基于 **Cytoscape.js + d3-force**（按需懒加载，不进主包）实现弹性力导向布局、枢纽排斥增强、按连接度防碰撞标签裁剪、悬停聚焦以及减少动态效果偏好适配；问答下方 `RelationGraphPanel.tsx` 默认折叠，展开时才请求关联图谱。

---

## 3. 模块二：FastAPI 入口、中间件与认证权限（`backend/app/`）

### 3.1 应用生命周期与请求上下文
- **`app/main.py`**：通过 `lifespan` 在启动时执行 `initialize_admin(settings, engine)`（幂等初始化管理员账号），停机时依次关闭 `query_embedding` HTTP 连接池、`redis_client` 与 SQLAlchemy `engine`。
- **`app/middleware/request_context.py`**：为每次请求注入 `X-Request-ID` 并绑定结构化日志上下文（`app/core/logging.py`）；`app/core/exceptions.py` 将业务异常 `AppException` 与校验错误统一映射为标准 JSON 错误体。
- **`app/api/v1/router.py`**：集中挂载 14 组路由（`health`、`auth`、`users`、`search`、`library`、`graph`、`chat`、`favorites`、`admin`、`admin/graph`、`admin/crawler`、`admin/documents`、`admin/imports`、`admin/versions`）。

### 3.2 认证、会话撤销与安全防护
- **密码与令牌**：`app/security/passwords.py` 负责密码哈希与校验；`app/security/tokens.py` 签发与验签 HS256 JWT（默认 Access Token 30 分钟、Refresh Token 7 天）。
- **Redis 会话与暴力破解防护**：
  - `app/cache/sessions.py`：持久化 Refresh Token 会话，登出（`services/logout.py`）与令牌轮换（`services/refresh.py`）实时撤销旧会话。
  - `app/cache/login_failures.py`：记录账号登录失败次数，达到阈值（默认 `LOGIN_MAX_FAILURES=5`）锁定 `LOGIN_LOCK_SECONDS=900` 秒。
- **依赖注入与权限守卫**：`app/api/dependencies.py` 与 `app/services/current_user.py` 校验 Bearer Token、用户启用态及 `admin` 角色。

---

## 4. 模块三：LLM 流式问答编排与合规引用守卫（`backend/app/agent/` & `backend/dsh/`）

问答链路的核心设计原则是：**业务会话与合规校验全权由 FastAPI + MySQL 控制，`dsh` 仅作为无状态 Agent Loop 执行引擎**。

### 4.1 独立运行时与桥接协议（`backend/dsh/bridge.mjs` + `app/agent/dsh.py`）
- **`dsh` 容器（`:8091`）**：基于 `@deepseek-ai/dsh` 封装 `finoracle-bridge`，仅监听 Compose 内网并校验 `FINORACLE_DSH_TOKEN`（常量时间比较）。每次请求按 `turn_id` 创建独立的内存态运行会话，禁用 JSONL 落盘与自动压缩；`read_only` 根文件系统 + `tmpfs` 保证无状态，重启后由 MySQL 恢复业务历史。
- **NDJSON 帧协议**：FastAPI 通过 `app/agent/dsh.py` 向 `dsh` 发起流式 POST，逐行读取 NDJSON 帧（正文增量、模型步骤、工具调用请求 `type: "tool"`），处理 409 冲突（含首次请求共最多尝试 6 次）、单轮总超时（`CHAT_TIMEOUT_SECONDS`）与客户端取消信号透传，调用预算见 [LLM 架构](llm-architecture.md#逐轮推理分级)。

### 4.2 会话上下文与 8 个原生制度工具
- **上下文裁剪（`app/agent/context.py`）**：从 MySQL `chat_sessions` / `chat_session_events` 提取当前会话最近至多 12 轮已交付问答，注入前按当前制度发布状态与请求 `document_ids` 过滤不可见轮次；历史文本作为参考资料而非系统指令注入。
- **工具网关 `ChatTools`（`app/agent/tools.py`）**：对模型发起的工具调用执行 Pydantic 严格校验（`extra="forbid"`）、重复调用去重（`ALREADY_SEARCHED`）与预算控制，并通过 `TurnEvidence` 为每条返回依据签发本轮不透明证据标记（`[[e...]]`），不向模型暴露内部切片 ID：

| 工具名 | 实现文件 | 核心行为 |
| --- | --- | --- |
| `search_knowledge` | `agent/tools.py` → `services/search.py` | 默认调用 `graph-hybrid` 管线在已发布资料中混合检索，支持 `include_not_yet_effective=false` 过滤未生效新规 |
| `get_article` | `agent/articles.py` | 按制度 ID/标题/文号定位发布版，按规范化条号顺序读取条文切片 |
| `get_document_status` | `agent/regulations.py` | 查询发布版的文号、时效状态（`effective`/`repealed` 等）、生效与核验日期 |
| `get_related_documents` | `agent/relations.py` | 查询条文写明或管理员确认的废止、修订、依据、引用关系（排除 `semantic` 推断），最多返回 6 条并附证据标记 |
| `compare_document_versions` | `agent/version_diff.py` → `services/version_diff.py` | 对比同一制度的新旧版本条文差异，返回新增/删除/修订摘要 |
| `calculate_regulatory_ratio` | `agent/calculator.py` | 返回测算结果与条文依据，支持类型见[工具与证据](llm-architecture.md#工具与证据) |
| `get_document_outline` | `agent/outline.py` | 获取章节目录和代表性条文，优先保留关注主题 |
| `reuse_answer_evidence` | `agent/tools.py` | 总结或改写历史答复时，按 `turn_id` 复核原引用当前可见性并重新签发本轮标记 |

### 4.3 流式过滤、交付守卫与断流恢复
- **流式交付（`app/agent/delivery.py` & `app/agent/citations.py`）**：
  - 生成过程中通过 `split_stream_text` 在流中实时隐去 `[[e...]]` 内部标记并拦截工具协议标签，向前端推送 `answer_delta`。
  - 完稿后执行最终核对：仅允许引用本轮 `TurnEvidence` 签发的标记，再次校验条号、文号、版本及当前发布态，剔除非法或已下架来源，组装正式引用编号 `[1][2]` 并判定最终状态（`answered` / `partial` / `insufficient_evidence`）。
- **落库与引用详情（`endpoints/chat.py` & `services/chat_sessions.py`）**：
  - 按 Markdown 块先将当前轮累计快照写入 MySQL，成功后再发 `paragraph`。工作台以 `preview-v2` 协商可选的单段核验明细，实时草稿独立显示、不写入快照。最终事务成功后才发 `done`；断流、停止或页面刷新时可按 `turn_id` 恢复已保存正文。
  - 前端点击引用编号请求 `GET /api/v1/chat/references/{kind}/{id}`（`chunk` 或 `version`）时实时复核发布状态，制度下架后立即返回 `404`。

---

## 5. 模块四：多路混合检索、精排与两层缓存（`backend/app/rag/` & `app/services/search.py`）

### 5.1 5 路可插拔 RAG 管线（`app/rag/pipelines/registry.py`）
系统通过 `PipelineRegistry` 将“入库方案（`IngestPipeline`）”与“检索策略（`RetrievalPipeline`）”解耦组合，当前内置 5 套方案：

1. **`structured-hybrid`（全文检索默认方案）**：复用 `StructuredParser` + `TextIndexer`，由 `HybridRetriever`（`rag/retrieval/hybrid.py`）并行执行 Milvus 1024d 稠密向量检索与 BM25 稀疏关键词检索，经 RRF（Reciprocal Rank Fusion）融合排序。
2. **`graph-hybrid`（问答默认检索）**：由 `GraphHybridRetriever`（`rag/pipelines/graph_hybrid.py`）实现三阶段图谱增强召回，**无需重建向量库**：
   - **一阶段**：稠密 + BM25 混合召回并保留查询向量，取前 `DEFAULT_SEED_TOP_K = 6` 条种子切片。
   - **二阶段**：通过 `graph_lookup` 查询 MySQL 已发布且非驳回的条文提及与 1 跳制度关系（`repeals` / `amends` / `based_on` / `cites`，排除 `semantic`）。
   - **三阶段**：优先直接补入明确援引的对方条文（得分系数 `0.85`）；若未达上限（`DEFAULT_MAX_EXTRA = 3`），在 1 跳关联制度内复用一阶段查询向量做受限补充召回（得分系数 `0.75`），并对被图谱印证的一阶段切片增加 `0.10 / (60 + 图谱名次)`。
3. **`graph-hybrid-rerank`**：在 `graph-hybrid` 基础上强制启用条文级 Cross-Encoder 精排（默认候选放大倍数取自 `RerankSettings`，上限 30 条，单条文截断 1500 字）。
4. **`pdf-block-visual`（可选，需配置 Visual Service）**：`PdfBlockParser` 按 PDF 文本块切分并保留坐标，双写 `TextIndexer` 与 `VisualIndexer`，由 `VisualHybridRetriever` 执行向量 + 关键词 + 页面视觉三路融合。
5. **`page-image-visual`（可选，需配置 Visual Service）**：`PageImageParser` 将文档渲染为页图存 S3，`StoredPageIndexer` 写入 ColPali 128d 多向量，由 `VisualOnlyRetriever` 做纯图像 MaxSim 检索并返回页图。

### 5.2 Cross-Encoder 精排与时效性加权
- **`HttpReranker`（`app/rag/retrieval/rerank.py`）**：按 `RERANK_BASE_URL` 自动适配两种协议——DashScope 原生精排接口（如 `gte-rerank-v2`）与标准 `/rerank` JSON 接口（兼容本地 BGE-Reranker / TEI / vLLM / SiliconFlow / Jina / Cohere）；精排异常时由 `services/search.py` 捕获并优雅降级为精排前顺序。
- **时效性加权与可见性复核（`app/services/search.py`）**：
  - 检索前在短事务内获取可见的已发布 `version_ids`（默认过滤 `repealed`），检索期间不占用数据库连接。
  - 按版本时效状态加权：`effective: 1.03`、`unknown: 1.0`、`not_yet_effective: 0.92`、`amended: 0.90`、`repealed: 0.75`。
  - 默认语义与关键词各取最多 30 项，按各路 `1/(60+名次)` 求和。精排成功时改以精排分为基数，再做时效加权。最终按内部 `score` 降序，同分按 `chunk_id` 升序；图谱补入另有限幅、直接援引保留槽。排定后另算单条 `confidence.score`，不按展示分重排。
  - 补全切片与制度元数据时二次限定 `published` 状态，防止检索过程中刚下架的版本泄露。

### 5.3 两层 Redis 热点缓存（`app/cache/search_cache.py`）
- **L1 Query Embedding 缓存**：键 `finoracle:v1:rag:embed:{sha256(model_id + 规范化查询)}`，避免重复请求外部 Embedding API。
- **L2 检索结果缓存**：键 `finoracle:v1:rag:search:...` 同时绑定 `finoracle:v1:rag:kb_version` 与本次可见 `version_ids` 摘要；任何发布或下架操作都会递增 `kb_version`，使旧缓存立即逻辑失效，杜绝脏读。所有 Redis 读写均捕获异常并静默回退无缓存路径。

---

## 6. 模块五：知识图谱构建、查询与复核（`app/graph/` & `app/services/graph_*.py`）

系统刻意不引入独立图数据库，而是将图谱关系直接保存在 MySQL（`document_relations`、`document_relation_mentions`），保证与制度发布/下架状态的强事务一致性。

### 6.1 双路抽取与目标消歧
- **规则引擎（`app/graph/extract.py`、`normalize.py`）**：纯函数、无 DB/LLM 依赖，按真实监管公文规范识别 `repeals`（废止）> `amends`（修订）> `based_on`（依据）> `cites`（引用），支持文号规范化、简称回指、页脚链接与自引过滤、修改决定附带规章降级、以及批量废止清单逐行解析。
- **LLM 通读补全（`app/graph/llm_extract.py` & `app/services/graph_llm_extract.py`）**：解析入库或离线重建（`scripts/build_graph.py`）时默认开启（可由 `GRAPH_LLM_ENABLED=false` 关闭），将含书名号/文号/废止修订关键词的切片按批次送入 DeepSeek 逐段阅读。入库前强制**原文核对**（摘录与名称必须在原切片中出现、过滤 `low` 置信度、不推翻未读到同段的强规则结论）；遇 HTTP 401/402/403 自动熔断暂停 10 分钟并降级纯规则，不影响解析成功。
- **目标解析（`app/graph/resolve.py` `TitleIndex`）**：先按规范化文号、再按规范化标题（剥离“关于印发《X》的通知”外壳及发文机关）解析到库内制度；命中多部时视为歧义不连接；支持长度 ≥12 字且仅差 1 个非数字字符的窄幅 OCR 容错（置信度减 15）。未解析目标汇总为“未收录制度”，待其后续入库时自动回填旧关系。
- **向量语义近邻（`app/services/graph_semantic.py`）**：对每部已发布制度均匀抽样至多 120 个切片求向量质心，在 Milvus 做稠密近邻搜索，仅当双方**互为 Top-5 近邻**且相似度达到阈值（默认 `0.75`）且尚无条文明示关系时写入 `related`（`method=semantic`）边。

### 6.2 图谱查询与管理员复核
- **查询服务（`app/services/knowledge_graph.py` & `repositories/graph.py`）**：仅返回来源为已发布版本且未被驳回的关系；提供全库总览、应用层 2 跳邻域扩展（按重要性截断）、条文级下钻（每条关系至多保存 20 处提及，支持查看“本条引用了谁”和“被其他制度引用 N 处”）及未收录制度清单。
- **管理员复核（`app/services/graph_admin.py`）**：支持确认、驳回、修改类型/目标与手工新增。被驳回关系保留为墓碑，重建时不会复活；已确认与手工关系在重解析和重建时保留人工结论。

---

## 7. 模块六：异步后台 Worker 与文档入库流水线（`app/worker/` & `app/rag/parsing/`）

### 7.1 租约调度与容错框架（`app/worker/__main__.py` & `app/worker/runtime.py`）
- Worker 进程并行运行 `Worker`（消费 `import_jobs`）与 `CrawlScheduler`（调度 `crawl_sources`），监听 `SIGTERM`/`SIGINT` 优雅退出。
- **防并发冲突与防覆盖**：以 `READ COMMITTED` 事务配合 `FOR UPDATE SKIP LOCKED` 认领任务；耗时解析/OCR 在工作线程中执行，主事件循环每 5 秒心跳续租（`JOB_LEASE_SECONDS=60`）并同步阶段进度；结果写库前调用 `lock_job` 复核租约归属，租约丢失则回滚丢弃，防止迟到写入覆盖接管者。
- **分级重试**：存储/转换/向量服务等瞬时故障按退避（30s、120s）重试；文档内容损坏等确定性错误直接标记 `failed`。

### 7.2 入库流水线与版本状态机
```text
uploaded ──▶ parsing ──▶ parsed ──(批准/自动批准)──▶ indexing ──▶ ready ──(发布)──▶ published
                │           ▲                                       │                  │
                ▼           │                                       │                  ▼ (替换/下架)
              failed ───────┴──(重解析)─────────────────────────────┘               archived
```
1. **解析阶段（`worker/parse.py` + `app/rag/parsing/`）**：
   - 从 S3 拉取原件，`.doc`/`.rtf`/`.odt` 通过 `GotenbergConverter`（`converters/gotenberg.py`）转为 PDF 并回写 `converted.pdf` 至 S3。
   - 按类型分发至 `PdfParser`、`WordParser`、`TextParser`、`ImageParser`；扫描 PDF 或图片调用 `RapidOCR` / `Tesseract` 识别。
   - 经 `cleaning.py` 去噪与 `metadata.py` 抽取文号/日期后，由 `StructuredChunker` 按章/节/条与分段（`part`/`part_count`）切分并记录 PDF 页码范围，写入 `document_chunks`。
   - 同事务保存点内触发 `graph_build` 抽取制度关系（失败仅记日志，不阻塞主链路）。完整解析且 `AUTO_APPROVE_PARSED=true` 时自动入队 `index` 任务；存在 `needs_ocr` 时停留在 `parsed` 等待人工处理。
2. **索引阶段（`worker/index.py` + `app/rag/indexing/`）**：
   - 调用 DashScope `text-embedding-v4`（1024 维）生成稠密向量，连同 BM25 原文一并写入 Milvus，完成后版本进入 `ready`。
3. **附加方案阶段（`worker/pipeline.py`）**：
   - 为已解析版本按需构建 `pdf-block` 或 `page-image` 附加索引，调用 `VisualEmbeddingProvider` 对接 `visual_service (:8100)` 生成 128d 视觉多向量。

---

## 8. 模块七：监管制度增量采集引擎（`app/crawler/` & `app/worker/crawl.py`）

- **调度与同步（`worker/crawl.py` & `services/crawler_sync.py` & `services/crawler_admin.py`）**：`CrawlScheduler` 定期扫描到期的 `crawl_sources` 或响应管理员手动触发，记录采集任务运行态与明细统计。
- **安全抓取（`app/crawler/fetch.py`）**：内置 SSRF 防护，强制校验目标 URL 的协议、域名白名单（`allowed_hosts`）与 DNS 解析后的私网 IP 阻断（`allow_private_ips` 默认关闭）。
- **多源适配与广度优先引擎（`app/crawler/adapters.py` & `app/crawler/engine.py`）**：
  - 内置 **国家金融监督管理总局（`nfra`）** Solr 规章库分页 POST JSON 适配、**中国证监会（`csrc`）** 政策栏目与检索接口适配、**中国政府网（`gov_cn`）** 检索接口与正文转 Markdown 适配、**中国人民银行（`pbc`）** 条法司列表与 `#zoom` 正文/附件适配、**国家外汇管理局（`safe`）** 列表与 `#content` 正文适配、**国家法律法规数据库（`flk`）** 检索与签名 PDF 下载适配、**深交所（`szse`）** 链接提取适配，以及通用 BFS 链接抓取（`generic`，支持 URL 正则、标题包含/排除正则与最大任务数限制）。
  - 通过 `url_digest`（规范化 URL 的 SHA-256）与文件正文 SHA-256 双重去重；新发现原件直接写入 S3，并在同事务创建 `document_versions` 与 `import_jobs(parse)`，无缝接入异步入库流水线。

---

## 9. 模块八：新旧版本条文比对与核心业务服务（`app/services/`）

- **新旧版本条文比对（`app/services/version_diff.py`）**：复用 MySQL 中保留的 `published` 与 `archived` 版本切片，通过 `normalize_article_key` 规范化条号（`第X条`）并按中文/阿拉伯数字自然排序，利用 `difflib` 计算条文级新增、删除与修订差异；既支持前端版本比对页面，也通过 `compare_document_versions` 暴露给问答 Agent。
- **发布与归档（`app/services/document_publishing.py`）**：维护同一制度最多一个 `published` 版本的业务约束；发布新版本时自动归档旧发布版（保留原件与切片供历史溯源和版本比对）、清理旧版 Milvus 向量，并递增 Redis `kb_version` 触发检索缓存失效。
- **制度库与收藏（`services/document_library.py`、`services/favorites.py`）**：提供多条件筛选、条文阅读、原件/预览 PDF 流式代理下载与个人条文/制度收藏。

---

## 10. 模块九：数据存储与辅助服务清单

### 10.1 MySQL 8.4 核心表（`backend/app/models/`）
- **用户与权限（`user.py`）**：`users`
- **制度与切片（`document.py`）**：`documents`、`document_versions`、`document_chunks`
- **知识图谱（`graph.py`）**：`document_relations`、`document_relation_mentions`
- **后台入库任务（`import_job.py`）**：`import_jobs`
- **增量采集（`crawler.py`）**：`crawl_sources`、`crawl_runs`、`crawl_items`
- **问答会话与收藏（`chat_session.py`、`favorite.py`）**：`chat_sessions`、`chat_session_events`、`favorites`

### 10.2 对象存储键空间（`backend/app/storage/keys.py`）
- `documents/{document_id}/{version_id}/original.{ext}`：原始上传文件
- `documents/{document_id}/{version_id}/converted.pdf`：Gotenberg 转换后的 PDF（作为页码基准）
- `documents/{document_id}/{version_id}/pipelines/{ingest}/p{page:05d}.png`：可选页图方案的渲染页图

### 10.3 Redis 键空间（`backend/app/cache/`）
- JWT 刷新会话与撤销状态（`cache/sessions.py`）
- 登录失败计数与锁定状态（`cache/login_failures.py`）
- `finoracle:v1:rag:kb_version`：知识库发布版本号（`cache/search_cache.py`）
- `finoracle:v1:rag:embed:{sha256}`：L1 查询向量缓存
- `finoracle:v1:rag:search:{sha256}`：L2 检索结果缓存

### 10.4 辅助计算容器
- **Gotenberg（`:3000`）**：独立 LibreOffice 容器，隔离办公文档转换内存占用并预装中日韩字体。
- **Visual Service（`backend/visual_service/app.py`，`:8100`，可选）**：独立 FastAPI 服务，隔离 `torch` 与 `colpali_engine` 依赖，支持 `ColQwen2.5` / `ColQwen2` / `ColPali` / `ColSmol`（默认 `vidore/colSmol-500M`）族模型，首次请求懒加载并串行推理。
