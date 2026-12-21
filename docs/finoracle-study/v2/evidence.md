# 引文正确，不代表比较关系正确

[当前工作树对照](evidence-before.json) · [实现及消融](evidence-after.json) · [固定输入与判据](../../../backend/eval/v2_evidence.py) · [回归测试](../../../backend/tests/test_v2_evidence.py) · [独立复核](audit.md)

## 对照结果

基线用上次[实施记录](../update.md)之后的实际代码，包含已修好的错卡、杠杆率等号和正反定义。复跑[原 16 个探针](../../../backend/eval/study_audit.py)，仍有 **7 处误导性原句直接进入终态**，新规则将这 7 处降为局部冲突或依据不足，均保留原引文。撤下一句不等于成功回答整题。

另外，在实现前固定 20 对草稿（7 对用仓库原文，13 对用合成条款）。每对有一条应干预，一条应保留。后者含反例说明、不同主体、试算和正确换算，保留只表示不应由该规则拦截。每臂均调用真实 `deliver`，使用内存来源加载器和固定核对日 2026-12-20，不测试网络、权限变更或模型发生错误的自然频率。输入摘要 `8a74e304…`。以下各消融从完成版**单独关闭**对应检测，不是顺序累加，也不移除历史防线。

|交付实现|历史探针中误导原句仍在|新 20 个应干预样例中漏处置|20 个保留对照被误撤|40 条引用检查异常|
|---|---:|---:|---:|---:|
|上次实施后|7|18|0|0|
|完整实现|0|0|0|0|
|不做指标、数值和比较符绑定|4|8|0|0|
|不核对条件关系、附加要求和适用范围|3|5|0|0|
|不做年份与期间局部核对|0|2|0|0|
|不提示明确子问缺口|0|2|0|0|

18 个冲突/不支持样例要求撤下原断言、返回 `partial` 且有检查；另 2 个缺口要求**保留**有据原句、另给 `insufficient`。同时核对引用条数、条号、版本 ID 与检查所指编号；各臂都未给新样例 `verified`。引用编号无误不代表引文蕴含所有主张。用旧实验 n=1–28 中的 26 份完整模型稿复放，`status`、引用数和 `review` 与 [update.json](../update.json) 相同；另两份只请求工具。原有自相矛盾的杠杆率措辞仍被拦截，四份偿付能力正反定义仍保留。没有新增模型审核或检索请求。

## 证据边界和失败方案

1. **同一个数字集合也能答错。** [商业银行资本管理办法第二十六条](../../../data/regulations/B02_商业银行资本管理办法_2023年发布.md#L135-L141)中，核心一级、一级、总资本分别不低于 5%、6%、8%；换序或把 `≥` 变成 `>` 不能因三个数字都出现而放行。[比对器](../../../backend/app/agent/rate_bindings.py)绑定整名、方向、精确小数和并列顺序；列数不一、分档或同名多值时不据此断言。测试发现单独的“高于”可能只是报告实绩，故正文不把单独“高于”当作“必须高于”。[交付层](../../../backend/app/agent/delivery.py)只处理有明确阈值表头、行内独引的两列表格，不去邻行借引用。
2. **“任一”本身不是错误。** [保险公司偿付能力管理规定第八条](../../../data/regulations/I02_保险公司偿付能力管理规定_2021年发布.md#L35-L43)同时列出正反定义。原文明确要求同时满足、草稿逐项列出同一组条件时，才否定“任一项即足够”；“不符合任一项即不达标”保留。仅有最低要求不推导全面合规。明示附加义务的主体和指标一致时，撤下无条件豁免；对只漏答的部分附缺口提示，不把缺证写成相反结论。
3. [其余局部检查](../../../backend/app/agent/explicit_conflicts.py)区分版本年份和施行日期、工作日和日、授权和强制。仅唯一已引且重读无冲突的有效条文、无附件和既有缺损时，才追加指定子问缺口。实测对照中，答案已说明金额不能确定时不应再提示遗漏。另独立解析 [S02 原 PDF](../../../data/regulations/S02_上市公司信息披露管理办法_2025年发布.pdf) 第十三条与第六十七条，登记[版本、施行日与整条指纹](../../../backend/app/agent/regulatory_evidence.py)，不把节假日顺延解释读入条文。
4. **不要把回归结果外推。** 首版独立 16 对的错误原句保留为 12→7；复核后修订同名版次、条件、阈值和授权表达以及表格、标签，复测为 0，后者已非盲测。另将 6 份来源解析夹具的 729 个条号键拆为 2,108 段原句，逐句调用局部否决器，未误撤；这只测自引，不测引用完整性或支持度。未纳入冻结集的三个缩略反例仍以 `answered + linked` 交付：只说“前两项”却互换数值、把“上面三项”说成三选一、只看单一指标即认定达标。见结果的 `limits` 及[独立困难样例](audit-edges.json)。不把无明确指代、跨条推理或多来源的答案标成已经验证。

## 复现

仓库根目录运行。`BASE` 指主报告还原的专用旧工作树副本，含数据与历史测试，不是干净 HEAD。在当前树直接传 `--baseline` 会因规则文件摘要不符而拒绝。命令均不写旧基线、原研究快照或请求账本。

```sh
set -eu
unset FIN_STUDY_JOINT
: "${BASE:?旧工作树副本的绝对路径}"
PYTHONPATH="$BASE/backend" backend/.venv/bin/python -B backend/eval/v2_evidence.py --baseline | cmp - docs/finoracle-study/v2/evidence-before.json
cd backend
.venv/bin/python -B -m eval.v2_evidence | cmp - ../docs/finoracle-study/v2/evidence-after.json
.venv/bin/python -B -c 'import json; from eval.study_update import delivery, ROOT; assert delivery() == json.loads((ROOT / "update.json").read_text())["delivery"]'
.venv/bin/python -B -m pytest -q --no-cov tests/test_{v2_evidence,explicit_conflicts,claim_review,delivery_consistency,regulatory_decisions,evidence_delivery,verified_metrics,repair_delivery}.py
```

局部测试共 295 项通过，其中新增 45 项；未调整项目全量覆盖率要求。上述复算与专项回归均为离线执行，真实模型调用为 0。
