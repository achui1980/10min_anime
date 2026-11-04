# 有界多轮事实修复验证

## 配置与调用预算

`llm.factual_repair_rounds` 默认 1，接受 0–3。事实阶段最多执行
`1 + 2*N` 次 `complete`：一次初审，每轮一次局部修复和一次整稿复核。
N=0/1/2/3 的上界分别为 1/3/5/7；关闭审稿则为 0。
这些预算不包含生成初稿、时长返工、provider 内部传输重试或 schema 修复请求。
进度容量沿用此上界，只为实际调用递增；usage 沿用三个 factual round kinds。

## 自动验证范围

- 两轮、三轮逐轮减少问题；下一轮使用上一轮的已采纳最佳稿及其问题授权。
- 初审无可修复项、仅审稿、首轮修净、无严格改善均提前停止。
- 每轮继续执行定位、引用回填、授权、结构验证、估算和整稿复核。
  对当前最佳稿比较，拒绝所有新增 major（包括待看片 major）；
  仅减少待看片项不能赢得择优。
- 第一轮采纳后，第二轮 repair 或 recheck 的预期异常、缺显式 issues、
  越权补丁或结构失败均保留第一轮稿、问题和最终警告。
  最近候选、候选警告、复核完成和采纳字段则准确描述失败尝试。
- 未知异常、ValueError、OSError、取消和 KeyboardInterrupt 向外传播。
- 多集报告、候选历史、sink、usage 分离；不改变 usage 的即时读取时序。

## 报告契约

新报告和草稿使用 schema_version=2。报告 rounds 包含完整诊断和选择状态，
不嵌 Script；草稿 rounds 仅包含 number/candidate。before 为最初稿，final 为最佳稿，
candidate 为最近尝试；accepted_rounds 为采纳总数。

loader 严格支持完整 v1 和 v2；v1 不允许 v2 元数据，v2 必须有非空 stop_reason、
rounds、accepted_rounds。保留实际正式稿字节 SHA 校验，校验轮次连续性、
问题链、采纳数、择优规则、最终问题/警告、最近摘要和停止/失败状态自洽。
后轮失败允许 accepted_rounds>0，但失败轮不得伪称已复核或采纳。
缺失/损坏报告或缺候选草稿不触发付费重跑。

正式稿 → 草稿 → 报告按原顺序分别原子发布，仍不是跨文件事务。
默认 script 配置切片 SHA（改动前实际字节基线）为
`b7d2eadd7af3a154f59f9188d6361ddb6ac2163285b66cc57405fc9b2f192257`；
默认切片字节和已有 mtime 迁移语义保持不变，显式改 N 则使 script 切片失效。

## 命令与边界

```bash
uv run pytest tests/test_factual_review.py tests/test_pipeline_factual_review.py tests/test_config.py tests/test_config_slices.py tests/test_single.py tests/test_pipeline.py -q -m 'not llm'
uv run pytest tests/ -q -m 'not llm'
```

用真实模型数据结构及假 provider 验证程序控制、发布和加载契约；
未调用付费 API、未修改 work 产物，未验证多轮对真实模型准确率的提升。
审稿 clean 仍仅代表本次审稿没有报告问题，不保证事实准确。
