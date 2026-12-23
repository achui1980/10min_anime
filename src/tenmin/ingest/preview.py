"""片尾下集预告区间检测（原始字幕双锚点法，保留前置正片 C 段）。"""

from __future__ import annotations

from collections.abc import Sequence
import math
import re
import unicodedata

from tenmin.ingest import clean, credits
from tenmin.ingest.srt_parser import RawCue

MIN_EPISODE_DURATION = 180.0
MIN_REGULAR_ED_SECONDS = 30.0
TAIL_PREVIEW_WINDOW_SECONDS = 60.0
TAIL_MIN_DURATION_RATIO = 0.75
SHORT_CUE_TAIL_WINDOW_SECONDS = 45.0
SHORT_CUE_MAX_CHARS = 28
ED_OVERLAP_TOLERANCE_SECONDS = 1.5
CLUSTER_MAX_GAP_SECONDS = 2.0
CLUSTER_MAX_LOOKBACK_SECONDS = 30.0

_EXPLICIT_HEADER_RE = re.compile(
    r"(?:下[一]?[集話话回]|次回)\s*(?:预告|預告|予告)",
    re.IGNORECASE,
)
_PREFIXED_EPISODE_NEXT_RE = re.compile(
    r"^[（(【\[「『\s]*第\s*[一二三四五六七八九十百零〇两兩\d]+\s*[集話话回]\s*"
    r"(?:下[一]?[集話话回]|次回)[^\s，,。！？!?]{0,16}$"
)
_LINE_INITIAL_NEXT_RE = re.compile(
    r"^[（(【\[「『\s]*"
    r"(?:第\s*[一二三四五六七八九十百零〇两兩\d]+\s*[集話话回]\s+)?"
    r"(?:"
    r"(?:下\s*(?:一\s*)?[集話话回]|次回)(?:\s*$|\s*[，,、：:「『【\[(（《])"
    r"|(?:下[一]?[集話话回]|次回)\s+[^\s，,。！？!?]{1,16}$"
    r")",
)
# 排除日常对话疑问或泛指词汇（如「下一集漫画什么时候出？」「下一集动画」「下一集，再说吧」）
_CONVERSATIONAL_FALSE_RE = re.compile(
    r"(?:[？?]|漫画|漫畫|动画|動畫|小说|小說|游戏|遊戲|单行本|單行本|发售|發售|更新|"
    r"杂志|雜誌|节目|節目|次回作|下回分解|下次再|下\s*(?:一\s*)?[集話话回][，,\s]*再)"
)
_STANDALONE_EPISODE_CARD_RE = re.compile(
    r"^[（(【\[「『\s]*第\s*(?P<num>[一二三四五六七八九十百零〇两兩\d]+)\s*[集話话回]"
    r"(?:[)）】\]」』》\s]*$"
    r"|(?=[)）】\]」』》\s:：,，、\-—~～「『【\[（(《])"
    r"[)）】\]」』》\s:：,，、.\-—~～…·「『【\[（(《》\u4e00-\u9fff\u3040-\u30ffA-Za-z0-9！？!?。]{0,24}[)）】\]」』》\s]*$)"
)

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "兩": 2,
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
    if s.isascii() and s.isdigit():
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
    if raw is None or not math.isfinite(duration) or duration <= 0.0:
        return None
    if not (math.isfinite(raw[0]) and math.isfinite(raw[1])):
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
    return bool(
        _LINE_INITIAL_NEXT_RE.match(norm) or _PREFIXED_EPISODE_NEXT_RE.match(norm)
    )


def _matches_next_episode_card(line: str, *, target_next_episode: int) -> bool:
    norm = unicodedata.normalize("NFKC", line).strip()
    if not norm:
        return False
    m = _STANDALONE_EPISODE_CARD_RE.match(norm)
    if m is None:
        return False
    # 拒绝无括号包裹的日常疑问对话句（如「第一话算什么吗？」）；括号包裹的标题卡如「(第三話 一定得停損嗎…？)」保留
    is_bracket_wrapped = norm[0] in "（(【[「『" and norm[-1] in "）)】]」』"
    if (
        not is_bracket_wrapped
        and ("吗" in norm or "嗎" in norm or "呢" in norm)
        and ("?" in norm or "？" in norm)
    ):
        return False
    parsed = parse_episode_numeral(m.group("num"))
    return parsed == target_next_episode


def _is_anchor_a_cue(cue: RawCue, *, duration: float) -> bool:
    stripped = clean.strip_markup(cue.text)
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    candidates = [*lines, " ".join(lines)] if len(lines) == 2 else lines
    return any(
        _is_explicit_preview_line(ln, cue_start=cue.start, duration=duration)
        for ln in candidates
    )


def _is_anchor_b_cue(cue: RawCue, *, target_next_episode: int) -> bool:
    stripped = clean.strip_markup(cue.text)
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    return any(
        _matches_next_episode_card(ln, target_next_episode=target_next_episode)
        for ln in lines
    )


def detect_preview_range(
    cues: Sequence[RawCue],
    *,
    duration: float | None,
    episode: int | None = None,
    ed_range: tuple[float, float] | None = None,
) -> tuple[float, float] | None:
    """在清洗剥离括号标题卡之前扫描片尾 RawCue，识别下集预告 [start, duration]。"""
    if (
        duration is None
        or not math.isfinite(duration)
        or duration < MIN_EPISODE_DURATION
        or not cues
    ):
        return None

    tail_floor = max(
        duration * TAIL_MIN_DURATION_RATIO,
        duration - TAIL_PREVIEW_WINDOW_SECONDS,
    )
    # 仅当 ed_range 位于后半段且未直抵片尾时，将其终点作为预告搜索下界；
    # 若 ed_range 提前在正片中段（如 17 分钟处后接 5 分钟 C 段），tail_floor 已自然排在更后。
    ed_span_valid = (
        ed_range is not None and (ed_range[1] - ed_range[0]) >= MIN_REGULAR_ED_SECONDS
    )
    has_regular_ed = (
        ed_range is not None
        and ed_span_valid
        and ed_range[0] >= duration * 0.5
        and ed_range[1] < duration - 2.0
    )
    ed_floor = (
        max(0.0, ed_range[1] - ED_OVERLAP_TOLERANCE_SECONDS)
        if has_regular_ed and ed_range is not None
        else 0.0
    )

    floor = max(tail_floor, ed_floor)
    tail_cues = sorted(
        (
            c
            for c in cues
            if c.start >= floor and c.start < duration and c.end > c.start
        ),
        key=lambda c: (c.start, c.end),
    )
    if not tail_cues:
        return None

    anchor_a_idx = next(
        (
            idx
            for idx, cue in enumerate(tail_cues)
            if _is_anchor_a_cue(cue, duration=duration)
        ),
        None,
    )
    target_next = episode + 1 if episode is not None else None
    anchor_b_idx = (
        next(
            (
                idx
                for idx, cue in enumerate(tail_cues)
                if _is_anchor_b_cue(cue, target_next_episode=target_next)
            ),
            None,
        )
        if target_next is not None
        else None
    )

    if anchor_a_idx is None and anchor_b_idx is None:
        return None

    # 锚点 A 在锚点 B 之前（或同时命中，或仅有锚点 A）：直接从锚点 A 起点切到片尾，绝不向前倒推吞并 C 段
    if anchor_a_idx is not None and (
        anchor_b_idx is None or anchor_a_idx <= anchor_b_idx
    ):
        return round_preview_range(
            (tail_cues[anchor_a_idx].start, duration), duration=duration
        )

    # 锚点 B 早于锚点 A（或仅有锚点 B）：仅在已知后半段常规 ED 护栏内沿紧凑连续台词簇回溯簇首
    if anchor_b_idx is None:
        return None
    anchor_cue = tail_cues[anchor_b_idx]
    cluster_start = anchor_cue.start
    if (
        has_regular_ed
        and ed_range is not None
        and ed_range[1] >= anchor_cue.start - CLUSTER_MAX_LOOKBACK_SECONDS
    ):
        hard_floor = max(
            floor,
            anchor_cue.start - CLUSTER_MAX_LOOKBACK_SECONDS,
            ed_range[1] - 1.0,
        )
        cur = anchor_b_idx
        while cur > 0:
            prev_cue = tail_cues[cur - 1]
            cur_cue = tail_cues[cur]
            gap = cur_cue.start - prev_cue.end
            if gap > CLUSTER_MAX_GAP_SECONDS or prev_cue.start < hard_floor:
                break
            prev_is_anchor = _is_anchor_a_cue(prev_cue, duration=duration) or (
                target_next is not None
                and _is_anchor_b_cue(prev_cue, target_next_episode=target_next)
            )
            if not prev_is_anchor and (
                credits.is_credits(prev_cue.text)
                or credits.is_credits(clean.strip_markup(prev_cue.text))
            ):
                break
            cluster_start = prev_cue.start
            cur -= 1

    return round_preview_range((cluster_start, duration), duration=duration)
