"""免参考图智能 OP/ED 自动检测：容器章节直读 + 跨集音频自相似对齐 + 增量特征缓存。"""

from __future__ import annotations

from dataclasses import dataclass
import math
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

_CHAPTER_PREFIX = (
    r"^[\s\[\(\{<【「『\-_/:：]*"
    r"(?:(?:chapter|ch\.?)\s*\d+\s*[\-_.:：/]+\s*|\d+\s*[\-_.:：/]+\s*)?"
)
_LATIN_THEME_SUFFIX = (
    r"(?:(?:[0-9]+[a-z0-9]*|v[0-9]+|[abc])|[\s\-_#.:：]+(?:v?[0-9]+[a-z0-9]*|[a-z]))?"
)
_CJK_THEME_SUFFIX = r"(?:[\s\-_#.:：]*[0-9a-z]*)?"
_CHAPTER_TRAIL = r"[\s\]\)\}>】」』\-_/:：]*$"

_OP_TITLE_RE = re.compile(
    _CHAPTER_PREFIX
    + r"(?:(?:op|opening(?:\s+credits)?)"
    + _LATIN_THEME_SUFFIX
    + r"|(?:オープニング|片[头頭](?:曲)?)"
    + _CJK_THEME_SUFFIX
    + r")"
    + _CHAPTER_TRAIL,
    re.IGNORECASE,
)
_ED_TITLE_RE = re.compile(
    _CHAPTER_PREFIX
    + r"(?:(?:ed|ending(?:\s+credits)?)"
    + _LATIN_THEME_SUFFIX
    + r"|(?:エンディング|片尾(?:曲)?)"
    + _CJK_THEME_SUFFIX
    + r")"
    + _CHAPTER_TRAIL,
    re.IGNORECASE,
)
_BODY_TITLE_RE = re.compile(
    r"(?:\b(?:part\s*[abc]|avant|prologue|epilogue|preview)\b|"
    r"aパート|bパート|cパート|アバン|本編|本篇|正片|次回予告|予告|预告)",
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
    if not math.isfinite(duration) or duration < MIN_EPISODE_SECONDS:
        return None
    if duration >= FULL_WINDOW_EPISODE_SECONDS:
        head = (0.0, min(SEARCH_WINDOW_SECONDS, duration))
        tail = (max(0.0, duration - SEARCH_WINDOW_SECONDS), duration)
        return head, tail
    return (0.0, duration * SHORT_HEAD_RATIO), (duration * SHORT_TAIL_START_RATIO, duration)


def _normalize_chapter_title(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", raw).casefold().split())


def probe_chapters(
    video: Path,
    duration: float,
    *,
    ffprobe_path: str = ffmpeg.FFPROBE,
) -> ChapterResult:
    """读取并校验容器内嵌 OP/ED 章节。FFmpegBinaryError 原样外抛。"""
    if not math.isfinite(duration) or duration <= 0:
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
        if not (math.isfinite(raw_start) and math.isfinite(raw_end)):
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
        is_op = bool(_OP_TITLE_RE.search(title))
        is_ed = bool(_ED_TITLE_RE.search(title))
        if is_op and not is_ed:
            if op_range is None and start < op_start_limit:
                op_range = (start, end)
        elif is_ed and not is_op:
            if end > ed_end_floor:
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
