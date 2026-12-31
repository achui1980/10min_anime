# CLI semantic events Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 通用事件提取在写稿前独立运行，支持复用、人工调分与失败回退。

**Architecture:** `script/events.py` 管提取和校验，`script/event_cache.py` 管发布与覆盖，pipeline 按集共享写稿输入。CLI 白名单按显式选择和 `events.enabled` 判定。

**Tech Stack:** Python、现有 Pydantic、Typer、pytest、LLMProvider。

**Spec:** docs/superpowers/specs/2026-12-31-cli-semantic-events-design.md

## Global Constraints

- 默认关闭；旧切片、提示词和旧稿保持兼容；不改 GUI，不加依赖。
- 1-based 位置作证据，写稿时转 idx；不写死作品或类型；真实样本只读。
- 每项先红后绿；用裸 `uv run pytest`，逐项提交，代码与测试同一提交。

---

### Task 1: 事件与缓存

**Files:** `src/tenmin/script/{events,event_cache,usage}.py`, `tests/test_events.py`。

**Interfaces:** `Event` 保留规格全部字段；`prepare_events(*, path: Path, track: DialogueTrack, glossary: dict[str,str], aliases: dict[str,list[str]], character_context: CharacterContext | None, provider: LLMProvider, llm: LLMConfig, usage: list[UsageRecord], force: bool) -> EventResult` 异步，`EventResult.events`、`warnings`、`cached`；输出契约失败包装为 `EventError`。`format_events(events: Sequence[Event], track: DialogueTrack) -> str`。

- [ ] 构造含禁区、重复 idx 和虚假行号的对白及 FakeProvider，断言 `assert event.key_timestamp == track.lines[event.key-1].start`，`assert len(provider.calls) == 1`（二次复用）。运行 `uv run pytest tests/test_events.py -q` 确认缺模块。
- [ ] 用 `enumerate(track.lines, 1)` 过滤；按 key 去重并从原轨回填证据。摘要取实际输入、参数及版本；原子写成功缓存，刷新前标记重试，命中时复验。覆盖按 `event.model_copy(update=validated_scores)` 应用。`track_call` 标记 events。
- [ ] 跑同一测试验证命中、损坏、空集、失败恢复、调分、非法评分和两类题材，再 `rtk git commit -m 'feat: extract and cache evidence-backed events'`。

### Task 2: 写稿提示词

**Files:** `src/tenmin/script/single.py`, `src/tenmin/script/prompts/single_episode.md`, `tests/test_event_prompt.py`。

**Interfaces:** `build_user_prompt` 和 `generate_script` 新增可选 `event_block: str = ''`。

- [ ] `uv run pytest tests/test_event_prompt.py -q` 先验证缺参数；断言 `assert draft.count('事件样例') == retry.count('事件样例') == 1`，检查旧模板和 gap 指令。
- [ ] 两份基础提示词传 `event_block=event_block`，条件替换 gap 优先规则，范例前插入事件，保留完整对白。重跑通过后 `rtk git commit -m 'feat: use events in draft and rewrite prompts'`。

### Task 3: CLI 与阶段注册

**Files:** `src/tenmin/{config,config_slices,cli,pipeline}.py`, `tests/test_{cli,config_slices,pipeline}.py`。

**Interfaces:** `cfg.events.enabled`，`Paths.events(episode: int) -> Path`，`Paths.events_usage`、`Paths.events_overrides`；`STAGES` 加 events。

- [ ] 先断言 `assert resolve_stages(only=['script','events']) == ['events','script']`，`assert 'events' not in slice_payload_disabled`，运行 `uv run pytest tests/test_cli.py tests/test_config_slices.py tests/test_pipeline.py -q`。
- [ ] 用 `enabled = cfg.events.enabled or 'events' in (only or []) or from_stage == 'events'`，仅实际提取构造主 provider。同步默认模板、阶段、路径测试；通过后 `rtk git commit -m 'feat: register optional events for CLI'`。

### Task 4: 逐集编排

**Files:** `src/tenmin/pipeline.py`, `tests/test_pipeline_events.py`。

**Interfaces:** 消费前三项接口；`run_script` 共用准备好的对白、图谱、术语、事件块。

- [ ] `uv run pytest tests/test_pipeline_events.py -q` 确认缺集成；用 `assert not paths.script(2).exists()` 检查独立提取，断言强制写稿不强制提取、失败时重试、调分失效、默认行为不变。
- [ ] 将事件准备放在单集 translate 后、写稿新鲜度前；有效摘要变更时强制重写，`await generate_script(..., event_block=block)`。写稿成功再记录消费身份。任务保留有界预取和取消；独立提取不读 signals。
- [ ] 重跑集成测试与 `uv run pytest -q`，提交 `rtk git commit -m 'feat: share episode inputs and invalidate scripts on event changes'`。

### Task 5: 验收与说明

**Files:** `README.md`, `AGENTS.md`。消费 `--only events` 与 `--only script`。

- [ ] 在临时副本测试两集，核对 `assert all(e['key'] in e['ids'] for e in events)`，比较重点台词、错误归属及耗时；不覆盖真实产物。
- [ ] 文档列出默认开关、路径、调分和重跑方式，`rtk git diff --check` 后 `rtk git commit -m 'docs: explain CLI event selection and verification'`。
