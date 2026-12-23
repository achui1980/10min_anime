"""免参考图智能 OP/ED 自动检测：容器章节直读 + 跨集音频自相似对齐 + 增量特征缓存。"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import unicodedata
import zlib

import numpy as np

from tenmin import atomic
from tenmin.ingest import av_match
from tenmin.ingest.credits import round_range
from tenmin.render import ffmpeg
from tenmin.render.ffmpeg import FFmpegBinaryError, FFmpegError

MIN_EPISODE_SECONDS = 180.0
FULL_WINDOW_EPISODE_SECONDS = 840.0
SEARCH_WINDOW_SECONDS = 420.0
SHORT_HEAD_RATIO = 0.45
SHORT_TAIL_START_RATIO = 0.55

CHAPTER_MIN_SECONDS = 30.0
CHAPTER_MAX_SECONDS = 150.0
CHAPTER_BOUNDARY_CAP_SECONDS = 600.0
CHAPTER_PREVIEW_MIN_SECONDS = 3.0
CHAPTER_PREVIEW_MAX_SECONDS = 90.0
CHAPTER_PREVIEW_TAIL_WINDOW = 300.0
CHAPTER_POST_PREVIEW_STORY_MIN_SECONDS = 5.0

CACHE_SCHEMA_VERSION = 1
CACHE_SUBDIR = Path("meta") / "audio-themes"
_EPISODE_CACHE_RE = re.compile(r"^E(\d+)\.json$")
_MAX_CACHE_FRAMES = 100_000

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
_PREVIEW_TITLE_RE = re.compile(
    _CHAPTER_PREFIX
    + r"(?:"
    + r"\b(?:next\s+(?:episode|time)(?:\s+preview)?|preview|trailer)\b"
    + r"(?:[\s\-_#.:：]+[0-9a-z]+)?"
    + r"|(?:次回(?:予告|预告|預告)|下[一]?[集話话回]?(?:预告|預告|予告)|予告|预告|預告)"
    + r"(?:[\s\-_#.:：]*[0-9a-z]+)?"
    + r")"
    + _CHAPTER_TRAIL,
    re.IGNORECASE,
)
_STORY_CHAPTER_RE = re.compile(
    r"(?:\b(?:part\s*[abc]|[abc][\s\-]*part|epilogue)\b|[abc]\s*パート|本編|本篇|正片|エピローグ)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ChapterResult:
    """单集容器章节解析结果。"""

    op_range: tuple[float, float] | None
    ed_range: tuple[float, float] | None
    catalog_complete: bool
    preview_range: tuple[float, float] | None = None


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
    """读取并校验容器内嵌 OP/ED 章节。FFmpegBinaryError、FFmpegError 与 FileNotFoundError 原样外抛。"""
    if not math.isfinite(duration) or duration <= 0:
        return ChapterResult(None, None, False)
    raw_chapters = ffmpeg.probe_chapters_json(video, ffprobe=ffprobe_path)
    if not raw_chapters:
        return ChapterResult(None, None, False)

    op_range: tuple[float, float] | None = None
    ed_range: tuple[float, float] | None = None
    preview_candidate: tuple[int, float, float] | None = None
    titled_chapters: list[tuple[float, float, str]] = []
    has_body_title = False
    valid_chapter_count = 0

    op_start_limit = min(duration * 0.5, CHAPTER_BOUNDARY_CAP_SECONDS)
    ed_end_floor = max(duration * 0.5, duration - CHAPTER_BOUNDARY_CAP_SECONDS)
    preview_start_floor = max(duration * 0.5, duration - CHAPTER_PREVIEW_TAIL_WINDOW)

    for entry in raw_chapters:
        start_val = entry.get("start_time")
        end_val = entry.get("end_time")
        if (
            start_val is None
            or end_val is None
            or isinstance(start_val, bool)
            or isinstance(end_val, bool)
        ):
            continue
        try:
            raw_start = float(start_val)  # type: ignore[arg-type]
            raw_end = float(end_val)  # type: ignore[arg-type]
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
        titled_chapters.append((start, end, title))
        if _BODY_TITLE_RE.search(title):
            has_body_title = True
        span = end - start
        if (
            CHAPTER_PREVIEW_MIN_SECONDS <= span <= CHAPTER_PREVIEW_MAX_SECONDS
            and start >= preview_start_floor
            and _PREVIEW_TITLE_RE.search(title)
        ):
            preview_candidate = (len(titled_chapters) - 1, start, end)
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

    preview_range: tuple[float, float] | None = None
    if preview_candidate is not None:
        preview_idx, pv_start, pv_end = preview_candidate
        has_post_preview_story = any(
            ch_start >= pv_end - 0.5
            and (ch_end - ch_start) >= CHAPTER_POST_PREVIEW_STORY_MIN_SECONDS
            and bool(_STORY_CHAPTER_RE.search(ch_title))
            for ch_start, ch_end, ch_title in titled_chapters[preview_idx + 1 :]
        )
        if not has_post_preview_story:
            pv_end = duration
        s_round = round(max(0.0, pv_start), 1)
        e_round = round(min(duration, pv_end), 1)
        if 0.0 <= s_round < e_round <= round(duration, 1):
            preview_range = (s_round, e_round)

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
        preview_range=preview_range,
    )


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
    weak_same_eof: bool = False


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
    if arr.ndim != 2 or arr.shape[0] <= 0 or arr.shape[1] != av_match.BANDS:
        raise ValueError(f"包络矩阵形状非法：{arr.shape}")
    if not np.all(np.isfinite(arr)):
        raise ValueError("包络包含非有限数值")
    compressed = zlib.compress(arr.tobytes(), level=6)
    return int(arr.shape[0]), base64.b64encode(compressed).decode("ascii")


def _decode_envelope(frames: int, payload_b64: str) -> np.ndarray:
    if frames <= 0 or frames > _MAX_CACHE_FRAMES:
        raise ValueError(f"frames 越界：{frames}")
    expected_bytes = frames * av_match.BANDS * 2
    compressed = base64.b64decode(payload_b64.encode("ascii"), validate=True)
    decomp = zlib.decompressobj()
    raw = decomp.decompress(compressed, expected_bytes + 1)
    if decomp.unconsumed_tail:
        raise ValueError("包络解压字节超出预期上限")
    raw += decomp.flush()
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


def _strict_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("字段必须为整数")
    return value


def _strict_float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("字段必须为数值")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("字段必须为有限浮点数")
    return result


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
        episode = _strict_int(data["episode"])
        if episode < 1 or (expected_episode is not None and episode != expected_episode):
            return None
        video_size = _strict_int(data["video_size"])
        video_mtime_ns = _strict_int(data["video_mtime_ns"])
        if video_size < 0:
            return None
        duration = _strict_float(data["duration"])
        head_start = _strict_float(data["head_start"])
        tail_start = _strict_float(data["tail_start"])
        head_frames = _strict_int(data["head_frames"])
        tail_frames = _strict_int(data["tail_frames"])
        head_b64 = data["head_b64"]
        tail_b64 = data["tail_b64"]
        if not isinstance(head_b64, str) or not isinstance(tail_b64, str):
            return None
        if (
            duration < MIN_EPISODE_SECONDS
            or head_start < 0
            or tail_start < 0
            or head_start >= duration
            or tail_start >= duration
        ):
            return None
        if video is not None and Path(video).is_file():
            stat = Path(video).stat()
            if stat.st_size != video_size or stat.st_mtime_ns != video_mtime_ns:
                return None
        head_env = _decode_envelope(head_frames, head_b64)
        tail_env = _decode_envelope(tail_frames, tail_b64)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, zlib.error):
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

    min_active_needed = math.ceil(min_frames * MIN_ACTIVE_FRACTION)
    span_steps = np.arange(min_frames, max_frames + 1, 5)
    span_roots = np.sqrt(span_steps)

    best: tuple[float, int, int, int, float] | None = None
    # lag = j - i
    for lag in range(-(rows - min_frames), cols - min_frames + 1):
        diag = sim_matrix.diagonal(lag)
        diag_len = diag.shape[0]
        if diag_len < min_frames:
            continue
        active_mask = diag >= ACTIVE_FRAME_SIM
        if int(np.count_nonzero(active_mask)) < min_active_needed:
            continue

        i0 = max(0, -lag)
        j0 = i0 + lag

        # 提取高于软门限的候选起点，再用前缀和矩阵评估 [start + min_frames, upper] 子区间
        prefix = np.empty(diag_len + 1, dtype=np.float64)
        prefix[0] = 0.0
        np.cumsum(diag, out=prefix[1:])

        active_prefix = np.empty(diag_len + 1, dtype=np.int64)
        active_prefix[0] = 0
        np.cumsum(active_mask, out=active_prefix[1:])

        candidate_starts = np.arange(0, diag_len - min_frames + 1, 2)
        starts = candidate_starts[active_mask[candidate_starts]]
        if starts.size == 0:
            continue

        s_col = starts[:, None]
        ends = s_col + span_steps[None, :]
        valid = ends <= diag_len
        clipped_ends = np.minimum(ends, diag_len)

        mean_sims = (prefix[clipped_ends] - prefix[s_col]) / span_steps[None, :]
        active_fracs = (active_prefix[clipped_ends] - active_prefix[s_col]) / span_steps[None, :]
        ok = valid & (mean_sims >= MIN_MEAN_SIM) & (active_fracs >= MIN_ACTIVE_FRACTION)
        if not np.any(ok):
            continue

        # 奖励更高相关度并适度偏好完整曲长（平方根避免吞入首尾静音）
        qualities = np.where(ok, (mean_sims - 0.35) * span_roots[None, :], -np.inf)
        flat_idx = int(np.argmax(qualities))
        r_idx, c_idx = divmod(flat_idx, span_steps.size)
        quality = float(qualities[r_idx, c_idx])
        if best is None or quality > best[0]:
            start_pos = int(starts[r_idx])
            best = (
                quality,
                i0 + start_pos,
                j0 + start_pos,
                int(span_steps[c_idx]),
                float(mean_sims[r_idx, c_idx]),
            )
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

    # 片尾同距弱相关标记：存在非弱同距配对时由上层剔除（防下集预告/赞助商尾卡污染），
    # 整部番仅有同距中等相关真 ED 时则保留不误杀。
    weak_same_eof = False
    if is_tail:
        rem_a = fp_a.duration - end_a
        rem_b = fp_b.duration - end_b
        weak_same_eof = (
            abs(rem_a - rem_b) < TAIL_EOF_TOLERANCE and mean_sim < TAIL_CARD_MIN_SIM
        )

    return _PairMatch(
        ep_a=fp_a.episode,
        ep_b=fp_b.episode,
        start_a=start_a,
        end_a=end_a,
        start_b=start_b,
        end_b=end_b,
        score=mean_sim,
        weak_same_eof=weak_same_eof,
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
            c
            for c in candidates
            if _overlap_ratio((c[0], c[1]), (top[0], top[1])) >= CLUSTER_OVERLAP_RATIO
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

    if any(not pm.weak_same_eof for pm in ed_pairs):
        ed_pairs = [pm for pm in ed_pairs if not pm.weak_same_eof]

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
    if duration is None or not math.isfinite(duration) or duration <= 0:
        return None
    op = round_range(op_range) if op_range is not None else None
    ed = round_range(ed_range) if ed_range is not None else None
    if op is not None and op[0] < 0:
        return None
    if ed is not None and ed[0] < 0:
        return None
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
