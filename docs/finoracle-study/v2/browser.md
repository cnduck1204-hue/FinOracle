# 工作台浏览器回放：预览不出卡，已核段不等终态

Playwright 驱动真实 Chromium 156.0.8078.4，浅色、1×，分别用 1440×900 和 390×844 的完整视口。每版 3 个场景 × 2 个尺寸，逐场景新浏览器上下文。只运行离线前端构建和本机 HTTP 夹具；拒绝非本机请求，未调用推理服务。旧版取自本轮开始时**含未提交修改**的工作树，不是裸 `269100f`。旧工作台本已实时展示增量，不发送交付头；新版发送 `preview-v2`。

| 同一时点 | 旧版 | 新版 |
|---|---|---|
| 草稿，两次真实 SSE 增量后，未发正式段 | 一张未经核验的指标卡；[桌面](browser/before-preview-1440.png) · [窄屏](browser/before-preview-390.png) | 仅正文和未核验提示，不泄露 UI JSON；[桌面](browser/after-preview-1440.png) · [窄屏](browser/after-preview-390.png) |
| 第二十六条，已发段落，暂不发 `done` | 原文，零张卡；[桌面](browser/before-card-1440.png) · [窄屏](browser/before-card-390.png) | 三项指标和本段来源已核对提示；[桌面](browser/after-card-1440.png) · [窄屏](browser/after-card-390.png) |
| 最后一段至终态的正文容器高度绝对变化（桌面 / 窄屏） | 19.625 / 0.594 CSS px | 0 / 0 CSS px |

[旧版数据](browser/before.json) · [新版数据](browser/after.json) · [回放脚本](../../../frontend/study/v2-browser.mjs)

- 草稿为构造的压力样例：先确认首段文字可见，再发送第二增量（含完整 `ui:metric-cards`），确认新增文字出现、无复制按钮，点「停止生成」后检测到 HTTP 流关闭、草稿清除。未模拟打字或以最终答案反推首帧。
- 正式段取自[历史固定条文](../perf-min.json)，两版补同一核验日。仅按协商协议给新版段落附带原终态 checks、status、evidence_review 和核验日。截图时终态尚未发送。终态各数值仅一份；原文/卡片来回切换，点击引用回读，实读剪贴板及下载 Markdown，刷新后逐字比较呈现。新版另验复制含核验日和版本、下载正文包含完整复制文本。
- 单独在核验段后以无 `done` 的 EOF 断开，历史接口只提供同轮 `interrupted` + `partial`（保留单段 `verified` 提示但无终态核验明细）。两版均恢复原文、刷新后不保留确定卡。未模拟 TCP 断网、服务端凭据或实际数据库；不能据此估算线上恢复率。
- 新版另在每个尺寸的历史会话中切换两组固定结果，不并入前后对照。S05 第六十三条共 5 个勾选框，勾选后仍提示仅记录阅读进度，复制保留全文。含储备线的测算表默认折叠重复试算器，展开后将核心一级资本净额 60 改成 67，结果为 6.7%，复制仍是原始 60 和整表。两组文档及正文均无横向溢出；表格内部可横向滚动。
- 截图点文档及正文均无横向溢出。高度差只针对 `.chat-answer-body`，不等于页面 CLS 或整体零跳动。这里的 HTTP 逐步释放由浏览器断言控制，不将人为停顿解释为推理或端到端耗时。窄屏为 Chromium 调整视口，非手机真机。

## 复跑

使用项目已有前端依赖及 Playwright Chromium，从仓库根目录：

```sh
cd frontend
node study/v2-browser.mjs
# 对照复跑：APP_ROOT 必须是还原后包含 node_modules（可链接）的旧 frontend 目录
SIDE=before APP_ROOT=/absolute/path/to/baseline/frontend node study/v2-browser.mjs
```

默认产物在前端 `test-results/v2-browser`，可设 `OUTPUT` 指定。人工交互可运行 `node study/v2-browser.mjs --serve`，按终端打印的本地登录地址，测试用户 `test_user` / `Password123`，仅填夹具内容。问题含“第二十六条”走原文样例，其他问题走预览样例；另一标签页打开 `/advance` 点击交付终态。也可选择替换历史为条件清单或试算，再刷新工作台。该分支仅供离线夹具选样，不能用于评价产品路由。
