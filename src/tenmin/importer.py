"""`tenmin import`：扫描一个目录，把视频与同名 SRT 配对、识别集号、预览 OP/ED 区间。

只负责「算出要导入什么」和「按用户确认过的计划登记」，不启动流水线 —— 那是 cli 的事。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel

from tenmin.config import EpisodeConfig, ProjectConfig, load_project
from tenmin.ingest import audio_themes, av_match
from tenmin.ingest.credits import round_range
from tenmin.ingest.normalize import (
    build_track,
    credit_range_source,
    resolve_manual_preview_range,
)
from tenmin.ingest.ocr_batch import VIDEO_SUFFIXES
from tenmin.ingest.preview import detect_preview_range, round_preview_range
from tenmin.ingest.srt_parser import RawCue, load_srt
from tenmin.pipeline import _source_duration, register_episode
from tenmin.render.ffmpeg import FFmpegBinaryError, FFmpegError
from tenmin.script.llm import LLMProvider

# 视频主体后面允许跟的语言后缀。顺序就是同一视频命中多个候选 SRT 时的优先级
# （主体完全相等的排在它们全部之前）。必须放开：`tenmin ocr` 自己的产物就是
# `<stem>.zh-Hans.srt` / `<stem>.zh-Hant.srt`，下载来的字幕也普遍带这类后缀。
LANGUAGE_SUFFIXES = ("zh-Hans", "zh-Hant", "sc", "tc", "chs", "cht", "zh", "ja", "jp", "jpn")
_LANGUAGE_SEPARATORS = (".", "_")
REFERENCE_SIDES = ("op", "ed")
REFERENCE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg"})
SOURCE_LABELS = {
    "av": "画面+音频",
    "chapter": "章节标记",
    "audio": "跨集音频",
    "subtitle": "字幕推断",
    "manual": "逐集手填",
    "default": "项目默认",
}
OP_SEARCH_SECONDS = 300
ED_SEARCH_SECONDS = 180


@dataclass(frozen=True)
class Pair:
    """一个视频与选中的那份 SRT；ignored_srts 是同样配得上、但优先级更低的候选。"""

    video: Path
    srt: Path
    ignored_srts: tuple[Path, ...] = ()


@dataclass
class Scan:
    pairs: list[Pair] = field(default_factory=list)
    unpaired_videos: list[Path] = field(default_factory=list)
    unpaired_srts: list[Path] = field(default_factory=list)
    references: dict[str, Path] = field(default_factory=dict)


def _require_dir(path: Path) -> None:
    if not path.exists():
        raise FileNotFoundError(f"找不到目录：{path}")
    if not path.is_dir():
        raise ValueError(f"不是目录：{path}")


def _srt_rank(video_stem: str, srt: Path) -> int | None:
    """这份 SRT 能不能配给这个视频；能就返回优先级（越小越优先），不能返回 None。

    大小写不敏感。只认「主体完全相等」与「主体 + 分隔符 + 一个语言后缀」两种形态，
    刻意不做模糊匹配：配错一集比少配一集难查得多。
    """
    stem = srt.name[: -len(".srt")].casefold()
    base = video_stem.casefold()
    if stem == base:
        return 0
    for rank, suffix in enumerate(LANGUAGE_SUFFIXES, start=1):
        for separator in _LANGUAGE_SEPARATORS:
            if stem == f"{base}{separator}{suffix.casefold()}":
                return rank
    return None


def _find_references(video_dir: Path, overrides: dict[str, Path]) -> dict[str, Path]:
    """只从视频目录顶层找未配置的侧，每侧最多一张。"""
    candidates: dict[str, list[Path]] = {
        side: [] for side in REFERENCE_SIDES if side not in overrides
    }
    for path in video_dir.iterdir():
        side = path.stem.casefold()
        if path.is_file() and side in candidates and path.suffix.lower() in REFERENCE_SUFFIXES:
            candidates[side].append(path)
    references: dict[str, Path] = {}
    for side, paths in candidates.items():
        if len(paths) > 1:
            names = "、".join(sorted(path.name for path in paths))
            raise ValueError(f"{side.upper()} 参考截图不止一张（{names}），只留一张再导入")
        if paths:
            references[side] = paths[0]
    return references


def scan_directory(
    video_dir: Path,
    srt_dir: Path | None = None,
    *,
    reference_overrides: dict[str, Path] | None = None,
) -> Scan:
    """单层枚举视频与 SRT 并配对。srt_dir 省略时从视频目录里找字幕。

    视频后缀复用 `ocr_batch.VIDEO_SUFFIXES`，字幕只认 `.srt`，两者都大小写不敏感。
    结果按文件名排序，保证预览与 LLM 兜底的输入顺序稳定。
    OP/ED 参考截图只从 video_dir 顶层查找，不查 srt_dir，也不进入未配对列表。
    reference_overrides 提供的侧直接使用该路径，忽略该侧全部目录截图（包括重复候选）。
    """
    _require_dir(video_dir)
    if srt_dir is not None:
        _require_dir(srt_dir)
    srt_root = srt_dir if srt_dir is not None else video_dir
    videos = sorted(
        (p for p in video_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES),
        key=lambda p: p.name,
    )
    srts = sorted(
        (p for p in srt_root.iterdir() if p.is_file() and p.suffix.lower() == ".srt"),
        key=lambda p: p.name,
    )
    scan = Scan()
    claimed: set[Path] = set()
    for video in videos:
        ranked: list[tuple[int, Path]] = []
        for srt in srts:
            rank = _srt_rank(video.stem, srt)
            if rank is not None:
                ranked.append((rank, srt))
        if not ranked:
            scan.unpaired_videos.append(video)
            continue
        ranked.sort(key=lambda item: (item[0], item[1].name))
        scan.pairs.append(
            Pair(
                video=video,
                srt=ranked[0][1],
                ignored_srts=tuple(srt for _, srt in ranked[1:]),
            )
        )
        claimed.update(srt for _, srt in ranked)
    scan.unpaired_srts = [srt for srt in srts if srt not in claimed]
    overrides = reference_overrides or {}
    scan.references = {**_find_references(video_dir, overrides), **overrides}
    return scan


@dataclass(frozen=True)
class Ambiguous:
    """文件名里剩下不止一个候选集号（升序去重），交给 LLM 兜底。"""

    candidates: tuple[int, ...]


# 匹配任何模式之前先剔掉的方括号 CRC32 校验码（`[E3A1B2C4]`）：它以 `E`+数字开头时
# 会被强模式当成集号，纯数字时又会在弱模式里多出一个候选。
_CRC_TAG = re.compile(r"\[[0-9A-Fa-f]{8}\]")

# 集号数字后面允许跟的版本后缀（`03v2` = 第 3 集的第 2 版）。
_VERSION = r"(?:v[0-9]+)?"

# 第一级强模式。全部在 NFKC 归一（全角数字/字母 → 半角）之后匹配。
# `E` 前面不许是字母，挡掉 `WEB`、`THE01` 这类误命中；数字（含版本后缀）后面不许紧跟
# 字母数字，挡掉没加方括号的十六进制串（`E3A1`）。S01E01 也会被第二条命中，
# 两条给出同一个数字，去重后不构成歧义。
_STRONG_PATTERNS = (
    re.compile(rf"S[0-9]{{1,2}}E([0-9]{{1,3}}){_VERSION}(?![A-Za-z0-9])", re.IGNORECASE),
    re.compile(rf"(?<![A-Za-z])EP?([0-9]{{1,3}}){_VERSION}(?![A-Za-z0-9])", re.IGNORECASE),
    re.compile(r"第\s*([0-9]{1,3})\s*[集話话]"),
)

# 第二级之前先剔掉的噪声 token：分辨率、编码、位深、音频编码（含声道写法 AAC2.0、
# DDP5.1）、独立的声道写法（5.1ch）、四位年份。两侧不许紧挨字母数字，免得啃掉标题的一部分。
_NOISE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"[0-9]{3,4}p|4k|[xh]\.?26[45]|avc|hevc|(?:aac|flac|opus|ddp?)(?:[0-9]\.[0-9])?"
    r"|[0-9]\.[0-9]ch"
    r"|[0-9]{1,2}bit|(?:19|20)[0-9]{2}"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# 第二级的分隔符：spec 列的 `-`、空白、`[`、`]`、`.`、`_`，外加中日文命名常见的
# 全角/半角圆括号与 `【】`（只会让更多「被分隔符包住的数字」露出来，不会制造新的歧义判定）。
_WEAK_SEPARATORS = re.compile(r"[-\s\[\]._()（）【】]+")
_WEAK_NUMBER = re.compile(rf"([0-9]{{1,3}}){_VERSION}", re.IGNORECASE)

# 非正片素材。ASCII 关键词两侧不许是字母（`Spy` 不算 SP、`Nova` 不算 OVA），
# 后面跟数字照样算（NCED1、SP01）。
_EXTRA = re.compile(
    r"(?<![A-Za-z])(?:NCOP|NCED|SP|OVA|PV|Menu)(?![A-Za-z])|预告|預告",
    re.IGNORECASE,
)


def _normalize(stem: str) -> str:
    return unicodedata.normalize("NFKC", stem)


def is_extra(stem: str) -> bool:
    """文件名主体是不是 NCOP / NCED / SP / OVA / PV / 预告 / Menu 这类非正片素材。"""
    return _EXTRA.search(_normalize(stem)) is not None


def _verdict(numbers: list[int]) -> int | Ambiguous | None:
    unique = sorted(set(numbers))
    if not unique:
        return None
    if len(unique) == 1:
        return unique[0]
    return Ambiguous(tuple(unique))


def parse_episode_number(stem: str) -> int | Ambiguous | None:
    """从文件名主体里认集号。纯函数，完全离线。

    先剔掉方括号 CRC32 校验码。强模式（E01 / EP01 / S01E01 / 第01集 / 第01話，
    E/S..E 两种允许 `v2` 版本后缀）任一命中就只看强模式；全部未命中才走弱模式：
    剔掉噪声 token 后，被分隔符包围的 1–3 位数字（可带 `v2` 后缀）。剩一个 → 集号；
    一个都没有 → None；不止一个 → Ambiguous。**绝不**按排序顺序补集号。
    """
    text = _CRC_TAG.sub(" ", _normalize(stem))
    strong = [int(m.group(1)) for pattern in _STRONG_PATTERNS for m in pattern.finditer(text)]
    if strong:
        return _verdict(strong)
    cleaned = _NOISE.sub(" ", text)
    weak = [
        int(match.group(1))
        for token in _WEAK_SEPARATORS.split(cleaned)
        if (match := _WEAK_NUMBER.fullmatch(token))
    ]
    return _verdict(weak)


EXTRA: Literal["extra"] = "extra"
"""LLM 兜底判为「非正片」时 resolve_ambiguous 返回的标记。"""

_RESOLVE_SYSTEM = """\
你在整理同一部番剧同一季的视频文件。请为下面每个文件名判断它是正片第几集：
- 是正片：episode 填集号（正整数），extra 填 false。
- 不是正片（NCOP、NCED、SP、OVA、PV、预告、菜单等）：episode 填 null，extra 填 true。
- 无法确定：episode 填 null，extra 填 false。不要按文件的排列顺序猜集号。
按输入里的 id 逐条返回，不要遗漏，也不要新增。"""


class _EpisodeGuess(BaseModel):
    id: int
    episode: int | None = None
    extra: bool = False


class _EpisodeGuesses(BaseModel):
    files: list[_EpisodeGuess]


async def resolve_ambiguous(
    stems: Sequence[str], provider: LLMProvider
) -> list[int | Literal["extra"] | None]:
    """把正则认不出/认出多个候选的文件名**打包成一次调用**交给 LLM。

    返回值与 stems 逐位对齐：集号、`EXTRA`（非正片）或 None（仍无法确定）。
    模型漏答、答了不在输入里的 id、给出非正整数集号，一律当「无法确定」；同一个 id
    答了两次取第一次。provider 抛的异常原样外抛，由调用方决定怎么降级。
    """
    if not stems:
        return []
    user = json.dumps(
        {"files": [{"id": i, "filename": stem} for i, stem in enumerate(stems, start=1)]},
        ensure_ascii=False,
    )
    response = await provider.complete(_RESOLVE_SYSTEM, user, _EpisodeGuesses)
    by_id: dict[int, _EpisodeGuess] = {}
    for guess in response.files:
        by_id.setdefault(guess.id, guess)
    verdicts: list[int | Literal["extra"] | None] = []
    for i in range(1, len(stems) + 1):
        guess = by_id.get(i)
        if guess is None:
            verdicts.append(None)
        elif guess.extra:
            verdicts.append(EXTRA)
        elif guess.episode is not None and guess.episode >= 1:
            verdicts.append(guess.episode)
        else:
            verdicts.append(None)
    return verdicts


@dataclass(frozen=True)
class AvSide:
    """一侧的画面+音频识别结果；range 为空表示识别失败，不能回落到字幕。"""

    range: tuple[float, float] | None
    distance: int | None = None
    reason: str | None = None
    estimated: bool = False


@dataclass(frozen=True)
class AutoSide:
    """免参考图自动检测（容器章节或跨集音频）的单侧结果。"""

    range: tuple[float, float] | None
    source: str
    confirmed_single: bool = False


def reference_hashes(cfg: ProjectConfig, references: dict[str, Path]) -> dict[str, int]:
    """先验证全部截图，坏图必须在 LLM 兜底与导入写入之前报错。"""
    hashes = {}
    for side, path in references.items():
        try:
            if not path.is_file():
                raise ValueError(f"参考截图不是可读文件：{path}")
            hashes[side] = av_match.image_hash(path, ffmpeg_path=cfg.render.ffmpeg_path)
        except FFmpegBinaryError:
            raise
        except (FFmpegError, OSError) as error:
            raise ValueError(
                f"参考截图读不出来：{path}（{_first_line(error)}）。换一张或删掉它再导入"
            ) from error
    return hashes


def _locate_side(
    cfg: ProjectConfig, video: Path, ref: int, *, label: str, start: float, end: float
) -> av_match.Match | AvSide:
    try:
        match = av_match.locate(
            video, ref, start=start, end=end, ffmpeg_path=cfg.render.ffmpeg_path
        )
    except FFmpegBinaryError:
        raise
    except FFmpegError as error:
        return AvSide(None, reason=f"{label} 抽帧失败：{_first_line(error)}")
    if match is None:
        return AvSide(None, reason=f"{label} 搜索窗内没有画面")
    if match.distance > av_match.MAX_DISTANCE:
        return AvSide(
            None,
            distance=match.distance,
            reason=f"{label} 画面对不上（最佳距离 {match.distance}/64，超过 12/64）",
        )
    return match


def _envelope(
    cfg: ProjectConfig, video: Path, start: float, duration: float = av_match.REFERENCE_SECONDS
):
    envelope = av_match.audio_envelope(
        av_match.read_pcm(
            video, start, duration, ffmpeg_path=cfg.render.ffmpeg_path
        )
    )
    if len(envelope) == 0:
        raise FFmpegError("解码音频不足一帧，无法生成音频包络")
    return envelope


def _op_sides(
    cfg: ProjectConfig, starts: dict[int, tuple[Path, float, av_match.Match]]
) -> dict[int, AvSide]:
    """选画面距离最小的集作音频参考，每集只读一次并共用稳健长度。"""
    if not starts:
        return {}
    sides: dict[int, AvSide] = {}
    usable = dict(starts)
    length = cfg.credits.op_length
    estimated = True
    if len(starts) > 1:
        reference = min(starts, key=lambda n: (starts[n][2].distance, n))
        video, _, match = starts[reference]
        try:
            ref_env = _envelope(cfg, video, match.time)
        except FFmpegBinaryError:
            raise
        except FFmpegError as error:
            reason = f"OP 参考集 E{reference:02d} 的音频读不出来：{_first_line(error)}"
            return {
                n: AvSide(None, distance=m.distance, reason=reason)
                for n, (_, _, m) in starts.items()
            }
        lengths = []
        for number, (video, _, match) in starts.items():
            if number == reference:
                continue
            try:
                env = _envelope(cfg, video, match.time)
            except FFmpegBinaryError:
                raise
            except FFmpegError as error:
                sides[number] = AvSide(
                    None, distance=match.distance, reason=f"OP 音频读不出来：{_first_line(error)}"
                )
                del usable[number]
                continue
            measured = av_match.op_length(ref_env, env)
            if measured is not None:
                lengths.append(measured)
        if lengths:
            length = av_match.median_length(lengths)
            if length is None:
                values = "、".join(f"{value:g}" for value in sorted(lengths))
                reason = f"各集 OP 长度相差太大（{values} 秒），定不了终点"
                sides.update(
                    {
                        n: AvSide(None, distance=m.distance, reason=reason)
                        for n, (_, _, m) in usable.items()
                    }
                )
                return sides
            estimated = False
    sides.update(
        {
            number: AvSide(
                (match.time, min(match.time + length, duration)),
                distance=match.distance,
                estimated=estimated,
            )
            for number, (_, duration, match) in usable.items()
        }
    )
    return sides


def _ed_sides(
    cfg: ProjectConfig, starts: dict[int, tuple[Path, float, av_match.Match]]
) -> dict[int, AvSide]:
    """从截图起点读到各集 EOF（至多 180 秒），端点证据逐集保留。"""
    sides = {
        n: AvSide((m.time, duration), distance=m.distance, estimated=True)
        for n, (_, duration, m) in starts.items()
    }
    if len(starts) <= 1:
        return sides
    reference = min(starts, key=lambda n: (starts[n][2].distance, n))
    video, duration, match = starts[reference]
    ref_seconds = duration - match.time
    try:
        ref_env = _envelope(cfg, video, match.time, ref_seconds)
    except FFmpegBinaryError:
        raise
    except FFmpegError as error:
        reason = f"ED 参考集 E{reference:02d} 的音频读不出来：{_first_line(error)}"
        return {
            n: AvSide(None, distance=m.distance, reason=reason)
            for n, (_, _, m) in starts.items()
        }
    ref_ends = []
    for number, (video, duration, match) in starts.items():
        if number == reference:
            continue
        seconds = duration - match.time
        try:
            env = _envelope(cfg, video, match.time, seconds)
        except FFmpegBinaryError:
            raise
        except FFmpegError as error:
            sides[number] = AvSide(
                None, distance=match.distance, reason=f"ED 音频读不出来：{_first_line(error)}"
            )
            continue
        ref_end, end = av_match.ed_endpoints(ref_env, env, ref_seconds, seconds)
        if ref_end is not None:
            ref_ends.append(ref_end)
        if end is not None:
            sides[number] = AvSide(
                (match.time, min(duration, match.time + end)), distance=match.distance
            )
    if ref_ends:
        # 多个对比有证据时取稳健中位数；EOF 证据不传播到任何其他集。
        end = av_match.median_length(ref_ends)
        if end is not None:
            _, duration, match = starts[reference]
            sides[reference] = AvSide(
                (match.time, min(duration, match.time + end)), distance=match.distance
            )
    return sides


def match_credits(
    cfg: ProjectConfig,
    candidates: Sequence[tuple[int, Pair, EpisodeConfig | None]],
    references: dict[str, int],
) -> dict[int, tuple[AvSide | None, AvSide | None]]:
    """对无手填区间的候选集做有界画面搜索，再确定 OP 长度与逐集 ED 终点。"""
    if not references:
        return {}
    eligible = [
        (number, pair)
        for number, pair, existing in candidates
        if existing is None or (existing.op_range is None and existing.ed_range is None)
    ]
    results: dict[int, tuple[AvSide | None, AvSide | None]] = {}
    starts: dict[int, tuple[Path, float, av_match.Match]] = {}
    ed_starts: dict[int, tuple[Path, float, av_match.Match]] = {}
    for index, (number, pair) in enumerate(eligible, start=1):
        print(f"正在匹配画面 {index}/{len(eligible)}")
        video = pair.video.resolve()
        duration = _source_duration(cfg, EpisodeConfig(number=number, video=video))
        if duration is None:
            failed = AvSide(None, reason="片长未知，没做画面匹配")
            results[number] = (
                failed if references.get("op") is not None else None,
                failed if references.get("ed") is not None else None,
            )
            continue
        op = ed = None
        if (ref := references.get("op")) is not None:
            found = _locate_side(
                cfg, video, ref, label="OP", start=0, end=min(OP_SEARCH_SECONDS, duration)
            )
            if isinstance(found, av_match.Match):
                starts[number] = (video, duration, found)
            else:
                op = found
        if (ref := references.get("ed")) is not None:
            found = _locate_side(
                cfg,
                video,
                ref,
                label="ED",
                start=max(0, duration - ED_SEARCH_SECONDS),
                end=duration,
            )
            if isinstance(found, av_match.Match):
                ed_starts[number] = (video, duration, found)
            else:
                ed = found
        results[number] = (op, ed)
    for number, op in _op_sides(cfg, starts).items():
        results[number] = (op, results[number][1])
    for number, ed in _ed_sides(cfg, ed_starts).items():
        results[number] = (results[number][0], ed)
    return results


@dataclass(frozen=True)
class RangePreview:
    """一集的区间预览。

    op_range / ed_range 是按侧选择的识别值（已有手填/项目默认时用 build_track 原值）；
    write 是确认后要写进 project.yaml 的那一对（已取整，特殊集允许单侧非空），
    None 表示一个都不写，note 说明为什么不写。
    """

    duration: float | None
    op_range: tuple[float, float] | None
    ed_range: tuple[float, float] | None
    write: tuple[tuple[float, float] | None, tuple[float, float] | None] | None
    note: str | None = None
    op_source: str | None = None
    ed_source: str | None = None
    op_distance: int | None = None
    ed_distance: int | None = None
    op_length_estimated: bool = False
    ed_length_estimated: bool = False
    preview_range: tuple[float, float] | None = None
    preview_source: str | None = None
    preview_write: tuple[float, float] | None = None


_UNSET = object()


def _resolve_preview(
    cfg: ProjectConfig,
    *,
    number: int,
    resolved_duration: float | None,
    manual_preview: tuple[float, float | None] | None,
    preview_auto: AutoSide | tuple[float, float] | None,
    raw_cues: list[RawCue] | None,
    ed_range: tuple[float, float] | None,
) -> tuple[tuple[float, float] | None, str | None, tuple[float, float] | None]:
    if manual_preview is not None:
        pv = (
            resolve_manual_preview_range(manual_preview, None, duration=resolved_duration)
            if resolved_duration is not None
            else (
                (float(manual_preview[0]), float(manual_preview[1]))
                if manual_preview[1] is not None and manual_preview[1] > manual_preview[0]
                else None
            )
        )
        return (pv, "manual" if pv is not None else None, None)
    if cfg.credits.default_preview_range is not None:
        pv = (
            resolve_manual_preview_range(
                None, cfg.credits.default_preview_range, duration=resolved_duration
            )
            if resolved_duration is not None
            else None
        )
        return (pv, "default" if pv is not None else None, None)
    if not cfg.credits.auto_detect or resolved_duration is None:
        return (None, None, None)
    auto_raw = preview_auto.range if isinstance(preview_auto, AutoSide) else preview_auto
    auto_src = preview_auto.source if isinstance(preview_auto, AutoSide) else "chapter"
    if auto_raw is not None:
        pv = round_preview_range(auto_raw, duration=resolved_duration)
        if pv is not None:
            return (pv, auto_src, pv)
    if raw_cues is not None:
        detected = detect_preview_range(
            raw_cues, duration=resolved_duration, episode=number, ed_range=ed_range
        )
        if detected is not None:
            pv = round_preview_range(detected, duration=resolved_duration)
            if pv is not None:
                return (pv, "subtitle", pv)
    return (None, None, None)


def infer_ranges(
    cfg: ProjectConfig,
    *,
    number: int,
    srt: Path,
    video: Path,
    existing: EpisodeConfig | None = None,
    op_av: AvSide | None = None,
    ed_av: AvSide | None = None,
    op_auto: AutoSide | None = None,
    ed_auto: AutoSide | None = None,
    preview_auto: AutoSide | tuple[float, float] | None = None,
    duration: float | None | object = _UNSET,
) -> RangePreview:
    """用 ingest 同一套 build_track 推断这一集的 OP/ED 与下集预告，并决定写不写。

    片长走 pipeline._source_duration：`FFmpegBinaryError`（ffprobe 配错）照旧外抛，
    其余探测失败降级为 None —— 此时 build_track 会退化到字幕末尾，ED 口径不可信，
    所以不写。existing 是预填条目：把它已有的区间原样喂给 build_track，预览才跟
    之后真正的 ingest 一致。
    提供 AvSide 的侧使用其结果，识别失败也不回落到自动检测或字幕；未配截图侧依次采用
    AutoSide（容器章节或跨集音频）或回退字幕推断。

    写入规则（OP/ED 两个字段直接驱动 credits 识别窗，只写一半会把另一半的窗关掉）：
    已有任一手填值 → 不写；片长未知 → 不写；项目级默认区间在这一集生效 → 不写
    （那不是推断值，钉成逐集值只会让项目默认以后改不动这一集）；常规情况下 OP 与 ED
    都识别成功且取整后有效才成对写入，仅在另一侧经完整章节编目或全项目双曲模板确认缺席
    时才受控单侧写入。

    下集预告（preview_range）在最终 ed_range 定案后按三级优先级解析：
    逐集手填 > default_preview_range > auto_detect（容器章节优先，其次原始字幕双锚点）；
    仅当自动检测命中且片长已知时写入 preview_write。
    """
    resolved_duration: float | None = (
        _source_duration(cfg, EpisodeConfig(number=number, video=Path(video).resolve()))
        if duration is _UNSET
        else duration  # type: ignore[assignment]
    )
    manual_op = existing.op_range if existing is not None else None
    manual_ed = existing.ed_range if existing is not None else None
    manual_preview = existing.preview_range if existing is not None else None
    raw_cues = load_srt(srt) if srt is not None else None
    oped_credits = cfg.credits.model_copy(
        update={"auto_detect": False, "default_preview_range": None}
    )

    track = build_track(
        srt,
        episode=number,
        source="srt",
        glossary=cfg.glossary,
        convert_traditional=cfg.locale.convert_traditional,
        show_title=cfg.show,
        op_range=manual_op,
        ed_range=manual_ed,
        duration=resolved_duration,
        ingest=cfg.ingest,
        credits=oped_credits,
        preview_range=None,
        exclude_ranges=existing.exclude_ranges if existing is not None else None,
    )

    op_range, ed_range = track.op_range, track.ed_range
    op_source = ed_source = None
    op_distance = ed_distance = None
    op_length_estimated = False
    ed_length_estimated = False

    def preview(write=None, note=None) -> RangePreview:
        pv_range, pv_source, pv_write = _resolve_preview(
            cfg,
            number=number,
            resolved_duration=resolved_duration,
            manual_preview=manual_preview,
            preview_auto=preview_auto,
            raw_cues=raw_cues,
            ed_range=ed_range,
        )
        return RangePreview(
            duration=resolved_duration,
            op_range=op_range,
            ed_range=ed_range,
            write=write,
            note=note,
            op_source=op_source,
            ed_source=ed_source,
            op_distance=op_distance,
            ed_distance=ed_distance,
            op_length_estimated=op_length_estimated,
            ed_length_estimated=ed_length_estimated,
            preview_range=pv_range,
            preview_source=pv_source,
            preview_write=pv_write,
        )

    if manual_op is not None or manual_ed is not None:
        return preview(note="已有手填区间，原样保留")
    sources = {
        credit_range_source(None, cfg.credits.default_op_range, track.duration),
        credit_range_source(None, cfg.credits.default_ed_range, track.duration),
    }
    if sources != {"inferred"}:
        return preview(note="项目级默认区间生效，不写逐集区间")

    if op_av is not None:
        op_range = op_av.range
        op_source = "av"
        op_distance = op_av.distance
        op_length_estimated = op_av.estimated
        op_single_ok = (
            op_av.range is not None
            and ed_av is None
            and ed_auto is not None
            and ed_auto.range is None
            and ed_auto.confirmed_single
        )
    elif op_auto is not None and op_auto.range is not None:
        op_range = op_auto.range
        op_source = op_auto.source
        op_single_ok = op_auto.confirmed_single or (
            ed_auto is not None and ed_auto.range is None and ed_auto.confirmed_single
        )
    elif op_auto is not None and op_auto.confirmed_single:
        op_range = None
        op_source = op_auto.source
        op_single_ok = False
    elif ed_auto is not None and ed_auto.range is not None and ed_auto.confirmed_single:
        op_range = None
        op_source = ed_auto.source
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
        ed_single_ok = (
            ed_av.range is not None
            and op_av is None
            and op_auto is not None
            and op_auto.range is None
            and op_auto.confirmed_single
        )
    elif ed_auto is not None and ed_auto.range is not None:
        ed_range = ed_auto.range
        ed_source = ed_auto.source
        ed_single_ok = ed_auto.confirmed_single or (
            op_auto is not None and op_auto.range is None and op_auto.confirmed_single
        )
    elif ed_auto is not None and ed_auto.confirmed_single:
        ed_range = None
        ed_source = ed_auto.source
        ed_single_ok = False
    elif op_auto is not None and op_auto.range is not None and op_auto.confirmed_single:
        ed_range = None
        ed_source = op_auto.source
        ed_single_ok = False
    else:
        ed_range = track.ed_range
        ed_source = "subtitle"
        ed_single_ok = False

    if resolved_duration is None:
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

    op_confirmed = op_single_ok and ed_av is None
    ed_confirmed = ed_single_ok and op_av is None
    decision = audio_themes.decide_auto_write(
        duration=resolved_duration,
        op_range=op_range,
        ed_range=ed_range,
        op_confirmed_single=op_confirmed,
        ed_confirmed_single=ed_confirmed,
    )
    if decision is not None:
        return preview(write=decision)
    if (
        (op_range is not None and ed_range is not None)
        or (op_range is not None and op_confirmed)
        or (ed_range is not None and ed_confirmed)
        or (op_range is not None and round_range(op_range) is None)
        or (ed_range is not None and round_range(ed_range) is None)
    ):
        return preview(note="取整到整秒后区间无效，两个都不写")
    if (
        op_auto is not None
        and ed_auto is not None
        and op_auto.confirmed_single
        and ed_auto.confirmed_single
        and op_range is None
        and ed_range is None
    ):
        return preview(note="OP 与 ED 未能都识别，两个都不写（未检出共同主题曲）")
    return preview(note="OP 与 ED 未能都识别，两个都不写")


@dataclass(frozen=True)
class Skipped:
    """跳过的一个视频及原因（给预览用）。"""

    path: Path
    reason: str


@dataclass(frozen=True)
class ImportItem:
    number: int
    pair: Pair
    prefilled: bool
    ranges: RangePreview

    @property
    def invalidates_outputs(self) -> bool:
        """补齐来源的预填集要写区间：OP/ED 进 EPISODE 切片、preview_range 进 ingest 切片，
        这一集已有的产物会失效重跑，预览要提示。"""
        return self.prefilled and (
            self.ranges.write is not None or self.ranges.preview_write is not None
        )


@dataclass
class ImportPlan:
    items: list[ImportItem] = field(default_factory=list)
    registered: list[Skipped] = field(default_factory=list)
    ambiguous: list[Skipped] = field(default_factory=list)
    failed: list[Skipped] = field(default_factory=list)
    extras: list[Path] = field(default_factory=list)
    unpaired_videos: list[Path] = field(default_factory=list)
    unpaired_srts: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    pending_fingerprints: list[audio_themes.EpisodeFingerprint] = field(default_factory=list)


# LLM 兜底调用失败的形态：LLMError（RuntimeError 子类）、没被包装的 httpx 传输异常、
# 以及 schema 校验失败的 pydantic ValidationError（ValueError 子类）。
_LLM_CALL_FAILURES = (RuntimeError, ValueError, httpx.HTTPError)


def _describe(error: BaseException) -> str:
    return str(error) or type(error).__name__


def _first_line(error: BaseException) -> str:
    return _describe(error).splitlines()[0]


async def _llm_numbers(
    pending: list[Pair],
    provider_factory: Callable[[], LLMProvider],
    plan: ImportPlan,
) -> list[tuple[int, Pair]]:
    """正则没认出来的那批文件交给 LLM。provider 只在这里、且确实有待判文件时才构造。

    构造失败（缺 key）或调用失败都不中断命令：这批文件按歧义跳过并给一条 warning，
    正则已判定的集照常导入。
    """
    if not pending:
        return []

    def skip_all(reason: str) -> list[tuple[int, Pair]]:
        plan.ambiguous.extend(Skipped(pair.video, reason) for pair in pending)
        return []

    try:
        provider = provider_factory()
    except (RuntimeError, ValueError) as error:
        plan.warnings.append(
            f"LLM 兜底不可用（{_describe(error)}），{len(pending)} 个文件按集号无法确定跳过"
        )
        return skip_all("文件名里认不出集号，LLM 兜底不可用")
    try:
        verdicts = await resolve_ambiguous([pair.video.stem for pair in pending], provider)
    except _LLM_CALL_FAILURES as error:
        plan.warnings.append(
            f"LLM 兜底调用失败（{_describe(error)}），{len(pending)} 个文件按集号无法确定跳过"
        )
        return skip_all("文件名里认不出集号，LLM 兜底调用失败")
    finally:
        aclose = getattr(provider, "aclose", None)
        if aclose is not None:
            await aclose()

    numbered: list[tuple[int, Pair]] = []
    for pair, verdict in zip(pending, verdicts, strict=True):
        if verdict == EXTRA:
            plan.extras.append(pair.video)
        elif verdict is None:
            plan.ambiguous.append(Skipped(pair.video, "文件名里认不出集号，LLM 也无法确定"))
        else:
            numbered.append((verdict, pair))
    return numbered


def _auto_detect_sides(
    cfg: ProjectConfig,
    candidates: Sequence[tuple[int, Pair, EpisodeConfig | None]],
    references: dict[str, int],
) -> tuple[
    dict[int, tuple[AutoSide | None, AutoSide | None]],
    list[audio_themes.EpisodeFingerprint],
    dict[int, float | None],
    dict[int, AutoSide],
]:
    """对候选集执行免截图 OP/ED 自动检测与容器章节下集预告探测（零磁盘写入）。"""
    if not cfg.credits.auto_detect or not candidates:
        return {}, [], {}, {}

    need_oped_auto = len(references) < 2
    need_preview_auto = cfg.credits.default_preview_range is None
    if not need_oped_auto and not need_preview_auto:
        return {}, [], {}, {}

    cand_videos: dict[int, Path] = {}
    cand_durations: dict[int, float | None] = {}
    auto_targets: list[tuple[int, Path, float]] = []
    chapter_targets: dict[int, tuple[Path, float]] = {}

    def _get_dur(number: int, video_path: Path) -> float | None:
        if number not in cand_durations:
            cand_durations[number] = _source_duration(
                cfg, EpisodeConfig(number=number, video=video_path)
            )
        return cand_durations[number]

    for number, pair, existing in candidates:
        video_path = pair.video.resolve()
        cand_videos[number] = video_path
        oped_eligible = need_oped_auto and (
            existing is None
            or (existing.op_range is None and existing.ed_range is None)
        )
        pv_eligible = need_preview_auto and (
            existing is None or existing.preview_range is None
        )
        if not oped_eligible and not pv_eligible:
            continue
        dur = _get_dur(number, video_path)
        if dur is None:
            continue
        if oped_eligible and {
            credit_range_source(None, cfg.credits.default_op_range, dur),
            credit_range_source(None, cfg.credits.default_ed_range, dur),
        } == {"inferred"}:
            auto_targets.append((number, video_path, dur))
            chapter_targets[number] = (video_path, dur)
        if pv_eligible:
            chapter_targets[number] = (video_path, dur)

    chapters_by_ep: dict[int, audio_themes.ChapterResult] = {}
    for number, (video_path, dur) in chapter_targets.items():
        if not video_path.is_file():
            continue
        try:
            chapters_by_ep[number] = audio_themes.probe_chapters(
                video_path, dur, ffprobe_path=cfg.render.ffprobe_path
            )
        except FFmpegBinaryError:
            raise
        except (FFmpegError, OSError, ValueError):
            continue

    chapter_previews: dict[int, AutoSide] = {}
    if need_preview_auto:
        for number, _, existing in candidates:
            if existing is not None and existing.preview_range is not None:
                continue
            chap = chapters_by_ep.get(number)
            if chap is not None and chap.preview_range is not None:
                chapter_previews[number] = AutoSide(range=chap.preview_range, source="chapter")

    if not auto_targets:
        return {}, [], cand_durations, chapter_previews

    fp_sources: list[tuple[int, Path | None, float | None]] = []
    for ep in cfg.episodes:
        if ep.number in cand_videos:
            continue
        if ep.video is None:
            fp_sources.append((ep.number, None, None))
            continue
        vpath = cfg.video_path(ep)
        if not vpath.is_file():
            ep_dur = None
        elif (
            cached := audio_themes.load_cached_fingerprint(
                audio_themes.fingerprint_cache_path(cfg.root, ep.number),
                expected_episode=ep.number,
                video=vpath,
            )
        ) is not None:
            ep_dur = cached.duration
        else:
            ep_dur = _source_duration(cfg, ep)
        fp_sources.append((ep.number, vpath, ep_dur))
    for number, _, _ in candidates:
        fp_sources.append((number, cand_videos[number], _get_dur(number, cand_videos[number])))

    fingerprints, newly_extracted = audio_themes.collect_fingerprints(
        cfg.root,
        fp_sources,
        ffmpeg_path=cfg.render.ffmpeg_path,
        persist=False,
        warnings=None,
    )
    theme_solution = audio_themes.solve_episode_themes(fingerprints)
    both_themes_locked = theme_solution.op_locked and theme_solution.ed_locked

    sides: dict[int, tuple[AutoSide | None, AutoSide | None]] = {}
    for number, _, _ in auto_targets:
        chap = chapters_by_ep.get(number, audio_themes.ChapterResult(None, None, False))
        theme_op, theme_ed = theme_solution.ranges.get(number, (None, None))
        ep_themes_locked = both_themes_locked and number in fingerprints

        op_auto: AutoSide | None = None
        if "op" not in references:
            if chap.op_range is not None:
                op_auto = AutoSide(
                    range=chap.op_range,
                    source="chapter",
                    confirmed_single=chap.catalog_complete or ep_themes_locked,
                )
            elif theme_op is not None:
                op_auto = AutoSide(
                    range=theme_op,
                    source="audio",
                    confirmed_single=ep_themes_locked
                    or (chap.catalog_complete and chap.ed_range is None),
                )
            elif chap.catalog_complete:
                op_auto = AutoSide(range=None, source="chapter", confirmed_single=True)
            elif ep_themes_locked:
                op_auto = AutoSide(range=None, source="audio", confirmed_single=True)

        ed_auto: AutoSide | None = None
        if "ed" not in references:
            if chap.ed_range is not None:
                ed_auto = AutoSide(
                    range=chap.ed_range,
                    source="chapter",
                    confirmed_single=chap.catalog_complete or ep_themes_locked,
                )
            elif theme_ed is not None:
                ed_auto = AutoSide(
                    range=theme_ed,
                    source="audio",
                    confirmed_single=ep_themes_locked
                    or (chap.catalog_complete and chap.op_range is None),
                )
            elif chap.catalog_complete:
                ed_auto = AutoSide(range=None, source="chapter", confirmed_single=True)
            elif ep_themes_locked:
                ed_auto = AutoSide(range=None, source="audio", confirmed_single=True)

        sides[number] = (op_auto, ed_auto)

    return sides, newly_extracted, cand_durations, chapter_previews


async def build_import_plan(
    cfg: ProjectConfig,
    video_dir: Path,
    srt_dir: Path | None = None,
    *,
    provider_factory: Callable[[], LLMProvider],
) -> ImportPlan:
    """扫描、识别集号、分拣，并对可导入集做区间推断。全程只读，不写任何文件。

    分拣顺序：非正片 → 集号（正则，再 LLM 兜底）→ 重复集号（同号文件全部跳过，
    不靠排序挑一个）→ 已登记且有来源（跳过，不替换来源、不覆盖区间）→ 其余可导入
    （预填条目补齐来源、保留已有区间）。`FFmpegBinaryError` 原样外抛。
    """
    overrides = {
        side: cfg.root / path
        for side in REFERENCE_SIDES
        if (path := getattr(cfg.credits, f"{side}_reference")) is not None
    }
    scan = scan_directory(video_dir, srt_dir, reference_overrides=overrides)
    references = reference_hashes(cfg, scan.references)
    plan = ImportPlan(
        unpaired_videos=list(scan.unpaired_videos), unpaired_srts=list(scan.unpaired_srts)
    )
    numbered: list[tuple[int, Pair]] = []
    pending: list[Pair] = []
    for pair in scan.pairs:
        if is_extra(pair.video.stem):
            plan.extras.append(pair.video)
            continue
        verdict = parse_episode_number(pair.video.stem)
        if isinstance(verdict, int):
            numbered.append((verdict, pair))
        else:
            pending.append(pair)
    numbered.extend(await _llm_numbers(pending, provider_factory, plan))

    counts = Counter(number for number, _ in numbered)
    by_number = {episode.number: episode for episode in cfg.episodes}
    candidates: list[tuple[int, Pair, EpisodeConfig | None]] = []
    for number, pair in sorted(numbered, key=lambda item: (item[0], item[1].video.name)):
        if counts[number] > 1:
            plan.ambiguous.append(Skipped(pair.video, f"集号 {number} 重复，同号文件都跳过"))
            continue
        existing = by_number.get(number)
        if existing is not None and existing.has_source:
            plan.registered.append(
                Skipped(pair.video, f"第 {number} 集已登记，跳过（不替换来源、不覆盖区间）")
            )
            continue
        candidates.append((number, pair, existing))
    matched = match_credits(cfg, candidates, references)
    auto_sides, newly_extracted, cand_durations, chapter_previews = _auto_detect_sides(
        cfg, candidates, references
    )
    for number, pair, existing in candidates:
        op_av, ed_av = matched.get(number, (None, None))
        op_auto, ed_auto = auto_sides.get(number, (None, None))
        preview_auto = chapter_previews.get(number)
        cached_dur = cand_durations.get(number, _UNSET)
        try:
            ranges = infer_ranges(
                cfg,
                number=number,
                srt=pair.srt,
                video=pair.video,
                existing=existing,
                op_av=op_av,
                ed_av=ed_av,
                op_auto=op_auto,
                ed_auto=ed_auto,
                preview_auto=preview_auto,
                duration=cached_dur,
            )
        except (ValueError, OSError) as error:
            plan.failed.append(Skipped(pair.video, f"字幕读不出来：{_describe(error)}"))
            continue
        plan.items.append(
            ImportItem(number=number, pair=pair, prefilled=existing is not None, ranges=ranges)
        )
    imported_numbers = {item.number for item in plan.items}
    persistable = imported_numbers | {ep.number for ep in cfg.episodes if ep.has_source}
    plan.pending_fingerprints = (
        [fp for fp in newly_extracted if fp.episode in persistable]
        if imported_numbers
        else []
    )
    return plan


def apply_import_plan(cfg: ProjectConfig, plan: ImportPlan) -> ProjectConfig:
    """按确认过的计划逐集登记：拷 SRT 到 srt/E{NN}.srt、记视频绝对路径、写区间建议。

    每一集各自原子写回 project.yaml，不做跨集事务：中途失败时已登记的集保留。
    """
    # 预览到确认之间可能新增来源或手填配置；先校验当前配置及全部待导入集，
    # 避免覆盖已登记来源，也避免遇到后面的冲突前已经拷了前面的字幕。
    cfg = load_project(cfg.config_path)
    by_number = {episode.number: episode for episode in cfg.episodes}
    for item in plan.items:
        existing = by_number.get(item.number)
        if existing is not None and existing.has_source:
            raise ValueError(f"第 {item.number} 集已登记来源，请重新预览导入计划")
    for item in plan.items:
        video, srt = item.pair.video, item.pair.srt
        if not video.is_file():
            raise FileNotFoundError(f"找不到要导入的来源文件：{video}")
        if srt is not None and not srt.is_file():
            raise FileNotFoundError(f"找不到要导入的来源文件：{srt}")
    if plan.items:
        valid_numbers = {item.number for item in plan.items} | {
            ep.number for ep in cfg.episodes if ep.has_source
        }
        for fp in plan.pending_fingerprints:
            if fp.episode in valid_numbers:
                audio_themes.save_fingerprint(cfg.root, fp)
    allow_auto_preview = cfg.credits.auto_detect and cfg.credits.default_preview_range is None
    for item in plan.items:
        op_range, ed_range = item.ranges.write if item.ranges.write is not None else (None, None)
        pv_write = item.ranges.preview_write if allow_auto_preview else None
        cfg = register_episode(
            cfg,
            episode=item.number,
            srt=item.pair.srt,
            video=item.pair.video,
            op_range=op_range,
            ed_range=ed_range,
            allow_single_range=item.ranges.write is not None,
            preview_range=pv_write,
        )
    return cfg


def _format_range(value: tuple[float, float] | None) -> str:
    if value is None:
        return "未识别"
    return f"{value[0]:.1f}–{value[1]:.1f} 秒"


def _format_side(
    value: tuple[float, float] | None, source: str | None, distance: int | None
) -> str:
    text = _format_range(value)
    if source is None:
        return text
    label = SOURCE_LABELS[source]
    if distance is not None:
        label += f"，距离 {distance}/{av_match.HASH_BITS}"
    return f"{text}（{label}）"


def render_preview(plan: ImportPlan, *, op_length: float = 90.0) -> list[str]:
    """逐项预览：集数、视频、SRT、片长、OP/ED、是否写入区间，以及各类跳过项。"""
    lines = [f"可导入 {len(plan.items)} 集："]
    for item in plan.items:
        ranges = item.ranges
        label = "（预填条目，补齐来源）" if item.prefilled else ""
        lines.append(
            f"  E{item.number:02d}  视频：{item.pair.video.name}  字幕：{item.pair.srt.name}{label}"
        )
        duration = "片长未知" if ranges.duration is None else f"片长 {ranges.duration:.1f} 秒"
        lines.append(
            f"       {duration}  "
            f"OP：{_format_side(ranges.op_range, ranges.op_source, ranges.op_distance)}  "
            f"ED：{_format_side(ranges.ed_range, ranges.ed_source, ranges.ed_distance)}"
        )
        if ranges.preview_range is not None:
            pv_line = (
                f"       下集预告：{_format_side(ranges.preview_range, ranges.preview_source, None)}"
            )
            if ranges.preview_write is not None:
                pv_line += f"，将写入 preview_range {list(ranges.preview_write)}"
            lines.append(pv_line)
        if ranges.op_length_estimated:
            lines.append(f"       OP 长度按 {op_length:g} 秒估计")
        elif ranges.op_source == "av" and ranges.op_range is not None:
            lines.append("       OP 长度由跨集音频测得")
        if ranges.ed_length_estimated:
            lines.append("       ED 终点按片尾估计（未测得共同歌曲终点，可能包含 C 段/预告）")
        elif ranges.ed_source == "av" and ranges.ed_range is not None:
            lines.append("       ED 终点由跨集音频测得")
        if ranges.write is not None:
            op, ed = ranges.write
            if op is not None and ed is not None:
                lines.append(f"       将写入区间：op_range {list(op)}，ed_range {list(ed)}")
            elif op is not None:
                lines.append(
                    f"       将写入单侧区间：op_range {list(op)}（本集未检出共同 ED，ed_range 保持为空）"
                )
            elif ed is not None:
                lines.append(
                    f"       将写入单侧区间：ed_range {list(ed)}（本集未检出共同 OP，op_range 保持为空）"
                )
        else:
            lines.append(f"       不写区间：{ranges.note}")
        if item.pair.ignored_srts:
            lines.append(
                "       忽略的候选字幕：" + "、".join(p.name for p in item.pair.ignored_srts)
            )
        if item.invalidates_outputs:
            lines.append(
                f"       提示：写入区间会改变 E{item.number:02d} 的配置切片，"
                "它已有的 ingest/timeline/audio/render 产物会失效重跑"
            )
    for title, skipped in (
        ("已登记跳过", plan.registered),
        ("集号无法确定跳过", plan.ambiguous),
        ("字幕读取失败跳过", plan.failed),
    ):
        if skipped:
            lines.append(f"{title}：")
            lines.extend(f"  {entry.path.name}：{entry.reason}" for entry in skipped)
    for title, paths in (
        ("非正片跳过", plan.extras),
        ("未配对视频", plan.unpaired_videos),
        ("未配对字幕", plan.unpaired_srts),
    ):
        if paths:
            lines.append(f"{title}：")
            lines.extend(f"  {path.name}" for path in paths)
    return lines
