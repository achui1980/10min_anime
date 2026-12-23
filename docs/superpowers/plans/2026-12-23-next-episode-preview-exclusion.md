# 下集预告自动剔除与片尾 C 段保留 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在保留片尾曲后正片（C 段）的前提下，自动或按人工配置识别片尾下集预告区间（`preview_range`），将预告字幕与时间段从翻译、高能信号、解说稿对白及画面选段中全链路剔除，并将自动识别结果显式写回 `project.yaml`。

**Architecture:** 建立「逐集人工 `EpisodeConfig.preview_range` > 项目默认 `CreditsConfig.default_preview_range` > 自动检测（容器章节直读 + 原始字幕双锚点识别）」三级优先级；自动检测采用「前置阶段（`auto_match_credits` / `importer` 读章节或已有字幕）+ `ingest` 阶段兜底（`resolve_srt` 产出字幕后在 `extract_prefix` 剥离标题卡前扫描 `RawCue` 并补写回 `project.yaml`、刷新 `ingest` 切片）」双阶段闭环；落入 `preview_range` 的对白轨行统一标为 `kind="credits"`，并在 `signals`、`script`、`validate` 与 `inspect` 四处同步追加 `preview_range` 禁区与展示。

**Tech Stack:** Python 3.12+, Pydantic v2 (`StrictModel`), `ruamel.yaml` (round-trip), `ffprobe` (`probe_chapters_json`), `pytest`.

**Spec:** `docs/superpowers/specs/2026-12-23-next-episode-preview-exclusion-design.md`

## Global Constraints

- **源码卫生硬门禁（`tests/test_source_hygiene.py`）**：
  - `src/` 内严禁使用裸 `assert`（一律显式条件判断抛异常）；
  - 所有 `open()` / `Path.read_text()` / `Path.write_text()` 调用必须显式传 `encoding="utf-8"`；
  - 写盘必须走 `tenmin.atomic`（`write_text` / `write_text_if_changed` / `atomic_path`）或 `pipeline.dump_round_trip`；
  - 代码与测试注释中严禁出现 `模块.py:行号` 交叉引用或内部计划编号字样。
- **测试命令硬规则**：一律使用裸 `uv run pytest ...`，严禁加 `rtk` 前缀。
- **存量切片字节兼容**：当 `CreditsConfig.default_preview_range is None` 与 `EpisodeConfig.preview_range is None` 时，所有阶段的 `.config/` 切片 JSON 必须与改动前**逐字节一致**（`test_multiround_default_slice_bytes_preserve_current_baseline` 不变）；且 `EpisodeConfig.preview_range` 非空时仅写入 `ingest` 阶段切片，绝不写入 `timeline` / `audio` / `render` 切片。
- **人工配置最高优先级**：逐集 `EpisodeConfig.preview_range` 高于项目级 `CreditsConfig.default_preview_range`，两者均高于自动检测；任一人工配置对当前集生效时，自动检测绝不运行、绝不覆盖。
- **C 段零误伤红线**：锚点 2a（显式预告提示词如 `下集预告` / `下一集，…` / `次回…`）起点直接取 `round(cue.start, 1)`，**严禁向前倒推吞并前置台词**；锚点 2b（括号/独立行 `第 M 話/集/回`）严格要求 `M == episode + 1`，回溯仅限 ED 结束后紧凑相邻簇（间隔 `<= 2.0s`、跨度 `<= 30.0s`、不越过常规片尾 `ed_end - 1.0s`）；字幕归属按 cue 中点 `(start + end) / 2.0` 落在 `[preview_start, preview_end]` 判定。
- **`tenmin import --dry-run` 与取消零写入**：`build_import_plan` 阶段不得向 `project.yaml` 或磁盘写入任何文件。

---

### Task 1: 配置、数据模型、阶段切片兼容与双源下集预告识别（`preview.py` + `audio_themes.py`）

**Files:**
- Modify: `src/tenmin/config.py`
- Modify: `src/tenmin/config_slices.py`
- Modify: `src/tenmin/models.py`
- Modify: `src/tenmin/ingest/audio_themes.py`
- Create: `src/tenmin/ingest/preview.py`
- Test: `tests/test_config.py`
- Test: `tests/test_config_slices.py`
- Test: `tests/test_audio_themes.py`
- Create: `tests/test_preview_detection.py`

**Interfaces:**
- Consumes:
  - `src/tenmin/config.py::_validate_open_credit_range(value: tuple[float, float | None] | None, field_name: str)`
  - `src/tenmin/ingest/srt_parser.py::RawCue(idx: int, start: float, end: float, text: str)`
  - `src/tenmin/ingest/clean.py::strip_markup(text: str) -> str`
- Produces:
  - `CreditsConfig.default_preview_range: tuple[float, float | None] | None = None`
  - `EpisodeConfig.preview_range: tuple[float, float | None] | None = None`
  - `DialogueTrack.preview_range: tuple[float, float] | None = None`
  - `audio_themes.ChapterResult(op_range, ed_range, catalog_complete, preview_range: tuple[float, float] | None = None)`
  - `src/tenmin/ingest/preview.py`:
    - `parse_episode_numeral(token: str) -> int | None`
    - `round_preview_range(raw: tuple[float, float] | None, *, duration: float) -> tuple[float, float] | None`
    - `is_in_preview_range(start: float, end: float, preview_range: tuple[float, float] | None) -> bool`
    - `detect_preview_range(cues: list[RawCue], *, duration: float | None, episode: int, ed_range: tuple[float, float] | None = None) -> tuple[float, float] | None`

- [ ] **Step 1: Write failing tests for config fields, config slices, chapter preview detection, and subtitle preview detection**

在 `tests/test_config.py` 追加配置校验测试：

```python
def test_preview_range_accepts_closed_and_open_end_and_rejects_inverted():
    ep_closed = EpisodeConfig(number=1, preview_range=(1400.2, 1425.0))
    assert ep_closed.preview_range == (1400.2, 1425.0)

    ep_open = EpisodeConfig(number=1, preview_range=(1400.2, None))
    assert ep_open.preview_range == (1400.2, None)

    credits = CreditsConfig(default_preview_range=(1410.0, None))
    assert credits.default_preview_range == (1410.0, None)

    with pytest.raises(ValidationError):
        EpisodeConfig(number=1, preview_range=(1425.0, 1400.0))

    with pytest.raises(ValidationError):
        EpisodeConfig(number=1, preview_range=(-1.0, 1400.0))

    with pytest.raises(ValidationError):
        CreditsConfig(default_preview_range=(1420.0, 1410.0))
```

在 `tests/test_config_slices.py` 追加切片兼容与隔离测试：

```python
def test_preview_range_only_enters_ingest_slice_when_non_none(tmp_path: Path):
    base_cfg = ProjectConfig(
        show="测试",
        slug="demo",
        root=tmp_path,
        episodes=[EpisodeConfig(number=1, video=Path("e01.mp4"))],
    )
    ingest_default = slice_payload(base_cfg, "ingest", episode=1)
    render_default = slice_payload(base_cfg, "render", episode=1)
    assert "default_preview_range" not in ingest_default["credits"]
    assert "preview_range" not in ingest_default["episode"]
    assert "preview_range" not in render_default["episode"]

    set_cfg = ProjectConfig(
        show="测试",
        slug="demo",
        root=tmp_path,
        credits=CreditsConfig(default_preview_range=(1400.0, None)),
        episodes=[
            EpisodeConfig(
                number=1,
                video=Path("e01.mp4"),
                preview_range=(1405.2, 1425.0),
            )
        ],
    )
    ingest_set = slice_payload(set_cfg, "ingest", episode=1)
    timeline_set = slice_payload(set_cfg, "timeline", episode=1)
    audio_set = slice_payload(set_cfg, "audio", episode=1)
    render_set = slice_payload(set_cfg, "render", episode=1)

    assert ingest_set["credits"]["default_preview_range"] == [1400.0, None]
    assert ingest_set["episode"]["preview_range"] == [1405.2, 1425.0]
    assert "preview_range" not in timeline_set["episode"]
    assert "preview_range" not in audio_set["episode"]
    assert "preview_range" not in render_set["episode"]
```

在 `tests/test_audio_themes.py` 追加章节预告检测测试：

```python
def test_probe_chapters_extracts_preview_and_extends_to_eof(monkeypatch, tmp_path: Path):
    payload = {
        "chapters": [
            {"start_time": "0.0", "end_time": "90.0", "tags": {"title": "OP"}},
            {"start_time": "90.0", "end_time": "1310.0", "tags": {"title": "Part A"}},
            {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "ED"}},
            {"start_time": "1400.4", "end_time": "1415.0", "tags": {"title": "次回予告"}},
        ]
    }
    monkeypatch.setattr(
        "tenmin.render.ffmpeg.probe_chapters_json",
        lambda video, *, ffprobe_path="ffprobe": json.dumps(payload),
    )
    res = probe_chapters(tmp_path / "ep.mkv", 1425.0)
    assert res.op_range == (0.0, 90.0)
    assert res.ed_range == (1310.0, 1400.0)
    assert res.catalog_complete is True
    assert res.preview_range == (1400.4, 1425.0)


def test_probe_chapters_keeps_preview_end_when_post_preview_story_chapter_follows(
    monkeypatch, tmp_path: Path
):
    payload = {
        "chapters": [
            {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "ED"}},
            {"start_time": "1400.0", "end_time": "1415.0", "tags": {"title": "Next Episode"}},
            {"start_time": "1415.0", "end_time": "1440.0", "tags": {"title": "Part C"}},
        ]
    }
    monkeypatch.setattr(
        "tenmin.render.ffmpeg.probe_chapters_json",
        lambda video, *, ffprobe_path="ffprobe": json.dumps(payload),
    )
    res = probe_chapters(tmp_path / "ep.mkv", 1440.0)
    assert res.preview_range == (1400.0, 1415.0)
```

新建 `tests/test_preview_detection.py` 覆盖两类字幕锚点、C 段保护、中文数字解析与边界拒绝：

```python
"""片尾下集预告原始字幕锚点检测单元测试。"""

from __future__ import annotations

from tenmin.ingest.preview import (
    detect_preview_range,
    is_in_preview_range,
    parse_episode_numeral,
    round_preview_range,
)
from tenmin.ingest.srt_parser import RawCue


def test_parse_episode_numeral_handles_arabic_and_chinese():
    assert parse_episode_numeral("2") == 2
    assert parse_episode_numeral("11") == 11
    assert parse_episode_numeral("二") == 2
    assert parse_episode_numeral("十") == 10
    assert parse_episode_numeral("十一") == 11
    assert parse_episode_numeral("二十") == 20
    assert parse_episode_numeral("二十四") == 24
    assert parse_episode_numeral("0") is None
    assert parse_episode_numeral("特别篇") is None


def test_explicit_header_preserves_tight_c_part_right_before_it():
    # 模拟《学生会也有洞》E08/E10：C 段末句紧贴「下集預告」前 0.1 秒结束
    cues = [
        RawCue(1, 1131.0, 1420.35, "喂！别跑啊！"),
        RawCue(2, 1420.44, 1421.44, "（下集預告）"),
        RawCue(3, 1421.50, 1425.80, "（夏日海洋之旅）"),
    ]
    preview = detect_preview_range(
        cues, duration=1426.0, episode=10, ed_range=(1040.0, 1130.0)
    )
    assert preview == (1420.4, 1426.0)
    assert is_in_preview_range(1131.0, 1420.35, preview) is False
    assert is_in_preview_range(1420.44, 1421.44, preview) is True
    assert is_in_preview_range(1421.50, 1425.80, preview) is True


def test_next_ep_short_title_cue_preserves_niya_c_part():
    # 模拟《乱世千金》E08/E11：ED 后先有正片 C 段，末尾单条「下一集，...」
    cues = [
        RawCue(1, 1415.4, 1428.2, "新手冒险家上路要多小心喔"),
        RawCue(2, 1436.04, 1438.20, "下一集,冒险家出道"),
    ]
    preview = detect_preview_range(
        cues, duration=1445.1, episode=11, ed_range=(1323.0, 1413.0)
    )
    assert preview == (1436.0, 1445.1)
    assert is_in_preview_range(1415.4, 1428.2, preview) is False
    assert is_in_preview_range(1436.04, 1438.20, preview) is True


def test_numbered_next_episode_card_walks_back_contiguous_fx_corner():
    # 模拟《FX战士久留美》E01：1400.17–1415.18 连续 15s 小课堂，末尾出现 (第二話)
    cues = [
        RawCue(1, 1300.0, 1308.0, "正片结尾台词"),
        RawCue(2, 1400.17, 1403.67, "你知道吗 所谓的FX啊"),
        RawCue(3, 1404.10, 1408.50, "只要加上杠杆就能撬动大资金"),
        RawCue(4, 1409.10, 1413.50, "但亏损也会同倍放大喔"),
        RawCue(5, 1413.93, 1415.18, "(第二話)\n(有槓桿就沒問題)"),
        RawCue(6, 1415.20, 1418.20, "(插畫：某某)"),
    ]
    preview = detect_preview_range(
        cues, duration=1425.0, episode=1, ed_range=(1310.0, 1400.0)
    )
    assert preview == (1400.2, 1425.0)
    assert is_in_preview_range(1400.17, 1403.67, preview) is True
    assert is_in_preview_range(1300.0, 1308.0, preview) is False


def test_numbered_next_episode_card_stops_at_gap_after_c_part():
    # 若 ED 后先有一段 C 段，隔 >2s 空隙再进有声预告 + (第N+1話)，绝不吞并前面的 C 段
    cues = [
        RawCue(1, 1392.0, 1397.0, "这段是 ED 后的正片 C 段反转"),
        RawCue(2, 1401.24, 1404.00, "(第十一話 全都得自己負責吧)\n萌智子 聽說最近的數據顯示"),
        RawCue(3, 1404.50, 1415.00, "九成的人都在悄悄爆仓喔"),
    ]
    preview = detect_preview_range(
        cues, duration=1425.1, episode=10, ed_range=(1310.0, 1390.0)
    )
    assert preview == (1401.2, 1425.1)
    assert is_in_preview_range(1392.0, 1397.0, preview) is False


def test_rejects_mismatched_episode_number_and_conversational_false_positives():
    # 季终集或正片悬念 C 段：提及非 N+1 集号、日常疑问句或纯反派台词均不误判
    cues = [
        RawCue(1, 1417.4, 1424.0, "从第一话开始就一直在算计我们吗？"),
        RawCue(2, 1424.5, 1428.7, "下一集漫画什么时候才发售啊？"),
    ]
    assert (
        detect_preview_range(
            cues, duration=1430.0, episode=11, ed_range=(1320.0, 1415.0)
        )
        is None
    )
    assert (
        detect_preview_range(
            cues, duration=120.0, episode=1, ed_range=None
        )
        is None
    )
    assert round_preview_range((1425.0, 1425.0), duration=1425.0) is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_config.py tests/test_config_slices.py tests/test_audio_themes.py tests/test_preview_detection.py -q`
Expected: FAIL (`ModuleNotFoundError: No module named 'tenmin.ingest.preview'` / missing fields).

- [ ] **Step 3: Implement config fields, slice filtering, `DialogueTrack.preview_range`, chapter preview detection, and `src/tenmin/ingest/preview.py`**

1. 修改 `src/tenmin/config.py`：
   - 在 `CreditsConfig` 的 `default_ed_range` 下方新增：
     ```python
     default_preview_range: tuple[float, float | None] | None = None
     ```
     并在 `CreditsConfig.validate_default_ranges` 中加入：
     ```python
     _validate_open_credit_range(self.default_preview_range, "default_preview_range")
     ```
   - 在 `EpisodeConfig` 的 `ed_range` 下方新增：
     ```python
     preview_range: tuple[float, float | None] | None = None
     ```
     并在 `EpisodeConfig` 中新增校验器：
     ```python
     @model_validator(mode="after")
     def _validate_preview(self) -> EpisodeConfig:
         _validate_open_credit_range(self.preview_range, "preview_range")
         return self
     ```

2. 修改 `src/tenmin/config_slices.py`：
   - 在 `_episode_payload(episode: EpisodeConfig, *, stage: str)`（把 `_episode_payload` 增加关键字参数 `stage: str`，并在 `_stage_slice` 调用 `_episode_payload(ep, stage=stage)`）：
     ```python
     def _episode_payload(episode: EpisodeConfig, *, stage: str) -> dict[str, Any]:
         dumped = episode.model_dump(mode="json")
         if episode.hardsub is None:
             del dumped["hardsub"]
         if episode.preview_range is None or stage != "ingest":
             del dumped["preview_range"]
         return dumped
     ```
   - 在 `_stage_slice` 构建完 `payload` 后，对 `credits` 子字典做空值省略：
     ```python
     if (
         "credits" in payload
         and isinstance(payload["credits"], dict)
         and cfg.credits.default_preview_range is None
     ):
         payload["credits"].pop("default_preview_range", None)
     ```

3. 修改 `src/tenmin/models.py`：
   - 在 `DialogueTrack` 的 `ed_range` 下方新增：
     ```python
     preview_range: tuple[float, float] | None = None
     ```

4. 修改 `src/tenmin/ingest/audio_themes.py`：
   - 在章节常量旁新增：
     ```python
     CHAPTER_PREVIEW_MIN_SECONDS = 3.0
     CHAPTER_PREVIEW_MAX_SECONDS = 90.0
     CHAPTER_PREVIEW_TAIL_WINDOW = 300.0
     _PREVIEW_TITLE_RE = re.compile(
         r"^(?:[\[(（【\s]*)"
         r"(?:next\s+(?:episode|time)|preview|trailer|次回予告|予告|下[一]?[集話话回]?(?:预告|預告)|预告|預告)"
         r"(?:[\s0-9a-z\-_.:：\]）】)]*)$",
         re.IGNORECASE,
     )
     _POST_PREVIEW_STORY_RE = re.compile(
         r"(?:part\s*[abc]|[abc]\s*パート|c\s*part|本編|本篇|正片|epilogue|エピローグ)",
         re.IGNORECASE,
     )
     ```
   - 在 `ChapterResult` 末尾新增带默认值字段：
     ```python
     preview_range: tuple[float, float] | None = None
     ```
   - 在 `probe_chapters` 中记录清洗后的章节列表 `(start, end, norm_title)`：对满足 `CHAPTER_PREVIEW_MIN_SECONDS <= (end - start) <= CHAPTER_PREVIEW_MAX_SECONDS` 且 `start >= max(duration * 0.5, duration - CHAPTER_PREVIEW_TAIL_WINDOW)` 且 `_PREVIEW_TITLE_RE.match(norm_title)` 的章节取末段作为候选 `(pv_start, pv_end)`；检查其后是否还有满足 `later_start >= pv_end - 0.5` 且 `_POST_PREVIEW_STORY_RE.search(later_title)` 的正片章节：若无则 `pv_end = duration`；用 `(round(pv_start, 1), round(pv_end, 1))`（满足 `0.0 <= s < e <= duration`）填入 `ChapterResult.preview_range`。

5. 新建 `src/tenmin/ingest/preview.py`：

```python
"""片尾下集预告区间检测（原始字幕双锚点法，保留前置正片 C 段）。"""

from __future__ import annotations

import re
import unicodedata

from tenmin.ingest import clean
from tenmin.ingest.srt_parser import RawCue

MIN_EPISODE_DURATION = 180.0
TAIL_PREVIEW_WINDOW_SECONDS = 60.0
TAIL_MIN_DURATION_RATIO = 0.75
SHORT_CUE_TAIL_WINDOW_SECONDS = 45.0
SHORT_CUE_MAX_CHARS = 28
ED_OVERLAP_TOLERANCE_SECONDS = 1.5
CLUSTER_MAX_GAP_SECONDS = 2.0
CLUSTER_MAX_LOOKBACK_SECONDS = 30.0

_EXPLICIT_HEADER_RE = re.compile(
    r"(?:下[一]?[集話话回]|次回)\s*(?:预告|預告)",
    re.IGNORECASE,
)
_LINE_INITIAL_NEXT_RE = re.compile(
    r"^[（(【\[「『\s]*"
    r"(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[集話话回]\s+)?"
    r"(?:下[一]?[集話话回]|次回)"
    r"(?:\s*$|\s*[，,、：:「『【\[(（]|\s+[^\s，,。！？!?]{1,16}$)",
)
# 排除日常对话疑问或泛指词汇（如「下一集漫画什么时候出？」「次回作」）
_CONVERSATIONAL_FALSE_RE = re.compile(
    r"(?:[？?]|漫画|漫畫|小说|小說|游戏|遊戲|单行本|單行本|发售|發售|更新)"
)
_STANDALONE_EPISODE_CARD_RE = re.compile(
    r"^[（(【\[「『\s]*第\s*(?P<num>[一二三四五六七八九十百零〇\d]+)\s*[集話话回]"
    r"(?:[\s:：、，,.\-—~～!！?？「」『』（）()\[\]【】\w\u4e00-\u9fff\u3040-\u30ff]{0,24})?$"
)

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100}


def parse_episode_numeral(token: str) -> int | None:
    """解析阿拉伯数字或常见中文集号（1–999），非法返回 None。"""
    s = unicodedata.normalize("NFKC", token).strip()
    if not s:
        return None
    if s.isdigit():
        val = int(s)
        return val if val > 0 else None

    total = 0
    current = 0
    for ch in s:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if current == 0:
                current = 1
            total += current * unit
            current = 0
        else:
            return None
    total += current
    return total if total > 0 else None


def round_preview_range(
    raw: tuple[float, float] | None, *, duration: float
) -> tuple[float, float] | None:
    """将预告区间规范到 0.1 秒精度并夹紧到 [0.0, duration]。"""
    if raw is None or duration <= 0.0:
        return None
    start = round(max(0.0, raw[0]), 1)
    end = round(min(duration, raw[1]), 1)
    if start >= end:
        return None
    return (start, end)


def is_in_preview_range(
    start: float, end: float, preview_range: tuple[float, float] | None
) -> bool:
    """按字幕中点判定是否落入下集预告区间，避免 0.1s 边界误伤紧邻的前置 C 段台词。"""
    if preview_range is None:
        return False
    midpoint = (start + end) * 0.5
    return preview_range[0] <= midpoint <= preview_range[1]


def _is_explicit_preview_line(line: str, *, cue_start: float, duration: float) -> bool:
    norm = unicodedata.normalize("NFKC", line).strip()
    if not norm:
        return False
    if _EXPLICIT_HEADER_RE.search(norm):
        return len(norm) <= SHORT_CUE_MAX_CHARS and not _CONVERSATIONAL_FALSE_RE.search(norm)
    if cue_start < duration - SHORT_CUE_TAIL_WINDOW_SECONDS:
        return False
    if len(norm) > SHORT_CUE_MAX_CHARS or _CONVERSATIONAL_FALSE_RE.search(norm):
        return False
    return bool(_LINE_INITIAL_NEXT_RE.match(norm))


def _matches_next_episode_card(line: str, *, target_next_episode: int) -> bool:
    norm = unicodedata.normalize("NFKC", line).strip()
    if not norm:
        return False
    m = _STANDALONE_EPISODE_CARD_RE.match(norm)
    if m is None:
        return False
    # 拒绝包含问号的长对话句（如「从第一话开始就...吗？」）
    if ("吗" in norm or "嗎" in norm or "呢" in norm) and (
        "?" in norm or "？" in norm
    ):
        return False
    parsed = parse_episode_numeral(m.group("num"))
    return parsed == target_next_episode


def detect_preview_range(
    cues: list[RawCue],
    *,
    duration: float | None,
    episode: int,
    ed_range: tuple[float, float] | None = None,
) -> tuple[float, float] | None:
    """在清洗剥离括号标题卡之前扫描片尾 RawCue，识别下集预告 [start, duration]。"""
    if duration is None or duration < MIN_EPISODE_DURATION or not cues:
        return None

    tail_floor = max(
        duration * TAIL_MIN_DURATION_RATIO,
        duration - TAIL_PREVIEW_WINDOW_SECONDS,
    )
    # 仅当 ed_range 位于后半段且未直抵片尾时，将其终点作为预告搜索下界；
    # 若 ed_range 提前在正片中段（如 17 分钟处后接 5 分钟 C 段），tail_floor 已自然排在更后。
    ed_floor = 0.0
    if (
        ed_range is not None
        and ed_range[0] >= duration * 0.5
        and ed_range[1] < duration - 2.0
    ):
        ed_floor = max(0.0, ed_range[1] - ED_OVERLAP_TOLERANCE_SECONDS)

    min_start = max(tail_floor, ed_floor)
    tail_cues = [c for c in cues if c.start >= min_start and c.end > c.start]
    if not tail_cues:
        return None

    # 锚点 A：显式「下集预告 / 次回予告 / 下一集，...」—— 直接从该条起点切到片尾，绝不向前倒推
    for cue in tail_cues:
        stripped = clean.strip_markup(cue.text)
        lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
        if any(
            _is_explicit_preview_line(ln, cue_start=cue.start, duration=duration)
            for ln in lines
        ):
            return round_preview_range((cue.start, duration), duration=duration)

    # 锚点 B：独立/括号标题卡「第 {episode + 1} 話/集/回」—— 沿 ED 后紧凑连续台词簇回溯簇首
    target_next = episode + 1
    anchor_idx: int | None = None
    for idx, cue in enumerate(tail_cues):
        stripped = clean.strip_markup(cue.text)
        lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
        if any(
            _matches_next_episode_card(ln, target_next_episode=target_next)
            for ln in lines
        ):
            anchor_idx = idx
            break

    if anchor_idx is None:
        return None

    anchor_cue = tail_cues[anchor_idx]
    cluster_start = anchor_cue.start
    hard_floor = max(
        min_start,
        anchor_cue.start - CLUSTER_MAX_LOOKBACK_SECONDS,
        (ed_range[1] - 1.0) if (ed_range is not None and ed_range[0] >= duration * 0.5 and ed_range[1] < duration - 2.0) else 0.0,
    )
    cur = anchor_idx
    while cur > 0:
        prev_cue = tail_cues[cur - 1]
        cur_cue = tail_cues[cur]
        gap = cur_cue.start - prev_cue.end
        if gap > CLUSTER_MAX_GAP_SECONDS or prev_cue.start < hard_floor:
            break
        cluster_start = prev_cue.start
        cur -= 1

    return round_preview_range((cluster_start, duration), duration=duration)
```

- [ ] **Step 4: Run tests and source hygiene check**

Run: `uv run pytest tests/test_config.py tests/test_config_slices.py tests/test_audio_themes.py tests/test_preview_detection.py tests/test_source_hygiene.py -q`
Expected: PASS (all green, including `test_multiround_default_slice_bytes_preserve_current_baseline`).

- [ ] **Step 5: Commit**

```bash
git add src/tenmin/config.py src/tenmin/config_slices.py src/tenmin/models.py src/tenmin/ingest/audio_themes.py src/tenmin/ingest/preview.py tests/test_config.py tests/test_config_slices.py tests/test_audio_themes.py tests/test_preview_detection.py
git commit -m "feat(ingest): add preview_range config and chapter/subtitle preview detection"
```

---

### Task 2: `ingest/normalize` 落轨分类与下游全链路禁区拦截（`signals` / `script` / `validate` / `inspect`）

**Files:**
- Modify: `src/tenmin/ingest/normalize.py`
- Modify: `src/tenmin/signals/gaps.py`
- Modify: `src/tenmin/signals/density.py`
- Modify: `src/tenmin/script/single.py`
- Modify: `src/tenmin/script/validate.py`
- Modify: `src/tenmin/cli.py`
- Test: `tests/test_normalize.py`
- Test: `tests/test_signals.py`
- Test: `tests/test_script_single.py`
- Test: `tests/test_validate.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes:
  - `tenmin.ingest.preview.detect_preview_range`, `is_in_preview_range`
  - `DialogueTrack.preview_range`
  - `EpisodeConfig.preview_range`, `CreditsConfig.default_preview_range`, `CreditsConfig.auto_detect`
- Produces:
  - `normalize.resolve_manual_preview_range(episode_range: tuple[float, float | None] | None, default_range: tuple[float, float | None] | None, *, duration: float | None) -> tuple[float, float] | None`
  - `normalize.preview_range_source(episode: EpisodeConfig, *, credits: CreditsConfig, duration: float | None, track_preview: tuple[float, float] | None = None) -> Literal["manual_episode", "manual_default", "auto", "none"]`
  - `normalize.build_track(..., preview_range: tuple[float, float | None] | None = None) -> DialogueTrack`（将中点落在最终 `preview_range` 内的行标为 `kind="credits"`，不影响 `find_credit_ranges` 盲窗推断，且将最终 `preview_range` 写入 `DialogueTrack.preview_range`）

- [ ] **Step 1: Write failing tests across `normalize`, `signals`, `script/single`, `script/validate`, and `cli inspect`**

1. 在 `tests/test_normalize.py` 追加：
   - `test_build_track_marks_detected_preview_as_credits_and_keeps_c_part_dialogue`：构造含 OP、正片、ED、ED 后 C 段台词（`1415.4–1428.2s`）以及末尾 `(第3話 ...)` / `下一集，...` 的 `RawCue` 列表，验证 C 段行仍为 `dialogue`，预告段行全部变为 `credits`，且 `track.preview_range` 非空、`translate` 的 `select_translatable(track)` 不包含任何预告行。
   - `test_build_track_manual_preview_range_overrides_auto_and_supports_open_end`：验证人工传入 `preview_range=(1410.0, None)` 时解析为 `(1410.0, duration)`，高于 `credits.default_preview_range` 与自动检测；当 `credits.auto_detect=False` 且无人工区间时不触发自动检测。

2. 在 `tests/test_signals.py` 追加：
   - `test_signals_exclude_preview_range_from_silent_gaps_and_density_bursts`：构造 `DialogueTrack(..., preview_range=(1400.0, 1425.0))`，验证 `find_silent_gaps` 与 `find_density_bursts` 均挖除/跳过 `1400.0–1425.0` 内的静默间隙和高密度爆发。

3. 在 `tests/test_script_single.py` 追加：
   - `test_build_credits_block_includes_preview_range_when_present`：验证 `build_credits_block(track)` 包含 `- 下集预告：1400.2s – 1425.0s（禁止选用）`，且 `build_dialogue_block` 与 `build_screen_text_block` 均不包含预告期已标为 `credits` 的行。

4. 在 `tests/test_validate.py` 追加：
   - `test_validate_script_drops_clip_overlapping_preview_range`：构造 `DialogueTrack(..., preview_range=(1400.0, 1425.0))` 与选在 `[1402.0, 1412.0]` 的 `Clip`，验证 `validate_script` 丢弃该 clip 并给出含 `下集预告` 的 warning，而选在 C 段 `[1385.0, 1395.0]` 的 `Clip` 原样保留。

5. 在 `tests/test_cli.py` 追加：
   - `test_inspect_displays_preview_range_when_present`：构造含 `preview_range=(1400.2, 1425.0)` 的 `01_dialogue/E01.dialogue.json`，运行 `CliRunner().invoke(app, ["inspect", slug, "--episode", "1"])`，断言输出包含 `下集预告` 与 `1400.2` / `23:20`。

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_normalize.py tests/test_signals.py tests/test_script_single.py tests/test_validate.py tests/test_cli.py -q`
Expected: FAIL on the new preview tests.

- [ ] **Step 3: Implement `normalize`, `signals`, `script`, `validate`, and `cli inspect` changes**

1. 修改 `src/tenmin/ingest/normalize.py`：
   - 将 `_resolve_manual_range` 的第一个参数类型放宽为 `episode_range: tuple[float, float | None] | None`，与 `default_range` 共用同一套开区间终点解析逻辑：
     ```python
     def _resolve_open_bound(
         raw: tuple[float, float | None], *, duration: float | None
     ) -> tuple[float, float] | None:
         start, raw_end = raw
         end = duration if raw_end is None else raw_end
         if end is None:
             return None
         if duration is not None:
             end = min(end, duration)
         return (start, end) if end > start else None
     ```
     `_resolve_manual_range` 依次对 `episode_range`（非 `None` 时直接返回解析结果，不落回 `default_range`，与既有语义一致：若逐集显式写了 `[start, None]` 但无 `duration`，返回 `None`；Wait：保持 `if episode_range is not None: return _resolve_open_bound(episode_range, duration=duration)`，当 `episode_range` 是闭区间 `(a, b)` 且 `duration is None` 时 `_resolve_open_bound` 返回 `(a, b)`，与原 `return episode_range` 100% 等价，且若传入 `duration` 还能安全夹紧超界终点？注意检查 `tests/test_normalize.py` 是否测试过逐集 `op_range` 超出 `duration` 原样返回！为确保 `op_range`/`ed_range` 既有单测 100% 零变化，保留 `_resolve_manual_range` 对闭区间 `episode_range` 的原有行为，仅当 `episode_range[1] is None` 时用 `duration` 解析终点；或单独写 `resolve_manual_preview_range` 处理 `preview_range` 与 `default_preview_range`！单独提供 `resolve_manual_preview_range` 最稳妥，零触碰 `op_range`/`ed_range` 原有边界）：
     ```python
     def resolve_manual_preview_range(
         episode_range: tuple[float, float | None] | None,
         default_range: tuple[float, float | None] | None,
         *,
         duration: float | None,
     ) -> tuple[float, float] | None:
         chosen = episode_range if episode_range is not None else default_range
         if chosen is None:
             return None
         start, raw_end = chosen
         end = duration if raw_end is None else raw_end
         if end is None:
             return None
         if duration is not None:
             end = min(end, duration)
         return (start, end) if end > start else None
     ```
   - 新增 `preview_range_source` 供 `cli.py::inspect` 使用：
     ```python
     PreviewRangeSource = Literal["manual_episode", "manual_default", "auto", "none"]

     def preview_range_source(
         episode: EpisodeConfig,
         *,
         credits: CreditsConfig = DEFAULT_CREDITS,
         duration: float | None = None,
         track_preview: tuple[float, float] | None = None,
     ) -> PreviewRangeSource:
         if (
             episode.preview_range is not None
             and resolve_manual_preview_range(
                 episode.preview_range, None, duration=duration
             )
             is not None
         ):
             return "manual_episode"
         if (
             episode.preview_range is None
             and resolve_manual_preview_range(
                 None, credits.default_preview_range, duration=duration
             )
             is not None
         ):
             return "manual_default"
         if track_preview is not None:
             return "auto"
         return "none"
     ```
   - 在 `build_track` 签名末尾新增 `preview_range: tuple[float, float | None] | None = None`：
     - 保持原有 `cues = split_dual_track(cues)`、逐条 `_classify` 与 `inferred_op, inferred_ed = find_credit_ranges(...)` 顺序**完全不变**（确保 `find_credit_ranges` 不会把片尾预告行误当成 ED 职员表簇）；
     - 算出 `op` 与 `ed` 后，解析 `resolved_preview`：
       ```python
       manual_preview = resolve_manual_preview_range(
           preview_range, credits.default_preview_range, duration=duration
       )
       if manual_preview is not None:
           resolved_preview = manual_preview
       elif (
           preview_range is None
           and credits.default_preview_range is None
           and credits.auto_detect
       ):
           resolved_preview = detect_preview_range(
               cues, duration=duration, episode=episode, ed_range=ed
           )
       else:
           resolved_preview = None
       ```
     - 若 `resolved_preview is not None`，将 `lines` 中满足 `is_in_preview_range(ln.start, ln.end, resolved_preview)` 且 `ln.kind != "credits"` 的行更新为 `ln.model_copy(update={"kind": "credits"})`；
     - 在返回的 `DialogueTrack(...)` 中传入 `preview_range=resolved_preview`。

2. 修改 `src/tenmin/signals/gaps.py`（`find_silent_gaps`）：
   ```python
   blocks = [
       b for b in (track.op_range, track.ed_range, track.preview_range) if b is not None
   ]
   ```

3. 修改 `src/tenmin/signals/density.py`（`_bucket_runs`）：
   ```python
   blocks = [
       b for b in (track.op_range, track.ed_range, track.preview_range) if b is not None
   ]
   ```

4. 修改 `src/tenmin/script/single.py`（`build_credits_block`）：
   ```python
   if track.preview_range:
       s, e = track.preview_range
       items.append(f"- 下集预告：{s:.1f}s – {e:.1f}s（禁止选用）")
   ```

5. 修改 `src/tenmin/script/validate.py`（`_reject_reason`）：
   ```python
   for label, credit in (
       ("片头曲", track.op_range),
       ("片尾曲", track.ed_range),
       ("下集预告", track.preview_range),
   ):
   ```

6. 修改 `src/tenmin/cli.py`（`inspect`）：
   - 在 `typer.echo(f"  OP: {_fmt_range(track.op_range)}  ED: {_fmt_range(track.ed_range)}  [{source_tag}]")` 后，若 `track.preview_range is not None`（或 `ep_cfg` 配置了 `preview_range` / `cfg.credits.default_preview_range`）：
     ```python
     pv_source_labels = {
         "manual_episode": "手填·单集",
         "manual_default": "手填·默认",
         "auto": "自动识别",
         "none": "无",
     }
     pv_src = (
         normalize.preview_range_source(
             ep_cfg,
             credits=cfg.credits,
             duration=track.duration,
             track_preview=track.preview_range,
         )
         if ep_cfg is not None
         else ("auto" if track.preview_range is not None else "none")
     )
     if track.preview_range is not None or pv_src != "none":
         typer.echo(
             f"  下集预告: {_fmt_range(track.preview_range)}  [{pv_source_labels[pv_src]}]"
         )
     ```

- [ ] **Step 4: Run tests and source hygiene check**

Run: `uv run pytest tests/test_normalize.py tests/test_signals.py tests/test_script_single.py tests/test_validate.py tests/test_cli.py tests/test_source_hygiene.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/tenmin/ingest/normalize.py src/tenmin/signals/gaps.py src/tenmin/signals/density.py src/tenmin/script/single.py src/tenmin/script/validate.py src/tenmin/cli.py tests/test_normalize.py tests/test_signals.py tests/test_script_single.py tests/test_validate.py tests/test_cli.py
git commit -m "feat: exclude preview_range across ingest, signals, script, validate, and inspect"
```

---

### Task 3: `pipeline` 与 `importer` 两阶段自动写回闭环、合成媒体回归与 `AGENTS.md` 同步

**Files:**
- Modify: `src/tenmin/pipeline.py`
- Modify: `src/tenmin/importer.py`
- Modify: `AGENTS.md`
- Test: `tests/test_pipeline_auto_credits.py`
- Test: `tests/test_pipeline.py`
- Test: `tests/test_importer.py`
- Test: `tests/test_audio_themes.py`

**Interfaces:**
- Consumes:
  - `audio_themes.probe_chapters(video, duration).preview_range`
  - `preview.detect_preview_range(cues, duration=..., episode=..., ed_range=...)`
  - `normalize.resolve_manual_preview_range`, `normalize.build_track(..., preview_range=...)`
- Produces:
  - `pipeline.register_episode(cfg, *, episode, srt=None, video, op_range=None, ed_range=None, allow_single_range=False, preview_range: tuple[float, float] | None = None) -> ProjectConfig`
  - `pipeline._write_preview_range(yaml_path: Path, number: int, preview_range: tuple[float, float]) -> bool`
  - `importer.RangePreview` trailing optional fields:
    - `preview_range: tuple[float, float] | None = None`
    - `preview_source: Literal["chapter", "subtitle"] | None = None`
    - `preview_write: tuple[float, float] | None = None`

- [ ] **Step 1: Write failing tests for Stage A (`auto_match_credits` + `importer`), Stage B (`ingest` fallback writeback + slice refresh), and `@pytest.mark.render` media IO**

1. 在 `tests/test_pipeline_auto_credits.py` 追加：
   - `test_auto_match_credits_writes_preview_range_from_chapters_or_existing_srt`：验证目标集已有手传 SRT（末尾含 `下一集，冒险家出道`）或容器含 `次回予告` 章节时，`auto_match_credits` 在 `ep.preview_range is None` 且 `default_preview_range is None` 时将 `preview_range: [1436.0, 1445.0]` 写回 `project.yaml`，且打印摘要；
   - `test_auto_match_credits_never_overwrites_manual_or_default_preview_range`：验证逐集已手填 `preview_range` 或项目配置了 `default_preview_range` 时，绝不改写 `project.yaml` 的 `preview_range`；
   - `test_run_pipeline_ingest_fallback_writes_preview_range_and_stays_fresh_on_second_run`：模拟首次生肉 OCR/软字幕抽取（`auto_match_credits` 时还没有磁盘 SRT，`resolve_srt` 在 `run_ingest` 期间才生成含 `(第二話)\n(有槓桿就沒問題)` 的 SRT），运行 `run_pipeline(..., only="ingest")` 后断言：
     1. `01_dialogue/E01.dialogue.json` 中 `preview_range` 已填充且预告行标为 `credits`、C 段行保留 `dialogue`；
     2. `project.yaml` 中该集已自动补写 `preview_range`；
     3. 紧接着第二次运行 `run_pipeline(..., only="ingest")` 时，`ingest` 判定为新鲜跳过（不会因第一次回写 `preview_range` 导致切片失配而白跑第二遍）。

2. 在 `tests/test_importer.py` 追加：
   - `test_import_detects_preview_range_zero_writes_on_dry_run_and_writes_on_apply`：构造含末尾 `下集预告` 的配对 SRT，验证 `build_import_plan` 产出 `preview_range` / `preview_write` 且磁盘 `project.yaml` 零修改，`render_preview` 展示 `下集预告`，`apply_import_plan` 后 `project.yaml` 写入 `preview_range`；人工预填集或配置了 `default_preview_range` 时 `preview_write` 为 `None`。

3. 在 `tests/test_audio_themes.py` 的 `@pytest.mark.render` 区域追加：
   - `test_probe_chapters_reads_preview_chapter_from_real_ffmetadata_container`：用本地 `ffmpeg` 合成含 `OP` / `Part A` / `ED` / `次回予告` 四个章节的真实 `.mkv` 容器，验证 `probe_chapters` 返回精确的 `preview_range`（延伸至片尾）。

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_pipeline_auto_credits.py tests/test_importer.py tests/test_audio_themes.py -q`
Expected: FAIL on the new writeback and importer preview tests.

- [ ] **Step 3: Implement `pipeline.py`, `importer.py`, and `AGENTS.md` updates**

1. 修改 `src/tenmin/pipeline.py`：
   - `_write_back_episode`：把循环扩展为 `for key in ("op_range", "ed_range", "preview_range"):`（仅当 `entry` 上对应属性非 `None` 且目标 YAML 条目原本未填该键时写 flow `CommentedSeq`；注意对 `preview_range` 单独判断 `target.get("preview_range") is None`，允许在已有 `op_range`/`ed_range` 或仅写 `preview_range` 时安全落盘）。
   - 新增 `_write_preview_range(yaml_path: Path, number: int, preview_range: tuple[float, float]) -> bool`：通过 `load_round_trip` 检查目标集的 `target.get("preview_range") is None` 时写入 flow `CommentedSeq([preview_range[0], preview_range[1]])` 并 `dump_round_trip`。
   - `register_episode`：新增关键字参数 `preview_range: tuple[float, float] | None = None`。`preview_range` 不参与 `(op_range is None) != (ed_range is None)` 的半边报错检查，通过 `EpisodeConfig(number=episode, op_range=op_range, ed_range=ed_range, preview_range=preview_range)` 统一校验合法性，并在目标集 `existing.preview_range is None` 时由 `_write_back_episode` 写入。
   - 新增辅助函数 `_existing_srt_for_preview(cfg: ProjectConfig, ep: EpisodeConfig, paths: Paths) -> Path | None`：
     - 若 `ep.srt is not None`：返回 `cfg.srt_path(ep)`（存在时）；
     - 否则检查已缓存且相对源视频仍然新鲜的 `paths.ocr_srt(ep.number)`（当 `cfg.hardsub_enabled(ep)` 为真）或 `paths.asr_srt(ep.number)`（复用 `resolve._is_usable_cache` 判据），存在则返回，否则返回 `None`。
   - 在 `auto_match_credits` 中：
     - 对本次目标集 `numbers` 中满足 `ep.has_source`、`ep.preview_range is None`、`cfg.credits.default_preview_range is None` 且 `cfg.credits.auto_detect` 为真的集，复用已探测的 `ChapterResult.preview_range`（优先）；若无章节预告且 `_existing_srt_for_preview` 找到了现成字幕，解析字幕调用 `preview.detect_preview_range(cues, duration=dur, episode=ep.number, ed_range=effective_ed)`；
     - 若检出 `pv_range`，调用 `_write_preview_range(yaml_path, ep.number, pv_range)` 写回、标记 `wrote_any = True` 并打印摘要（例如 `E10：下集预告 1400.2–1425.1 秒（自动识别），已写入 project.yaml` 或并入同集提示）。
   - 在 `run_ingest` 与 `run_ingest_corrected` 中：
     - 调用 `normalize.build_track` 时传入 `preview_range=ep.preview_range`；
     - 若 `ep.preview_range is None`、`cfg.credits.default_preview_range is None`、`cfg.credits.auto_detect` 为真、`(cfg.root / "project.yaml").is_file()` 且 `track.preview_range is not None`，调用 `_write_preview_range(cfg.root / "project.yaml", ep.number, track.preview_range)` 并打印一行提示。
   - 在 `run_pipeline` 的 `ingest` 分支中：
     - 在 `run_ingest` / `run_ingest_corrected` 执行完毕后、`touch_stamp(stamp, outputs)` 之前，若 `project_yaml.is_file()`，检查磁盘最新 `load_project(project_yaml)` 中任一集的 `preview_range` 是否相对当前 `cfg` 发生了补写；若是，更新 `cfg` 并再次调用 `config_slices.write_slices(cfg, active)`，确保 `.config/E{NN}.ingest.json` 的内容和 mtime 先于 `ingest.done` 戳子落定，下一次运行 `ingest` 保持新鲜不重跑！

2. 修改 `src/tenmin/importer.py`：
   - `SOURCE_LABELS` 保持兼容（`"chapter": "章节标记"`, `"subtitle": "字幕推断"` 已存在）。
   - `RangePreview` 末尾追加默认字段：
     ```python
     preview_range: tuple[float, float] | None = None
     preview_source: str | None = None
     preview_write: tuple[float, float] | None = None
     ```
   - 在 `_auto_detect_sides`（或同级章节收集结构）中顺带保留每集的 `chapter_res.preview_range`。
   - 在 `infer_ranges` 中：
     - 若 `existing` 已手填 `preview_range` 或 `cfg.credits.default_preview_range` 在该集 `duration` 下生效，解析展示 `preview_range` 但 `preview_write = None`；
     - 否则当 `cfg.credits.auto_detect` 为真且 `duration is not None` 时，优先取章节 `chapter_preview`，其次在 `candidate.srt is not None` 时对已读出的 `raw_cues` 调用 `detect_preview_range(raw_cues, duration=duration, episode=candidate.episode, ed_range=ed)`；命中时填 `preview_range`、`preview_source`（`"chapter"` 或 `"subtitle"`）与 `preview_write = preview_range`（预览阶段纯内存零写盘）。
   - 在 `apply_import_plan` 中调用 `pipeline.register_episode` 时传入 `preview_range=item.ranges.preview_write`。
   - 在 `render_preview` 中：仅当 `r.preview_range is not None` 时追加一行展示（如 `下集预告 23:20–23:45 [字幕推断]`，无预告时不改变原有输出格式，保持存量快照测试稳定）。

3. 更新 `AGENTS.md`：
   - 在 `config.py`、`pipeline.py`、`importer.py` 与 `audio_themes.py` 对应段落简要补齐 `preview_range` / `default_preview_range` 三级优先级、`ingest/preview.py` 双锚点与 C 段保护规则、以及前置 + `ingest` 双阶段补写与全链路四处拦截说明。

- [ ] **Step 4: Run full test suite and media regression**

Run:
```bash
uv run pytest tests/ -q
uv run pytest -m render tests/test_audio_themes.py -q
```
Expected: Full suite PASS, 0 failures; `-m render` media regression PASS.

- [ ] **Step 5: Commit**

```bash
git add src/tenmin/pipeline.py src/tenmin/importer.py AGENTS.md tests/test_pipeline_auto_credits.py tests/test_pipeline.py tests/test_importer.py tests/test_audio_themes.py
git commit -m "feat: wire two-phase preview_range writeback into pipeline and importer"
```
