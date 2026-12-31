# CLI Sentence Alignment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 旧稿可选逐句定位同集剧情，沿用已有声音与字幕。

**Architecture:** 机器映射只存文本和位置，纯函数在基础 Timeline 上替换源区间。CLI 按集惰性准备映射，单独记录 timeline 消费状态。

**Tech Stack:** Python、现有 pydantic/LLM provider、pytest、ffmpeg。

**Spec:** docs/superpowers/specs/2026-12-31-cli-sentence-alignment-design.md

## Global Constraints

只改 CLI 及共享后端，无 GUI 控件、视觉识别、转场检测或自动改稿。`alignment.enabled: false`。默认关闭时旧配置切片、旧提示词、旧产物及请求数不变，GUI 默认阶段不触发。禁止覆盖现有项目。各任务以 spec 全文为约束。裸 `uv run pytest`，其余普通命令前缀 rtk。

### Task 1: 绑定契约与缓存

**Files:** 新增 `src/tenmin/script/alignment.py`, `src/tenmin/script/alignment_cache.py`, `tests/test_alignment.py`；修改 `src/tenmin/script/usage.py`。

**Interfaces:** 提供 `CueRef(id:int,chunk:int,ordinal:int,text:str)`、`Part(text:str,dialogue_id:int)`、`Bindings = dict[int, list[Part]]`。`async prepare_alignment` 以关键字 cues、track、llm、cache_path、overrides_path、usage_path、provider_factory（无参同步）、force 返回含 bindings、warnings、digest 的结果。复用传入项目模型配置；仅在需要时创建并关闭自有客户端。失败抛 LLMError 或独立 AlignmentError；无候选正常空结果。

- [ ] 写 fake provider 测试，覆盖 spec 输入与输出 2–3、缓存首段、重复台词、局部错误、无依据、非法覆盖与异常关闭。核心断言：`assert result.bindings[2][0].dialogue_id == 3`（第 2 行被过滤，第三行 idx 与第一行相同）。
- [ ] `uv run pytest tests/test_alignment.py -q` 确认缺实现。
- [ ] 用 `enumerate(track.lines, 1)` 过滤，`''.join(p.text for p in parts) == cue.text` 逐条严格校验，0 回退；对机器缓存完整复验，覆盖列表单独合并。按 spec 建输入身份，`track_call` 记录 alignment，原子写入用量与有效机器映射。定义并在报告注明 JSON 示例及接口。
- [ ] 重跑上述测试通过，`rtk git commit -m 'feat: validate and cache sentence bindings'`（先暂存任务文件）。

### Task 2: 安全替换时间轴

**Files:** 新增 `src/tenmin/render/alignment.py`, `tests/test_render_alignment.py`，必要时复用 `src/tenmin/render/timeline.py` 帧助手。

**Interfaces:** 消费 script.alignment 的 CueRef/Bindings；提供 `apply_alignment(timeline, cues, bindings, track, *, source_duration, min_clip_seconds, max_backtrack_seconds) -> tuple[Timeline, list[str]]`（track 是 DialogueTrack，warnings 含中文统计）。

- [ ] 构造相邻两句、跨原段、hold 和禁区等样本，`assert new.model_dump(exclude={'segments'}) == base.model_dump(exclude={'segments'})`，并检查候选中点命中、拒绝时原样、前后邻居、倒跳、连续短句、片尾、冲突连锁、非整数帧率与无 fps；覆盖 spec 时间轴全部安全条件。
- [ ] `uv run pytest tests/test_render_alignment.py -q` 确认红灯。
- [ ] 复核字幕顺序；按字数累计比例算共享边界，已知 fps 用整数帧；`start = midpoint - duration / 2` 后约束于合法区间，合并短段、移窗、按先后处理冲突。检查最终幕与基础段及 hold，必要时回退。只复制 segments，统计实际采用和回退。
- [ ] 重跑上述测试，暂存任务文件并 `rtk git commit -m 'feat: align source windows while preserving timeline and holds'`。

### Task 3: CLI 编排、配置与新鲜度

**Files:** `src/tenmin/{cli,pipeline,config,config_slices}.py`, `tests/test_{pipeline,cli,config_slices}.py`, 新增 `tests/test_pipeline_alignment.py`。

**Interfaces:** 调用 `prepare_alignment` 和 `apply_alignment`，保留旧 `run_timeline` 调用形式。Paths 公开 alignment、alignment_usage、alignment_overrides。配置 StrictModel enabled=False、有限非负 max_backtrack_seconds=5。

- [ ] 写 spec 入口及缓存全矩阵测试，包括 `assert 'alignment' not in STAGES`、`assert CLI_STAGES.index('alignment') == CLI_STAGES.index('voice') + 1`；覆盖预检、force、无密钥命中、部分发布、失败恢复和禁用。
- [ ] `uv run pytest tests/test_pipeline_alignment.py -q` 验证失败。
- [ ] 共享 chunk 实例及 pause_evidence，`sentence_cues(chunk, 0.0, cfg=cfg.render, pauses=pauses)` 按序编号。按 spec 在 timeline 判新鲜前准备，显式与自动区分，调用纯替换函数再落盘；写前使旧消费标记失效，timeline 及 ASS 均成功后再写摘要。保留原有文件输入和 GUI 默认路径。更新布局断言。
- [ ] `uv run pytest tests/test_pipeline_alignment.py tests/test_pipeline.py tests/test_cli.py tests/test_config_slices.py -q`，通过后暂存并 `rtk git commit -m 'feat: integrate optional CLI sentence alignment'`。

### Task 4: 合成媒体验收与使用说明

**Files:** 新增 `tests/test_alignment_media.py`，修改 `README.md`, `AGENTS.md`。

**Interfaces:** 使用 render.alignment.apply_alignment 及现有音视频渲染入口；CLI 使用 `--only alignment` 与 `--from alignment`。

- [ ] 先写本地合成素材测试，已知源颜色、音调、帧率；`assert frames == expected_frames`，验证换源、音画时差不超过一帧、hold 及短句边界。`uv run pytest tests/test_alignment_media.py -q`，确认关闭替换会使正例失败（临时测试输入空映射）。
- [ ] 恢复正确绑定，运行同命令，记录结果；若发现生产问题报告给控制者。文档写 `alignment: {enabled: true, max_backtrack_seconds: 5}`、覆盖 JSON 示例、费用/缓存、回退与效果边界，更新阶段及配置计数。控制者另用两集副本离线复验 23 点。
- [ ] 暂存任务文件，`rtk git commit -m 'test: verify aligned media and document CLI workflow'`。
