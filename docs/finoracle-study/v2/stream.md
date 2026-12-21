# 流式交付：草稿即时可读，已核段不等终态

**起点不是“关闭过流式”。** [上一轮实施](../update.md)的工作台默认已能接收 `answer_delta`，但每次都更新整页会话状态、重新解析完整 Markdown，已闭合的模型 UI 甚至可能先于查证显示。相反，真正可核对的单段 `verified` 缺少同步的核验信息，只能在 `done` 后增强。旧版与新版的真实浏览器对照见[截图和交互](browser.md)。

## 三个状态，不拼接草稿与正式答案

1. [请求与解析](../../../frontend/src/lib/chat-stream.ts)保留 `answer_delta`。`X-Answer-Delivery: preview-v2` 只协商已核段元数据。`turn` 有会话号时须匹配请求；若显式编号跳帧、换轮、断流则中断，不拿最后的文字当终态。旧服务端无会话号或无核验元数据时仍支持原有协议。
2. [预览](../../../frontend/src/components/ChatPreview.tsx)直接读取当前模型轮的真实累积前缀；首次到达即交给 React，后续同屏幕帧的更新共享一次重绘通知，不按字数安排播放、不会补放已过期内容。每次只更新本轮草稿子树。普通文字直接渲染，安全的独立段落按正文和光标状态复用；围栏、公式、列表、跨段引用等保留完整 Markdown 上下文。模型草稿不激活引用、组件、测算、复制或导出。新工具、模型重试、正式段、取消和终态都会撤下旧预览。
3. [工作台](../../../frontend/src/pages/WorkspacePage.tsx)始终把已提交的正文、引用存成 `partial`。仅首个单段、`answered`、日期有效、检查均已核且来源齐全、`linked` 无提示时，额外把核验视图交给[投影校验](../../../frontend/src/lib/chat-presentation.ts)，仍须逐项满足原文、版本和数值约束。第二段撤下单段增强；终态再比较正文、引用、摘要和前置核验字段，不一致时保留正式正文及警告而放弃增强。断线按同会话、同轮的持久快照恢复，不追加草稿、不把中断显示为完成。停止时显式取消悬挂中的流读取；滚动按真实内容高度变化跟随，读者离开底部超过 64 px 暂停，点回底部恢复。

## 分解实验

复用[历史 A 稿](../../../frontend/study/observed.json)作样本，不认定该稿的附加监管结论正确。第二组在稿前加固定 Markdown 表，第三组拼接四份作为长文压力样本。每 12 字符切一帧，129 个前缀，逐帧核对实际预览与全文 Markdown 版的 SSR 标记（忽略标签之间的额外换行），均一致。

[消融测试](../../../frontend/src/components/ChatPreview.perf.test.tsx)仅测解析和 SSR 局部工作，手动模拟 `memo` 的浅比较。三个版本均用同一个草稿 Markdown 渲染器，隔离全文重算、块复用、纯文本捷径的影响，不是三个部署快照。首圈预热，之后 12 圈轮换顺序，按全部前缀的最近秩算 P50/P95，单位 ms/帧；解析次数和输入字符为每份稿累计。[复跑数据](stream.json)

| 样本 | 全文重算 | 只复用段 | 复用段＋普通文字直出 | Markdown 调用次数 | 送入 Markdown 的字符数 |
|---|---:|---:|---:|---:|---:|
| 历史，15 帧 | 0.1243 / 0.2182 | 0.0990 / 0.1895 | 0.0085 / 0.1412 | 15 → 16 → 2 | 1440 → 878 → 218 |
| 表格，23 帧 | 0.2579 / 0.4178 | 0.0891 / 0.2366 | 0.0060 / 0.2275 | 23 → 26 → 10 | 3306 → 1194 → 448 |
| 长文，91 帧 | 0.6035 / 1.0933 | 0.0842 / 0.2219 | 0.0064 / 0.1787 | 91 → 106 → 43 | 50226 → 4946 → 1998 |

**未采用的方案和边界。** 单纯分段会多解析一次刚结束的段落以移除光标，调用次数反而增加。普通文字直出原型曾在“8% ”后多显示一个尾空格，经前缀比对发现并回退该情况。高风险 Markdown 不盲切，可能依然全文重算。每次通知仍扫描当前前缀，后台标签页的绘制也受浏览器节流。这里不能推断用户首字、模型速度或真实布局耗时；流式前缀不是结论，只有部分确定性整段能在 `done` 前增强。若正式段和终态同一帧抵达，直接呈现最新状态，不人为延迟终态。

## 复跑

使用前端现有依赖，无需 API 密钥。下面的 Vite 命令只提供本地页面，不装载项目代理配置。浏览器测试自行拦截所用 API，未命中的后端请求不得代理至真实服务。

```sh
cd frontend
node_modules/.bin/vitest run src/lib/{api,chat-stream,chat-verified}.test.ts src/components/ChatPreview{,.perf}.test.tsx
FIN_STREAM_PERF=1 node_modules/.bin/vitest run src/components/ChatPreview.perf.test.tsx --reporter=verbose
npm run typecheck
# 窗口 A：仅前端静态开发服务
node --input-type=module -e "import {createServer} from 'vite'; import react from '@vitejs/plugin-react'; const s=await createServer({configFile:false,envDir:false,plugins:[react()],server:{host:'127.0.0.1',strictPort:true,port:5193}});await s.listen();s.printUrls()"
# 窗口 B：同在 frontend 下
E2E_BASE_URL=http://127.0.0.1:5193 node_modules/.bin/playwright test e2e/chat.spec.ts
```

本轮 5 个 Vitest 文件 82 项、类型检查和既有 Chromium `chat.spec.ts` 11 项通过；浏览器运行时另对未模拟 `/api` 直接返回 404。涵盖唤醒等待中的取消、拆分 UTF-8、会话/轮次错配、历史恢复、新一轮并发、用户离开底部、引用保持和宽窄屏。该部分新增真实推理 0 次。
