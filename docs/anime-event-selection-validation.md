# 番剧事件选择验证记录

日期：2026-11-22。权威设计：`docs/superpowers/specs/2026-11-22-anime-event-selection-design.md`。

## 实际执行结果

在 `.worktrees/anime-event-selection` 执行，使用默认 pytest 标记门；没有下载模型、调用真实付费 API 或运行真实素材管线。

| 命令 | 实际结果 |
| --- | --- |
| `uv run pytest tests/test_pipeline_events.py tests/test_pipeline.py tests/test_config_slices.py -q`（Task 5 前基线） | 357 passed，6.99s |
| 同一命令（补测、修正测试构造后，生产实现前） | 32 failed、359 passed，6.49s；确认缺上下文、依赖身份和失败收据 |
| 同一命令（实现后） | 391 passed，5.89s |
| `uv run pytest tests/ -q`（首次集成） | 1 failed、4346 passed、61 skipped，30.59s；源码 IO 守卫要求二进制 open 显式 encoding |
| 目标命令（最终验证） | 396 passed，8.71s |
| `uv run pytest tests/ -q`（最终验证） | 4352 passed、61 skipped、1 warning，30.79s |

首次补测存在两个测试构造错误（`to_script` 参数和切片嵌套形状），在生产实现前修正。自审补测曾把 Path 字段直接赋成字符串，修正为 Path 后最终通过。未修改 golden 或放宽守卫。最终 warning 来自 google.genai 的 Python 3.17 弃用提示；uv 另提示继承的 VIRTUAL_ENV 与本 worktree `.venv` 不同，实际使用 worktree 环境。

完整原始输出及自审索引：`.superpowers/sdd/2026-11-22-anime-event-selection/task-5-report.md`。

## 新接口与完成身份边界

- `_docgen_event_context(cfg, paths, script, episode)` 只读目标集对白、源视频片长和 `_load_event_repair_beats` 已认证修复链。坏/缺失/集号不匹配的对白为 `None`；视频缺失、非普通文件或探测失败为未知片长，不拿字幕末尾代替。`FFmpegBinaryError` 仍传播。
- `_docgen_inputs`：空 events 只有 Script；有 events 加目标对白、能解析路径的源视频、review/drafts。视频路径即使缺失也纳入身份；没有配置路径时不造路径。docgen 配置切片由既有包装加入。
- `_docgen_event_fingerprint` 使用规范路径和普通文件的流式 SHA-256。缺失、非普通文件及读取失败记 `null`，不读 FIFO。同 mtime 内容变化、可选输入删除/出现、同字节但路径变化都会使收据失配。
- `.config/E{NN}.docgen-events.done` 仅记录输入与 table/narration 输出摘要。事件分支先原子清空收据，完成两份输出后最后原子发布；失败留下无效收据，下次重建。独立文件原子写不构成多文件事务，也不认证事件语义。
- 新鲜度仍检查 mtime，再核对输入和输出字节身份。稳定未知/缺失输入也被记录，下一次未变化运行可以跳过。空 events 完全忽略事件收据，维持旧 script-only 依赖、table/narration 字节输出。
- `config_slices.STAGE_FIELDS` 无需新增字段；`render.ffprobe_path` 继续在 EXCLUDED，EPISODE 不加入历史 docgen 切片。来源路径由收据捕获，测试锁住旧切片实际字节。
- 复核状态由当前认证审稿记录恢复；删除/替换 review 或 drafts 后重建，旧 `repair_recheck` 不保留，显示 `repair_unverified`。不新增模型调用、配置旋钮、事件 sidecar 或反向关联字段。

## 摘要成本

普通复用检查读取完整源视频一次；内容身份失配后本次重建还会再次读取输入摘要。已因 mtime 判旧时可直接重建。内存为有界流式缓冲，但磁盘读取和 CPU 成本不是免费。

实测命令：`rtk proxy uv run python .superpowers/sdd/2026-11-22-anime-event-selection/task-5-digest-benchmark.py`。
临时合成 64 MiB 普通文件（三次连续读取，可能命中 OS 缓存，执行时与测试并行）：0.025609s、0.026565s、0.027036s。
SHA-256：`281e519df3077b557c6b03f5da83c4e8d397219259615dd7c3308f89cae8f2a6`。
这是合成字节成本测量，不是实际视频大小/外置盘/冷缓存性能验收；真实整集视频摘要耗时未测量。

## 历史稿升级

已有项目应用新生成契约需显式运行 `uv run tenmin run <slug> --episode N --only script --force`（有真实调用成本，须由使用者授权执行）。仅重跑 docgen 不会为旧稿生成事件。历史空事件稿继续原输出。

## 真实番剧人工对照：未执行

未获本次真实素材管线/付费模型调用许可，因此 spec §8.2 及计划真实对照步骤未执行，不能标为通过。剧情推进、动作/少对白、情绪关系和喜剧四类样本均未运行；六项人工效果指标均未验收。

后续需固定素材、模型、配置和目标时长，在隔离目录保留旧新版 Script、事件表、usage 和耗时。人工检查关键因果遗漏及 must 判断、铺垫/揭示/反应/结果与撤回、观赏点对连贯解说的贡献、概述对白支持及待看片项、正式/局部修复稿一致性、tokens/失败返工/总耗时。发现真实问题后再运行受影响自动化。

当前结论：自动化契约回归通过；真实选材、剧情覆盖率与成片效果改善仍未验证。
