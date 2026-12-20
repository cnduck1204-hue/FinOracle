# DeepSeek Harness 问答运行时

`dsh` 是 FinOracle 的问答运行时，随默认 Compose 环境启动。从仓库根目录运行初始化命令，在 `backend/.env` 填写 `DEEPSEEK_API_KEY` 和 `DASHSCOPE_API_KEY`，再启动服务。

```sh
python3 backend/scripts/init_env.py
docker compose --env-file backend/.env up --build -d --wait
```

| 配置 | 用途 |
| --- | --- |
| `CHAT_DSH_TOKEN` | API 与 `dsh` 的共享令牌。初始化脚本自动生成，也可为现有 `.env` 补齐。 |
| `CHAT_DSH_URL` | FastAPI 的内部桥接地址。Compose 默认使用 `http://dsh:8091`，可按实际网络覆盖。 |
| `CHAT_DSH_CONTEXT_WINDOW` | 模型可用上下文窗口，默认 32768 tokens。切换模型时按其容量调整。 |
| `CHAT_RISK_THINKING` | API 按本轮问题选择风险比较及法定例外题，开启 Flash `low` 思考。默认 `true`，关闭后只需重建 API 容器。 |
| `CHAT_MODEL`、`CHAT_BASE_URL` | 模型名称与提供方地址，默认 `deepseek-flash` 和 `https://api.deepseek.com`。 |
| `DEEPSEEK_API_KEY` | 模型凭据，由 `dsh` 使用。留空时可以启动本地环境，问答会返回服务不可用。 |

FastAPI 负责账户隔离、制度工具、历史可见性过滤和引用校验。`dsh` 作为无状态容器运行原生 Agent Loop，通过私有 HTTP/NDJSON 传送调用状态、工具请求、正文增量和完成文本。默认 Compose 只在容器网络内开放 `dsh`，已禁用本地 JSONL 会话落盘和官方会话日志上传，容器内 `/var/lib/finoracle-dsh` 使用 `tmpfs`。

历史列表和已交付问答保存在 MySQL（唯一业务真相源）。每个轮次独立创建内存运行会话，用当前业务会话中仍处于已发布且在授权范围内的已交付历史恢复上下文。历史制度引用要通过工具重新核对当前可见性，再签发本轮标记。浏览器断线或停止生成后可恢复已保存的正文。

升级已有环境也使用上述命令，一次重建 `api` 和 `dsh`，继续使用原来的数据库。

## 私有耗时记录

传入规范的顶层 `request_id` 时，桥接在 `done` 或 `error` 附加 `timing`。API 仅写入当前轮私有 trace，不回传给模型、浏览器或历史正文。旧请求不传此字段时帧结构不变。

- `parsed_ms`、`init_ms`、`done_ms` 分别在请求解析、创建 Agent、写终帧前采集，为从收到 `/turns` 开始的单调毫秒偏移，不包含会话清理时间。`encode_ms`、`enqueue_ms` 是终帧之前 NDJSON 序列化及同步调用 `res.write` 的累计耗时，后者不是网络传输时间。
- `models[]` 以 `attempt` 关联 API 的模型记录。`start_ms` 是原生流开始，`sent_ms` 是该轮 HTTP 请求体发送完毕（若客户端没有发布 Undici 诊断事件则缺省）。`first_output_ms` 取首个非空白正文或工具增量，`first_reasoning_ms` 仅记录时间，不保存思考内容。均不是已核验答案的送达时间。
- `tools[]` 以 `id` 关联 API 的 `tool_id`，起止时间覆盖转发、API 执行和收到结果。API `tools[].searches[].timing` 中各阶段的 `start_ms/end_ms` 以**本次检索**为零点。`embedding` 含缓存访问，`embed_query` 仅标记实际向量化；`dense/keyword` 覆盖线程调度和向量库调用；`mysql_scope/mysql_graph/mysql_hydrate` 包含事务及相应数据处理。未执行的阶段缺省。

以请求 ID 关联时间线。不要跨进程相减，也不要把父子、并行或相互包含的区间相加。

## 自定义

FastAPI 每轮将提示词、工具 schema 和宽松的模型调用安全上限交给 `dsh`，不干预正常 Agent Loop 决策；工具预算与重复查询兜底由 FastAPI Tool Gateway 统一控制。 [提示词](../app/agent/context.py) · [工具定义](../app/agent/tools.py) · [架构决策 ADR](../../docs/adr-dsh-runtime-integration.md)

模型协议选项和插件范围由 Harness 配置管理。跨轮上下文长度由 FastAPI 的历史投影控制。 [profile.yml](profile.yml)

## 本机调试

调试宿主机上的 FastAPI 时，在 `backend/` 下启动仅绑定回环地址的桥接服务。

```sh
docker compose -f compose.yaml -f - up --build -d --wait dsh <<'YAML'
services:
  dsh:
    ports:
      - "127.0.0.1:8091:8091"
YAML
```

本机 FastAPI 默认连接 `http://127.0.0.1:8091`。如果已有 `.env` 中的 `CHAT_DSH_URL` 指向容器地址，以 `CHAT_DSH_URL=http://127.0.0.1:8091` 覆盖本机 FastAPI 的启动环境。

## 验证独立运行时

需要 Node.js 24.9 或更高版本。测试用真实 `dsh` 和本机模拟模型服务验证制度工具、正文增量、重启后的历史恢复和取消。

```sh
dsh_test_root=$(mktemp -d)
npm install --prefix "$dsh_test_root" --no-audit --no-fund --ignore-scripts @deepseek-ai/dsh@0.2.2-rc.5
cp backend/dsh/{bridge.mjs,bridge.test.mjs,profile.yml} "$dsh_test_root/"
node --test "$dsh_test_root/bridge.test.mjs"
```
