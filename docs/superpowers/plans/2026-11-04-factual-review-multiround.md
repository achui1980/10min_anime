# 有界多轮事实修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox syntax.

**Goal:** 允许最多三轮事实修复，失败保留当前最佳稿，持久化完整轮次历史。

**Architecture:** 在现有 review_and_repair 中将单次 repair/recheck 改为有界循环。ReviewRun 扩展轮次记录与停止原因，pipeline 分离候选草稿与报告，严格兼容旧报告。

**Tech Stack:** Python、Pydantic、pytest、现有 LLMProvider；不新增依赖。

**Spec:** `docs/superpowers/specs/2026-11-04-factual-review-multiround-design.md`

## Global Constraints

- 默认一轮，合法 0–3，最多 1+2*N complete；首审没有问题立即结束。
- 从当前最佳稿修复，先结构验证、重算、整稿复核、严格择优后更新最佳稿。
- 无改善或预期失败停止；未知/IO/取消/中断传播。后轮失败仍保留前轮采纳成果。
- 严重问题仍继续交付；拒所有新增 major，visual-only 不能赢得择优。
- 直接 main，无提交，无付费验证；保留全部原有未提交代码、测试、文档和备份。
- pipeline 与 pytest 命令用裸 uv run；其余 shell 使用 rtk。

### Task 1: 多轮控制及报告集成

**Files:** 修改 `src/tenmin/config.py`、`src/tenmin/script/factual_models.py`、`src/tenmin/script/factual_review.py`、`src/tenmin/script/single.py`、`src/tenmin/pipeline.py`；扩展 `tests/test_config.py`、`tests/test_factual_review.py`、`tests/test_pipeline_factual_review.py`、`tests/test_single.py`/`tests/test_config_slices.py`（必要时）。新增 `docs/script-factual-review-multiround-validation.md`。

**Interfaces:** 保留 review_and_repair 的输入、generate_script tuple 和 sink 接口；ReviewRun 增加 rounds 列表、stop_reason 和 accepted_rounds，默认 schema_version=2。每轮模型 ReviewRound 含 number/candidate/issues_before/issues_after/candidate_warnings/recheck_completed/accepted/selection_reason/errors。PersistedReviewReport 严格兼容 v1/v2，通过版本区分轮次元数据；报告 rounds 排除 candidate，drafts rounds 保留 number/candidate。最终 candidate/recheck_completed/candidate_accepted 是最近尝试摘要，final/ final_issues/warnings 为最佳稿。

- [ ] RED：新增假 provider 测试，配置3成功、4失败；两轮递减问题、第二轮基于第一轮稿、第一轮修好提前结束、三轮上限7call、0轮1call、无改善3call、第二轮预期失败保留第一轮及其警告、后轮新增major拒、未知异常和取消传播。使用现有测试 helper 构造真实 Script/VerifiedIssue，不复制实现计算。
- [ ] 运行 `uv run pytest tests/test_factual_review.py tests/test_config.py -q -m 'not llm'` 确认新增测试因尚未实现失败。
- [ ] 将配置声明改为 `factual_repair_rounds: int = Field(default=1, ge=0, le=3)`；在已通过初审后循环 `for number in range(1, cfg.llm.factual_repair_rounds + 1)`。每轮独立记录候选，apply_patch/validate/apply_estimates 输入为最佳稿；choose_candidate 比较最佳稿问题；采纳时更新 run.final/final_issues/warnings 并累加 accepted_rounds。未采纳、无问题、预期失败立即返回，后轮失败不能重置 final。首审/关闭/只审也设置明确 stop_reason。
- [ ] v2 状态校验允许后轮失败且 accepted_rounds>0，但最近失败候选绝不视为已采纳；校验轮数/采纳数量/停止状态自洽。v1 保留原来的严格规则。最终事实状态由 final_issues 判断，失败额外 status=review_failed；disabled 不得有轮次。
- [ ] pipeline 发布完整轮次摘要与独立候选草稿，保持 script→drafts→report 顺序和 SHA；进度分母改为 enabled 时 `1+2*N`。增加 loader 测试：有效旧v1、新v2、第二轮失败但第一轮稿采纳、坏轮次/伪采纳/摘要不符拒；没有诊断不触发LLM；每集 sink/usage/history 不串。
- [ ] 运行 `uv run pytest tests/test_factual_review.py tests/test_pipeline_factual_review.py tests/test_config.py tests/test_config_slices.py tests/test_single.py tests/test_pipeline.py -q -m 'not llm'`，修正回归。更新多轮验证文档，列调用预算、提前停止、容错、旧报告兼容与真实准确率未验证。
- [ ] 运行 `uv run pytest tests/ -q -m 'not llm'`、范围 Ruff、`rtk git diff --check`；保存修改文件、RED/GREEN、命令输出与遗留到本计划 workspace/task-1-report.md。不要提交。

### Task 2: 独立审查与终验

**Files:** 只读 Task 1 增量 diff；必要修复沿原实现者完成并重新审查。

- [ ] 对照 spec 检查最佳稿单调保留、拒候选/失败轮不污染最终警告、v1/v2严格加载、schema版本分离草稿、最多调用上限和退出条件。
- [ ] 使用实现报告的测试证据，独立审查不重复无变化测试；控制器最后运行全量无付费测试和 diff check。
- [ ] 记录结果与真实准确率边界，向用户说明配置3是最多三轮、最多7complete、实现已留main未提交。
