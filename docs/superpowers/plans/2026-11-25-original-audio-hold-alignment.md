# 原声留白对齐 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 复用已有旁白和 MP3，让可授权的原声留白实际播放引用对白，并同步调整后续配音与字幕落点。

**Architecture:** 在时间轴模块内完成身份解析、工作副本静音时长协调及局部源片替换。先按调整后的配音跨度建立基准画面，再替换静音窗口；保留时间轴与混音两层独立复核，撤销失败窗口后重新构建。

**Tech Stack:** 现有 Python、Pydantic 数据模型、pytest、ffmpeg/ffprobe；不新增依赖。

**Spec:** `docs/superpowers/specs/2026-11-25-original-audio-hold-alignment-design.md`

## Global Constraints

- 只修复原声留白；不同时修改字幕断句、事实审稿、图谱或 OP/ED 匹配。
- Script、原始 VoiceTrack、MP3 不修改；不新增配置或持久化模型字段。
- 引文须唯一定位，完整处于本 beat 已选同集 clip 及真实视频范围内。
- 窗外保持调整后基准画面的源映射与顺序；不侵入旁白、不变速、不补黑或冻结。
- 不放宽覆盖率、端点、连续性、集号、beat 或防串音检查。
- pytest 和 pipeline 使用裸 `uv run`；其他 shell 命令遵循仓库 RTK 约定。
- 独立 worktree 实施，按任务派发实现及审查；未经另行要求不提交、不合并，不覆盖生产产物。

## Review Focus

1. MP3 结束位置通常不是整数帧：不能把音频边界强移到帧网格而截断旁白；Task 2 验证非整数帧及媒体输出误差。
2. 多处留白撤销后旧窗口坐标失效：Task 2 验证首处失败、后处仍准确对齐。
3. 一个 chunk 隐藏多个留白或配音顺序异常：Task 1 保留唯一身份拒绝，Task 2 保留防串音验证。
4. 已选 clip 虽存在但引文在授权范围外、视频 EOF 外或属于另一集：Task 1 验证拒绝且不挪用其他来源。
5. 窗口跨越原基准切点、紧邻 beat 尾部或片段极短：Task 2 验证替换连续、没有零长段、没有累计时长漂移。

## 文件与职责

- 修改 `src/tenmin/render/timeline.py`：内部对齐计划、窗口替换、工作时长和固定点编排；更新现有“clip.start 为硬约束”的说明，注明仅授权留白例外。
- 修改 `tests/test_render_timeline.py`：行为回归、授权边界、源映射及输入不可变性。
- 修改 `tests/test_render_audio.py`：用真实新时间轴验证混音独立校验及 MP3 延时。
- 新建 `tests/test_render_hold_alignment_media.py`：本地合成媒体回归，工具不可用时按既有模式 skip。
- 新建 `docs/original-audio-hold-alignment-validation.md`：记录离线 E08 与合成媒体验证证据及未完成的试听边界。

### Task 1: 解析可授权对白并协调工作静音

**Files:** `src/tenmin/render/timeline.py`, `tests/test_render_timeline.py`

**Interfaces:**
- 消费 `_chunk_holds(script, original, cfg)` 及 `locate_hold_line`；身份始终依据原始 VoiceTrack。
- 新增内部不可变 `_HoldAlignment`：`chunk_index: int`, `hold_index: int`, `source_start: float`, `source_end: float`，源区间长度即工作静音长度。
- 新增 `_plan_hold_alignments(script: Script, original: VoiceTrack, dialogue: DialogueTrack, source_duration: float, *, frame_rate: float | None, cfg: RenderConfig) -> tuple[dict[int, _HoldAlignment], dict[int, str], list[str]]`，分别返回 chunk 索引计划、拒绝原因、实际时长调整提示。

- [ ] **Step 1: 添加失败测试。** 使用现有 `hold_script`、`two_chunk_track`、`quote_track`：引文 114–115 可规划为至少原 2 秒；引文 114–117 时规划长度至少 3 秒；两者均完整覆盖引文且不超 100–120 授权范围。原始 script/voice 的 `model_dump()` 前后相同。
- [ ] **Step 2: 添加授权与身份测试。** 引文越过 clip、越过真实 EOF、同文不同时间歧义、跨集 clip、合并/隐藏身份、原始时长不符均进入拒绝结果；不生成候选计划。引文贴近 clip 终点时只收掉多余静音，不能裁短引文。
- [ ] **Step 3: 运行新增测试确认失败。** `uv run pytest tests/test_render_timeline.py -q`；新接口缺失/新断言失败，记录失败原因后实现。
- [ ] **Step 4: 实现规划。** 有帧率时引文源起止向外取整到帧边界，再在授权交集内选择连续区间；优先保留原静音长度，空间不足时缩到完整引文所需长度。不存在完整合法区间则拒绝。无帧率用原秒数。相同输入始终选择同一区间。
- [ ] **Step 5: 运行该文件测试。** 新规划测试全部通过；此任务不改变 `build_timeline` 行为，既有测试也应通过。按规格与代码分别审查本任务。

### Task 2: 静音窗口替换与固定点重建

**Files:** `src/tenmin/render/timeline.py`, `tests/test_render_timeline.py`

**Interfaces:**
- 消费 Task 1 的 `_HoldAlignment` 与 `_plan_hold_alignments`。
- 新增 `_align_hold_segments(timeline: Timeline, segment_episodes: list[int], track: VoiceTrack, alignments: dict[int, _HoldAlignment]) -> tuple[Timeline, list[int], dict[int, str]]`：返回替换后的时间轴、逐段 episode、无法替换的 chunk 原因。
- `_build_once` 增加仅内部使用的 `exact_beat_ids: set[str] | None = None`；默认路径保持原行为。选中的 beat 用累计目标时长分配基准 clip 长度，防止逐段独立取整累积漂移；源范围不足依然报错或由复核撤销，不伪造时长。
- `build_timeline` 公共签名和返回类型不变；`_assess_holds`、音频独立校验判据不变。

- [ ] **Step 1: 将错过对白案例改成失败回归。** `test_quote_outside_actual_silence_retracts_and_recalculates` 改名为对齐成功，quote 114–115 时窗口 8–10，实际 `source_intervals` 完整覆盖 quote，后句仍从 10 秒开始。原已对齐案例输出及无警告约定保留。
- [ ] **Step 2: 单独锁住安全复核。** 原覆盖率/端点参数化及源不连续拒绝案例改为直接构造基准时间轴调用 `_assess_holds`，避免成功修复掩盖校验边界；保留交错 chunk、跨集、未知 beat、孤立或隐藏身份用例。
- [ ] **Step 3: 添加同步与组合测试。** quote 114–117 将静音从 2 延到至少 3 秒，后句 offset 和字幕同步顺延；两个留白首个无法定位时仅撤销首个、后个重建后仍覆盖引用。覆盖跨基准切点、beat 尾部、多 beat、非整数 MP3 时长、23.976/25/30 fps、极短切片及 EOF。
- [ ] **Step 4: 添加局部性断言并运行红灯。** 对比调整后 `_build_once` 基准，窗口外逐段 `source_intervals` 映射不变；片段连续覆盖输出轴、无零长段、总片长匹配配音跨度（浮点误差以内）。无留白及 `dialogue=None` 结果维持旧测试。运行 `uv run pytest tests/test_render_timeline.py -q`，确认失败来自缺少修复。
- [ ] **Step 5: 实现局部替换。** 将工作时长应用到深拷贝 chunk，保留 pause evidence 的原对象到副本映射。按真实 chunk offset+duration 定位静音窗，基准段在窗口边界裁开，插入连续引用源区间，窗口外沿用原映射及 episode。音频结束不强制帧量化；源帧选择与实际编码偏差由媒体回归约束。
- [ ] **Step 6: 接入固定点。** 规划失败先清掉对应工作留白；构建、替换、原 `_assess_holds` 复核；失败清零后重建，后续只处理仍激活的计划。只输出最终保留窗口的时长调整提示，每个撤销原因一次；原无留白路径保持原实现。
- [ ] **Step 7: 运行回归并审查。** `uv run pytest tests/test_render_timeline.py tests/test_render_audio.py tests/test_pipeline.py -q`。检查输入对象不可变、offset 对应原 chunk 顺序、sidecar 数量等于 segments，确认未放宽安全闸。

### Task 3: 混音、合成媒体与 E08 离线验收

**Files:** `tests/test_render_audio.py`, `tests/test_render_hold_alignment_media.py`, `docs/original-audio-hold-alignment-validation.md`

**Interfaces:** 消费不变的 `build_timeline`、`audio._valid_hold_windows(timeline, track)` 及现有 render/audio 参数构建入口；本任务不新增生产接口。

- [ ] **Step 1: 添加混音契约回归。** 用 Task 2 生成的延长窗口和原始 VoiceTrack，断言独立音频校验接受所有保留窗口，后续 `adelay` 取新 offset 而不是原 `hold_after` 累加。人为改坏 source 映射或叠入旁白时仍拒绝。
- [ ] **Step 2: 添加并执行合成媒体验证。** lavfi 生成有可区分画面及音调的源片、非整数帧长度旁白，至少两处留白且一处延长；通过真实渲染/混音入口生成临时输出。解码检查引用音调实际落在静音窗、窗口外旁白起点未提前，画面引用片段正确，误差不超过一帧加一次音频采样量化。覆盖跨切点并使用多处窗口暴露累计误差；不能只检查命令字符串。若失败先定位帧/采样量化原因再修改，不能扩大验收误差掩盖漂移。
- [ ] **Step 3: 跑针对性测试。** `uv run pytest tests/test_render_timeline.py tests/test_render_audio.py tests/test_render_hold_alignment_media.py -q`；媒体依赖齐全时相关用例必须实际执行，通过后再跑全量。
- [ ] **Step 4: E08 离线回放。** 只读取主工作区 `work/seitokai` 的现有 script、voice、dialogue、项目配置及视频时长/帧率，调用新 `build_timeline`；结果写入临时验收目录。逐处记录八个引用的授权 clip、实际源区间、覆盖率、端点、混音独立校验、旧新静音长度及总片长；输入文件摘要前后一致。任一失败必须如实列出原因，不能改生产稿凑数量。
- [ ] **Step 5: 全量验证。** `uv run pytest tests/ -q`；记录通过/跳过/失败数以及媒体测试是否执行。审阅完整 diff，确认只有计划内文件且不含生产产物。
- [ ] **Step 6: 记录与全分支审查。** 将实际测试命令、E08 逐处证据、视听验证范围写入验证文档，明确未完成真实试听的部分。派发独立全分支审查，修正实际发现后重跑受影响检查；向用户交付改动和证据，不自动覆盖成片或合并分支。
