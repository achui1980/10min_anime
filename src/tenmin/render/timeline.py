"""时间轴重算。全是纯函数。

普通基准画面保留 clip.start 的 anchor 起点，时长按配音/clip 比例分配。
唯一定位且获本节点同集选片授权的原声留白，仅在实际静音窗替换为连续引用源片；
窗外映射与次序仍来自基准画面，原始剧本和配音不修改。
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from tenmin.config import DEFAULT_RENDER, RenderConfig
from tenmin.intervals import merge_intervals
from tenmin.models import (
    Beat,
    Clip,
    DialogueTrack,
    HoldWindow,
    Script,
    SubtitleCue,
    Timeline,
    TimelineSegment,
    VoiceChunk,
    VoiceTrack,
)
from tenmin.render.chunks import assign_holds, split_sentences
from tenmin.render.ffmpeg import run as run_ffmpeg
from tenmin.script.budget import narration_chars

# 画面与音频总时长的容忍差。超过就报 warning，不报错。
DRIFT_TOLERANCE = DEFAULT_RENDER.drift_tolerance
HOLD_MIN_COVERAGE = 0.70
HOLD_EDGE_TOLERANCE = 0.25


def source_intervals(
    segments: list[TimelineSegment], start: float, end: float
) -> list[tuple[float, float]]:
    """Map a timeline window onto the actual played source pieces."""
    intervals: list[tuple[float, float]] = []
    for seg in segments:
        lo, hi = max(start, seg.timeline_start), min(end, seg.timeline_end)
        if hi <= lo or seg.timeline_end <= seg.timeline_start:
            continue
        ratio = (seg.source_end - seg.source_start) / (seg.timeline_end - seg.timeline_start)
        intervals.append((seg.source_start + (lo - seg.timeline_start) * ratio,
                          seg.source_start + (hi - seg.timeline_start) * ratio))
    return intervals


def hold_coverage(intervals: list[tuple[float, float]], start: float, end: float) -> float:
    """Fraction of the quoted source interval actually played (no tolerance padding)."""
    if end <= start:
        return 0.0
    return sum(max(0, min(hi, end) - max(lo, start))
               for lo, hi in merge_intervals(intervals)) / (end - start)


def align_to_frame(seconds: float, frame_rate: float | None) -> float:
    """把秒数吸附到最近的帧边界。frame_rate 为 None（帧率未知）时原样返回。

    为什么要对齐：ffmpeg 的 trim 只能按帧切，`trim=start=100.000:end=120.000` 实际
    留下的是 `[ceil(100×fps), ceil(120×fps))` 那些帧，段时长与声明值差最多一帧
    （23.976fps → 41.7ms）。不对齐的话 timeline.json 里记的数字与 ffmpeg 真正用的
    数字不是一回事，而每段的差随机正负，累起来就是「成片时长与 total_seconds 差
    零点几秒」（真实 E02 修前 0.062 秒 = 1.5 帧）。对齐之后段时长恒为整数个帧，
    声明值与实测值就对得上了。

    取**最近**的帧而不是向上/向下取整：偏差上界是半帧而不是一帧，且不会把 clip
    的起点系统性地往后推。

    已知局限（刻意不处理）：这里假设帧落在 `k/fps` 上，而真实源片的视频轨可能有
    非零 start_time（实测 work/saijo 的 mp4 是 0.021333 秒，正好约半帧），那时真实
    帧格在 `start_time + k/fps`。**这不影响每段的帧数**（长度恰好 N/fps 的区间里
    永远正好装 N 个帧格，不管相位），只影响「边界落在两帧中间还是正好压在一帧上」：
    压在帧上时 `%.3f` 的四舍五入（±0.5ms）有可能把首/尾那一帧多算或少算一个，也就
    退回对齐之前的行为。要彻底消掉得把相位也探出来记进产物，收益（最多一帧）不值得
    再加一个字段与一次探测。drift 检查是这件事的兜底。
    """
    if frame_rate is None:
        return seconds
    return math.floor(seconds * frame_rate + 0.5) / frame_rate


_DISPLAY_STOPS = "，、；,;"
_PAUSE_MARKER = re.compile(r"silence_(start|end):\s*([0-9.]+)")
# 实测 saijo E02 / akujo E11 的安全切点距停顿边缘最多约 0.223s；
# 浴室句的危险切点距离两侧停顿均约 0.68s。容差只用于验收，绝不吸附时间轴。
_PAUSE_EDGE_TOLERANCE = 0.25


def detect_voice_pauses(path: Path, *, ffmpeg: str = "ffmpeg") -> list[tuple[float, float]]:
    """一次读取缓存 voice 音频，找出长于 0.12s 且低于 -30dB 的停顿（相对 chunk）。"""
    stderr = run_ffmpeg(
        [
            "-hide_banner", "-i", str(path), "-af", "silencedetect=noise=-30dB:d=0.12",
            "-f", "null", "-",
        ],
        ffmpeg=ffmpeg, timeout=60,
    )
    marks = [(kind, float(value)) for kind, value in _PAUSE_MARKER.findall(stderr)]
    return [
        (value, marks[index + 1][1])
        for index, (kind, value) in enumerate(marks[:-1])
        if kind == "start" and marks[index + 1][0] == "end"
    ]


def _split_display(
    text: str, cap: int, min_seconds: float, duration: float, *,
    pauses: list[tuple[float, float]] | None = None, offset: float = 0.0,
) -> list[str]:
    """优先较后的自然断点，失败则回溯；给了停顿证据时还须与音频吻合。"""
    if len(text) <= cap:
        return [text]
    total_weight = narration_chars(text)
    if total_weight <= 0:
        return [text]

    def eligible(piece: str) -> bool:
        return sum(ch.isalnum() for ch in piece) > 2 and (
            duration * narration_chars(piece) / total_weight >= min_seconds
        )

    def choose(position: int) -> list[str] | None:
        rest = text[position:]
        if len(rest) <= cap:
            return [rest] if eligible(rest) else None
        lower = max(1, int(cap * 0.6))
        for cut in range(min(cap, len(rest) - 1), lower - 1, -1):
            if rest[cut - 1] not in _DISPLAY_STOPS:
                continue
            piece = rest[:cut]
            if not eligible(piece):
                continue
            boundary = position + cut
            predicted = offset + duration * narration_chars(text[:boundary]) / total_weight
            if pauses is not None and not any(
                start - _PAUSE_EDGE_TOLERANCE <= predicted <= end + _PAUSE_EDGE_TOLERANCE
                for start, end in pauses
            ):
                continue
            following = choose(boundary)
            if following is not None:
                return [piece, *following]
        return None

    return choose(0) or [text]


def sentence_cues(
    chunk: VoiceChunk, start: float, *, cfg: RenderConfig = DEFAULT_RENDER,
    pauses: list[tuple[float, float]] | None = None,
) -> list[SubtitleCue]:
    """把一个 chunk 的字幕按句切开，按字数比例分配 chunk.duration。

    pauses 是 chunk 内相对音频起点的静音窗；None 保留直接调用的纯文本拆分行为，
    空列表表示已经查过但没有可信静音，因而不得新增软拆显示 cue。

    一个 chunk 常常是好几句话拼起来一次性合成的（省 TTS 调用次数），
    但字幕不能整段话挂几十秒不动——观众读完第一句时，画面上该已经是第二句了。
    没有逐句的真实音频时长，只能按字数比例估算，这是唯一可行的近似。

    这个估算有多准（实测，不是推理）：拿真 Edge TTS 把 10 集的每一句单独合成
    一遍（359 段），归一化掉逐句合成多出来的静音之后，跟这里的字数比例结果对比 244 个
    句边界 —— 时刻误差 p50 0.365 秒、p90 0.817 秒、max 1.615 秒，>1 秒的 13 个。
    要彻底消掉它得消费 edge-tts 的 SentenceBoundary 元数据（`Communicate.save(音频,
    元数据)` 免费给，实测切句结果与 split_sentences 逐句吻合），但那要改 voice 阶段的
    产物契约（多一个元数据文件、VoiceChunk 加字段、存量 chunk 没有元数据要有退路），
    属于一个独立专项，不在本次范围内。

    **相邻 cue 刻意共享精确边界，不插间隙**。ASS 的时间戳只有厘秒精度，
    理论上两条恰好相接的 cue 可能舍入到同一个值、或极短 cue 舍入成零长度。实测 10 集
    已生成的 .ass 共 362 条 Dialogue：`end == start` 0 条、`end < start` 0 条、相邻
    重叠 0 条，298 对相邻 cue 在厘秒级恰好首尾相接（libass 正常处理）。零长度在结构上
    也够不到：cue 时长 ≈ 句字数 × (chunk 时长 / chunk 字数)，而 render/tts.py 的时长
    体检把后者压在 ≈0.11 秒/字以上，所以一个字的句子也有 11 厘秒。
    反过来，插 20–40ms 间隙会让这 298 处**每一处**都多一次字幕闪断，那是真实存在的
    观感损失，换来的是一个测不到的问题。
    """
    base = split_sentences(chunk.text)
    total_weight = sum(narration_chars(sentence) for sentence in base)
    sentences: list[str] = []
    elapsed_weight = 0
    for sentence in base:
        weight = narration_chars(sentence)
        sentences.extend(_split_display(
            sentence, cfg.subtitle_soft_max_chars, cfg.subtitle_min_seconds,
            chunk.duration * weight / max(1, total_weight),
            pauses=pauses,
            offset=chunk.duration * elapsed_weight / max(1, total_weight),
        ))
        elapsed_weight += weight
    if not sentences:
        return [SubtitleCue(start=start, end=start + chunk.duration, text=chunk.text)]
    if len(sentences) == 1:
        return [SubtitleCue(start=start, end=start + chunk.duration, text=sentences[0])]

    weights = [narration_chars(sentence) for sentence in sentences]
    total_weight = sum(weights)
    if total_weight <= 0:
        weights = [1] * len(sentences)
        total_weight = len(sentences)

    cues: list[SubtitleCue] = []
    cursor = start
    for sentence, weight in zip(sentences, weights, strict=True):
        duration = chunk.duration * weight / total_weight
        cues.append(SubtitleCue(start=cursor, end=cursor + duration, text=sentence))
        cursor += duration
    # 累积浮点误差可能让最后一句结束时刻偏离 chunk 边界，钳死到精确值
    cues[-1].end = start + chunk.duration
    return cues


def beat_audio_seconds(chunks: list[VoiceChunk]) -> float:
    """本 beat 的音频总时长。含 hold 静音——静音期间也得有画面。"""
    return sum(chunk.duration + chunk.hold_after for chunk in chunks)


def clip_seconds(clips: Iterable[Clip]) -> float:
    """这些 clip 的总时长。ratio 的分母只能有一处算法。"""
    return sum(clip.duration for clip in clips)


def beat_clip_seconds(beat: Beat) -> float:
    """本 beat **声明**的画面总时长（含那些会被 usable_clips 丢掉的 clip）。"""
    return clip_seconds(beat.clips)


def scale_ratio(audio_seconds: float, clip_seconds: float) -> float:
    if clip_seconds <= 0:
        return 0.0
    return audio_seconds / clip_seconds


def usable_clips(
    beat: Beat, source_duration: float
) -> tuple[list[Clip], list[str]]:
    """挑出「起点本身合法」的 clip，返回 (能用的, warnings)。

    这一遍刻意只查**跟 ratio 无关**的条件，因为 ratio 是拿这些 clip 的时长算出来的：
    一条坏 clip 不该改变它兄弟的缩放倍率。原来是边算边查，于是

    - `start=NaN`（人工改坏 script.json）→ beat_clip_seconds 变成 NaN → ratio 变成
      NaN → **整个 beat 的每一段**都算不出终点，一条不剩；
    - 起点越界的 clip 虽然被丢掉，它的时长仍然算进了 clip_seconds → 幸存的那条被
      按偏小的 ratio 缩放，画面比旁白短一截（实测：真实 E02 的 script 配 900 秒源片，
      画面 143 秒 vs 旁白 214 秒）。

    过滤之后 ratio 只按真的会出画面的 clip 算，上面两条都不成立：坏 clip 只影响自己，
    幸存的 clip 会被拉长到撑满这个 beat 的旁白时长（代价是镜头更慢，但**不失同步**，
    而且丢弃本身已经报了 warning）。
    """
    kept: list[Clip] = []
    warnings: list[str] = []
    for clip in beat.clips:
        # 负数会原样变成 `trim=start=-3.000`（ffmpeg 把它当 0 之前，等于静默改了这一段
        # 的内容），NaN 则**两道**边界比较都为 False，一路漏到 JSON 里变成非法字面量
        # `NaN`。两者都只可能来自人工编辑 script.json —— validate.py 按
        # DialogueTrack.duration 查过 [0, 片长]，但它管不到人手改的那一版。
        if not (math.isfinite(clip.start) and clip.start >= 0):
            warnings.append(
                f"beat {beat.id} 的 clip 起点 {clip.start} 不是 [0, 片长) 里的秒数，"
                "已丢弃该段（人工改过 script.json？）"
            )
            continue
        if clip.start >= source_duration:
            warnings.append(
                f"beat {beat.id} 的 clip 起点 {clip.start:.1f}s 超出源片长 "
                f"{source_duration:.1f}s，已丢弃该段"
            )
            continue
        if not (math.isfinite(clip.duration) and clip.duration > 0):
            warnings.append(
                f"beat {beat.id} 的 clip {clip.start:.1f}s 时长是 {clip.duration}，"
                "已丢弃该段（人工改过 script.json？）"
            )
            continue
        kept.append(clip)
    return kept, warnings


def chunks_by_beat(track: VoiceTrack) -> dict[str, list[VoiceChunk]]:
    grouped: dict[str, list[VoiceChunk]] = {}
    for chunk in track.chunks:
        grouped.setdefault(chunk.beat_id, []).append(chunk)
    return grouped


def _chunk_holds(
    script: Script, track: VoiceTrack, cfg: RenderConfig
) -> dict[int, tuple[list[int], str | None]]:
    """Reconstruct hold identity from sentence boundaries and original chunk order."""
    result: dict[int, tuple[list[int], str | None]] = {}
    for beat in script.beats:
        sentences = split_sentences(beat.narration)
        if not sentences:
            continue
        assigned = assign_holds(sentences, beat.audio.holds, rate=cfg.rate)
        owners: dict[int, list[int]] = {}
        for index, item in enumerate(beat.audio.holds):
            boundary = next(iter(assign_holds(sentences, [item], rate=cfg.rate)))
            owners.setdefault(boundary, []).append(index)
        cursor = 0
        indices = [i for i, chunk in enumerate(track.chunks) if chunk.beat_id == beat.id]
        for global_index in indices:
            chunk = track.chunks[global_index]
            begin = cursor
            while cursor < len(sentences) and "".join(sentences[begin:cursor + 1]) != chunk.text:
                cursor += 1
            if cursor == len(sentences):
                result[global_index] = ([], "chunk 文本与剧本句界不符")
                continue
            cursor += 1
            boundary = cursor - 1
            group = owners.get(boundary, [])
            expected = assigned.get(boundary, 0.0)
            hidden = any(owners.get(k) for k in range(begin, boundary))
            error = ("chunk 跳过了中间留白边界" if hidden else
                     "合并的留白身份不唯一" if len(group) > 1 else
                     "留白身份或时长不一致" if abs(chunk.hold_after - expected) > 0.001 or
                     (chunk.hold_after > 0 and not group) else None)
            result[global_index] = (group, error)
    for i, chunk in enumerate(track.chunks):
        if chunk.hold_after > 0 and i not in result:
            result[i] = ([], "找不到该配音 chunk 的留白身份")
    return result


@dataclass(frozen=True)
class _HoldAlignment:
    """Original chunk identity and the continuous source span for its working silence."""

    chunk_index: int
    hold_index: int
    source_start: float
    source_end: float


def _directional_frame_count(seconds: float, fps: float, *, up: bool) -> int:
    """Round directionally, correcting only integer-adjacent machine roundoff.

    Seconds representation and multiplication can each contribute roundoff;
    two ULPs of the product cover that noise, not a media-time tolerance.
    Genuine off-grid values still round in the requested direction.
    """
    frames = seconds * fps
    nearest = round(frames)
    if abs(frames - nearest) <= 2 * math.ulp(frames):
        return nearest
    return math.ceil(frames) if up else math.floor(frames)


def _plan_hold_alignments(
    script: Script, original: VoiceTrack, dialogue: DialogueTrack,
    source_duration: float, *, frame_rate: float | None, cfg: RenderConfig,
) -> tuple[dict[int, _HoldAlignment], dict[int, str], list[str]]:
    """Plan without mutating inputs or using proportionally scaled clip bounds.

    Each quote must fit one valid, same-beat, same-episode selected clip. With
    known fps, quote bounds round outward and the clip/video intersection rounds
    inward. Work in frame counts so spare silence also has frame-aligned bounds.
    Prefer the original silence length (rounded up), then as much spare silence
    as authorization allows. Start at the quote unless the end forces a shift
    back. Ties across clips choose the earliest source span deterministically.
    """
    from tenmin.script.validate import locate_hold_line

    if frame_rate is not None and (not math.isfinite(frame_rate) or frame_rate <= 0):
        raise ValueError("帧率必须是有限正数")

    plans: dict[int, _HoldAlignment] = {}
    rejected: dict[int, str] = {}
    warnings: list[str] = []
    identities = _chunk_holds(script, original, cfg)
    by_id = {beat.id: beat for beat in script.beats}
    ordered_indices = [i for beat in script.beats for i, chunk in enumerate(original.chunks)
                       if chunk.beat_id == beat.id]
    order_ok = ordered_indices == list(range(len(original.chunks)))
    for i, chunk in enumerate(original.chunks):
        prefix = f"beat {chunk.beat_id} 留白已撤销："
        if not math.isfinite(chunk.hold_after):
            rejected[i] = prefix + "原始留白时长不是有限秒数"
            continue
        if chunk.hold_after <= 0:
            continue
        owners, error = identities.get(i, ([], "找不到留白身份"))
        beat = by_id.get(chunk.beat_id)
        if error or len(owners) != 1 or beat is None:
            rejected[i] = prefix + (error or "留白身份不唯一")
            continue
        if not order_ok:
            rejected[i] = prefix + "配音 chunk 顺序与时间轴不一致"
            continue
        if dialogue.episode != original.episode:
            rejected[i] = prefix + "对白轨与配音集号不一致"
            continue
        hold_index = owners[0]
        quote = beat.audio.holds[hold_index].quote
        located = locate_hold_line({dialogue.episode: dialogue}, [original.episode], quote)
        if located is None:
            rejected[i] = prefix + f"「{quote}」同集原声无法唯一定位"
            continue
        _, line = located
        if not (math.isfinite(source_duration) and source_duration > 0 and
                math.isfinite(line.start) and math.isfinite(line.end) and
                0 <= line.start < line.end <= source_duration):
            rejected[i] = prefix + f"「{quote}」对白不在真实视频范围内"
            continue

        quote_start, quote_end = line.start, line.end
        desired = chunk.hold_after
        if frame_rate is not None:
            quote_start = _directional_frame_count(quote_start, frame_rate, up=False)
            quote_end = _directional_frame_count(quote_end, frame_rate, up=True)
            desired = _directional_frame_count(desired, frame_rate, up=True)
        candidates: list[tuple[float, float]] = []
        for clip in beat.clips:
            if not (clip.episode == original.episode and
                    math.isfinite(clip.start) and math.isfinite(clip.end) and
                    0 <= clip.start < clip.end):
                continue
            lo, hi = clip.start, min(clip.end, source_duration)
            if frame_rate is not None:
                lo = _directional_frame_count(lo, frame_rate, up=True)
                hi = _directional_frame_count(hi, frame_rate, up=False)
            if not (lo <= quote_start < quote_end <= hi):
                continue
            length = min(max(desired, quote_end - quote_start), hi - lo)
            start = min(quote_start, hi - length)
            candidates.append((start, start + length))
        if not candidates:
            rejected[i] = prefix + f"「{quote}」完整对白及帧边界不在本节点同集 clip 授权内"
            continue
        start, end = min(candidates, key=lambda span: (-(span[1] - span[0]), span[0]))
        if frame_rate is not None:
            start, end = start / frame_rate, end / frame_rate
        plans[i] = _HoldAlignment(i, hold_index, start, end)
        seconds = end - start
        if not math.isclose(seconds, chunk.hold_after, rel_tol=0, abs_tol=1e-9):
            warnings.append(
                f"beat {beat.id} 留白「{quote}」时长调整："
                f"{chunk.hold_after:.3f}s → {seconds:.3f}s（完整对白及授权帧边界）"
            )
    return plans, rejected, warnings


def _build_once(
    script: Script,
    track: VoiceTrack,
    source_duration: float,
    *,
    frame_rate: float | None = None,
    cfg: RenderConfig = DEFAULT_RENDER,
    pause_evidence: dict[int, list[tuple[float, float]]] | None = None,
    segment_episodes: list[int] | None = None,
    exact_beat_ids: set[str] | None = None,
) -> tuple[Timeline, list[str]]:
    """按 beat 逐段重算画面时长，产出成片时间轴。

    **一个 beat 只要有 chunk，就必须至少产出一段画面**，否则抛 ValueError。理由：
    音频游标（字幕与旁白落点的唯一驱动）在 clip 检查**之前**就推进了 —— 它必须
    这么推，因为旁白已经合成出来了、占着这段时间。所以一个「有旁白、没画面」的
    beat 会让音频保住时间而画面没有输出，**此后每一段画面都相对旁白整体前移**，
    全片失同步。这不是「尾部少一点画面」，是从那个 beat 起内容全部对错。

    为什么是硬失败而不是本项目惯用的「降级 + warning」：

    - 触发条件本身就是「源片跟剧本对不上」，不是「稿子写得不够好」。实测（真实
      saijo E02 的 script.json + voice.json）把 source_duration 从 1509.97 压到
      900 秒，climax 与 outro 两个 beat 的全部 clip 都落在片长之外，画面比旁白
      少 71.4 秒 —— 真因是「配的 video 不是这一集/被截断了」，唯一有用的动作是
      去修 project.yaml 或换源片，而不是接受一份错位的成片。
    - 降级出来的东西没有价值：填黑场能救回同步，但那个 beat 的旁白就对着黑屏讲，
      而且**同一个原因**还会让相邻 beat 的 clip 被「钳到片尾」，内容照样错。
    - script/validate.py 对**同一个条件**（「某个节点的 clip 全灭」）已经是硬失败
      （见那边 `if not kept` 的长注释）。那道闸按 DialogueTrack.duration（字幕末尾）
      判，这里按**视频**片长判，两者对不上时就漏到这一层 —— 语义上是同一道闸的
      下半段，行为该一致。
    - 代价很小：timeline 是纯计算，贵的 LLM 与 TTS 产物都已经落盘，改完
      project.yaml 跑 `--from timeline` 就继续。

    仍然降级的是**同一个 beat 里丢掉部分 clip**（剩下的还撑得住这段时长）与
    「beat 压根没有 chunk」（音频与画面同时跳过，不会失同步）—— 那两条都不失同步。
    """
    grouped = chunks_by_beat(track)
    segments: list[TimelineSegment] = []
    subtitles: list[SubtitleCue] = []
    offsets: list[float] = []
    warnings: list[str] = []
    audio_cursor = 0.0
    picture_cursor = 0.0

    for beat in script.beats:
        chunks = grouped.get(beat.id, [])
        if not chunks:
            warnings.append(f"beat {beat.id} 没有配音 chunk，已跳过")
            continue

        # 音频游标：字幕与旁白落点都由它驱动
        for chunk in chunks:
            offsets.append(audio_cursor)
            subtitles.extend(sentence_cues(
                chunk, audio_cursor, cfg=cfg,
                pauses=None if pause_evidence is None else pause_evidence.get(id(chunk), []),
            ))
            audio_cursor += chunk.duration + chunk.hold_after

        audio_seconds = beat_audio_seconds(chunks)
        # 先筛掉起点不合法的 clip，再拿**剩下的**算 ratio（理由见 usable_clips）。
        # clip 总时长为 0（clips 为空、或全被筛掉）时 ratio 是 0，于是下面每条 clip 都会
        # 缩放成零长被丢掉，最后由 beat 级的那道闸统一报错 —— 刻意不在这里提前 continue，
        # 免得同一个失同步条件有两条出口、两套消息。
        clips, clip_warnings = usable_clips(beat, source_duration)
        warnings.extend(clip_warnings)
        beat_warnings = list(clip_warnings)
        ratio = scale_ratio(audio_seconds, clip_seconds(clips))
        emitted = 0
        exact = exact_beat_ids is not None and beat.id in exact_beat_ids
        beat_picture_start = picture_cursor
        declared_cursor = 0.0
        target_cursor = 0.0
        for clip_index, clip in enumerate(clips):
            source_start = align_to_frame(clip.start, frame_rate)
            if exact:
                # Allocate from cumulative targets, including sub-frame pieces.
                # MP3 endpoints are real seconds, not a video-frame grid. The
                # final target closes exactly at the working audio span.
                declared_cursor += clip.duration
                target_end = (audio_seconds if clip_index == len(clips) - 1 else
                              declared_cursor * ratio)
                source_end = source_start + (target_end - target_cursor)
                target_cursor = target_end
            else:
                source_end = align_to_frame(source_start + clip.duration * ratio, frame_rate)
            if source_end > source_duration:
                if exact:
                    raise ValueError(
                        f"beat {beat.id} 对齐基准画面超出源片长，无法覆盖真实配音跨度"
                    )
                message = (
                    f"beat {beat.id} 的 clip {clip.start:.1f}s 延长到 {source_end:.1f}s "
                    f"超出源片长 {source_duration:.1f}s，已钳到片尾"
                )
                warnings.append(message)
                beat_warnings.append(message)
                # 钳到片尾的这个值刻意**不**再对齐：片尾之后没有下一帧可选，
                # 而往回退一帧会凭空丢掉最后那点画面。
                source_end = source_duration
            if source_end <= source_start:
                message = (
                    f"beat {beat.id} 的 clip {clip.start:.1f}s 缩放后时长为 0，已丢弃该段"
                )
                warnings.append(message)
                beat_warnings.append(message)
                continue
            length = source_end - source_start
            picture_end = beat_picture_start + target_cursor if exact else picture_cursor + length
            segments.append(
                TimelineSegment(
                    beat_id=beat.id,
                    source_start=source_start,
                    source_end=source_end,
                    timeline_start=picture_cursor,
                    timeline_end=picture_end,
                )
            )
            if segment_episodes is not None:
                segment_episodes.append(clip.episode)
            picture_cursor = picture_end
            emitted += 1

        if emitted == 0:
            # warnings 在抛异常时是拿不到的（调用方只看得到异常消息），所以把这个
            # beat 自己那几条**拼进消息里** —— 它们才是「为什么一段都没有」的答案。
            detail = "\n".join(f"  - {w}" for w in beat_warnings) or "  - （这个节点没有 clip）"
            raise ValueError(
                f"beat {beat.id} 有 {audio_seconds:.1f}s 旁白却一段画面都没有。"
                f"这会让这个节点之后的画面全部相对旁白前移、整片失同步，"
                f"所以这里直接拦掉。逐条原因：\n{detail}\n"
                f"源片是不是配错集数／被截断了？（project.yaml 的 episodes[].video）"
                f"要么改 03_script/ 里这个节点的 clip 时间戳，再跑 --from timeline。"
            )

    # 这道检查在健康数据上**近乎恒真**（画面长度是从音频长度按 ratio 推出来的，两个
    # 游标按构造必然吻合，实测 10 集残余舍入 ±0.002 秒），它真正的作用是兜住两条降级
    # 路径：clip 被「钳到片尾」而缩短，以及帧对齐带来的半帧级抖动。所以它留着，但
    # 容忍度必须可配（原来写死 0.5）。
    if abs(picture_cursor - audio_cursor) > cfg.drift_tolerance:
        warnings.append(
            f"画面总时长 {picture_cursor:.1f}s 与音频总时长 {audio_cursor:.1f}s "
            f"相差超过 {cfg.drift_tolerance}s，成片尾部会有画面缺失或黑屏，"
            "请检查 timeline.json"
        )

    timeline = Timeline(
        episode=track.episode,
        segments=segments,
        subtitles=subtitles,
        narration_offsets=offsets,
        total_seconds=audio_cursor,
        frame_rate=frame_rate,
    )
    return timeline, warnings


def _align_hold_segments(
    timeline: Timeline, segment_episodes: list[int], track: VoiceTrack,
    alignments: dict[int, _HoldAlignment],
) -> tuple[Timeline, list[int], dict[int, str]]:
    """Replace only complete, same-beat silence windows; preserve outside mappings.

    Source spans come from the authorized planner. Output boundaries follow
    actual MP3 offsets without snapping narration. Failed windows leave their
    baseline untouched and are removed by the caller before rebuilding.
    """
    result = timeline.model_copy(deep=True)
    episodes = list(segment_episodes)
    if len(episodes) != len(result.segments):
        raise ValueError("画面片段与集号 sidecar 数量不一致")
    rejected: dict[int, str] = {}
    for index, plan in sorted(alignments.items()):
        chunk = track.chunks[index]
        if chunk.hold_after <= 0:
            continue
        reason = f"beat {chunk.beat_id} 留白已撤销：静音窗无法完整替换同节点同集画面"
        if index >= len(timeline.narration_offsets):
            rejected[index] = reason
            continue
        begin = timeline.narration_offsets[index] + chunk.duration
        end = begin + chunk.hold_after
        touched = [(seg, ep) for seg, ep in zip(result.segments, episodes, strict=True)
                   if seg.timeline_start < end and seg.timeline_end > begin]
        cursor = begin
        valid = math.isclose(plan.source_end - plan.source_start, chunk.hold_after,
                             rel_tol=0, abs_tol=1e-9)
        for seg, ep in touched:
            lo, hi = max(begin, seg.timeline_start), min(end, seg.timeline_end)
            valid = valid and ep == track.episode and seg.beat_id == chunk.beat_id
            valid = valid and math.isclose(lo, cursor, rel_tol=0, abs_tol=1e-9)
            cursor = hi
        if not valid or not touched or not math.isclose(cursor, end, rel_tol=0, abs_tol=1e-9):
            rejected[index] = reason
            continue
        played = source_intervals([seg for seg, _ in touched], begin, end)
        source_cursor = plan.source_start
        unchanged = True
        for (lo, hi), (seg, _) in zip(played, touched, strict=True):
            unchanged = unchanged and math.isclose(lo, source_cursor, rel_tol=0, abs_tol=1e-9)
            unchanged = unchanged and math.isclose(
                seg.source_end - seg.source_start, seg.timeline_end - seg.timeline_start,
                rel_tol=0, abs_tol=1e-9,
            )
            source_cursor = hi
        if unchanged and math.isclose(source_cursor, plan.source_end, rel_tol=0, abs_tol=1e-9):
            continue

        segments: list[TimelineSegment] = []
        sidecar: list[int] = []
        inserted = False
        for seg, ep in zip(result.segments, episodes, strict=True):
            if seg.timeline_end <= begin or seg.timeline_start >= end:
                segments.append(seg)
                sidecar.append(ep)
                continue
            # Clip the original mapping at real silence endpoints; no source
            # rescaling or rounding outside the replacement is allowed.
            if seg.timeline_start < begin:
                lo, hi = source_intervals([seg], seg.timeline_start, begin)[0]
                segments.append(TimelineSegment(
                    beat_id=seg.beat_id, source_start=lo, source_end=hi,
                    timeline_start=seg.timeline_start, timeline_end=begin,
                ))
                sidecar.append(ep)
            if not inserted:
                segments.append(TimelineSegment(
                    beat_id=chunk.beat_id, source_start=plan.source_start,
                    source_end=plan.source_end, timeline_start=begin, timeline_end=end,
                ))
                sidecar.append(track.episode)
                inserted = True
            if seg.timeline_end > end:
                lo, hi = source_intervals([seg], end, seg.timeline_end)[0]
                segments.append(TimelineSegment(
                    beat_id=seg.beat_id, source_start=lo, source_end=hi,
                    timeline_start=end, timeline_end=seg.timeline_end,
                ))
                sidecar.append(ep)
        result.segments = segments
        episodes = sidecar
    return result, episodes, rejected


def _assess_holds(
    script: Script, original: VoiceTrack, working: VoiceTrack,
    dialogue: DialogueTrack, timeline: Timeline, cfg: RenderConfig,
    segment_episodes: list[int],
) -> tuple[list[HoldWindow], dict[int, str]]:
    from tenmin.script.validate import locate_hold_line

    by_id = {beat.id: beat for beat in script.beats}
    identities = _chunk_holds(script, original, cfg)
    windows: list[HoldWindow] = []
    rejected: dict[int, str] = {}
    # The offsets follow beat order, not necessarily the order of track.chunks.
    ordered_indices = [i for beat in script.beats for i, chunk in enumerate(working.chunks)
                       if chunk.beat_id == beat.id]
    # render.audio pairs these offsets with track.chunks in original order.
    # If the two orders disagree, even a correctly reconstructed hold would
    # refer to the wrong chunk's audio; no such window can be trusted.
    if ordered_indices != list(range(len(working.chunks))):
        return [], {
            i: (f"beat {chunk.beat_id} 孤立留白已撤销：找不到该配音 chunk 的节点"
                if chunk.beat_id not in by_id else
                f"beat {chunk.beat_id} 配音 chunk 顺序与时间轴不一致，留白已撤销")
            for i, chunk in enumerate(working.chunks) if chunk.hold_after > 0
        }
    offsets = dict(zip(ordered_indices, timeline.narration_offsets, strict=False))
    voice_intervals = [
        (offsets[i], offsets[i] + working.chunks[i].duration)
        for i in ordered_indices if i in offsets
    ]
    for i, chunk in enumerate(working.chunks):
        if chunk.hold_after <= 0:
            continue
        owners, error = identities.get(i, ([], "找不到留白身份"))
        beat = by_id.get(chunk.beat_id)
        if error or len(owners) != 1 or i not in offsets or beat is None:
            rejected[i] = f"beat {chunk.beat_id} 合并/孤立留白已撤销：{error or '数量不唯一'}"
            continue
        index = owners[0]
        quote = beat.audio.holds[index].quote
        located = locate_hold_line({dialogue.episode: dialogue}, [working.episode], quote)
        if located is None:
            rejected[i] = f"beat {chunk.beat_id} 留白「{quote}」同集原声无法定位，已撤销"
            continue
        _, line = located
        begin = offsets[i] + chunk.duration
        end = begin + chunk.hold_after
        touched = [(seg, ep) for seg, ep in
                   zip(timeline.segments, segment_episodes, strict=True)
                   if seg.timeline_start < end and seg.timeline_end > begin]
        played = source_intervals([seg for seg, _ in touched], begin, end)
        source_ok = bool(touched) and all(ep == working.episode and
                                           seg.beat_id == beat.id for seg, ep in touched)
        continuous = len(played) == 1 or all(
            abs(played[k][1] - played[k + 1][0]) <= 1e-6
            for k in range(len(played) - 1))
        if (not source_ok or not played or not continuous or
                any(begin < b and end > a for j, (a, b) in enumerate(voice_intervals)
                    if ordered_indices[j] != i) or
                hold_coverage(played, line.start, line.end) < HOLD_MIN_COVERAGE):
            rejected[i] = (
                f"beat {chunk.beat_id} 留白「{quote}」静音窗内原声覆盖不足/串音/跨集，已撤销"
            )
            continue
        if (min(lo for lo, _ in played) > line.start + HOLD_EDGE_TOLERANCE or
                max(hi for _, hi in played) < line.end - HOLD_EDGE_TOLERANCE):
            rejected[i] = f"beat {chunk.beat_id} 留白「{quote}」原声端点偏差过大，已撤销"
            continue
        windows.append(HoldWindow(beat_id=beat.id, hold_index=index, quote=quote,
                                  episode=working.episode, source_start=line.start,
                                  source_end=line.end, start=begin, end=end))
    return windows, rejected


def build_timeline(
    script: Script, track: VoiceTrack, source_duration: float, *,
    dialogue: DialogueTrack | None = None, frame_rate: float | None = None,
    cfg: RenderConfig = DEFAULT_RENDER,
    pause_evidence: dict[int, list[tuple[float, float]]] | None = None,
) -> tuple[Timeline, list[str]]:
    """Build a timeline; with dialogue, align and verify authorized silence."""
    if dialogue is None:
        return _build_once(script, track, source_duration, frame_rate=frame_rate,
                           cfg=cfg, pause_evidence=pause_evidence)
    if dialogue.episode != track.episode:
        raise ValueError(f"对白轨集号 {dialogue.episode} 与配音集号 {track.episode} 不一致")
    plans, planning_rejected, _ = _plan_hold_alignments(
        script, track, dialogue, source_duration, frame_rate=frame_rate, cfg=cfg,
    )
    working = track.model_copy(deep=True)
    working_pauses = None if pause_evidence is None else {
        id(copy): pause_evidence.get(id(original), [])
        for original, copy in zip(track.chunks, working.chunks, strict=True)
    }
    removed = [reason for _, reason in sorted(planning_rejected.items())]
    for index in planning_rejected:
        working.chunks[index].hold_after = 0.0
    for index, plan in plans.items():
        working.chunks[index].hold_after = plan.source_end - plan.source_start
    for _ in range(1 + sum(c.hold_after > 0 for c in track.chunks)):
        episodes: list[int] = []
        timeline, warnings = _build_once(script, working, source_duration,
                                         frame_rate=frame_rate, cfg=cfg,
                                          pause_evidence=working_pauses,
                                          segment_episodes=episodes,
                                          exact_beat_ids={working.chunks[i].beat_id for i in plans})
        timeline, episodes, replacement_rejected = _align_hold_segments(
            timeline, episodes, working, plans,
        )
        windows, rejected = _assess_holds(script, track, working, dialogue,
                                          timeline, cfg, episodes)
        rejected.update(replacement_rejected)
        for index, reason in sorted(rejected.items()):
            working.chunks[index].hold_after = 0.0
            plans.pop(index, None)
            removed.append(reason)
        if not rejected:
            timeline.hold_windows = windows
            adjusted = []
            for index, plan in sorted(plans.items()):
                seconds = plan.source_end - plan.source_start
                if not math.isclose(seconds, track.chunks[index].hold_after,
                                    rel_tol=0, abs_tol=1e-9):
                    beat = next(b for b in script.beats if b.id == working.chunks[index].beat_id)
                    quote = beat.audio.holds[plan.hold_index].quote
                    adjusted.append(
                        f"beat {beat.id} 留白「{quote}」时长调整："
                        f"{track.chunks[index].hold_after:.3f}s → {seconds:.3f}s"
                        "（完整对白及授权帧边界）"
                    )
            return timeline, removed + adjusted + warnings
    raise ValueError("留白固定点未收敛")
