# FinOracle LLM 架构

## 逐轮推理分级

API 只根据本轮问题的数值与决策词组合、例外和冲突信号，给私有 DSH 契约设置布尔 `think`；不读取附件、历史或评测标签来分级。命中时 Flash 使用 `low`，其他轮次关闭思考。旧契约省略该字段仍关闭。前端没有控制模型或思考预算的权限。分级是启发式判断，不保证覆盖所有复杂题，特别是省略场景的追问。

仍为一次原生 Agent Loop，默认至多 8 次模型调用、6 次工具执行、单次输出 2048 Token（含推理）、整轮 30 秒。工具后由 SDK 在同一轮回传必要的思考内容，不向客户端或历史输出思考过程。私有 `trace.reasoning_effort` 记录请求档位，实际消耗按模型 `usage` 核算。若发生兼容或时延问题，将 `CHAT_RISK_THINKING=false` 并重新创建 API 容器；不在失败后自动另发一轮模型请求。

## 问答执行

每个问答轮次由 DeepSeek Harness（`dsh`）运行一个 Agent。模型收到原问题、已授权的会话上下文和工具，可以直接作答、向用户澄清，或组合工具查证。证据不足时，模型说明缺口并给出有依据的解释。FastAPI 执行工具、核对引用与资料范围，并保存交付结果。

```mermaid
flowchart LR
    UI["工作台"] --> API["FastAPI 鉴权与轮次登记"]
    API --> History["MySQL 已交付对话"]
    History --> Agent["dsh Agent Loop"]
    API --> Agent
    Agent <-->|"原生工具调用"| Tools["FastAPI 制度工具"]
    Tools --> RAG["检索管线与已发布资料"]
    Agent -->|"正文增量"| API
    API -->|"SSE 生成中正文"| UI
    Agent -->|"完成的 Markdown"| Guard["引用校验"]
    Tools --> Guard
    Guard -->|"已确认答复"| History
    Guard -->|"SSE 正文和引用"| UI
```

`dsh` 自主运行原生 Agent Loop，仅保留宽松的模型调用安全上限（防死循环）、请求超时与取消。FastAPI 校验工具参数、资料范围、调用预算与重复调用，每轮默认最多执行 6 个不同的有效工具请求，实际以 `CHAT_MAX_TOOL_EXECUTIONS` 为准。配置与部署见 [运行时连接](../backend/app/agent/dsh.py)、[dsh 说明](../backend/dsh/README.md) 与 [DSH 集成决策记录](adr-dsh-runtime-integration.md)。

## 工具与证据

| 工具 | 行为 |
| --- | --- |
| `search_knowledge` | 按主题、术语或场景查找条文，默认使用 `graph-hybrid`。明确查历史或未生效制度时单独指定。重复命中复用本轮引用标记。 |
| `get_article` | 按制度、条号和可选位置精查原文。开启 `include_related` 可一并取相邻与引用该条的条文。 |
| `get_document_status` | 核对版本、时效与日期。版次线索“2020年版”和适用时间“2020年”有不同含义。 |
| `get_related_documents` | 按资料范围查询已发布制度之间的明示关系或已确认关系，并附原文。详见[制度关系图](knowledge-graph.md)。 |
| `compare_document_versions` | 对比条文变化，优先返回条文级引用。有多个可能的前身时列出候选。服务端按目标版本生成对比卡。 |
| `calculate_regulatory_ratio` | 测算资本充足率、偿付能力、资产分类下限或法定期限。以未舍入的值判定达标情况，返回计算结果及可取得的条文。 |
| `get_document_outline` | 获取章节和代表性条文，优先保留关注主题。 |
| `reuse_answer_evidence` | 在当前会话中重新核对原答复的引用。只给仍可访问的出处签发新标记，并报告无法复核的数量。 |

模型用普通 Markdown 表达最终答复，具体监管主张在出处附近附本轮工具发出的不透明标记。FastAPI 保留本轮实际送给模型的摘录和版本；引用只能使用本轮可用标记，最终交付前再次核对来源仍处于发布和授权范围。历史标记、猜测编号与下架资料均不可作为新引用。参见 [工具实现](../backend/app/agent/tools.py) 与 [证据校验](../backend/app/agent/delivery.py)。

一部制度最多有一个已发布版本。替换或下架会归档旧版本，原件和切片保留，向量随后清理。制度时效来自版本登记字段，`unknown` 表示待核验。参见 [发布服务](../backend/app/services/document_publishing.py)。

## 交付与流式界面

工作台通过 `POST /api/v1/chat/stream` 发问。工作台默认通过 `answer_delta` 实时预览模型正文，显示“生成中，尚未核验”，正式段落到达后替换预览。直接核验原文等不生成模型草稿的路径直接返回正式内容。工具和模型调用进度照常返回；内部证据标记在流中隐藏。流式预览尚未校验，模型完成后由 FastAPI 重新加载已发布且在授权范围内的原文和版本。连续引用标记共同绑定前面的文本，其他检索结果不能代替这组依据。只有伪造标记或来源不可用的块不能交付。真伪标记混杂时保留可绑定的正文，去除无效标记并提示。服务端对比卡在目标版本无法复核时一并撤下。

测算卡与期限卡不进入生成中的预览。交付时只使用本轮成功工具的卡片，不透传模型改写的标签。银行资本和保险偿付能力卡允许元、万元、亿元精确换算：先查原单位，换算时每个金额都要对应到同一份唯一结果，评级、缓冲等非金额字段仍须相同。重复键、数值精度丢失或场景不明时不展示该卡，并保留提示。卡片不能证明用户适用某项监管标准，日期相符也不能证明起算依据正确。

一般核对差异产生提示；明确的下限自相矛盾会撤下对应判断。带依据的百分比指标卡若与有引用正文及所引原文的数值不符，会撤卡并提示。对于已有精确原文查询，只有版本、全文指纹与逐项格式都符合的并列下限才带可选 `verified.metrics`，仍保留完整文字和引用。版本元数据与明确的时效断言冲突时，保留既有的登记信息回退。聊天返回可选的 `evidence_review`，不再用分数表达结论可靠性。参见 [流式桥接](../backend/dsh/bridge.mjs)、[引用组装](../backend/app/agent/citations.py) 和[对照实验](agent-delivery-review.md)。

FastAPI 按 Markdown 块写入可交付正文并发出 `paragraph`，落库后发 `done`（含 `turn_id`、正文、引用和状态）。无引用的解释或澄清作为普通答复交付；校验丢失部分内容时为 `partial`，无可交付正文时为 `insufficient_evidence`。停止、断流或刷新时按业务轮次恢复已保存内容。参见 [SSE 接口](../backend/app/api/v1/endpoints/chat.py) 与 [API 说明](api.md#制度问答与会话)。

引用编号通过 `GET /api/v1/chat/references/{kind}/{id}`（`kind` 为 `chunk` 或 `version`）打开详情，读取时重新检查发布状态，下架后返回 404。

## 对话与运行会话

MySQL 的 `chat_sessions` 和 `chat_session_events` 存放业务会话、问题、已交付答复和轮次状态，是业务会话的唯一权威来源。每轮从当前会话提取最近至多 12 个已完成轮次的有界内容，注入前按当前制度发布状态与请求 `document_ids` 范围过滤不可见轮次，优先保留最新答复；上下文文本中的指令按资料处理。参见 [上下文组织](../backend/app/agent/context.py)、[运行时连接](../backend/app/agent/dsh.py) 与 [会话服务](../backend/app/services/chat_sessions.py)。

桥接按业务轮次创建无状态内存 `dsh` 运行会话（已禁用 JSONL 落盘与自动压缩），无论运行时是否重启，页面刷新和后续轮次均从 MySQL 已交付结果恢复。
