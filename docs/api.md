# 后端 API 说明

本文概括 FinOracle 后端接口约定，完整字段与示例以运行实例的 `/docs` 或 `/openapi.json` 为准。默认前缀 `/api/v1`（本地 Compose 为 `http://127.0.0.1:8001/api/v1`，前端通过同源 `/api/v1` 代理）。

## 认证、账号与用户管理

默认 Access Token 30 分钟、Refresh Token 7 天（Bearer JWT）。客户端须串行刷新并同时替换双令牌；重放旧 Refresh Token 会撤销对应会话。禁用账号立即使全部旧会话失效，重新启用须重新登录。

| 接口 | 说明 |
| --- | --- |
| `POST /auth/register` | 注册普通用户（`username`, `email`, `password`, `confirm_password`） |
| `POST /auth/login` | 用户名或邮箱登录，返回双令牌与 `UserResponse` |
| `POST /auth/refresh` | 使用 `refresh_token` 轮换双令牌 |
| `POST /auth/logout` | 撤销当前会话（204） |
| `GET` / `PATCH /users/me` | 查询或修改当前用户的 `username` / `email` |
| `GET /admin/users` | 管理员分页查询用户（`q`, `role`, `status`, `page`, `page_size`） |
| `GET /admin/users/{user_id}` | 管理员查询用户详情 |
| `PATCH /admin/users/{user_id}/status` | 管理员启用/禁用普通用户（不可操作管理员） |

## 制度库与个人收藏

登录用户可浏览已发布制度并管理个人收藏夹与收藏项（制度、条文切片或问答轮次）。

| 接口 | 说明 |
| --- | --- |
| `GET /library/facets` | 查询已发布制度的分类与标签分面统计 |
| `GET /library` | 分页浏览已发布制度（支持搜索、分类、标签与时效筛选） |
| `GET /library/{document_id}` | 读取已发布制度详情及当前发布版本 |
| `GET /library/{document_id}/chunks` | 分页阅读已发布版本的条文切片 |
| `GET /library/{document_id}/versions` | 查询制度的可阅读版本列表 |
| `GET /library/{document_id}/diff` | 对比同一制度不同版本的条文差异 |
| `GET /favorites/tree` | 查询收藏夹树 |
| `GET /favorites/lookup` | 查询目标对象是否已收藏 |
| `POST /favorites/folders` | 创建收藏夹 |
| `PATCH` / `DELETE /favorites/folders/{folder_id}` | 重命名、移动或删除收藏夹 |
| `GET` / `POST /favorites` | 分页查询收藏列表 / 新增收藏 |
| `PATCH` / `DELETE /favorites/{favorite_id}` | 更新收藏备注/目录/标签或取消收藏 |
| `POST /favorites/batch-delete` / `POST /favorites/batch-move` | 批量删除或移动文件夹与收藏项 |

## 制度关系图

登录用户可查看制度之间的引用、依据、修订与废止关系。可见范围与制度库一致：节点是有已发布版本的制度，边只采用来源为已发布版本的关系；条文引用、但库内没有（或未发布）的制度以“未收录”节点出现。设计与识别规则见 [制度关系图](knowledge-graph.md)。

| 接口 | 说明 |
| --- | --- |
| `GET /graph/overview` | 按制度库筛选条件（`q`、`category`、`tag`、`validity_status`、`include_repealed`）查看制度之间的关系；`external=false` 不含未收录制度，`limit` 为节点上限（10–300，默认 120），超出时保留连接最多的 |
| `GET /graph/subgraph` | 一组制度（`document_ids`，至多 50 个）及其直接相连的制度，供问答展示引用制度的关系；未发布的制度被忽略 |
| `GET /graph/documents/{document_id}` | 以某部制度为中心的邻域（`depth` 为 1 或 2）；制度未发布时 404 |
| `GET /graph/edges/{edge_id}` | 一条关系的原文依据：摘录、所在切片 `chunk_id`、识别方法与置信度，以及 `occurrences`（这条关系在条文里的全部提及，含所在条文位置与引用了对方的哪一条）；来源版本未发布时 404 |
| `GET /graph/documents/{document_id}/clauses` | 一部制度各条文的关系：`outgoing` 是每个切片里引用了哪些制度，`incoming` 是每一条被其他制度引用的次数；制度未发布时 404 |
| `GET /graph/documents/{document_id}/citations` | 其他制度的哪些条文引用了这部制度的某一条（`article`，如“第四十六条”，“第二款”并入所在的条）；只含已发布来源与未驳回的关系 |

以上接口均支持 `types`（可重复）限定关系类型：`cites`、`based_on`、`amends`、`repeals`、`related`。响应为 `{nodes, edges, truncated, center}`。节点 `id` 对库内制度是制度 ID，对未收录制度是 `ext:` 加规范化标题；边的方向是“发出关系的制度 → 对方”，`method` 标明来源（`rule` 规则、`semantic` 语义相近、`llm` 模型复核、`manual` 手工），`confirmed` 表示管理员已确认。管理员驳回的关系对用户不可见。

### 关系复核（管理员）

| 接口 | 说明 |
| --- | --- |
| `GET /admin/graph/summary` | 关系总数，按复核状态、方法、类型分组的数量，未连接制度的数量，以及需关注（自动生成、置信度低于 70、未复核）的数量 |
| `GET /admin/graph/duplicates` | 规范化后名称相同的已发布制度分组。多半是同一份文件被导入了多次：引用方无法确定指的是哪一份，关系因此连不上。只列出，不删除；摘要里的 `duplicate_groups` 是组数 |
| `GET /admin/graph/relations` | 分页查看全部关系（含未发布版本发出的）。支持 `q`、`relation_type`、`method`、`review_status`、`max_confidence`、`unresolved`；待复核且置信度低的排在前面 |
| `POST /admin/graph/relations/confirm-all` | 批量确认符合条件的待复核关系 |
| `PATCH /admin/graph/relations/{relation_id}` | 确认、驳回或恢复（`review_status`），改关系类型（`relation_type`），改连目标制度（`target_document_id`，`null` 为解除）。改类型或目标而未指定状态时视为确认 |
| `POST /admin/graph/relations` | 手工添加关系（`source_document_id`、`target_document_id`、`relation_type`）。来源制度须有已发布版本；已存在同一对制度的关系时 409 |
| `DELETE /admin/graph/relations/{relation_id}` | 删除手工添加的关系；自动识别的关系只能驳回（409） |

确认、驳回、改动与手工添加的结论在重新解析或重建关系时保留；驳回的关系留作墓碑，不会被重建重新识别出来。

## 增量采集（管理员）

| 接口 | 说明 |
| --- | --- |
| `GET` / `POST /admin/crawler/sources` | 查询采集源列表 / 新建采集源 |
| `PATCH` / `DELETE /admin/crawler/sources/{source_id}` | 编辑采集源配置或启停 / 删除采集源（保留已入库制度） |
| `POST /admin/crawler/sources/{source_id}/run` | 手动触发一次增量同步（202） |
| `GET /admin/crawler/runs` | 分页查询同步运行历史（支持 `source_id`、`status`、`page`、`page_size`） |
| `GET /admin/crawler/runs/{run_id}` | 查询单次同步详情及明细条目 |

## 文档入库与版本管理（管理员）

以下接口均需管理员 Bearer Access Token。上传后返回 202 `ImportJob`，由后台 worker 解析并按配置自动进入向量化；详情见 [文档入库架构](document-ingestion.md)。

| 接口 | 说明 |
| --- | --- |
| `POST /admin/documents/parse` | 同步解析预览（`multipart/form-data`，不入库，最大 50 MB） |
| `POST /admin/imports` | 上传文件并创建导入任务（新建制度传 `title`，追加版本传 `document_id`） |
| `GET /admin/imports` / `GET /admin/imports/tasks` / `GET /admin/imports/{job_id}` | 分页查询导入任务、任务汇总或查看任务进度与错误 |
| `POST /admin/imports/{job_id}/retry` | 重试 `failed` 状态的导入任务 |
| `GET /admin/documents` | 分页查询制度列表（支持 `q`、`published`、`category`、`tag`） |
| `GET` / `PATCH` / `DELETE /admin/documents/{document_id}` | 查看、更新制度元信息，或删除整份制度及其全部版本（无进行中任务时可用，204） |
| `GET /admin/documents/{document_id}/versions` | 查看制度的全部版本（从新到旧） |
| `POST /admin/versions/publish-all` | 一键发布全部已就绪（`ready` 且无进行中任务）的版本 |
| `GET` / `PATCH` / `DELETE /admin/versions/{version_id}` | 查询版本、更新元信息或删除未发布/非归档草稿版本 |
| `GET /admin/versions/{version_id}/chunks` | 分页读取版本切片 |
| `PATCH /admin/versions/{version_id}/chunks/{chunk_id}` | 修改指定切片内容 |
| `GET /admin/versions/{version_id}/file` | 流式读取原件（`variant=original`）或转换后的 PDF（`variant=pdf`） |
| `POST /admin/versions/{version_id}/reparse` | 重新解析（`parsed` / `ready` / `failed`） |
| `POST /admin/versions/{version_id}/approve` | 批准向量化（`parsed` / `archived`） |
| `POST /admin/versions/{version_id}/publish` | 发布 `ready` 版本（原发布版本自动归档） |
| `POST /admin/versions/{version_id}/withdraw` | 下架 `published` 版本为 `archived` |
| `GET /admin/versions/{version_id}/pipelines` | 查看版本各检索方案的索引状态 |
| `GET` / `POST /admin/versions/{version_id}/pipelines/{name}` | 查看或触发附加检索方案索引 |

## 条文检索

| 接口 | 说明 |
| --- | --- |
| `GET /search/pipelines` | 列出检索方案及可用状态（默认 `structured-hybrid`） |
| `POST /search` | 在已发布制度中检索（`query`, 可选 `document_ids`, `top_k`, `pipeline`） |
| `GET /search/images/{chunk_id}` | 读取页图检索结果对应的 PNG 图像 |

`results` 按检索顺序返回。`score` 是内部排序键；`confidence.score` 是单条查询匹配度（0–100），两者不等同。全文检索直接显示匹配度和档位，可展开 `reasons`。`temporal_note` 提示登记时效；`coverage` 给出 `as_of`、制度数、版本数、去重命中数与可观察的 `gaps`，空列表不保证完整。不使用旧缓存里的整体 `confidence`。

## 制度问答与会话

| 接口 | 说明 |
| --- | --- |
| `POST /chat/attachments` | 上传并解析问答临时附件 |
| `POST /chat/stream` | SSE 流式问答（`question`, 可选 `session_id`, `document_ids`, `request_id`） |
| `GET` / `POST /chat/sessions` | 查询会话列表（支持 `q`、`pinned`、`archived` 与游标分页）/ 新建会话 |
| `GET` / `PATCH` / `DELETE /chat/sessions/{session_id}` | 查看轮次详情、重命名/置顶/归档或删除会话 |
| `GET /chat/references/{kind}/{id}` | 打开条文或版本引用详情（`kind` 为 `chunk` / `version`，下架后返回 404） |

`/chat/stream` 事件依次包含 `turn`、`model`、`tool`、`progress`、`answer_delta`、`paragraph`、`done`（或 `error`）。架构细节见 [LLM 架构](llm-architecture.md)。

请求头 `X-Answer-Delivery: checkpointed` 只抑制未核验的 `answer_delta`，不影响进度、已提交的 `paragraph` 和终态。工作台改用 `X-Answer-Delivery: preview-v2`，与不带头的旧客户端一样实时接收 `answer_delta`。模型草稿不激活引用和组件，首个正式段落取代草稿。断线或失败以当前轮最近已提交的段落快照恢复，不把尚未提交的内容追加到账本。

`paragraph`、`done` 和历史 `result` 可含 `verified`（`kind`、`title`、至多四组 `metrics` 标签/值对），只来自确定性核对路径。终态可提供 `as_of` 和核对项 `checks`。仅 `preview-v2` 下，确定性路径的首个完整单段在检查点写成功后可同级附带 `as_of`、`status: "answered"`、`checks`、`evidence_review`（无警告 `linked`）。字段必须与同次构造的整答一致，检查逐项为 `verified` 且能回指本段引用。它不是会话完成事件，`done` 仍须等待最终事务成功；中断快照为 `partial`，不带这些核验明细。无此头、未知值或可选字段不全不得提前增强。工作台仅用符合结构的整条原文呈现下限或条件清单；正文是复制和回退底本。问答不呈现检索匹配分。

聊天的 `done` 及会话历史中的 `result` 使用可选字段 `evidence_review`。它含 `state` 和字符串数组 `notes`。交付完整性仍由 `status` 表示，两者独立。客户端应以 `done.answer` 替换流式预览，并按 `citations[].number` 打开出处。

| `evidence_review.state` | 界面 | 含义 |
| --- | --- | --- |
| `linked` | 引用可追溯 | 已找到发布范围内的引用，未发现已知核对项。结论是否成立及具体适用性仍需阅读原文。 |
| `needs_review` | 依据待核对 | 已有可追溯引用，`notes` 给出未标注的正文、版本限制、条文或测算差异等提示。 |
| `insufficient` | 依据不足 | 本轮没有可交付的制度依据。仍可保留澄清说明或部分正文。 |

没有使用工具的普通答复、旧记录和未完成的检查点可能没有此字段。新版聊天接口不再返回 `confidence`。旧记录无需迁移，客户端忽略历史分数。检索、图谱等独立接口的评分字段不变。

## 统一错误格式

错误响应统一为 `{code, message, request_id}`。常见状态码：

| HTTP | 含义 |
| --- | --- |
| 401 | 凭据或令牌无效（客户端可尝试一次串行刷新） |
| 403 | 账号被禁用或无管理员权限 |
| 404 | 资源不存在或已下架不可见 |
| 409 | 唯一键冲突、重复文件或版本/任务状态冲突 |
| 413 / 415 | 文件过大、页数超限或格式不支持 |
| 422 | 参数校验失败或文件损坏/为空 |
| 429 | 登录失败次数超限 |
| 503 | 数据库、Redis、存储、检索或问答服务暂不可用 |
