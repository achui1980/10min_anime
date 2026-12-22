# 免参考图智能 OP/ED 自动检测 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 `tenmin run` 与 `tenmin import` 增加默认开启、免手动截图的智能 OP/ED 自动检测（容器章节轨直读 + 跨集音频自相似对角线对齐 + `meta/audio-themes/` 增量特征缓存），无缝融入现有三级回退与手工截图匹配体系。

**Architecture:** 新增独立模块 `src/tenmin/ingest/audio_themes.py` 承载容器章节解析、首尾音频包络压缩缓存（`float16 + zlib + base64` 存 `work/<slug>/meta/audio-themes/E{NN}.json`）与跨集自相似对角线对齐及主曲聚类算法。在 `CreditsConfig` 新增 `auto_detect: bool = True`（放入 `config_slices.EXCLUDED` 保持存量阶段配置切片逐字节不变），并接入 `pipeline.auto_match_credits` 与 `importer`（严格保证 `import --dry-run` 及交互取消时零磁盘写入，支持完整编目或双侧主曲已锁定前提下的受控单侧写回）。

**Tech Stack:** Python 3.12+, NumPy, Pydantic v2, ruamel.yaml, FFmpeg / FFprobe, pytest

**Spec:** `docs/superpowers/specs/2026-12-22-auto-oped-detection-design.md`

## Global Constraints

- **运行测试命令规则**：一律使用裸 `uv run pytest ...`，**禁止**加 `rtk` 或 `rtk proxy` 前缀（中文输出会触发 rtk UTF-8 抓取层崩溃）；做变异检查时带 `PYTHONDONTWRITEBYTECODE=1`。
- **源码卫生硬约束（`tests/test_source_hygiene.py` 逐文件 AST 扫描）**：
  1. 所有 `Path.read_text` / `open` 必须显式声明 `encoding="utf-8"`。
  2. `src/tenmin/` 内严禁使用 `assert` 语句（用显式 `if ...: raise ...`）。
  3. `src/tenmin/` 内所有文件落盘必须经过 `tenmin.atomic`（`atomic.write_text` 等），严禁直接调 `Path.write_text` / `write_bytes` / `shutil.copyfile`。
  4. 注释与 docstring 严禁写 `模块.py:行号` 形式的仓内行号引用（改写符号名，如 `ingest/av_match.py 的 audio_envelope`）。
  5. `src/` 与 `tests/` 的任何位置（含注释与字符串）严禁出现计划任务编号字样（正则 `\bP\d-[A-Z]\b|\bP\d 的\b|（[A-Z]\d+）|\bTask \d+\b` 会被 `test_no_internal_task_codes_in_comments` 拦截）。
- **配置切片兼容约束**：`credits.auto_detect` 必须列入 `src/tenmin/config_slices.py` 的 `EXCLUDED`，确保 `tests/test_config_slices.py` 中默认配置切片的 SHA-256 基线一字节不变。
- **不引入新第三方依赖**：音频包络复用 `av_match.read_pcm`（8kHz s16le 单声道）与 `av_match.audio_envelope`（10fps × 16 对数频带），矩阵运算仅用标准库与已安装的 `numpy`。
- **工作区隔离注意**：若工作区存在与本计划无关的其他改动或未跟踪文件，`git add` 时只精确指定本步骤涉及的文件路径，禁止 `git add .` 或 `git add -A`。

---

### Task 1: 配置开关、FFprobe 章节读取与容器章节解析层

**Files:**
- Modify: `src/tenmin/config.py:255-285`
- Modify: `src/tenmin/config_slices.py:107-130`
- Modify: `src/tenmin/render/ffmpeg.py:240-310`
- Create: `src/tenmin/ingest/audio_themes.py`
- Modify: `tests/test_config.py`
- Modify: `tests/test_config_slices.py`
- Create: `tests/test_audio_themes.py`

**Interfaces:**
- Consumes:
  - `tenmin.render.ffmpeg`: `FFPROBE`, `PROBE_TIMEOUT_SECONDS`, `FFmpegError`, `FFmpegBinaryError`, `capture_run`, `_require_binary`, `tail`, `_decode`
- Produces:
  - `CreditsConfig.auto_detect: bool = True`（位于 `src/tenmin/config.py`，并加入 `src/tenmin/config_slices.py` 的 `EXCLUDED`）
  - `ffmpeg.probe_chapters_json(path: Path, *, ffprobe: str = FFPROBE) -> list[dict[str, object]]`
  - `audio_themes.ChapterResult`（frozen dataclass：`op_range: tuple[float, float] | None`, `ed_range: tuple[float, float] | None`, `catalog_complete: bool`）
  - `audio_themes.probe_chapters(video: Path, duration: float, *, ffprobe_path: str = ffmpeg.FFPROBE) -> ChapterResult`
  - `audio_themes.search_windows(duration: float) -> tuple[tuple[float, float], tuple[float, float]] | None`

- [ ] **Step 1: 编写配置开关、切片排除与章节/搜索窗解析的失败测试**

在 `tests/test_config.py` 末尾追加测试：

```python
def test_credits_auto_detect_defaults_true_and_accepts_bool(tmp_path: Path):
    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text("show: 测试番\n", encoding="utf-8")
    cfg = load_project(yaml_path)
    assert cfg.credits.auto_detect is True

    yaml_path.write_text("show: 测试番\ncredits:\n  auto_detect: false\n", encoding="utf-8")
    cfg_off = load_project(yaml_path)
    assert cfg_off.credits.auto_detect is False
```

在 `tests/test_config_slices.py` 末尾追加测试：

```python
def test_credits_auto_detect_is_excluded_from_stage_slices(tmp_path: Path):
    from tenmin.config import CreditsConfig, ProjectConfig
    from tenmin.config_slices import stage_slice_json

    base = ProjectConfig(show="测试", root=tmp_path, config_path=tmp_path / "project.yaml")
    toggled = base.model_copy(update={"credits": CreditsConfig(auto_detect=False)})
    assert stage_slice_json(base, "ingest", 1) == stage_slice_json(toggled, "ingest", 1)
```

新建 `tests/test_audio_themes.py`：

```python
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tenmin.ingest import audio_themes
from tenmin.render import ffmpeg
from tenmin.render.ffmpeg import FFmpegBinaryError, FFmpegError


def test_search_windows_skips_short_and_splits_medium_and_full_durations():
    assert audio_themes.search_windows(179.9) is None

    mid = audio_themes.search_windows(600.0)
    assert mid is not None
    head, tail = mid
    assert head == pytest.approx((0.0, 270.0))
    assert tail == pytest.approx((330.0, 600.0))
    assert head[1] < tail[0]

    full = audio_themes.search_windows(1440.0)
    assert full == ((0.0, 420.0), (1020.0, 1440.0))


def test_probe_chapters_matches_op_and_ed_and_marks_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "E01.mkv"
    video.write_bytes(b"fake")
    payload = {
        "chapters": [
            {"start_time": "0.000", "end_time": "38.000", "tags": {"title": "Avant"}},
            {"start_time": "38.000", "end_time": "128.000", "tags": {"title": "ＯＰ"}},
            {"start_time": "128.000", "end_time": "1310.000", "tags": {"title": "Part A"}},
            {"start_time": "1310.000", "end_time": "1400.000", "tags": {"title": "Ending"}},
            {"start_time": "1400.000", "end_time": "1425.000", "tags": {"title": "次回予告"}},
        ]
    }
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: payload["chapters"],
    )
    res = audio_themes.probe_chapters(video, 1425.0)
    assert res.op_range == (38.0, 128.0)
    assert res.ed_range == (1310.0, 1400.0)
    assert res.catalog_complete is True


def test_probe_chapters_single_side_requires_structured_body_chapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "E12.mkv"
    video.write_bytes(b"fake")

    # 季终集完整编目（有 OP + Part A + Part B，无常规 ED）→ catalog_complete=True
    structured = [
        {"start_time": "0.0", "end_time": "90.0", "tags": {"title": "Opening"}},
        {"start_time": "90.0", "end_time": "720.0", "tags": {"title": "Aパート"}},
        {"start_time": "720.0", "end_time": "1420.0", "tags": {"title": "Bパート"}},
    ]
    monkeypatch.setattr(
        ffmpeg, "probe_chapters_json", lambda path, *, ffprobe=ffmpeg.FFPROBE: structured
    )
    res_ok = audio_themes.probe_chapters(video, 1420.0)
    assert res_ok.op_range == (0.0, 90.0)
    assert res_ok.ed_range is None
    assert res_ok.catalog_complete is True

    # 粗糙切点（仅 OP + Chapter 2，无正片结构标题或不足 3 章）→ catalog_complete=False
    rough = [
        {"start_time": "0.0", "end_time": "90.0", "tags": {"title": "OP"}},
        {"start_time": "90.0", "end_time": "1420.0", "tags": {"title": "Chapter 02"}},
    ]
    monkeypatch.setattr(
        ffmpeg, "probe_chapters_json", lambda path, *, ffprobe=ffmpeg.FFPROBE: rough
    )
    res_rough = audio_themes.probe_chapters(video, 1420.0)
    assert res_rough.op_range == (0.0, 90.0)
    assert res_rough.ed_range is None
    assert res_rough.catalog_complete is False


def test_probe_chapters_rejects_out_of_bounds_or_misplaced_chapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "bad.mkv"
    video.write_bytes(b"fake")
    bad = [
        # 太短（<30s）
        {"start_time": "0.0", "end_time": "15.0", "tags": {"title": "OP"}},
        # OP 出现在下半集（>600s）
        {"start_time": "800.0", "end_time": "890.0", "tags": {"title": "Opening"}},
        # ED 结束太早（<840s）
        {"start_time": "400.0", "end_time": "490.0", "tags": {"title": "ED"}},
    ]
    monkeypatch.setattr(
        ffmpeg, "probe_chapters_json", lambda path, *, ffprobe=ffmpeg.FFPROBE: bad
    )
    res = audio_themes.probe_chapters(video, 1440.0)
    assert res.op_range is None
    assert res.ed_range is None
    assert res.catalog_complete is False


def test_probe_chapters_json_uses_devnull_without_nostdin_and_propagates_binary_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"fake")
    seen_args: list[str] = []

    def fake_capture(args, **kwargs):
        seen_args.extend(args)
        assert "-nostdin" not in args
        assert kwargs.get("stdin") == subprocess.DEVNULL
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=json.dumps({"chapters": [{"start_time": "0", "end_time": "90"}]}),
            stderr="",
        )

    monkeypatch.setattr(ffmpeg, "_require_binary", lambda name: None)
    monkeypatch.setattr(ffmpeg, "capture_run", fake_capture)
    chapters = ffmpeg.probe_chapters_json(video, ffprobe="custom-ffprobe")
    assert len(chapters) == 1
    assert seen_args[0] == "custom-ffprobe"

    with pytest.raises(FFmpegBinaryError):
        ffmpeg.probe_chapters_json(video, ffprobe="/nonexistent/ffprobe-binary-xyz")
```

- [ ] **Step 2: 运行测试验证失败**

Run: `uv run pytest tests/test_config.py -k auto_detect tests/test_config_slices.py -k auto_detect tests/test_audio_themes.py -v`
Expected: FAIL（`ImportError: cannot import name 'audio_themes'` / `AttributeError: 'CreditsConfig' object has no attribute 'auto_detect'`）

- [ ] **Step 3: 实现 `CreditsConfig.auto_detect`、`EXCLUDED`、`ffmpeg.probe_chapters_json` 与 `audio_themes` 章节/搜索窗层**

1. 在 `src/tenmin/config.py` 的 `CreditsConfig` 中（紧跟 `op_length: float = Field(default=90.0, gt=0)` 之后）添加：

```python
    # 免参考图智能 OP/ED 检测开关（容器章节直读 + 跨集音频自相似对齐）。
    # 优先级低于逐集手填、default_*_range 与手工参考截图，高于纯字幕推断。
    auto_detect: bool = True
```

2. 在 `src/tenmin/config_slices.py` 的 `EXCLUDED` 集合中（紧跟 `"credits.op_length",` 之后）添加：

```python
        "credits.auto_detect",
```

3. 在 `src/tenmin/render/ffmpeg.py` 中（紧跟 `_probe_field` 之后）添加 `probe_chapters_json`：

```python
def probe_chapters_json(
    path: Path,
    *,
    ffprobe: str = FFPROBE,
) -> list[dict[str, object]]:
    """用 ffprobe 读取容器内嵌章节列表（JSON），失败抛 FFmpegError。"""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"找不到媒体文件 {path}（读不了章节信息）")
    _require_binary(ffprobe)
    args = [ffprobe, "-v", "error", "-print_format", "json", "-show_chapters", str(path)]
    try:
        completed = capture_run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise FFmpegError(
            f"ffprobe 读 {path} 的章节信息超时（超过 {PROBE_TIMEOUT_SECONDS} 秒）：\n"
            f"{shlex.join(args)}\n\n"
            f"{tail(_decode(error.stderr))}"
        ) from error
    if completed.returncode != 0:
        raise FFmpegError(
            f"ffprobe 读不出 {path} 的章节信息，退出码 {completed.returncode}：\n"
            f"{tail(completed.stderr)}"
        )
    try:
        parsed = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as error:
        raise FFmpegError(f"ffprobe 章节 JSON 解析失败：{error}") from error
    if not isinstance(parsed, dict):
        return []
    raw_chapters = parsed.get("chapters")
    if not isinstance(raw_chapters, list):
        return []
    return [item for item in raw_chapters if isinstance(item, dict)]
```

（确认 `src/tenmin/render/ffmpeg.py` 顶部导入了 `json`；若未导入，在标准库导入区加上 `import json`。）

4. 新建 `src/tenmin/ingest/audio_themes.py`（先放入常量、搜索窗与容器章节解析）：

```python
"""免参考图智能 OP/ED 自动检测：容器章节直读 + 跨集音频自相似对齐 + 增量特征缓存。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import unicodedata

from tenmin.render import ffmpeg

MIN_EPISODE_SECONDS = 180.0
FULL_WINDOW_EPISODE_SECONDS = 840.0
SEARCH_WINDOW_SECONDS = 420.0
SHORT_HEAD_RATIO = 0.45
SHORT_TAIL_START_RATIO = 0.55

CHAPTER_MIN_SECONDS = 30.0
CHAPTER_MAX_SECONDS = 150.0
CHAPTER_BOUNDARY_CAP_SECONDS = 600.0

_OP_TITLE_RE = re.compile(
    r"(?:^|[\s\[\(\-_/:：])(?:op|opening|オープニング|片头|片頭)(?:$|[\s\]\)\-_/:：0-9])",
    re.IGNORECASE,
)
_ED_TITLE_RE = re.compile(
    r"(?:^|[\s\[\(\-_/:：])(?:ed|ending|エンディング|片尾)(?:$|[\s\]\)\-_/:：0-9])",
    re.IGNORECASE,
)
_BODY_TITLE_RE = re.compile(
    r"(?:part\s*[abc]|aパート|bパート|cパート|アバン|avant|prologue|epilogue|"
    r"本編|本篇|正片|preview|次回予告|予告|预告)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ChapterResult:
    """单集容器章节解析结果。"""

    op_range: tuple[float, float] | None
    ed_range: tuple[float, float] | None
    catalog_complete: bool


def search_windows(duration: float) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """按单集时长返回互不重叠的 (头部搜索窗, 尾部搜索窗)；过短片源返回 None。"""
    if duration < MIN_EPISODE_SECONDS:
        return None
    if duration >= FULL_WINDOW_EPISODE_SECONDS:
        head = (0.0, min(SEARCH_WINDOW_SECONDS, duration))
        tail = (max(0.0, duration - SEARCH_WINDOW_SECONDS), duration)
        return head, tail
    return (0.0, duration * SHORT_HEAD_RATIO), (duration * SHORT_TAIL_START_RATIO, duration)


def _normalize_chapter_title(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    return unicodedata.normalize("NFKC", raw).casefold().strip()


def probe_chapters(
    video: Path,
    duration: float,
    *,
    ffprobe_path: str = ffmpeg.FFPROBE,
) -> ChapterResult:
    """读取并校验容器内嵌 OP/ED 章节。FFmpegBinaryError 原样外抛。"""
    if duration <= 0:
        return ChapterResult(None, None, False)
    raw_chapters = ffmpeg.probe_chapters_json(video, ffprobe=ffprobe_path)
    if not raw_chapters:
        return ChapterResult(None, None, False)

    op_range: tuple[float, float] | None = None
    ed_range: tuple[float, float] | None = None
    has_body_title = False
    valid_chapter_count = 0

    op_start_limit = min(duration * 0.5, CHAPTER_BOUNDARY_CAP_SECONDS)
    ed_end_floor = max(duration * 0.5, duration - CHAPTER_BOUNDARY_CAP_SECONDS)

    for entry in raw_chapters:
        try:
            raw_start = float(entry.get("start_time", -1.0))
            raw_end = float(entry.get("end_time", -1.0))
        except (TypeError, ValueError):
            continue
        start = max(0.0, min(duration, raw_start))
        end = max(0.0, min(duration, raw_end))
        if end <= start:
            continue
        valid_chapter_count += 1
        tags = entry.get("tags")
        title_obj = tags.get("title") if isinstance(tags, dict) else None
        title = _normalize_chapter_title(title_obj)
        if not title:
            continue
        if _BODY_TITLE_RE.search(title):
            has_body_title = True
        span = end - start
        if not (CHAPTER_MIN_SECONDS <= span <= CHAPTER_MAX_SECONDS):
            continue
        if op_range is None and _OP_TITLE_RE.search(title) and start < op_start_limit:
            op_range = (start, end)
        elif ed_range is None and _ED_TITLE_RE.search(title) and end > ed_end_floor:
            ed_range = (start, end)

    if op_range is not None and ed_range is not None and op_range[1] > ed_range[0]:
        op_range = None
        ed_range = None

    both_found = op_range is not None and ed_range is not None
    single_structured = (
        (op_range is not None or ed_range is not None)
        and valid_chapter_count >= 3
        and has_body_title
    )
    return ChapterResult(
        op_range=op_range,
        ed_range=ed_range,
        catalog_complete=both_found or single_structured,
    )
```

- [ ] **Step 4: 运行测试验证通过（含配置切片完整性与源码卫生）**

Run: `uv run pytest tests/test_config.py tests/test_config_slices.py tests/test_audio_themes.py tests/test_source_hygiene.py -q`
Expected: PASS

- [ ] **Step 5: 提交本阶段改动**

```bash
rtk git add src/tenmin/config.py src/tenmin/config_slices.py src/tenmin/render/ffmpeg.py src/tenmin/ingest/audio_themes.py tests/test_config.py tests/test_config_slices.py tests/test_audio_themes.py && rtk git commit -m "feat(credits): add auto_detect config and container chapter probe"
```

---

### Task 2: 音频特征增量缓存与跨集自相似对角线对齐核心算法

**Files:**
- Modify: `src/tenmin/ingest/audio_themes.py`
- Modify: `tests/test_audio_themes.py`

**Interfaces:**
- Consumes:
  - `tenmin.atomic.write_text`
  - `tenmin.ingest.av_match`: `BANDS` (16), `ENVELOPE_RATE` (10), `read_pcm`, `audio_envelope`
  - `tenmin.ingest.credits.round_range`
  - `tenmin.render.ffmpeg`: `FFMPEG`, `FFmpegBinaryError`, `FFmpegError`
- Produces (in `src/tenmin/ingest/audio_themes.py`):
  - `EpisodeFingerprint`（frozen dataclass：`episode: int`, `video_size: int`, `video_mtime_ns: int`, `duration: float`, `head_start: float`, `head_env: np.ndarray`, `tail_start: float`, `tail_env: np.ndarray`）
  - `fingerprint_cache_path(root: Path, episode: int) -> Path`（`root / "meta" / "audio-themes" / f"E{episode:02d}.json"`）
  - `save_fingerprint(root: Path, fp: EpisodeFingerprint) -> Path`
  - `load_cached_fingerprint(path: Path, *, expected_episode: int | None = None, video: Path | None = None) -> EpisodeFingerprint | None`
  - `extract_fingerprint(episode: int, video: Path, duration: float, *, ffmpeg_path: str = ffmpeg.FFMPEG) -> EpisodeFingerprint | None`
  - `collect_fingerprints(root: Path, sources: Sequence[tuple[int, Path | None, float | None]], *, ffmpeg_path: str = ffmpeg.FFMPEG, persist: bool = True, warnings: list[str] | None = None) -> tuple[dict[int, EpisodeFingerprint], list[EpisodeFingerprint]]`
  - `ThemeSolution`（frozen dataclass：`op_locked: bool`, `ed_locked: bool`, `ranges: dict[int, tuple[tuple[float, float] | None, tuple[float, float] | None]]`）
  - `solve_episode_themes(fingerprints: Mapping[int, EpisodeFingerprint]) -> ThemeSolution`
  - `decide_auto_write(*, duration: float | None, op_range: tuple[float, float] | None, ed_range: tuple[float, float] | None, op_confirmed_single: bool, ed_confirmed_single: bool) -> tuple[tuple[float, float] | None, tuple[float, float] | None] | None`

- [ ] **Step 1: 编写缓存序列化/只读历史复用与跨集对齐聚类的失败测试**

在 `tests/test_audio_themes.py` 追加以下测试：

```python
import numpy as np


def _synthetic_theme_envelope(
    total_seconds: float,
    theme_start: float,
    theme_len: float,
    *,
    seed: int,
    theme_seed: int,
) -> np.ndarray:
    """构造 10fps × 16 频带的合成对数能量包络：背景为集属随机起伏，主题曲段共享固定旋律包络。"""
    frames = int(round(total_seconds * 10))
    rng_bg = np.random.default_rng(seed)
    env = rng_bg.uniform(0.3, 1.2, size=(frames, 16))

    t_frames = int(round(theme_len * 10))
    rng_theme = np.random.default_rng(theme_seed)
    t_idx = np.arange(t_frames)[:, None] / 10.0
    bands = np.arange(16)[None, :]
    melody = (
        2.0
        + 1.1 * np.sin(2.0 * np.pi * 0.37 * t_idx + bands * 0.45)
        + 0.7 * np.cos(2.0 * np.pi * 0.83 * t_idx - bands * 0.31)
        + rng_theme.normal(0.0, 0.08, size=(t_frames, 16))
    )
    s_idx = int(round(theme_start * 10))
    e_idx = min(frames, s_idx + t_frames)
    env[s_idx:e_idx] = np.clip(melody[: e_idx - s_idx], 0.05, None)
    return env


def _make_fp(
    episode: int,
    duration: float,
    *,
    op: tuple[float, float] | None,
    ed: tuple[float, float] | None,
    bg_seed: int,
    op_seed: int = 1001,
    ed_seed: int = 2002,
) -> audio_themes.EpisodeFingerprint:
    windows = audio_themes.search_windows(duration)
    assert windows is not None
    (h_start, h_end), (t_start, t_end) = windows
    head_env = _synthetic_theme_envelope(
        h_end - h_start,
        op[0] - h_start if op is not None else 0.0,
        (op[1] - op[0]) if op is not None else 0.0,
        seed=bg_seed * 10 + 1,
        theme_seed=op_seed,
    )
    tail_env = _synthetic_theme_envelope(
        t_end - t_start,
        ed[0] - t_start if ed is not None else 0.0,
        (ed[1] - ed[0]) if ed is not None else 0.0,
        seed=bg_seed * 10 + 2,
        theme_seed=ed_seed,
    )
    return audio_themes.EpisodeFingerprint(
        episode=episode,
        video_size=12345,
        video_mtime_ns=67890,
        duration=duration,
        head_start=h_start,
        head_env=head_env,
        tail_start=t_start,
        tail_env=tail_env,
    )


def test_fingerprint_cache_roundtrip_and_readonly_reuse_when_video_deleted(tmp_path: Path):
    video = tmp_path / "E01.mp4"
    video.write_bytes(b"video-bytes-01")
    stat = video.stat()
    fp = audio_themes.EpisodeFingerprint(
        episode=1,
        video_size=stat.st_size,
        video_mtime_ns=stat.st_mtime_ns,
        duration=1420.0,
        head_start=0.0,
        head_env=np.full((4200, 16), 1.25, dtype=np.float64),
        tail_start=1000.0,
        tail_env=np.full((4200, 16), 2.5, dtype=np.float64),
    )
    cache_path = audio_themes.save_fingerprint(tmp_path, fp)
    assert cache_path == tmp_path / "meta" / "audio-themes" / "E01.json"

    # 视频在盘且 size/mtime 一致 → 命中
    loaded = audio_themes.load_cached_fingerprint(cache_path, expected_episode=1, video=video)
    assert loaded is not None
    assert loaded.episode == 1
    assert np.allclose(loaded.head_env, fp.head_env, atol=1e-2)

    # 视频被修改（size 变化）→ 失效返回 None
    video.write_bytes(b"video-bytes-01-modified")
    assert audio_themes.load_cached_fingerprint(cache_path, expected_episode=1, video=video) is None

    # 源视频已从磁盘删除（video=None 或文件不存在）→ 作为只读历史指纹复用
    video.unlink()
    reused = audio_themes.load_cached_fingerprint(cache_path, expected_episode=1, video=video)
    assert reused is not None
    assert reused.duration == 1420.0

    # 缓存 JSON 损坏 → 静默返回 None，不炸异常
    cache_path.write_text("{corrupted-json", encoding="utf-8")
    assert audio_themes.load_cached_fingerprint(cache_path, expected_episode=1, video=None) is None


def test_collect_fingerprints_persist_false_writes_nothing_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "E02.mp4"
    video.write_bytes(b"fake")
    fake_fp = _make_fp(2, 1440.0, op=(10.0, 100.0), ed=(1320.0, 1410.0), bg_seed=2)
    monkeypatch.setattr(
        audio_themes,
        "extract_fingerprint",
        lambda ep, path, dur, *, ffmpeg_path=ffmpeg.FFMPEG: fake_fp,
    )
    fps, newly = audio_themes.collect_fingerprints(
        tmp_path, [(2, video, 1440.0)], persist=False
    )
    assert 2 in fps
    assert len(newly) == 1
    assert not (tmp_path / "meta").exists()


def test_solve_episode_themes_aligns_shifted_oped_and_rejects_unrelated_episode():
    # E01: OP [5, 95], ED [1320, 1410]（后接 30s 下集预告）
    # E02: OP [78, 168]（长冷开场平移 73s）, ED [1305, 1395]（平移 15s）
    # E03: 完全无关异片（种子完全不同）
    fp1 = _make_fp(1, 1440.0, op=(5.0, 95.0), ed=(1320.0, 1410.0), bg_seed=11)
    fp2 = _make_fp(2, 1440.0, op=(78.0, 168.0), ed=(1305.0, 1395.0), bg_seed=22)
    fp3 = _make_fp(
        3,
        1440.0,
        op=(40.0, 130.0),
        ed=(1310.0, 1400.0),
        bg_seed=33,
        op_seed=9991,
        ed_seed=9992,
    )
    sol = audio_themes.solve_episode_themes({1: fp1, 2: fp2, 3: fp3})
    assert sol.op_locked is True
    assert sol.ed_locked is True

    op1, ed1 = sol.ranges[1]
    op2, ed2 = sol.ranges[2]
    op3, ed3 = sol.ranges[3]
    assert op1 is not None and abs(op1[0] - 5.0) <= 1.5 and abs(op1[1] - 95.0) <= 1.5
    assert ed1 is not None and abs(ed1[0] - 1320.0) <= 1.5 and abs(ed1[1] - 1410.0) <= 1.5
    assert op2 is not None and abs(op2[0] - 78.0) <= 1.5 and abs(op2[1] - 168.0) <= 1.5
    assert ed2 is not None and abs(ed2[0] - 1305.0) <= 1.5 and abs(ed2[1] - 1395.0) <= 1.5
    assert op3 is None and ed3 is None


def test_solve_episode_themes_dominant_cluster_filters_shared_bgm_in_finale():
    # E01, E02, E03 共享 90s 真 ED [1310, 1400]；
    # E03 与季终集 E04 在尾部窗前段共享 60s 剧中插曲 BGM（E03 [1180, 1240], E04 [1060, 1120]），E04 无常规 ED。
    fp1 = _make_fp(1, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=1)
    fp2 = _make_fp(2, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=2)
    fp3 = _make_fp(3, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=3)
    fp4 = _make_fp(4, 1440.0, op=(10.0, 100.0), ed=None, bg_seed=4)

    ost = _synthetic_theme_envelope(60.0, 0.0, 60.0, seed=77, theme_seed=5555)
    fp3.tail_env[int((1180.0 - fp3.tail_start) * 10) : int((1240.0 - fp3.tail_start) * 10)] = ost
    fp4.tail_env[int((1060.0 - fp4.tail_start) * 10) : int((1120.0 - fp4.tail_start) * 10)] = ost

    sol = audio_themes.solve_episode_themes({1: fp1, 2: fp2, 3: fp3, 4: fp4})
    assert sol.op_locked is True
    assert sol.ed_locked is True
    assert sol.ranges[3][1] is not None and abs(sol.ranges[3][1][0] - 1310.0) <= 1.5
    assert sol.ranges[4][0] is not None
    assert sol.ranges[4][1] is None


def test_decide_auto_write_distinguishes_confirmed_single_side_from_unconfirmed():
    # 双侧均有效 → 成对取整返回
    assert audio_themes.decide_auto_write(
        duration=1440.0,
        op_range=(10.4, 100.8),
        ed_range=(1310.2, 1400.9),
        op_confirmed_single=False,
        ed_confirmed_single=False,
    ) == ((10.0, 100.0), (1310.0, 1400.0))

    # 仅 OP 有效，但已确认（如双侧主曲均锁定而季终集无常规 ED，或完整章节编目）→ 允许单写 OP
    assert audio_themes.decide_auto_write(
        duration=1440.0,
        op_range=(10.4, 100.8),
        ed_range=None,
        op_confirmed_single=True,
        ed_confirmed_single=False,
    ) == ((10.0, 100.0), None)

    # 仅 OP 有效，但未确认（全项目未锁定 ED 主曲）→ 两侧都不写
    assert (
        audio_themes.decide_auto_write(
            duration=1440.0,
            op_range=(10.4, 100.8),
            ed_range=None,
            op_confirmed_single=False,
            ed_confirmed_single=False,
        )
        is None
    )
```

- [ ] **Step 2: 运行测试验证失败**

Run: `uv run pytest tests/test_audio_themes.py -v`
Expected: FAIL（`AttributeError: module 'tenmin.ingest.audio_themes' has no attribute 'EpisodeFingerprint'`）

- [ ] **Step 3: 在 `src/tenmin/ingest/audio_themes.py` 实现指纹缓存编解码、采集与跨集自相似对齐聚类算法**

扩展 `src/tenmin/ingest/audio_themes.py`，加入完整实现：

```python
import base64
from collections.abc import Mapping, Sequence
import json
import zlib

import numpy as np

from tenmin import atomic
from tenmin.ingest import av_match
from tenmin.ingest.credits import round_range
from tenmin.render.ffmpeg import FFmpegBinaryError, FFmpegError

CACHE_SCHEMA_VERSION = 1
CACHE_SUBDIR = Path("meta") / "audio-themes"
_EPISODE_CACHE_RE = re.compile(r"^E(\d+)\.json$")

# 跨集音频对齐参数（与 10fps × 16 频带包络配套）
PATCH_FRAMES = 10          # 1.0s 粗滑窗
FINE_FRAMES = 3            # 0.3s 边界精修微窗
THEME_MIN_SECONDS = 55.0
THEME_MAX_SECONDS = 130.0
MIN_MEAN_SIM = 0.56
ACTIVE_FRAME_SIM = 0.42
MIN_ACTIVE_FRACTION = 0.75
FINE_EDGE_SIM = 0.65
TAIL_EOF_TOLERANCE = 1.0
TAIL_CARD_MIN_SIM = 0.75
CLUSTER_OVERLAP_RATIO = 0.50


@dataclass(frozen=True)
class EpisodeFingerprint:
    """单集首尾搜索窗的 10fps × 16 频带音频指纹。"""

    episode: int
    video_size: int
    video_mtime_ns: int
    duration: float
    head_start: float
    head_env: np.ndarray
    tail_start: float
    tail_env: np.ndarray


@dataclass(frozen=True)
class _PairMatch:
    ep_a: int
    ep_b: int
    start_a: float
    end_a: float
    start_b: float
    end_b: float
    score: float


@dataclass(frozen=True)
class ThemeSolution:
    """跨集主曲对齐结果。"""

    op_locked: bool
    ed_locked: bool
    ranges: dict[int, tuple[tuple[float, float] | None, tuple[float, float] | None]]


def fingerprint_cache_path(root: Path, episode: int) -> Path:
    return Path(root) / CACHE_SUBDIR / f"E{episode:02d}.json"


def _encode_envelope(env: np.ndarray) -> tuple[int, str]:
    arr = np.asarray(env, dtype="<f2")
    if arr.ndim != 2 or arr.shape[1] != av_match.BANDS:
        raise ValueError(f"包络矩阵形状非法：{arr.shape}")
    compressed = zlib.compress(arr.tobytes(), level=6)
    return int(arr.shape[0]), base64.b64encode(compressed).decode("ascii")


def _decode_envelope(frames: int, payload_b64: str) -> np.ndarray:
    if frames <= 0:
        raise ValueError("frames 必须为正整数")
    raw = zlib.decompress(base64.b64decode(payload_b64.encode("ascii"), validate=True))
    expected_bytes = frames * av_match.BANDS * 2
    if len(raw) != expected_bytes:
        raise ValueError(f"包络字节长度不匹配：{len(raw)} != {expected_bytes}")
    arr = np.frombuffer(raw, dtype="<f2").reshape((frames, av_match.BANDS))
    if not np.all(np.isfinite(arr)):
        raise ValueError("包络包含非有限数值")
    return arr.astype(np.float64)


def save_fingerprint(root: Path, fp: EpisodeFingerprint) -> Path:
    """将单集音频指纹原子写入 work/<slug>/meta/audio-themes/E{NN}.json。"""
    head_frames, head_b64 = _encode_envelope(fp.head_env)
    tail_frames, tail_b64 = _encode_envelope(fp.tail_env)
    payload = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "episode": fp.episode,
        "video_size": fp.video_size,
        "video_mtime_ns": fp.video_mtime_ns,
        "duration": fp.duration,
        "head_start": fp.head_start,
        "head_frames": head_frames,
        "head_b64": head_b64,
        "tail_start": fp.tail_start,
        "tail_frames": tail_frames,
        "tail_b64": tail_b64,
    }
    dest = fingerprint_cache_path(root, fp.episode)
    atomic.write_text(dest, json.dumps(payload, ensure_ascii=True, indent=2) + "\n")
    return dest


def load_cached_fingerprint(
    path: Path,
    *,
    expected_episode: int | None = None,
    video: Path | None = None,
) -> EpisodeFingerprint | None:
    """读取单集指纹缓存：源片存在时核对 size + mtime_ns；源片已删时只读复用；损坏返回 None。"""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema_version") != CACHE_SCHEMA_VERSION:
            return None
        episode = int(data["episode"])
        if expected_episode is not None and episode != expected_episode:
            return None
        video_size = int(data["video_size"])
        video_mtime_ns = int(data["video_mtime_ns"])
        duration = float(data["duration"])
        head_start = float(data["head_start"])
        tail_start = float(data["tail_start"])
        head_frames = int(data["head_frames"])
        tail_frames = int(data["tail_frames"])
        head_b64 = data["head_b64"]
        tail_b64 = data["tail_b64"]
        if not isinstance(head_b64, str) or not isinstance(tail_b64, str):
            return None
        if duration < MIN_EPISODE_SECONDS:
            return None
        if video is not None and Path(video).is_file():
            stat = Path(video).stat()
            if stat.st_size != video_size or stat.st_mtime_ns != video_mtime_ns:
                return None
        head_env = _decode_envelope(head_frames, head_b64)
        tail_env = _decode_envelope(tail_frames, tail_b64)
    except (OSError, ValueError, TypeError, KeyError, zlib.error):
        return None
    return EpisodeFingerprint(
        episode=episode,
        video_size=video_size,
        video_mtime_ns=video_mtime_ns,
        duration=duration,
        head_start=head_start,
        head_env=head_env,
        tail_start=tail_start,
        tail_env=tail_env,
    )


def extract_fingerprint(
    episode: int,
    video: Path,
    duration: float,
    *,
    ffmpeg_path: str = ffmpeg.FFMPEG,
) -> EpisodeFingerprint | None:
    """从源视频抽取首尾搜索窗音频包络。时长过短返回 None；FFmpegBinaryError 原样外抛。"""
    windows = search_windows(duration)
    if windows is None:
        return None
    video = Path(video)
    stat = video.stat()
    (head_start, head_end), (tail_start, tail_end) = windows
    head_pcm = av_match.read_pcm(video, head_start, head_end - head_start, ffmpeg_path=ffmpeg_path)
    tail_pcm = av_match.read_pcm(video, tail_start, tail_end - tail_start, ffmpeg_path=ffmpeg_path)
    head_env = av_match.audio_envelope(head_pcm)
    tail_env = av_match.audio_envelope(tail_pcm)
    min_frames = int(THEME_MIN_SECONDS * av_match.ENVELOPE_RATE)
    if head_env.shape[0] < min_frames or tail_env.shape[0] < min_frames:
        raise FFmpegError(f"E{episode:02d} 首尾音频包络不足最短主题曲长度")
    return EpisodeFingerprint(
        episode=episode,
        video_size=stat.st_size,
        video_mtime_ns=stat.st_mtime_ns,
        duration=duration,
        head_start=head_start,
        head_env=head_env,
        tail_start=tail_start,
        tail_env=tail_env,
    )


def collect_fingerprints(
    root: Path,
    sources: Sequence[tuple[int, Path | None, float | None]],
    *,
    ffmpeg_path: str = ffmpeg.FFMPEG,
    persist: bool = True,
    warnings: list[str] | None = None,
) -> tuple[dict[int, EpisodeFingerprint], list[EpisodeFingerprint]]:
    """汇总项目内可用指纹（含磁盘已删历史集的 meta/ 缓存）。

    persist=False 时不写任何磁盘文件（供 import 预览 / --dry-run 用），新提取的指纹放在第二返回值中。
    """
    root = Path(root)
    result: dict[int, EpisodeFingerprint] = {}
    newly_extracted: list[EpisodeFingerprint] = []
    seen_episodes: set[int] = set()

    for episode, video, duration in sources:
        seen_episodes.add(episode)
        cache_path = fingerprint_cache_path(root, episode)
        cached = load_cached_fingerprint(cache_path, expected_episode=episode, video=video)
        if cached is not None:
            result[episode] = cached
            continue
        if video is None or not Path(video).is_file() or duration is None:
            continue
        try:
            fp = extract_fingerprint(episode, video, duration, ffmpeg_path=ffmpeg_path)
        except FFmpegBinaryError:
            raise
        except (FFmpegError, OSError, ValueError) as error:
            if warnings is not None:
                first_line = (str(error) or type(error).__name__).splitlines()[0]
                warnings.append(f"E{episode:02d} 音频特征提取失败，跳过该集自动比对：{first_line}")
            continue
        if fp is None:
            continue
        result[episode] = fp
        newly_extracted.append(fp)
        if persist:
            save_fingerprint(root, fp)

    cache_dir = root / CACHE_SUBDIR
    if cache_dir.is_dir():
        for entry in sorted(cache_dir.iterdir()):
            match = _EPISODE_CACHE_RE.match(entry.name)
            if match is None:
                continue
            ep_num = int(match.group(1))
            if ep_num in seen_episodes:
                continue
            cached = load_cached_fingerprint(entry, expected_episode=ep_num, video=None)
            if cached is not None:
                result[ep_num] = cached

    return result, newly_extracted


def _window_features(env: np.ndarray, win: int) -> np.ndarray:
    """构造滑窗特征矩阵：拼接逐帧频谱形状（去频带均值）与时间调制（去窗内时间均值），L2 归一化。"""
    n_frames = env.shape[0]
    if n_frames < win:
        return np.zeros((0, win * av_match.BANDS * 2), dtype=np.float64)

    # 1. 逐帧频谱形状（消除整体响度偏移，但保留音色分布）
    spectral = env - env.mean(axis=1, keepdims=True)
    # 2. 逐频带时间起伏（消除静止背景底噪或静音固定偏移）
    n_out = n_frames - win + 1
    shape_patches = np.lib.stride_tricks.sliding_window_view(spectral, win, axis=0)
    raw_patches = np.lib.stride_tricks.sliding_window_view(env, win, axis=0)
    # sliding_window_view 输出形状为 (n_out, BANDS, win)
    temporal_patches = raw_patches - raw_patches.mean(axis=2, keepdims=True)

    combined = np.concatenate(
        [shape_patches.reshape(n_out, -1), temporal_patches.reshape(n_out, -1)],
        axis=1,
    )
    # 静音或近似恒定信号门控：时间起伏标准差过低则置零，防止静音段互相高相关
    temporal_std = np.sqrt(np.mean(temporal_patches * temporal_patches, axis=(1, 2)))
    norms = np.linalg.norm(combined, axis=1, keepdims=True)
    quiet = (temporal_std < 1e-2) | (norms[:, 0] < 1e-6)
    safe_norms = np.where(norms < 1e-6, 1.0, norms)
    normalized = combined / safe_norms
    normalized[quiet] = 0.0
    return normalized


def _refine_pair_edges(
    env_a: np.ndarray,
    env_b: np.ndarray,
    coarse_start_a: int,
    coarse_start_b: int,
    coarse_len: int,
) -> tuple[int, int, int]:
    """用 0.3s 微窗补偿 1.0s 粗滑窗的半窗外溢，精确收缩主题曲起止帧。"""
    fine_a = _window_features(env_a, FINE_FRAMES)
    fine_b = _window_features(env_b, FINE_FRAMES)
    half_pad = PATCH_FRAMES // 2
    inner_len = max(1, coarse_len - 2 * half_pad)
    sa = min(max(0, coarse_start_a + half_pad), max(0, fine_a.shape[0] - 1))
    sb = min(max(0, coarse_start_b + half_pad), max(0, fine_b.shape[0] - 1))
    max_avail = min(fine_a.shape[0] - sa, fine_b.shape[0] - sb)
    length = min(inner_len, max_avail)
    if length <= 2:
        return sa, sb, max(1, length)

    sims = np.sum(fine_a[sa : sa + length] * fine_b[sb : sb + length], axis=1)
    left = 0
    while left + 1 < length and not (
        sims[left] >= FINE_EDGE_SIM and sims[left + 1] >= FINE_EDGE_SIM
    ):
        left += 1
    right = length - 1
    while right - 1 > left and not (
        sims[right] >= FINE_EDGE_SIM and sims[right - 1] >= FINE_EDGE_SIM
    ):
        right -= 1
    if right <= left:
        return sa, sb, length
    span_frames = (right - left) + FINE_FRAMES
    return sa + left, sb + left, span_frames


def _best_diagonal_run(
    sim_matrix: np.ndarray,
    min_frames: int,
    max_frames: int,
) -> tuple[int, int, int, float] | None:
    """在粗窗余弦相似度矩阵的所有对角线上搜索得分最高的主题曲连续段。"""
    rows, cols = sim_matrix.shape
    if rows < min_frames or cols < min_frames:
        return None

    best: tuple[float, int, int, int, float] | None = None
    # lag = j - i
    for lag in range(-(rows - min_frames), cols - min_frames + 1):
        i0 = max(0, -lag)
        j0 = i0 + lag
        diag_len = min(rows - i0, cols - j0)
        if diag_len < min_frames:
            continue
        diag = sim_matrix[i0 + np.arange(diag_len), j0 + np.arange(diag_len)]

        # 双指针提取高于软门限的候选区段，再用前缀和找最优 [min_frames, max_frames] 子区间
        prefix = np.concatenate([[0.0], np.cumsum(diag)])
        active_prefix = np.concatenate([[0], np.cumsum((diag >= ACTIVE_FRAME_SIM).astype(int))])

        step = 2
        for start in range(0, diag_len - min_frames + 1, step):
            if diag[start] < ACTIVE_FRAME_SIM:
                continue
            upper = min(diag_len, start + max_frames)
            # 在 [start + min_frames, upper] 内评估以 5 帧为步长的终点及 upper
            for end in range(start + min_frames, upper + 1, 5):
                span = end - start
                mean_sim = float((prefix[end] - prefix[start]) / span)
                if mean_sim < MIN_MEAN_SIM:
                    continue
                active_frac = (active_prefix[end] - active_prefix[start]) / span
                if active_frac < MIN_ACTIVE_FRACTION:
                    continue
                # 奖励更高相关度并适度偏好完整曲长（平方根避免吞入首尾静音）
                quality = (mean_sim - 0.35) * (span ** 0.5)
                if best is None or quality > best[0]:
                    best = (quality, i0 + start, j0 + start, span, mean_sim)
    if best is None:
        return None
    _, sa, sb, span, mean_sim = best
    return sa, sb, span, mean_sim


def _match_pair_side(
    fp_a: EpisodeFingerprint,
    fp_b: EpisodeFingerprint,
    *,
    is_tail: bool,
) -> _PairMatch | None:
    env_a = fp_a.tail_env if is_tail else fp_a.head_env
    env_b = fp_b.tail_env if is_tail else fp_b.head_env
    offset_a = fp_a.tail_start if is_tail else fp_a.head_start
    offset_b = fp_b.tail_start if is_tail else fp_b.head_start

    feat_a = _window_features(env_a, PATCH_FRAMES)
    feat_b = _window_features(env_b, PATCH_FRAMES)
    min_patches = int(THEME_MIN_SECONDS * av_match.ENVELOPE_RATE) - PATCH_FRAMES + 1
    max_patches = int(THEME_MAX_SECONDS * av_match.ENVELOPE_RATE) - PATCH_FRAMES + 1
    if feat_a.shape[0] < min_patches or feat_b.shape[0] < min_patches:
        return None

    sim_matrix = feat_a @ feat_b.T
    found = _best_diagonal_run(sim_matrix, min_patches, max_patches)
    if found is None:
        return None
    sa, sb, coarse_patches, mean_sim = found
    coarse_frames = coarse_patches + PATCH_FRAMES - 1
    ra, rb, refined_frames = _refine_pair_edges(env_a, env_b, sa, sb, coarse_frames)
    refined_seconds = refined_frames / av_match.ENVELOPE_RATE
    if not (THEME_MIN_SECONDS - 3.0 <= refined_seconds <= THEME_MAX_SECONDS + 3.0):
        return None

    start_a = offset_a + ra / av_match.ENVELOPE_RATE
    end_a = min(fp_a.duration, start_a + refined_seconds)
    start_b = offset_b + rb / av_match.ENVELOPE_RATE
    end_b = min(fp_b.duration, start_b + refined_seconds)

    if is_tail:
        rem_a = fp_a.duration - end_a
        rem_b = fp_b.duration - end_b
        if abs(rem_a - rem_b) < TAIL_EOF_TOLERANCE and rem_a < 5.0 and mean_sim < TAIL_CARD_MIN_SIM:
            return None

    return _PairMatch(
        ep_a=fp_a.episode,
        ep_b=fp_b.episode,
        start_a=start_a,
        end_a=end_a,
        start_b=start_b,
        end_b=end_b,
        score=mean_sim,
    )


def _overlap_ratio(a: tuple[float, float], b: tuple[float, float]) -> float:
    inter = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    shortest = min(a[1] - a[0], b[1] - b[0])
    if shortest <= 0:
        return 0.0
    return inter / shortest


def _select_dominant_theme_pairs(pairs: Sequence[_PairMatch]) -> list[_PairMatch]:
    """按同集区间重叠度 >= 50% 做连通聚类，选总得分最高的主曲簇，滤除跨集共用剧中插曲。"""
    n = len(pairs)
    if n <= 1:
        return list(pairs)

    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    by_ep: dict[int, list[tuple[int, tuple[float, float]]]] = {}
    for idx, pm in enumerate(pairs):
        by_ep.setdefault(pm.ep_a, []).append((idx, (pm.start_a, pm.end_a)))
        by_ep.setdefault(pm.ep_b, []).append((idx, (pm.start_b, pm.end_b)))

    for occurrences in by_ep.values():
        for i in range(len(occurrences)):
            idx_i, seg_i = occurrences[i]
            for j in range(i + 1, len(occurrences)):
                idx_j, seg_j = occurrences[j]
                if _overlap_ratio(seg_i, seg_j) >= CLUSTER_OVERLAP_RATIO:
                    union(idx_i, idx_j)

    clusters: dict[int, list[_PairMatch]] = {}
    for idx, pm in enumerate(pairs):
        clusters.setdefault(find(idx), []).append(pm)

    best_cluster = max(
        clusters.values(),
        key=lambda items: (
            sum(item.score * ((item.end_a - item.start_a) ** 0.5) for item in items),
            len(items),
        ),
    )
    return best_cluster


def _aggregate_side(
    episodes: Sequence[int],
    dominant_pairs: Sequence[_PairMatch],
) -> dict[int, tuple[float, float] | None]:
    votes: dict[int, list[tuple[float, float, float]]] = {ep: [] for ep in episodes}
    for pm in dominant_pairs:
        votes[pm.ep_a].append((pm.start_a, pm.end_a, pm.score))
        votes[pm.ep_b].append((pm.start_b, pm.end_b, pm.score))

    resolved: dict[int, tuple[float, float] | None] = {}
    for ep in episodes:
        candidates = votes[ep]
        if not candidates:
            resolved[ep] = None
            continue
        # 只聚合与该集最高分候选重叠 >= 50% 的票，取起止时间中位数
        top = max(candidates, key=lambda item: item[2])
        consistent = [
            c for c in candidates if _overlap_ratio((c[0], c[1]), (top[0], top[1])) >= CLUSTER_OVERLAP_RATIO
        ]
        start = float(np.median([c[0] for c in consistent]))
        end = float(np.median([c[1] for c in consistent]))
        resolved[ep] = (start, end) if end > start else None
    return resolved


def solve_episode_themes(
    fingerprints: Mapping[int, EpisodeFingerprint],
) -> ThemeSolution:
    """在至少 2 集可用指纹上求解主 OP/ED 区间。"""
    episodes = sorted(fingerprints)
    if len(episodes) < 2:
        return ThemeSolution(
            op_locked=False,
            ed_locked=False,
            ranges={ep: (None, None) for ep in episodes},
        )

    op_pairs: list[_PairMatch] = []
    ed_pairs: list[_PairMatch] = []
    for i in range(len(episodes)):
        fp_a = fingerprints[episodes[i]]
        for j in range(i + 1, len(episodes)):
            fp_b = fingerprints[episodes[j]]
            op_match = _match_pair_side(fp_a, fp_b, is_tail=False)
            if op_match is not None:
                op_pairs.append(op_match)
            ed_match = _match_pair_side(fp_a, fp_b, is_tail=True)
            if ed_match is not None:
                ed_pairs.append(ed_match)

    dom_op = _select_dominant_theme_pairs(op_pairs)
    dom_ed = _select_dominant_theme_pairs(ed_pairs)
    op_by_ep = _aggregate_side(episodes, dom_op)
    ed_by_ep = _aggregate_side(episodes, dom_ed)

    ranges: dict[int, tuple[tuple[float, float] | None, tuple[float, float] | None]] = {}
    for ep in episodes:
        op_r = op_by_ep[ep]
        ed_r = ed_by_ep[ep]
        if op_r is not None and ed_r is not None and op_r[1] > ed_r[0]:
            op_r = None
            ed_r = None
        ranges[ep] = (op_r, ed_r)

    return ThemeSolution(
        op_locked=bool(dom_op),
        ed_locked=bool(dom_ed),
        ranges=ranges,
    )


def decide_auto_write(
    *,
    duration: float | None,
    op_range: tuple[float, float] | None,
    ed_range: tuple[float, float] | None,
    op_confirmed_single: bool,
    ed_confirmed_single: bool,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None] | None:
    """判定自动检出的区间能否写入配置（成对写入，或经确认的特殊集单侧写入）。"""
    if duration is None or duration <= 0:
        return None
    op = round_range(op_range) if op_range is not None else None
    ed = round_range(ed_range) if ed_range is not None else None
    if op is not None and op[1] > duration:
        op = round_range((op[0], duration))
    if ed is not None and ed[1] > duration:
        ed = round_range((ed[0], duration))

    if op_range is not None and op is None:
        return None
    if ed_range is not None and ed is None:
        return None

    if op is not None and ed is not None:
        if op[1] > ed[0]:
            return None
        return op, ed
    if op is not None and ed is None:
        return (op, None) if op_confirmed_single else None
    if ed is not None and op is None:
        return (None, ed) if ed_confirmed_single else None
    return None
```

- [ ] **Step 4: 运行全量相关测试（含源码卫生）**

Run: `uv run pytest tests/test_audio_themes.py tests/test_source_hygiene.py -v`
Expected: PASS

- [ ] **Step 5: 提交本阶段改动**

```bash
rtk git add src/tenmin/ingest/audio_themes.py tests/test_audio_themes.py && rtk git commit -m "feat(credits): implement audio theme fingerprint cache and diagonal solver"
```

---

### Task 3: `pipeline.py` 受控单侧写回支持与 `tenmin run` 自动检测接入

**Files:**
- Modify: `src/tenmin/pipeline.py:961-1035`
- Modify: `src/tenmin/pipeline.py:1055-1120`
- Modify: `src/tenmin/pipeline.py:1154-1249`
- Modify: `tests/test_pipeline.py`

**Interfaces:**
- Consumes:
  - `tenmin.ingest.audio_themes`: `ChapterResult`, `EpisodeFingerprint`, `ThemeSolution`, `probe_chapters`, `collect_fingerprints`, `solve_episode_themes`, `decide_auto_write`
  - `tenmin.importer`: `AvSide`, `match_credits`, `reference_hashes`（函数体内延迟导入）
- Produces:
  - `pipeline._write_credit_ranges(yaml_path: Path, number: int, op_range: tuple[float, float] | None, ed_range: tuple[float, float] | None) -> bool`（支持单侧非 `None` 写回，保留 ruamel 格式与注释）
  - `pipeline.register_episode(..., allow_single_range: bool = False) -> ProjectConfig`（默认 `False` 严格保持成对要求，传 `True` 时允许单侧写入）
  - `pipeline.auto_match_credits(cfg: ProjectConfig, numbers: Sequence[int]) -> tuple[ProjectConfig, list[str]]`（支持手工参考截图优先 + `credits.auto_detect` 容器章节与跨集音频自动补全，只写回 `numbers` 中未手填的目标集）

- [ ] **Step 1: 在 `tests/test_pipeline.py` 编写单侧写回、冷启动缓存、追更单写目标集与截图失败不回落的失败测试**

在 `tests/test_pipeline.py` 末尾追加以下测试：

```python
def test_register_episode_allows_single_range_only_when_explicitly_enabled(tmp_path: Path):
    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text("show: 测试番\nepisodes: []\n", encoding="utf-8")
    video = tmp_path / "E01.mp4"
    video.write_bytes(b"fake-video")
    cfg = load_project(yaml_path)

    # 默认 allow_single_range=False 仍拒绝半边区间
    with pytest.raises(ValueError, match="成对"):
        register_episode(cfg, episode=1, srt=None, video=video, op_range=(0.0, 90.0))

    # 显式开启 allow_single_range=True 允许单侧写入（OP 单侧与 ED 单侧均覆盖）
    updated = register_episode(
        cfg,
        episode=1,
        srt=None,
        video=video,
        op_range=(0.0, 90.0),
        ed_range=None,
        allow_single_range=True,
    )
    ep1 = updated.episode_by_number(1)
    assert ep1.op_range == (0.0, 90.0)
    assert ep1.ed_range is None

    updated2 = register_episode(
        updated,
        episode=2,
        srt=None,
        video=video,
        op_range=None,
        ed_range=(1310.0, 1400.0),
        allow_single_range=True,
    )
    ep2 = updated2.episode_by_number(2)
    assert ep2.op_range is None
    assert ep2.ed_range == (1310.0, 1400.0)


def test_auto_match_credits_cold_start_then_incremental_run_only_writes_target_episode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tenmin.ingest import audio_themes
    from tenmin.pipeline import auto_match_credits

    v1 = tmp_path / "E01.mp4"
    v2 = tmp_path / "E02.mp4"
    v1.write_bytes(b"video-1")
    v2.write_bytes(b"video-2")

    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text(
        f"show: 测试番\nepisodes:\n  - number: 1\n    video: {v1}\n",
        encoding="utf-8",
    )

    from tests.test_audio_themes import _make_fp

    fp_map = {
        1: _make_fp(1, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=1),
        2: _make_fp(2, 1440.0, op=(25.0, 115.0), ed=(1300.0, 1390.0), bg_seed=2),
    }
    monkeypatch.setattr("tenmin.pipeline._source_duration", lambda cfg, ep: 1440.0)
    monkeypatch.setattr(
        audio_themes,
        "probe_chapters",
        lambda video, duration, *, ffprobe_path: audio_themes.ChapterResult(None, None, False),
    )
    monkeypatch.setattr(
        audio_themes,
        "extract_fingerprint",
        lambda ep, video, duration, *, ffmpeg_path: fp_map[ep],
    )

    # 第 1 集单集冷启动：提取并落盘 E01 指纹缓存，但不足 2 集不写区间、不报错
    cfg1 = load_project(yaml_path)
    cfg1_after, warns1 = auto_match_credits(cfg1, [1])
    assert warns1 == []
    assert cfg1_after.episode_by_number(1).op_range is None
    assert (tmp_path / "meta" / "audio-themes" / "E01.json").is_file()

    # 模拟 E01 源视频在追更前已从磁盘删掉，随后只跑第 2 集（numbers=[2]）
    v1.unlink()
    cfg2 = register_episode(cfg1_after, episode=2, srt=None, video=v2)
    cfg2_after, warns2 = auto_match_credits(cfg2, [2])
    assert warns2 == []

    # 只写本次运行的目标集 E02，绝不回头改写历史集 E01！
    assert cfg2_after.episode_by_number(1).op_range is None
    assert cfg2_after.episode_by_number(1).ed_range is None
    ep2 = cfg2_after.episode_by_number(2)
    assert ep2.op_range is not None and abs(ep2.op_range[0] - 25.0) <= 2.0
    assert ep2.ed_range is not None and abs(ep2.ed_range[0] - 1300.0) <= 2.0


def test_auto_match_credits_screenshot_failure_does_not_fallback_to_audio_themes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tenmin.ingest import audio_themes, av_match
    from tenmin.pipeline import auto_match_credits
    from tests.test_audio_themes import _make_fp

    op_img = tmp_path / "op.png"
    op_img.write_bytes(b"fake-png")
    v1 = tmp_path / "E01.mp4"
    v2 = tmp_path / "E02.mp4"
    v1.write_bytes(b"v1")
    v2.write_bytes(b"v2")

    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text(
        f"show: 测试番\ncredits:\n  op_reference: op.png\n"
        f"episodes:\n  - number: 1\n    video: {v1}\n  - number: 2\n    video: {v2}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tenmin.pipeline._source_duration", lambda cfg, ep: 1440.0)
    monkeypatch.setattr(av_match, "image_hash", lambda path, *, ffmpeg_path: 0)
    # 模拟 OP 手工截图距离 30/64 匹配失败
    monkeypatch.setattr(
        av_match,
        "locate",
        lambda video, ref, *, start, end, ffmpeg_path: av_match.Match(time=10.0, distance=30),
    )
    fp_map = {
        1: _make_fp(1, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=1),
        2: _make_fp(2, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=2),
    }
    monkeypatch.setattr(
        audio_themes,
        "probe_chapters",
        lambda video, duration, *, ffprobe_path: audio_themes.ChapterResult(None, None, False),
    )
    monkeypatch.setattr(
        audio_themes,
        "extract_fingerprint",
        lambda ep, video, duration, *, ffmpeg_path: fp_map[ep],
    )

    cfg = load_project(yaml_path)
    updated, warnings = auto_match_credits(cfg, [1, 2])
    # OP 配了手工截图但匹配失败 → 不得偷偷用 audio_themes 的 OP 覆盖，且产生警告
    assert updated.episode_by_number(1).op_range is None
    assert any("距离" in w for w in warnings)
```

- [ ] **Step 2: 运行新增测试确认失败**

Run: `uv run pytest tests/test_pipeline.py -k "allows_single_range or cold_start_then_incremental or screenshot_failure_does_not_fallback" -v`
Expected: FAIL

- [ ] **Step 3: 实现 `pipeline.py` 单侧写回支持与 `auto_match_credits` 统一调度**

1. 修改 `src/tenmin/pipeline.py` 中的 `_write_back_episode`（约第 997 行），只写非 `None` 的区间字段：

```python
    if write_ranges:
        for key in ("op_range", "ed_range"):
            raw_range = getattr(entry, key)
            if raw_range is None:
                continue
            value = CommentedSeq(list(raw_range))
            value.fa.set_flow_style()
            target[key] = value
```

2. 修改 `src/tenmin/pipeline.py` 中的 `_write_credit_ranges`（约第 1005 行），支持一侧或两侧非 `None`：

```python
def _write_credit_ranges(
    yaml_path: Path,
    number: int,
    op_range: tuple[float, float] | None,
    ed_range: tuple[float, float] | None,
) -> bool:
    """只把非空的 OP/ED 区间写进已有且两字段均空的集条目。"""
    if op_range is None and ed_range is None:
        return False
    doc = load_round_trip(yaml_path)
    episodes = doc.get("episodes") if isinstance(doc, Mapping) else None
    if not isinstance(episodes, list):
        return False
    target = next(
        (
            item
            for item in episodes
            if isinstance(item, MutableMapping) and item.get("number") == number
        ),
        None,
    )
    if target is None or target.get("op_range") is not None or target.get("ed_range") is not None:
        return False
    for key, pair in (("op_range", op_range), ("ed_range", ed_range)):
        if pair is None:
            continue
        value = CommentedSeq(list(pair))
        value.fa.set_flow_style()
        target[key] = value
    dump_round_trip(doc, yaml_path)
    return True
```

3. 修改 `src/tenmin/pipeline.py` 中的 `register_episode`（约第 1154 行），增加关键字参数 `allow_single_range: bool = False`：

```python
def register_episode(
    cfg: ProjectConfig,
    *,
    episode: int,
    srt: Path | None,
    video: Path,
    op_range: tuple[float, float] | None = None,
    ed_range: tuple[float, float] | None = None,
    allow_single_range: bool = False,
) -> ProjectConfig:
```

并在区间校验与写入标记处（原 `op_range is not None` 判据在仅 `ed_range` 非空时会漏写）统一改为 `has_ranges`：

```python
    if not allow_single_range and (op_range is None) != (ed_range is None):
        raise ValueError("op_range 与 ed_range 必须成对提供（只写一半会把另一半的识别窗关掉）")
    has_ranges = op_range is not None or ed_range is not None
    if has_ranges:
        EpisodeConfig(number=episode, op_range=op_range, ed_range=ed_range)
        cfg.episodes = [EpisodeConfig.model_validate(e) for e in current.get("episodes", [])]
```

以及下方 `existing` / 新建分支中：

```python
    if existing is not None:
        existing.srt = relative_srt
        existing.video = video_source
        if has_ranges and existing.op_range is None and existing.ed_range is None:
            existing.op_range = op_range
            existing.ed_range = ed_range
            write_ranges = True
        entry = existing
    else:
        entry = EpisodeConfig(
            number=episode,
            srt=relative_srt,
            video=video_source,
            op_range=op_range,
            ed_range=ed_range,
        )
        write_ranges = has_ranges
        cfg.episodes.append(entry)
```

4. 重写 `src/tenmin/pipeline.py` 中的 `auto_match_credits`（约第 1055 行），统一串联「手工参考截图 → 容器章节 → 跨集音频对齐」：

```python
def auto_match_credits(
    cfg: ProjectConfig, numbers: Sequence[int]
) -> tuple[ProjectConfig, list[str]]:
    """在写配置切片前为无手填区间的目标集自动定位并写回 OP/ED 区间。

    优先级：逐集手填 > 项目级 default_*_range > 手工参考截图 > 免截图自动检测（auto_detect）。
    配了手工截图的侧若匹配失败，保留失败警告，不回落到免截图检测。
    `meta/audio-themes/` 可跨全项目集读取指纹参与求解，但只写回本次运行的目标集 `numbers`。
    """
    from tenmin.importer import Pair, match_credits, reference_hashes
    from tenmin.ingest import audio_themes

    if cfg.credits.default_op_range is not None or cfg.credits.default_ed_range is not None:
        return cfg, []

    overrides = {
        side: cfg.root / path
        for side in ("op", "ed")
        if (path := getattr(cfg.credits, f"{side}_reference")) is not None
    }
    need_auto = cfg.credits.auto_detect and len(overrides) < 2
    if not overrides and not need_auto:
        return cfg, []

    targets = [
        ep
        for n in numbers
        if (ep := _find_episode(cfg, n)) is not None
        and ep.has_source
        and ep.op_range is None
        and ep.ed_range is None
    ]
    if not targets and not (need_auto and cfg.episodes):
        return cfg, []

    warnings: list[str] = []
    references: dict[str, int] = {}
    if overrides and targets:
        try:
            references = reference_hashes(cfg, overrides)
        except FFmpegBinaryError:
            raise
        except (FFmpegError, FileNotFoundError, OSError, ValueError) as error:
            warnings.append(f"OP/ED 参考截图读取失败，按未手填区间继续：{_short_error(error)}")
            if not need_auto:
                return cfg, warnings

    av_matched: dict[int, tuple[object, object]] = {}
    if references and targets:
        candidates = [
            (ep.number, Pair(video=ep.video, srt=Path()), ep)
            for ep in targets
            if ep.video is not None
        ]
        av_matched = match_credits(cfg, candidates, references)

    durations: dict[int, float | None] = {}
    for ep in cfg.episodes:
        if ep.video is not None and ep.video.is_file():
            durations[ep.number] = _source_duration(cfg, ep)
        else:
            durations[ep.number] = None

    chapters_by_ep: dict[int, audio_themes.ChapterResult] = {}
    theme_solution = audio_themes.ThemeSolution(op_locked=False, ed_locked=False, ranges={})
    if need_auto:
        for ep in targets:
            dur = durations.get(ep.number)
            if ep.video is None or not ep.video.is_file() or dur is None:
                continue
            try:
                chapters_by_ep[ep.number] = audio_themes.probe_chapters(
                    ep.video, dur, ffprobe_path=cfg.render.ffprobe_path
                )
            except FFmpegBinaryError:
                raise
            except (FFmpegError, OSError, ValueError):
                continue

        # 只要仍有目标集未能单靠章节搞定未配截图侧，就汇总全项目指纹并做跨集音频求解
        sources = [(ep.number, ep.video, durations.get(ep.number)) for ep in cfg.episodes]
        fingerprints, _ = audio_themes.collect_fingerprints(
            cfg.root,
            sources,
            ffmpeg_path=cfg.render.ffmpeg_path,
            persist=True,
            warnings=warnings,
        )
        if targets:
            theme_solution = audio_themes.solve_episode_themes(fingerprints)

    both_themes_locked = theme_solution.op_locked and theme_solution.ed_locked
    wrote = False
    for ep in targets:
        dur = durations.get(ep.number)
        if dur is None:
            if references:
                warnings.append(f"E{ep.number:02d} 片长未知，跳过 OP/ED 自动匹配")
            continue
        if {
            credit_range_source(None, cfg.credits.default_op_range, dur),
            credit_range_source(None, cfg.credits.default_ed_range, dur),
        } != {"inferred"}:
            continue

        op_av, ed_av = av_matched.get(ep.number, (None, None))
        chap = chapters_by_ep.get(
            ep.number, audio_themes.ChapterResult(None, None, False)
        )
        theme_op, theme_ed = theme_solution.ranges.get(ep.number, (None, None))

        # OP 侧按优先级选择：手工截图（含显式失败不回落） > 容器章节 > 跨集音频
        op_failed_reason: str | None = None
        if "op" in overrides:
            op_val = op_av.range if op_av is not None else None
            if op_val is None:
                op_failed_reason = op_av.reason if op_av is not None and op_av.reason else "OP 参考截图未命中"
            op_single_ok = False
        elif need_auto:
            if chap.op_range is not None:
                op_val = chap.op_range
                op_single_ok = chap.catalog_complete or both_themes_locked
            else:
                op_val = theme_op
                op_single_ok = both_themes_locked or chap.catalog_complete
        else:
            op_val = None
            op_single_ok = False

        # ED 侧按优先级选择：手工截图（含显式失败不回落） > 容器章节 > 跨集音频
        ed_failed_reason: str | None = None
        if "ed" in overrides:
            ed_val = ed_av.range if ed_av is not None else None
            if ed_val is None:
                ed_failed_reason = ed_av.reason if ed_av is not None and ed_av.reason else "ED 参考截图未命中"
            ed_single_ok = False
        elif need_auto:
            if chap.ed_range is not None:
                ed_val = chap.ed_range
                ed_single_ok = chap.catalog_complete or both_themes_locked
            else:
                ed_val = theme_ed
                ed_single_ok = both_themes_locked or chap.catalog_complete
        else:
            ed_val = None
            ed_single_ok = False

        if op_failed_reason or ed_failed_reason:
            reasons = [r for r in (op_failed_reason, ed_failed_reason) if r]
            warnings.append(
                f"E{ep.number:02d} OP/ED 未能都匹配（{'；'.join(reasons)}），保持未手填"
            )
            continue

        decision = audio_themes.decide_auto_write(
            duration=dur,
            op_range=op_val,
            ed_range=ed_val,
            op_confirmed_single=op_single_ok and "ed" not in overrides,
            ed_confirmed_single=ed_single_ok and "op" not in overrides,
        )
        if decision is None:
            if "op" in overrides or "ed" in overrides:
                warnings.append(f"E{ep.number:02d} OP/ED 未能配齐写入条件，保持未手填")
            continue
        op_write, ed_write = decision
        if _write_credit_ranges(cfg.config_path, ep.number, op_write, ed_write):
            wrote = True

    if wrote:
        cfg = load_project(cfg.config_path)
    return cfg, warnings
```

- [ ] **Step 4: 运行 `test_pipeline.py` 与现有 `test_av_match.py` / `test_source_hygiene.py`**

Run: `uv run pytest tests/test_pipeline.py tests/test_av_match.py tests/test_source_hygiene.py -q`
Expected: PASS

- [ ] **Step 5: 提交本阶段改动**

```bash
rtk git add src/tenmin/pipeline.py tests/test_pipeline.py && rtk git commit -m "feat(pipeline): wire auto OP/ED detection and confirmed single-side writeback"
```

---

### Task 4: `importer.py` 预览零写入接入、确认后指纹落盘与文档更新

**Files:**
- Modify: `src/tenmin/importer.py:36-40`
- Modify: `src/tenmin/importer.py:544-695`
- Modify: `src/tenmin/importer.py:756-931`
- Modify: `tests/test_importer.py`
- Modify: `AGENTS.md`

**Interfaces:**
- Consumes:
  - `tenmin.ingest.audio_themes`: `ChapterResult`, `EpisodeFingerprint`, `probe_chapters`, `collect_fingerprints`, `solve_episode_themes`, `save_fingerprint`, `decide_auto_write`
  - `tenmin.pipeline.register_episode(..., allow_single_range=...)`
- Produces:
  - `importer.AutoSide`（frozen dataclass：`range: tuple[float, float] | None`, `source: str` (`"chapter"` | `"audio"`), `confirmed_single: bool = False`）
  - `importer.RangePreview.write: tuple[tuple[float, float] | None, tuple[float, float] | None] | None`
  - `importer.ImportPlan.pending_fingerprints: list[EpisodeFingerprint]`（`build_import_plan` 全程只驻留内存零写入；`apply_import_plan` 确认后原子落盘至 `meta/audio-themes/E{NN}.json`）

- [ ] **Step 1: 在 `tests/test_importer.py` 编写 `--dry-run` 零写入、确认后指纹落盘、来源标签与特殊集单侧写入预览的失败测试**

在 `tests/test_importer.py` 末尾追加测试：

```python
@pytest.mark.asyncio
async def test_import_auto_detect_dry_run_writes_nothing_and_apply_saves_fingerprints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tenmin.ingest import audio_themes
    from tests.test_audio_themes import _make_fp

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    yaml_path = proj_dir / "project.yaml"
    yaml_path.write_text("show: 测试番\nepisodes: []\n", encoding="utf-8")

    in_dir = tmp_path / "incoming"
    in_dir.mkdir()
    for ep in (1, 2):
        (in_dir / f"Show - E{ep:02d}.mp4").write_bytes(f"v{ep}".encode())
        (in_dir / f"Show - E{ep:02d}.srt").write_text(
            "1\n00:03:00,000 --> 00:03:05,000\n普通台词\n", encoding="utf-8"
        )

    fp_map = {
        1: _make_fp(1, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=1),
        2: _make_fp(2, 1440.0, op=(25.0, 115.0), ed=(1300.0, 1390.0), bg_seed=2),
    }
    monkeypatch.setattr("tenmin.importer._source_duration", lambda cfg, ep: 1440.0)
    monkeypatch.setattr(
        audio_themes,
        "probe_chapters",
        lambda video, duration, *, ffprobe_path: audio_themes.ChapterResult(None, None, False),
    )
    monkeypatch.setattr(
        audio_themes,
        "extract_fingerprint",
        lambda ep, video, duration, *, ffmpeg_path: fp_map[ep],
    )

    cfg = load_project(yaml_path)
    plan = await build_import_plan(
        cfg, in_dir, provider_factory=lambda: pytest.fail("should not call LLM")
    )

    # 预览阶段（对应 --dry-run 或用户确认前）绝不在磁盘创建 meta/audio-themes
    assert not (proj_dir / "meta").exists()
    assert len(plan.pending_fingerprints) == 2
    assert len(plan.items) == 2
    assert plan.items[0].ranges.op_source == "audio"
    assert plan.items[0].ranges.ed_source == "audio"
    assert plan.items[0].ranges.write is not None

    preview_text = "\n".join(render_preview(plan))
    assert "跨集音频" in preview_text

    # 确认导入后：指纹写入 meta/audio-themes/，且区间写入 project.yaml
    updated = apply_import_plan(cfg, plan)
    assert (proj_dir / "meta" / "audio-themes" / "E01.json").is_file()
    assert (proj_dir / "meta" / "audio-themes" / "E02.json").is_file()
    assert updated.episode_by_number(1).op_range is not None
    assert updated.episode_by_number(2).ed_range is not None


@pytest.mark.asyncio
async def test_import_auto_detect_confirmed_single_side_preview_and_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tenmin.ingest import audio_themes
    from tests.test_audio_themes import _make_fp

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    yaml_path = proj_dir / "project.yaml"
    yaml_path.write_text("show: 测试番\nepisodes: []\n", encoding="utf-8")

    in_dir = tmp_path / "incoming"
    in_dir.mkdir()
    for ep in (1, 2, 3):
        (in_dir / f"Show - E{ep:02d}.mp4").write_bytes(f"v{ep}".encode())
        (in_dir / f"Show - E{ep:02d}.srt").write_text(
            "1\n00:03:00,000 --> 00:03:05,000\n普通台词\n", encoding="utf-8"
        )

    # E01/E02 同时锁定 OP 和 ED；E03 为季终集有常规 OP、无常规 ED
    fp_map = {
        1: _make_fp(1, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=1),
        2: _make_fp(2, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=2),
        3: _make_fp(3, 1440.0, op=(10.0, 100.0), ed=None, bg_seed=3),
    }
    monkeypatch.setattr("tenmin.importer._source_duration", lambda cfg, ep: 1440.0)
    monkeypatch.setattr(
        audio_themes,
        "probe_chapters",
        lambda video, duration, *, ffprobe_path: audio_themes.ChapterResult(None, None, False),
    )
    monkeypatch.setattr(
        audio_themes,
        "extract_fingerprint",
        lambda ep, video, duration, *, ffmpeg_path: fp_map[ep],
    )

    cfg = load_project(yaml_path)
    plan = await build_import_plan(
        cfg, in_dir, provider_factory=lambda: pytest.fail("should not call LLM")
    )
    item3 = next(item for item in plan.items if item.number == 3)
    assert item3.ranges.write is not None
    assert item3.ranges.write[0] is not None
    assert item3.ranges.write[1] is None

    preview_text = "\n".join(render_preview(plan))
    assert "op_range" in preview_text

    updated = apply_import_plan(cfg, plan)
    ep3 = updated.episode_by_number(3)
    assert ep3.op_range is not None
    assert ep3.ed_range is None
```

- [ ] **Step 2: 运行新增测试验证失败**

Run: `uv run pytest tests/test_importer.py -k "auto_detect" -v`
Expected: FAIL

- [ ] **Step 3: 修改 `src/tenmin/importer.py` 接入免截图检测，并更新 `AGENTS.md`**

1. 在 `src/tenmin/importer.py` 顶部导入 `from tenmin.ingest import audio_themes, av_match`，并扩展 `SOURCE_LABELS`：

```python
SOURCE_LABELS = {
    "av": "画面+音频",
    "chapter": "章节标记",
    "audio": "跨集音频",
    "subtitle": "字幕推断",
}
```

2. 在 `AvSide` 附近新增轻量数据类 `AutoSide` 并更新 `RangePreview.write` 类型注解：

```python
@dataclass(frozen=True)
class AutoSide:
    """免参考图自动检测（容器章节或跨集音频）的单侧结果。"""

    range: tuple[float, float] | None
    source: str
    confirmed_single: bool = False
```

在 `RangePreview` 中将 `write` 改为：

```python
    write: tuple[tuple[float, float] | None, tuple[float, float] | None] | None
```

3. 扩展 `infer_ranges` 接收可选参数 `op_auto: AutoSide | None = None, ed_auto: AutoSide | None = None`：
   - 对每一侧：若提供了 `op_av` / `ed_av`（手工截图路径），照旧走 `AvSide`（即使 `range is None` 也不回落到 `op_auto` 或字幕推断！）；
   - 否则若提供了 `op_auto` / `ed_auto` 且其 `range is not None`，采用 `auto.range` 与 `auto.source`（`"chapter"` 或 `"audio"`）；
   - 若 `op_auto` 的 `range is None` 但 `ed_auto` 已确认特殊集无 OP（`ed_auto is not None and ed_auto.confirmed_single and ed_auto.range is not None`），则 OP 保持 `None`（不误拿字幕静区兜底塞进特殊集！），反之对 ED 侧同理；
   - 其余未命中情况回退到 `track.op_range` / `track.ed_range`（`source = "subtitle"`）；
   - 写入判定：若存在 `AvSide` 失败（`op_av is not None and op_av.range is None` 或 `ed_av` 同理），保留原 `OP 与 ED 未能都识别，两个都不写（...）` 说明；否则当一侧为 `None` 时，仅在该侧未配手工截图且另一侧由 `AutoSide(confirmed_single=True)` 确认时，通过 `audio_themes.decide_auto_write(...)` 生成单侧 `write=(op, None)` 或 `(None, ed)`，否则仍按成对要求返回 `write=(op, ed)` 或不写。

参考 `infer_ranges` 核心衔接代码：

```python
    if op_av is not None:
        op_range = op_av.range
        op_source = "av"
        op_distance = op_av.distance
        op_length_estimated = op_av.estimated
        op_single_ok = False
    elif op_auto is not None and op_auto.range is not None:
        op_range = op_auto.range
        op_source = op_auto.source
        op_single_ok = op_auto.confirmed_single
    elif ed_auto is not None and ed_auto.range is not None and ed_auto.confirmed_single:
        op_range = None
        op_source = None
        op_single_ok = False
    else:
        op_range = track.op_range
        op_source = "subtitle"
        op_single_ok = False

    if ed_av is not None:
        ed_range = ed_av.range
        ed_source = "av"
        ed_distance = ed_av.distance
        ed_length_estimated = ed_av.estimated
        ed_single_ok = False
    elif ed_auto is not None and ed_auto.range is not None:
        ed_range = ed_auto.range
        ed_source = ed_auto.source
        ed_single_ok = ed_auto.confirmed_single
    elif op_auto is not None and op_auto.range is not None and op_auto.confirmed_single:
        ed_range = None
        ed_source = None
        ed_single_ok = False
    else:
        ed_range = track.ed_range
        ed_source = "subtitle"
        ed_single_ok = False

    if duration is None:
        return preview(note="片长未知，不写区间")

    av_failed = (op_av is not None and op_av.range is None) or (
        ed_av is not None and ed_av.range is None
    )
    if av_failed:
        note = "OP 与 ED 未能都识别，两个都不写"
        reasons = [
            side.reason
            for side in (op_av, ed_av)
            if side is not None and side.range is None and side.reason
        ]
        if reasons:
            note += "（" + "；".join(reasons) + "）"
        return preview(note=note)

    if op_range is not None and ed_range is not None:
        op = round_range(op_range)
        ed = round_range(ed_range)
        if op is None or ed is None or op[1] > ed[0]:
            return preview(note="取整到整秒后区间无效，两个都不写")
        return preview(write=(op, ed))

    decision = audio_themes.decide_auto_write(
        duration=duration,
        op_range=op_range,
        ed_range=ed_range,
        op_confirmed_single=op_single_ok and ed_av is None,
        ed_confirmed_single=ed_single_ok and op_av is None,
    )
    if decision is not None:
        return preview(write=decision)
    return preview(note="OP 与 ED 未能都识别，两个都不写")
```

4. 在 `ImportPlan` 中新增字段：

```python
    pending_fingerprints: list[audio_themes.EpisodeFingerprint] = field(default_factory=list)
```

5. 在 `build_import_plan` 中（`matched = match_credits(cfg, candidates, references)` 之后）：
   - 当 `cfg.credits.auto_detect` 为真、项目级 `default_op_range` 与 `default_ed_range` 均未设置且 `len(overrides) < 2` 时，对未手填候选集探测 `probe_chapters`，并汇总已登记 `cfg.episodes` + 候选集调用 `audio_themes.collect_fingerprints(..., persist=False, warnings=plan.warnings)`（零磁盘写入！把返回的 `newly_extracted` 存入 `plan.pending_fingerprints`），再调 `solve_episode_themes` 为每集构造 `(op_auto, ed_auto)` 传给 `infer_ranges`。

6. 在 `apply_import_plan` 中：
   - 在全部预检查通过后、`register_episode` 循环前，遍历 `plan.pending_fingerprints` 调用 `audio_themes.save_fingerprint(cfg.root, fp)` 落盘缓存；
   - 在调用 `register_episode` 时传入 `allow_single_range=item.ranges.write is not None`。

7. 在 `render_preview` 中支持单侧写入展示：

```python
        if ranges.write is not None:
            op, ed = ranges.write
            if op is not None and ed is not None:
                lines.append(f"       将写入区间：op_range {list(op)}，ed_range {list(ed)}")
            elif op is not None:
                lines.append(f"       将写入区间：op_range {list(op)}（ED 未检出常规片尾，不写 ed_range）")
            elif ed is not None:
                lines.append(f"       将写入区间：ed_range {list(ed)}（OP 未检出常规片头，不写 op_range）")
```

8. 更新 `AGENTS.md` 中关于 `importer.py` / `pipeline.py` / `audio_themes.py` 的说明段落，准确描述 `credits.auto_detect`（进 `EXCLUDED`）、`src/tenmin/ingest/audio_themes.py`（容器章节 + `meta/audio-themes/E{NN}.json` + 跨集音频对齐）以及确认后单侧写入规则。

- [ ] **Step 4: 运行全量测试套件验证零回归**

Run: `PYTHONDONTWRITEBYTECODE=1 uv run pytest tests/ -q`
Expected: 全量通过（含 `test_source_hygiene.py`、`test_config_slices.py`、`test_importer.py`、`test_pipeline.py`、`test_av_match.py`、`test_audio_themes.py`）。

- [ ] **Step 5: 提交本阶段改动**

```bash
rtk git add src/tenmin/importer.py tests/test_importer.py AGENTS.md && rtk git commit -m "feat(importer): integrate zero-write preview and auto OP/ED detection"
```
