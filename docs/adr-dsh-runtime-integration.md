# ADR: FinOracle 中 DeepSeek Harness（`dsh`）的集成与会话架构决策

- **状态**：已采纳（2026-12）
- **评估版本**：`@deepseek-ai/dsh@0.2.2-rc.5`、`deepseek-harness-sdk==0.2.2rc2`
- **真实模型验证**：`deepseek-flash`（`https://api.deepseek.com`）

---

## 1. 背景与决策问题

FinOracle 使用 DeepSeek Harness（`dsh`）作为金融制度问答的 Agent Runtime。在架构评审中，我们系统评估了两个核心问题：

1. **集成方式**：是否应从现有的“独立容器 + 自定义 HTTP/NDJSON Bridge”迁移到官方 Python SDK（`deepseek-harness-sdk`，JSON-RPC over `stdio`）？
2. **会话形态**：是否应从现有的“Turn-based 一次性运行会话 + MySQL 投影”迁移到“Conversation 级持久化 DSH Session + 原生 `compaction-basic` 自动压缩”？

---

## 2. 决策结论

**保留现有“独立 DSH 容器 + HTTP/NDJSON Bridge + Turn-based 无状态运行会话 + MySQL 唯一业务真相源”架构**，并在此基础上完成最小化收敛：

1. **不采用官方 Python SDK（`stdio` JSON-RPC）**。
2. **不迁移至 DSH 持久化 Session-based，不启用 `compaction-basic`，不新增 `dsh_session_id` 数据库字段**。
3. **简化 Bridge 对 Agent Loop 的步级干预**：移除动态工具隐藏与 `remaining_tool_calls` 耦合，放宽防死循环安全上限（`MAX_MODEL_CALLS = 8`），让 DSH 原生 Agent Loop 自主决策，由 FastAPI Tool Gateway 负责查询预算与重复检索兜底。
4. **禁用无用的 DSH JSONL 落盘**：在 `profile.yml` 中禁用 `sessions`（`dsh-session-persistence-jsonl`）与 `session-checkpoint-policy`，容器内 `/var/lib/finoracle-dsh` 改用 `tmpfs`，避免磁盘持续累积且无需开发垃圾回收系统。
5. **强化 Turn-based 历史权限过滤**：在向模型注入 MySQL 历史前，按当前制度发布状态与 `document_ids` 范围过滤历史轮次，避免已下架或越权内容继续进入模型上下文。

---

## 3. 决策依据与实验数据

### 3.1 不采用官方 Python SDK 的原因（基于 `0.2.2rc2` 源码与 PoC 实测）

- **不支持 Token 级逐字流式（`text-delta`）**：`@deepseek-ai/dsh-sdk-jsonrpc-server` 仅转发 `session/event`（整段提交后的 `assistant/message`、`tool/call`、`tool/result`），未订阅 `agent/assistant-stream`，无法满足前端工作台 `POST /api/v1/chat/stream` 的逐字流式渲染需求。
- **缺少单会话取消方法**：官方 JSON-RPC 协议未提供 `session/cancel`，用户点击“停止生成”时无法精准中止单个在途任务。
- **部署耦合度上升**：官方 SDK 需在 FastAPI 进程内通过 `stdio` 管理子进程生命周期，且同步客户端需在异步 Web 服务中额外桥接线程；现有独立容器 HTTP/NDJSON 方案在故障隔离、健康检查和跨语言解耦上更适合多租户后端。

### 3.2 不迁移至 DSH 持久化 Session-based 的原因（阶段 0 P1～P10 实验结果）

我们在隔离环境中基于 `@deepseek-ai/dsh@0.2.2-rc.5` 运行了 10 项验证实验（P1～P9 确定性 Mock LLM 测试 + P10 真实 `deepseek-flash` 4 轮金融制度追问对比）：

| 实验项 | 结果 | 关键实测结论 |
| --- | --- | --- |
| **P1** Session 复用与重启恢复 | 通过 | 3 轮累积 + 进程重启后 `ctx.agents.resume` 成功恢复，逐字流式正常。 |
| **P2** `compaction-basic` 触发 | 有条件通过 | 可原生触发 `compaction/start` / `summary` / `end`；但默认 `headroomTokens=65536` 与 32K 窗口冲突，必须显式覆写。 |
| **P3** Delivery Guard 拒答与**部分交付（partial）** | **不通过** | 拒答可通过 `buildForkSeed` 回退到轮次前边界；但**部分交付存在结构性矛盾**：不 Fork 会将未过审的伪造段落留在下轮上下文，Fork 回轮次前又会丢失用户实际收到的合规段落，除非伪造 DSH 内部事件序列。 |
| **P4** 用户中途取消 | 通过 | 断开 HTTP 触发 `agent.cancel()` 并释放锁，后续轮次正常。 |
| **P5** 制度失效 vs **权限撤销** | **不通过** | 复用旧 DSH Session 时，权限撤销后历史工具返回的受限数据仍直接暴露在模型上下文中，Prompt 与 Delivery Guard 无法阻止模型复述，必须整条作废并从 MySQL 重建。 |
| **P6** 压缩摘要证据与受限信息 | **不通过** | 受限信息与旧证据标记会被折叠进压缩摘要，权限撤销后仍持续残留，必须整条作废。 |
| **P7** 并发与工具回调隔离 | 通过 | 同会话并发返回 409，跨会话工具回调按 `turn_id`/`call_id` 严格隔离。 |
| **P8** 双写异常一致性 | **不通过** | DSH 先于 MySQL `flush`，若随后 MySQL 提交崩溃，未提交轮次已污染 DSH 日志，需引入 `last_clean_seq` + 补偿 Fork 状态机。 |
| **P9** Append-only 磁盘增长与删除 | **不通过** | `0.2.2-rc.5` 的 `SessionPersistence` 严格 append-only 且**无原生 `delete()` API**，业务删会话与废弃 Fork 清理需绕过持久化抽象直接操作磁盘文件。 |
| **P10** 真实 `deepseek-flash` 4 轮对比 | **关键负面证据** | **Turn-based**：Turn 3/4 均主动调用 `search_knowledge` 签发新标记，0 次误抄旧标记（总耗时 11.1s）。<br>**Session-based**：Turn 3/4 **直接跳过工具调用并照抄第 1 轮旧标记 `[[e_sb1_第二十三条]]`**（总耗时 8.6s），在真实 `Delivery Guard` 下会被拦截或降级。 |

**核心权衡**：复用 DSH 持久化 Session 仅替代了约 40 行 `history_hints()` 代码，却必须引入 Fork、部分交付事件合成、权限变更整会话重建、双写补偿状态机、JSONL 孤儿文件 GC 以及旧标记清洗机制，系统总复杂度显著上升，违背最小化复杂度的目标。

---

## 4. 未来重新评估的条件

在以下条件同时或关键性满足前，不重启本轮架构迁移讨论：

1. **官方 SDK 能力补齐**：官方 SDK 协议原生支持 `text-delta` 逐字流式推送、单会话 `session/cancel`，以及面向后端服务的远程传输或无痛异步客户端。
2. **业务形态演进**：真实多轮评测数据表明，当前 12 轮 / 6000 字符的 `history_hints()` 投影频繁导致长程任务遗忘、或业务强依赖跨多轮保留完整工具执行轨迹。
3. **DSH 会话治理完善**：DSH 提供原生的会话删除/清理 API 与安全的交付后内容修正机制，能够以低复杂度满足金融权限撤销和 Delivery Guard 一致性要求。
