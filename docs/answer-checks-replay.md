# 逐项核验与离线回放

全文检索展示单条匹配度、版本、时效与列表缺口，实证见[检索对照](search-match-replay.md)。智能问答的正面核验只来自本轮独立事实，前端不读检索分、不调用评审模型。原来的 `evidence_review` 仍承载来源和风险提示。旧客户端可忽略新增的 `checks`。

## 交付边界

[交付层](../backend/app/agent/delivery.py)从同轮授权范围内重读来源。[规则](../backend/app/agent/regulatory_decisions.py)和[限定问法](../backend/app/agent/claim_review.py)要求完整输入或显式列出缺项，用[版本和条文指纹](../backend/app/agent/regulatory_evidence.py)限定可证明的范围。仅在数字、版本和条款都能确定时重建相关判断。新版本、截断、重复或同号异文不继承正面核验。未知问法回到原流程，做有限的冲突拦截，不给肯定结论。

每个 `checks[]` 元素含 `subject`、`state`、`detail` 及本次交付的 `citations` 编号。来源以制度、版本和切片或版本记录定位，不按相似标题合并。`verified` 只指明示范围，`conflict` 指具体冲突，`insufficient` 指缺条件，`unchecked` 指未核验。`not_applicable` 不显示。流式段落不授予核验，终态传输和历史读取使用同一份结果。`partial` 表示仍有未答内容或已撤下判断，不能作为整篇评级。仅有旧字段时展示原有提示或说明可查原文，不推断事实正确。

|对象|依赖与通过条件|冲突和缺口|用户可查内容|
|---|---|---|---|
|规则与例外|完整题设匹配限定问法，适用日、版本、必需条款和规则一致，重新生成判断|同时有效异文列作冲突，缺条、错版和缺输入指出尚缺什么。逐个保留已成立的判断|对应条款与限制。保险签约已知只核对第十六条第六款，个案举证另列|
|试算和比较|题设金额、层级、单位、固定分母、比较符与完整依据匹配。按精确值比较，结果显示时才舍入|工具输入冲突则撤卡。缺档次、适用条件或正式公式时限制为题设试算|[资本试算](../backend/app/agent/capital_review.py)列金额、分母、阈值推导和缺口。分层缺口不能累计|
|版本数量|两版日期、工具记录、条号对齐统计与合计一致|未唯一定位两版时不报统计。条号迁移与义务实质变化单列尚未核验|版本记录、逐条对照节选及可用原文。统计不证明义务变化数量|
|同一判断的一致性|只识别明确的同指标相反方向、直接对应的数值/单位/授权或例外冲突。确定性答案由同一事实生成|冲突撤下，保留可分开的相邻项。无法明确识别同一时间、主体或场景时不宣布一致|撤下原因和相关来源。未找到相反表述不会生成通过标识|
|引用与阅读|仅接受有效的本轮映射。历史缺映射明确告知未能还原|同号错版拒绝显示，未完成不导出核验底稿|单项直接说明，多项展开核验详情。正文短引用或段落依据，制度依据列出全部来源。打印和导出使用交付值|

## 验收场景

- 流贷受托支付按第三十条三项判定，第二十九条为补充说明。金额恰为一千万元不能单靠该项触发。
- 两法总资本最低线各自需要 8% 的原文依据。去掉其中一部仍保留另一部，追问核心一级 5%、一级 6% 必须重新绑定。
- 各级资本净额为 60、80、100 亿元，风险加权资产 1000 亿元。仅在第二十六、二十七条完整且同版时，列出一般口径含储备线及 15、5、5 亿元的分层缺口。清空分母不能变成零。未核实第十九、二十条正式公式、附件 19/23 和系统重要性银行配套全文时不能据此作整体判断。
- 允许达到开会门槛但仍缺表决票数，允许偿付能力达标同时属于重点核查对象。相反标题或尾注、同条错层级、错误金额单位均有正反测试。参见[交付用例](../backend/tests/test_claim_review.py)、[显式冲突对照](../backend/tests/test_explicit_conflicts.py)与[规则测试](../backend/tests/test_regulatory_decisions.py)。
- 对一轮回答点击引用、按 Escape，检查焦点返回和正文宽度。模拟同切片错版必须拒显。编辑试算后打印，核验原交付值、版本与切片对应关系。模拟断线与刷新，检查无新核验套用到草稿。

## 复跑

在仓库根目录用 PowerShell 运行。回放仅需已有离线材料。`FIN_SMOKE` 指向原始六轮目录，`FIN_EVIDENCE` 指向新建的私有输出目录。输出含原文和历史信息，不加入 Git。不要运行实际问答、检索服务或联网冒烟。

```powershell
$env:FIN_AUDIT = (Resolve-Path audit_admin).Path
$env:FIN_ANSWERS = Join-Path $env:FIN_EVIDENCE 'answers.json'
Push-Location backend
.venv\Scripts\python.exe -m eval.replay_answer_checks $env:FIN_SMOKE --output $env:FIN_ANSWERS
.venv\Scripts\python.exe -m pytest -q -rs
Pop-Location
Push-Location frontend
npm.cmd test
npm.cmd run build
$env:FIN_DIST = (Resolve-Path dist).Path
node_modules\.bin\playwright.cmd test -c e2e/offline.config.ts --workers=3 --fully-parallel
$env:E2E_BASE_URL = 'https://search.invalid'
$env:SEARCH_UI_DIST = $env:FIN_DIST
node_modules\.bin\playwright.cmd test e2e/search-match.spec.ts
$env:E2E_BASE_URL = 'https://offline.invalid'
$env:CARD_ARCHIVE = Join-Path $env:FIN_SMOKE 'terminal.jsonl'
$env:CARD_OUTPUT = Join-Path $env:FIN_EVIDENCE 'cards'
node_modules\.bin\playwright.cmd test e2e/ChatWidgets.replay.spec.ts
Pop-Location
```

[回放器](../backend/eval/replay_answer_checks.py)按请求标识关联台账、草稿、最后一组工具回执和终态。数据库查源替换为同轮录得的完整条文。两版卡的服务端副本来自原终态，只做与工具回执的交叉比对。此法不能测试新一轮模型生成质量、线上权限变化或实时知识库完整性。[工作台用例](../frontend/e2e/chat.offline.ts)只读取磁盘包，拦截所有出站请求。对基线还需用原构建，设 `FIN_BASELINE=1`，移除 `FIN_ANSWERS` 并换输出目录。回放新包时清除 `FIN_BASELINE`。独立渲染耗时用例需要另设 `FINORACLE_REPLAY_INPUT` 为六轮原始终态 JSONL 或结果数组，`FINORACLE_REPLAY_OUTPUT` 为私有输出文件。
