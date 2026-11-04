# 有界多轮事实修复

用户已批准聊天中的方案：默认一轮，允许 0–3 轮；首次审稿后，每轮修复当前最佳稿并整稿复核。无可修复问题、达到上限、无严格改善或预期失败就停止，发布当前最佳稿并继续制作。第二轮失败不能丢失第一轮的成果。

## 执行契约

- `factual_repair_rounds` 默认 1，合法范围 0–3；0 只审稿。最多 `1 + 2*N` 次 complete，底层重试另算。
- 每轮使用最佳稿、该稿问题与该稿警告；复用现有授权、结构检查、估算、整稿复核和保守择优。拒绝新增所有 major，待看片问题减少不能独立赢得择优。
- 无改善立即停止，不重复尝试相同稿件；已采纳轮次保留，后续预期失败只回退到最佳稿。未知异常、IO、取消、中断仍传播。
- 最终事实状态与停止原因分开：`status` 保留 clean/issues_remaining/review_failed/disabled，后续预期失败 status=review_failed，但允许已有已复核采纳稿；`stop_reason` 表示 disabled/no_repairable_issues/audit_only/round_limit/no_improvement/failed。
- 报告新版本 2，记录每轮 candidate、issues_before、issues_after、candidate_warnings、recheck_completed、accepted、selection_reason、errors；草稿只放 drafts 文件，正文报告不嵌完整 Script。原 before 是最初待审稿，final 是最佳稿。旧 candidate 等字段保留为最近尝试的兼容摘要；candidate_accepted 表示最近尝试，accepted_rounds 记录总采纳轮数。最终警告来自最佳稿。
- loader 同时严格支持现有 v1 与 v2，继续校验 SHA 和状态一致性；缺旧报告不触发付费重跑。默认配置字节不变，不改既有切片迁移语义。
- 进度容量随 N 变化，每轮事件重复使用现有 usage round kinds。usage 读取时序不改。
- 直接 main，保留所有已有未提交工作和旧验收备份；不提交、不跑付费真实生成。自动验证针对多轮控制正确性，不宣称改善模型准确率。
