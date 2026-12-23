# FinOracle 最终评测

正式集固定为 [100 道全文检索题](audit_20261223/retrieval_eval_set.jsonl)和 [100 道智能问答题](audit_20261223/qa_eval_set.jsonl)。另有 [20 道术语泛化题](audit_20261223/generalization_retrieval_20.jsonl)，单独统计。题集与原文核对记录由 [冻结清单](audit_20261223/dataset_freeze_manifest.json) 校验。

## 复跑

按[根目录说明](../../README.md)启动本地服务，确保知识库与冻结清单中的文档版本、切片编号一致。脚本使用 backend/.env 中的管理员账号，调用本地真实接口，会创建测试会话并产生模型调用费用。以下命令在 backend 目录执行，复制输入到新目录可避免混用历史结果。

```sh
run=eval/work-$(date +%Y%m%d-%H%M%S)
mkdir "$run" && cp eval/audit_20261223/{*.py,*_eval_set.jsonl,generalization_retrieval_20.jsonl,dataset_freeze_manifest.json,ground_truth_verification.json} "$run/"
.venv/bin/python "$run/run_eval.py" --mode search
.venv/bin/python "$run/compute_metrics.py" --stage retrieval
.venv/bin/python "$run/check_generalization.py"
.venv/bin/python "$run/run_eval.py" --mode qa
.venv/bin/python "$run/prepare_review.py"
```

同一次运行中断后，在原 run_eval.py 命令后追加 `--resume`。脚本按题号续跑，并保留多轮问答的会话上下文。已有原始结果时不要直接覆盖。

## 结果与判读

- [正式检索结果](audit_20261223/retrieval_metrics.csv)覆盖结构化混合检索、图谱混合检索、图谱混合检索加重排，每种方案各请求 100 次。93 道常规题计入排名指标。时效和域外问题按各自条件统计，分组存在交集。
- [泛化结果](audit_20261223/generalization_results.json)记录每道题在前十条结果中的首个相关排名。为空表示没有命中。
- [问答接口统计](audit_20261223/qa_transport.json)记录请求、协议、引用和时延。延迟取成功请求的非空测量值。接口成功、返回引用与语义正确是三个不同指标。
- 仅向独立 Gemini 评审提供本地生成的 `blind_review.jsonl`。每题附参考答案、必答点、禁止断言、预期行为和来源，追问附上文。按正确性 40、完整性 20、引用 20、时效 10、可读性 5、相关性 5 评分。总分达到 80 且未触发否决项才计正确。缺失评审时不报告正确率。
- 原始问答流、检索响应、盲评输入和映射表留在本机。旧版题库中仍供自动化测试或离线回放使用的文件继续保留。
