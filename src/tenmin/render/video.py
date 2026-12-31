"""视频渲染：一次 ffmpeg 调用完成 trim + concat + 烧字幕 + 挂音轨。

视频只编码一次。编两次等于多掉一次画质、多等几分钟。
代价是烧字幕出错时要连带重跑切片拼接——接受。
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from tenmin.atomic import atomic_path
from tenmin.config import DEFAULT_RENDER
from tenmin.mask import DEFAULT_SIGMA, MaskRange, blur_filter
from tenmin.models import Timeline, TimelineSegment
from tenmin.progress import NullProgressReporter, ProgressReporter, percent_reporter
from tenmin.render.ffmpeg import (
    FFmpegError,
    escape_filter_arg,
    escape_filter_path,
    run,
    run_with_progress,
)
from tenmin.render.timeline import _directional_frame_count

# 全部从 config 的默认值派生。WIDTH/HEIGHT 尤其重要：它必须跟
# render/subtitles.py 的 PlayResX/Y 同源，否则烧上去的字幕会被静默缩放。
WIDTH = DEFAULT_RENDER.width
HEIGHT = DEFAULT_RENDER.height
CRF = DEFAULT_RENDER.crf
PRESET = DEFAULT_RENDER.preset
TUNE = DEFAULT_RENDER.tune
VIDEOTOOLBOX_BITRATE = DEFAULT_RENDER.videotoolbox_bitrate
OUTRO_FONT_NAME = DEFAULT_RENDER.outro_font_name
PIX_FMT = "yuv420p"

# 每段输入的 seek 余量（秒），两端各留这么多。
#
# 为什么两端都要留，而不是 `-ss source_start -t duration` 打得刚刚好：
# - **前**：`-ss` 是输入级 seek，ffmpeg 会丢掉时间戳小于它的帧。而参数是按 `%.3f`
#   写出去的，四舍五入有可能落到 source_start **之后**（毫秒级）；source_start 恰好
#   是一个帧边界时（render/timeline.py 的帧对齐之后这是**常态**），那一帧就被输入层
#   丢掉了，而 trim 还想要它 —— 一段少一帧。往前多解一点永远是安全的，精确切割由
#   filter 层的 trim 负责。
# - **后**：`-t` 限的是 demuxer 读进来的**包**时长（按 dts 算），有 B 帧时最后一个
#   需要的帧其 dts 会晚于 pts，掐死到 duration 有丢尾帧的风险。
#
# 0.5 秒的代价实测为零：真实 E02（23 段）用 0 / 0.5 / 2.0 三种余量跑完整渲染，
# 产物 md5 全部相同，耗时 23.24 / 23.55 / 23.87 秒（都在噪声内）。
SEEK_MARGIN_SECONDS = 0.5


def _require_cfr(
    video: Path, frame_rate: float, *, ffmpeg: str,
    spans: Sequence[tuple[float, float]] | None = None,
    required_counts: Sequence[int] | None = None,
) -> None:
    """Verify decoded PTS spacing, not nominal/average stream metadata.

    A frame-count clock is safe only for actual CFR at the requested rate.
    Decode without fps conversion; integer PTS avoids rounded showinfo pts_time.
    One timebase tick permits rational-rate timestamp quantization, not drops.
    """
    if not math.isfinite(frame_rate) or frame_rate <= 0:
        raise FFmpegError("帧计数渲染需要有限正数 CFR 帧率")
    log = run(["-hide_banner", "-i", str(video), "-map", "0:v:0", "-an",
               "-vf", "showinfo", "-fps_mode", "passthrough", "-f", "null", "-"],
              ffmpeg=ffmpeg)
    base = re.search(r"config in time_base:\s*(\d+)/(\d+)", log)
    pts = [int(p) for p in re.findall(r"\bn:\s*\d+\s+pts:\s*(-?\d+)", log)]
    if base is None or len(pts) < 2:
        raise FFmpegError("无法验证源视频 CFR 时间戳，拒绝帧计数渲染")
    tick = Fraction(int(base[1]), int(base[2]))
    period = 1 / Fraction(frame_rate).limit_denominator(1_000_000)
    # Only consumed spans need CFR; damaged PTS in unrelated source sections
    # must not block a normal edit. Include one preceding/following frame so
    # a sparse span with just one selected frame cannot pass vacuously.
    times = [p * tick for p in pts]
    if spans is None:
        spans = [(float(times[0]), float(times[-1] + period))]
    if required_counts is None:
        required_counts = [
            _directional_frame_count(hi, frame_rate, up=True) -
            _directional_frame_count(lo, frame_rate, up=True) for lo, hi in spans]
    for (lo, hi), count in zip(spans, required_counts, strict=True):
        if count <= 0:
            continue  # This fragment is also omitted by the renderer.
        # trim rescales its start to the input timebase. Comparing the decimal
        # directly can skip a rational boundary by <1 ns and falsely reject EOF.
        start = math.floor(Fraction(f"{lo:.9f}") / tick + Fraction(1, 2)) * tick
        end = Fraction(f"{hi:.9f}")
        first = next((i for i, t in enumerate(times) if t >= start), len(pts))
        after = next((i for i in range(first, len(pts)) if times[i] >= end), len(pts))
        # Include actual neighboring frames by index, even if a gap puts them
        # far outside the numeric span. Never infer full coverage from a prefix.
        consumed_end = first + count
        scope = pts[max(0, first - 1):min(len(pts), max(after + 1, consumed_end))]
        # One rational clock for the entire consumed sequence. Each phase
        # residual must fit the same single-tick-wide quantization band;
        # granting a new tick on every edge admits drift that later returns.
        phases = [p * tick - i * period for i, p in enumerate(scope)]
        bad_spacing = (any(b <= a for a, b in pairwise(scope)) or
                       (bool(phases) and max(phases) - min(phases) > tick))
        if (first == len(pts) or consumed_end > len(pts) or bad_spacing or
                times[first] - start > period + tick or
                (consumed_end <= len(pts) and times[consumed_end - 1] >= end + period + tick) or
                (after == len(pts) and times[-1] + period + tick < end)):
            raise FFmpegError("选用源片段变帧率或可用 CFR 帧数不足，拒绝帧计数渲染")


def segment_input_args(video: Path, source_start: float, source_end: float) -> list[str]:
    """一段画面的输入参数。`-copyts` 是这套做法的关键。

    `-copyts` 让 filter 看到的仍然是**原片时间戳**，于是 filtergraph 里的
    `trim=start=…:end=…` 一个字都不用改，选出来的帧集合与「满长度输入 + trim」
    完全相同 —— 实测（真实 E02 全片，23 段）产物 md5 逐字节相同，耗时从 33.3 秒
    降到 24.1 秒。不带 `-copyts` 的写法（`-ss X -t D` 让时间戳归零、filter 不再
    trim）会多出 16 帧、时长从 217.339 变成 218.006，**不是**等价变换。
    """
    lead = max(source_start - SEEK_MARGIN_SECONDS, 0.0)
    duration = source_end - lead + SEEK_MARGIN_SECONDS
    args: list[str] = []
    # 第一段的 lead 常常被钳到 0，那时 -ss 0 与不写完全等价，省掉它让 argv 短一点。
    if lead > 0:
        args += ["-ss", f"{lead:.3f}"]
    args += ["-t", f"{duration:.3f}", "-i", str(video)]
    return args


def quality_args(
    encoder: str,
    *,
    crf: str = CRF,
    preset: str = PRESET,
    tune: str = TUNE,
    videotoolbox_bitrate: str = VIDEOTOOLBOX_BITRATE,
) -> list[str]:
    """videotoolbox 不认 -crf/-preset，只能给码率。

    tune 空字符串 = 不传 `-tune`。空值也照传的话 x264 会报
    `Unknown tune ''`，而「不调」是默认状态、不该需要一个哨兵值。
    """
    if encoder.endswith("videotoolbox"):
        return ["-b:v", videotoolbox_bitrate]
    args = ["-crf", crf, "-preset", preset]
    if tune:
        args += ["-tune", tune]
    return args


def frame_rate_arg(frame_rate: float) -> str:
    """帧率写成 ffmpeg 认的**有理数**（`24000/1001`），不是十进制近似。

    十进制不够用：`r=23.976024` 只是 24000/1001 的六位近似，color 源按它生成的
    时间戳会跟正片那条 24000/1001 的网格慢慢错开，成片仍然不是严格 CFR。真实 E02
    实测 —— 写 `r=23.976024` 修后 `avg_frame_rate=193000000/8049707`
    （23.9760279）与 `r_frame_rate=24000/1001`（23.9760240）**还是不相等**，
    差 4e-6 fps；写成 `r=24000/1001` 之后两者逐位相同。

    limit_denominator 是把 float 还原成那个有理数的正规做法：ffprobe 给的
    `24000/1001` 转成 float 再转回来会精确命中（实测 23.976/24/25/29.97/59.94/
    12.5 六个常见帧率全部 `float(Fraction) == 原值`），因为分母都远小于 1e6，
    连分数收敛到它就停。这样 probe_frame_rate 的返回值可以老老实实是 float
    （帧对齐的算术要它），有理数只在拼 filtergraph 这一处还原。
    """
    return str(Fraction(frame_rate).limit_denominator(1_000_000))


def _locked_rate(timeline: Timeline, frame_rate: float | None) -> float | None:
    # Persisted alignment cuts use the grid on which their source windows were validated.
    if timeline.alignment_frame_lock:
        return timeline.frame_rate
    return frame_rate if timeline.hold_windows else None


def _output_frames(segment: TimelineSegment, fps: float) -> int:
    return (_directional_frame_count(segment.timeline_end, fps, up=True) -
            _directional_frame_count(segment.timeline_start, fps, up=True))


def build_render_args(
    *,
    video: Path,
    timeline: Timeline,
    audio: Path,
    ass: Path,
    out_path: Path,
    encoder: str,
    width: int = WIDTH,
    height: int = HEIGHT,
    crf: str = CRF,
    preset: str = PRESET,
    tune: str = TUNE,
    videotoolbox_bitrate: str = VIDEOTOOLBOX_BITRATE,
    frame_rate: float | None = None,
    fade_out_seconds: float = 0.0,
    outro_seconds: float = 0.0,
    outro_title: str = "",
    outro_message: str = "",
    outro_font_name: str = OUTRO_FONT_NAME,
    mask_ranges: Sequence[MaskRange] = (),
    mask_sigma: float = DEFAULT_SIGMA,
) -> list[str]:
    """拼出渲染用的 ffmpeg 参数列表（不含 ffmpeg 本身）。

    输入结构是「一段一个 `-ss/-t` 输入 + 全局 `-copyts`」，见 segment_input_args。
    所以 `[N:v]` 里的 N **就是**段序号，音轨排在全部段之后（`[{段数}:a]`）。

    `mask_ranges` 非空时在拼接结果与烧字幕之间插一段高斯模糊（见下面那处拼接）。
    """
    if not timeline.segments:
        raise ValueError("timeline 里没有任何 segment，无法渲染")

    parts: list[str] = []
    locked_rate = _locked_rate(timeline, frame_rate)
    if locked_rate is not None:
        frame_rate = locked_rate
    labels = []
    for index, segment in enumerate(timeline.segments):
        # trim 用的仍然是原片时间戳（靠 -copyts 保住），所以这两个数字与「满长度
        # 输入」时代一模一样。format=yuv420p 显式写出来是为了 concat 前两路
        # （正片与片尾卡）格式确定：ffmpeg 的格式协商结果**跟图的形状有关**，
        # 不该靠它现场猜（实测加上之后产物 md5 逐字节不变）。
        if locked_rate is not None:
            # Millisecond trims can admit a forbidden frame at a fractional cut.
            # Allocate frames from cumulative output boundaries for the whole edit.
            # A sub-frame outside piece may own no output frame; do not freeze it.
            count = _output_frames(segment, locked_rate)
            if count <= 0:
                continue
            trim = (f"trim=start={segment.source_start:.9f},trim=end_frame={count},"
                    f"setpts=N/({frame_rate_arg(locked_rate)}*TB)")
        else:
            trim = (f"trim=start={segment.source_start:.3f}:end={segment.source_end:.3f},"
                    "setpts=PTS-STARTPTS")
        parts.append(
            f"[{index}:v]{trim},scale={width}:{height},setsar=1,format={PIX_FMT}[v{index}]"
        )
        labels.append(f"[v{index}]")
    # concat derives each segment's duration from its last frame. Single-frame
    # fragments can contribute zero PTS duration; rebuild the final CFR clock
    # from the allocated frame count, never from a sum of per-piece durations.
    clock = f",setpts=N/({frame_rate_arg(locked_rate)}*TB)" if locked_rate is not None else ""
    parts.append(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0{clock}[vcat]")
    if mask_ranges:
        # 模糊插在 concat 之后、subtitles 之前 —— 这是整套功能的要害：
        # - concat 的输出 PTS 从 0 开始，所以 enable 表达式里的 t 就是**成片时间轴**，
        #   跟人工标注的秒数一一对应（实测 concat 前后做同一组 enable，模糊的帧集合
        #   逐帧一致）。
        # - subtitles 在模糊**之后**，所以被糊掉的是番剧画面（含原片自带的硬字幕），
        #   tenmin 自己烧的解说字幕仍然清晰。顺序反了的话解说字幕也跟着糊。
        #
        # 滤镜长什么样由 mask.blur_filter 说了算 —— 集成路径（这里）与独立命令
        # `tenmin mask-apply` 共用同一份定义，两边的模糊效果不会走样。
        parts.append(f"[vcat]{blur_filter(mask_ranges, mask_sigma)}[vblurred]")
        parts.append(f"[vblurred]subtitles=filename={escape_filter_path(ass)}[vout]")
    else:
        parts.append(f"[vcat]subtitles=filename={escape_filter_path(ass)}[vout]")

    final_label = "[vout]"
    if fade_out_seconds > 0:
        fade_start = max(timeline.total_seconds - fade_out_seconds, 0.0)
        parts.append(
            f"{final_label}fade=t=out:st={fade_start:.3f}:d={fade_out_seconds:.3f}[vfaded]"
        )
        final_label = "[vfaded]"
    if outro_seconds > 0:
        # 结尾黑卡：番剧名+集数在上，感谢语在下，样式跟正片字幕保持一致（黄字黑边）。
        #
        # font / text 三个值全部来自 config（outro_title 由 cfg.show 拼出、
        # outro_message 是 render.outro_message、字体名是本函数的 outro_font_name
        # 参数，由 pipeline.run_render 从 render.outro_font_name 递进来），
        # 所以一律走 escape_filter_arg —— 它已经含外层单引号，别再自己补一对。
        # `%` 不靠转义：drawtext 默认按 strftime 展开 `%`，靠末尾的 expansion=none
        # 关掉（实测 `%Y-%m-%d` 与 textfile= 的基准真值像素逐字节相同）。
        #
        # `r=` / `setsar=1` / `format=` 三件都是为了跟正片那一路**逐项对齐**：
        # - r=：color 源不给帧率时默认 **25fps**。跟 23.976 的正片 concat，容器时长
        #   仍然是对的（实测 2s+3s → 5.002s），但成片变成 VFR：真实 E02 修前
        #   `avg_frame_rate=869000000/36223751`（23.990）≠ `r_frame_rate=24000/1001`。
        #   帧率从源片探（见 pipeline.run_render），不写死 23.976。
        # - setsar/format：正片那一路显式写了这两个，两路在 concat 处相遇时格式必须
        #   一致，否则又回到「靠 ffmpeg 现场协商」—— 而协商结果跟图的形状有关。
        rate = "" if frame_rate is None else f"r={frame_rate_arg(frame_rate)}:"
        parts.append(
            f"color=c=black:s={width}x{height}:{rate}d={outro_seconds:.3f},"
            f"setsar=1,format={PIX_FMT}[cardbg]"
        )
        font = escape_filter_arg(outro_font_name)
        title = escape_filter_arg(outro_title)
        message = escape_filter_arg(outro_message)
        parts.append(
            f"[cardbg]drawtext=font={font}:text={title}:fontcolor=yellow:"
            "bordercolor=black:borderw=4:fontsize=64:x=(w-text_w)/2:y=(h-text_h)/2-60:"
            "expansion=none[card1]"
        )
        parts.append(
            f"[card1]drawtext=font={font}:text={message}:fontcolor=yellow:"
            "bordercolor=black:borderw=4:fontsize=44:x=(w-text_w)/2:y=(h-text_h)/2+40:"
            "expansion=none[card]"
        )
        parts.append(f"{final_label}[card]concat=n=2:v=1:a=0[vfinal]")
        final_label = "[vfinal]"

    return [
        "-y",
        # 全局开关（不是 per-input 的）：一次就够，让每段输入的 -ss 不改写时间戳。
        "-copyts",
        # --- 为什么这里**没有** -t / -shortest（跟 render/audio.py 刻意相反）---
        #
        # 画面这一路只可能比声明的长度**短**，短的那一半 -t 补不了、截的那一半没得截：
        # 段边界按帧取整只会让每段 <= 声明时长，片尾卡是精确 d= 秒。真实 E02 实测
        # video 流 217.342 秒、audio 流 217.404 秒，容器时长由音频给出（mp4 取两条流
        # 的较大值），末尾 0.062 秒（约 1.5 帧）没有画面 —— 播放器停在最后一帧。
        # 加 `-t 217.404` 实测产物 **md5 逐字节相同**（20abf057…），即纯粹的空操作。
        # `-shortest` 方向更是反的：它钉的是最短那条输入。
        #
        # 音频那边需要 apad+atrim 是因为它两个方向都会跑偏（amix duration=longest），
        # 而且它是**容器时长的来源**，所以那边钉、这边不钉。
        *[
            arg
            for segment in timeline.segments
            for arg in segment_input_args(video, segment.source_start, segment.source_end)
        ],
        "-i",
        str(audio),
        "-filter_complex",
        ";".join(parts),
        "-map",
        final_label,
        "-map",
        f"{len(timeline.segments)}:a",
        "-c:v",
        encoder,
        *quality_args(
            encoder,
            crf=crf,
            preset=preset,
            tune=tune,
            videotoolbox_bitrate=videotoolbox_bitrate,
        ),
        "-pix_fmt",
        PIX_FMT,
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        str(out_path),
    ]


def render_video(
    *,
    video: Path,
    timeline: Timeline,
    audio: Path,
    ass: Path,
    out_path: Path,
    encoder: str,
    width: int = WIDTH,
    height: int = HEIGHT,
    crf: str = CRF,
    preset: str = PRESET,
    tune: str = TUNE,
    videotoolbox_bitrate: str = VIDEOTOOLBOX_BITRATE,
    frame_rate: float | None = None,
    fade_out_seconds: float = 0.0,
    outro_seconds: float = 0.0,
    outro_title: str = "",
    outro_message: str = "",
    outro_font_name: str = OUTRO_FONT_NAME,
    mask_ranges: Sequence[MaskRange] = (),
    mask_sigma: float = DEFAULT_SIGMA,
    reporter: ProgressReporter | None = None,
    ffmpeg: str = DEFAULT_RENDER.ffmpeg_path,
) -> Path:
    """真跑 ffmpeg 渲染，返回成品路径。

    跟 mix_audio 一样先落同目录的 `.part` 再原子改名 —— 一次渲染要几分钟，中途
    Ctrl-C 留下的截断 mp4 mtime 最新，_is_fresh 会把它当成品跳过（见 atomic 模块）。
    """
    reporter = reporter or NullProgressReporter()
    # 进度分母跟产物长度同源（Timeline.output_seconds 是唯一定义），否则百分比会
    # 停在 99% 或提前撞 100%。
    total_seconds = timeline.output_seconds(outro_seconds)

    locked_rate = _locked_rate(timeline, frame_rate)
    if locked_rate is not None:
        _require_cfr(video, locked_rate, ffmpeg=ffmpeg,
                     spans=[(s.source_start, s.source_end) for s in timeline.segments],
                     required_counts=[_output_frames(s, locked_rate) for s in timeline.segments])

    with atomic_path(out_path) as part:
        args = build_render_args(
            video=video,
            timeline=timeline,
            audio=audio,
            ass=ass,
            out_path=part,
            encoder=encoder,
            width=width,
            height=height,
            crf=crf,
            preset=preset,
            tune=tune,
            videotoolbox_bitrate=videotoolbox_bitrate,
            frame_rate=frame_rate,
            fade_out_seconds=fade_out_seconds,
            outro_seconds=outro_seconds,
            outro_title=outro_title,
            outro_message=outro_message,
            outro_font_name=outro_font_name,
            mask_ranges=mask_ranges,
            mask_sigma=mask_sigma,
        )
        run_with_progress(
            args,
            total_seconds=total_seconds,
            on_progress=percent_reporter(reporter, "render"),
            ffmpeg=ffmpeg,
        )
    return out_path
