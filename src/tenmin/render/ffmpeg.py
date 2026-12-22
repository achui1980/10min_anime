"""ffmpeg / ffprobe 子进程封装。解析部分是纯函数，单独测。"""

from __future__ import annotations

import io
import json
import math
import re
import shlex
import shutil
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from contextvars import copy_context
from functools import lru_cache
from pathlib import Path
from typing import IO

from tenmin.media_cancel import capture_run, checkpoint, owned_popen

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
# 字体可用性只能靠 fontconfig 的 fc-list 查（ffmpeg 自己测不出来，见 font_available）。
# 它不一定装，所以那个函数的返回值是三态的。
FC_LIST = "fc-list"
STDERR_TAIL_LINES = 30
# stderr 排空线程的 join 上限。走到这个上限只可能是 ffmpeg 已经退出但线程还没收到 EOF，
# 属于「不该发生」；给个上限是为了宁可丢掉诊断信息也不把出片卡成永久挂死。
STDERR_DRAIN_TIMEOUT_SECONDS = 10.0

# --- 超时。只给「短命令」设，长时间编码刻意不设（见 run 的 docstring） ---
# ffprobe 读容器 duration 实测 0.045 秒（346MB mkv，本地 SSD）。60 秒是它的 1300 倍，
# 留给「源片在转速降下来的外置盘/网络挂载上」这类慢 I/O —— 本项目自己就跑在 /Volumes 上。
PROBE_TIMEOUT_SECONDS = 60.0
# `ffmpeg -filters` / `-encoders` 是纯进程内枚举，不碰任何媒体文件，正常是毫秒级。
CAPABILITY_TIMEOUT_SECONDS = 30.0

# ffmpeg -filters / -encoders 每行形如 " .. ass  V->V  描述"，
# 标志列只由大写字母和点组成，名字是紧跟其后的第一个 token。
# 宽度必须从 2 起：-encoders 的标志列是 6 列（"V....D"），但 -filters 只有 2 列
# （ffmpeg 9 实测 " .. subtitles"）。写死 3 起会让 -filters 一个都解析不出来，
# 于是 has_filter("subtitles") 恒为 False，preflight 谎报「没编 libass」。
_NAME_LINE = re.compile(r"^\s*[A-Z.]{2,6}\s+(\S+)\s")


class FFmpegError(RuntimeError):
    """ffmpeg 非零退出。消息里必须带 stderr 尾部，否则等于没报错。"""


class FFmpegBinaryError(FFmpegError):
    """`render.ffmpeg_path` / `render.ffprobe_path` 指向的可执行文件压根不存在。

    **必须跟「探测这个文件失败」分开**，因为 `pipeline._source_duration` 对后者是
    刻意的静默降级（`catch (FFmpegError, OSError)` → 退化成「字幕末尾当片长」，好让
    「只有 SRT」这条合法用法能跑）。如果「二进制配错」也走那条降级，那么
    `project.yaml` 里 `ffprobe_path` 打错一个字符，ingest 阶段就会**完全静默地**用
    字幕末尾当片长 —— 而那会系统性挪动整个 ED 窗（实测真实片长比字幕末尾长
    1.8~24.3 秒）。配置写错必须响亮报错，所以 _source_duration 单独把它放过去。

    仍然是 FFmpegError 子类，所以照旧落在 cli.PIPELINE_ERRORS 里（一行红字，不是
    一整页 traceback）。
    """


def parse_names(text: str) -> set[str]:
    """从 -filters / -encoders 的输出里抽出可用名字。"""
    return {m.group(1) for m in (_NAME_LINE.match(line) for line in text.splitlines()) if m}


# `-progress` 一个块里的时间字段，按优先级排列。实测 ffmpeg 9 一个块同时发这三个，
# 而且 out_time_us 排在 out_time_ms **前面** —— 所以它们必须是回退链而不是各自
# 独立处理，否则一个块会把 on_progress 回调三次。
#
# out_time_ms 的名字带 "ms" 但单位是**微秒**（众所周知的 ffmpeg 老 bug/历史遗留），
# 跟 out_time_us 同值，所以两者共用同一个除数 1_000_000。
_MICROSECOND_KEYS = ("out_time_ms", "out_time_us")
_TIMECODE_KEY = "out_time"


def _parse_timecode(value: str) -> float | None:
    """`HH:MM:SS.ffffff` → 秒。认不出返回 None（ffmpeg 会发 N/A）。"""
    parts = value.strip().lstrip("-").split(":")
    if len(parts) != 3:
        return None
    try:
        hours, minutes, seconds = (float(p) for p in parts)
    except ValueError:
        return None
    return hours * 3600 + minutes * 60 + seconds


def progress_seconds(fields: Mapping[str, str]) -> float | None:
    """从一个 `-progress` 块里读出「已经编码到第几秒」。读不出返回 None。

    只认 out_time_ms 是个静默失效的隐患：某个 build 停发它，进度条就永远冻在 0，
    而且没有任何警告 —— 渲染看起来卡死了，其实在正常跑。所以走回退链。
    """
    for key in _MICROSECOND_KEYS:
        raw = fields.get(key)
        if raw is None:
            continue
        try:
            return int(raw) / 1_000_000
        except ValueError:
            continue  # N/A：换下一个字段，别把整条链打死
    raw = fields.get(_TIMECODE_KEY)
    if raw is None:
        return None
    return _parse_timecode(raw)


def _decode(raw: str | bytes | None) -> str:
    """TimeoutExpired.stderr 的类型随 text= 与是否真读到东西而变，统一成 str。"""
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return raw


def tail(text: str, lines: int = STDERR_TAIL_LINES) -> str:
    """取末尾若干行。ffmpeg 的真实错误永远在 stderr 尾部。

    刻意**不**用 str.splitlines()：它除了 `\\n` 还在 `\\r` 上切，而 ffmpeg 的统计行
    正是 `\\r` 结尾的。实测一次 60 秒编码的 stderr 有 70 个 `\\n` 但 4 个 `\\r`，
    splitlines() 把它数成 75 行 —— 「末尾 30 行」里凭空混进 5 行进度碎片，真正的
    错误被顶出去。加了 -nostats 之后正常情况下不再有 `\\r`（实测降到 0 个），
    但显式按 `\\r` 的真实语义处理才不用依赖「上游一定记得加那个 flag」。

    `\\r` 的语义是「回到行首重写」，所以一个物理行（`\\n` 之间）的可见内容就是
    最后一个 `\\r` 之后的那段 —— 跟终端上看到的一致。
    """
    stripped = text.rstrip("\n")
    if not stripped:
        return ""
    visible: list[str] = []
    for line in stripped.split("\n"):
        collapsed = line.rpartition("\r")[2]
        if not collapsed and "\r" in line:
            # 整行都是被后续写覆盖掉的统计，没有任何可见内容，不该占掉一行配额
            continue
        visible.append(collapsed)
    return "\n".join(visible[-lines:])


def run(args: list[str], *, ffmpeg: str = FFMPEG, timeout: float | None = None) -> str:
    """跑 ffmpeg，返回 stderr（ffmpeg 的进度与日志都在 stderr）。

    source 视频的容器元数据（title/album/description 等标签）常年是老字幕组用非
    UTF-8 编码硬塞进去的脏数据，ffmpeg 会把这些原始字节原样打到 stderr 里。严格
    UTF-8 解码遇到这种输入必炸——所以这里用 errors="replace"，脏字节换成 U+FFFD，
    不让一段无关的元数据把整条渲染流水线搞挂。

    **调用方**：`extract_subtitle_track` / `extract_audio_track`（生肉路径的素材层）。
    出片路径上那两次真实编码（audio.mix_audio、video 的剪辑拼接）仍走 run_with_progress，
    preflight 里那些探测各自直接 subprocess.run。

    `_require_binary` 这一行是跟着那两个调用方一起加的，不是顺手：它们把这个函数接到了
    **ingest 阶段**，而那里不跑 render 的 preflight —— 也就是说 ffmpeg 侧原来那条
    「`_require_binary` 全靠 preflight 经 has_filter 顺手调到」的隐式保障在这条路上不存在。
    没有它，`render.ffmpeg_path` 打错一个字符换来的是一行裸 `[Errno 2]`。
    （`run_with_progress` 身上是同一个洞，只是仍被 preflight 遮着。）

    timeout 默认 None = 不设上限，这是**刻意的**：这个函数是给「一次几分钟的真实编码」
    准备的形态，设上限只会在慢机器上误杀一次已经跑了一半的活。长跑任务的中止交给用户
    Ctrl-C（现在会正确杀掉子进程）。「本该毫秒级返回」的探测才该传具体值进来。
    """
    _require_binary(ffmpeg)
    argv = [ffmpeg, "-nostdin", *args]
    try:
        completed = capture_run(
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            # ffmpeg 会抢共享 TTY 的 stdin 然后静默挂死整条流水线。-nostdin 让它自己
            # 不读，DEVNULL 从 OS 层面兜底 —— 后者才是结构性保证，不依赖 flag 支持。
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        # subprocess.run 超时会自己 kill 子进程再抛，这里只负责把它翻译成人话。
        raise FFmpegError(
            f"ffmpeg 超时（超过 {timeout} 秒）：\n{shlex.join(argv)}\n\n"
            f"stderr 末尾 {STDERR_TAIL_LINES} 行：\n{tail(_decode(error.stderr))}"
        ) from error
    if completed.returncode != 0:
        raise FFmpegError(
            f"ffmpeg 退出码 {completed.returncode}，命令：\n"
            f"{shlex.join(argv)}\n\n"
            f"stderr 末尾 {STDERR_TAIL_LINES} 行：\n{tail(completed.stderr)}"
        )
    return completed.stderr


def _probe_field(
    path: Path,
    entries: str,
    what: str,
    *,
    ffprobe: str,
    stream: str | None = None,
) -> str:
    """跑一次 ffprobe 读一个字段，返回 stdout（已 strip）。失败一律 FFmpegError。

    四个 ffprobe 消费者（probe_duration / probe_frame_rate / has_audio_stream /
    has_subtitle_stream）**全部**走这个壳子：它们的失败处理、超时、`_require_binary` 前置
    检查、以及那条「刻意不加 -nostdin」的约束必须一模一样，各写一份迟早会漂
    （has_audio_stream 就漂过一次：手写第三份 subprocess.run，既没有 TimeoutExpired 处理
    也没有 is_file 前置检查，而 `subprocess.TimeoutExpired` 不在 cli.PIPELINE_ERRORS 里
    —— 「源片在掉线的外置盘上」这个正是那个 timeout 要处理的场景，用户会看到一整页
    traceback）。

    `what` 只进错误消息。
    """
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"找不到媒体文件 {path}（读不了{what}）")
    _require_binary(ffprobe)
    args = [ffprobe, "-v", "error"]
    if stream is not None:
        args += ["-select_streams", stream]
    args += ["-show_entries", entries, "-of", "csv=p=0", str(path)]
    # 刻意**不**加 -nostdin：ffprobe 不认这个选项。实测 ffprobe 9.0.1 会直接报
    # `Failed to set value '-v' for option 'nostdin': Option not found` 并退出 1。
    # 它这边只能靠 stdin=DEVNULL 防抢 TTY。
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
            f"ffprobe 读 {path} 的{what}超时（超过 {PROBE_TIMEOUT_SECONDS} 秒）：\n"
            f"{shlex.join(args)}\n\n"
            f"源片是不是在一个很慢/已经掉线的盘上？\n{tail(_decode(error.stderr))}"
        ) from error
    if completed.returncode != 0:
        raise FFmpegError(
            f"ffprobe 读不出 {path} 的{what}，退出码 {completed.returncode}：\n"
            f"{tail(completed.stderr)}"
        )
    return completed.stdout.strip()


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


def probe_duration(path: Path, *, ffprobe: str = FFPROBE) -> float:
    """用 ffprobe 读时长（秒）。读不出、或读出来不是个正数，一律抛错。

    容器的 `format=duration` 是**容器声明**的时长，不是解码出来的样本数。对 edge-tts
    出的 mp3 来说它含编码器延迟与末尾 padding，所以比真实语音略长几十毫秒。这条**刻意
    不改**：render/tts.py 的时长体检 band 是按当前这个行为标定的（115 个真实 chunk），
    换成 `-count_frames` 之类的精确测法会让那套上下界整个失准。这里只是把这件事写明。

    两条合理性检查都是「宁可响亮失败」：
    - 文件不存在 → FileNotFoundError，说「文件不存在」而不是「读不出时长」。后者会把
      用户送去查 ffprobe / 容器格式，而真因往往是路径写错或外置盘没挂上。顺带省掉一次
      注定失败的子进程。刻意用 FileNotFoundError（OSError 子类），因为
      pipeline._source_duration 靠 catch (FFmpegError, OSError) 让「只有 SRT」这条
      合法用法降级，换成别的类型会把那条路打死。
    - 时长 <= 0 → FFmpegError。截断/空的容器会给出一个**看起来正常**的数字，timeline
      拿它去算偏移一路不报错，只会静默出一个时间轴全错的成片。
    """
    raw = _probe_field(path, "format=duration", "时长", ffprobe=ffprobe)
    try:
        duration = float(raw)
    except ValueError as error:
        raise FFmpegError(f"ffprobe 读不出 {path} 的时长，输出是 {raw!r}") from error
    if duration <= 0:
        raise FFmpegError(
            f"ffprobe 报 {path} 的时长是 {duration} 秒，这不可能是个能用的媒体文件"
            "（截断的下载？0 字节壳子？）。它会静默毒化整条时间轴，所以这里直接拦掉。"
        )
    return duration


def probe_frame_rate(path: Path, *, ffprobe: str = FFPROBE) -> float:
    """第一条视频轨的帧率（fps）。读不出、或读出来不是个正数，一律抛错。

    取 **r_frame_rate** 而不是 avg_frame_rate：前者是容器声明的「基准帧率」
    （实测真实源片 `24000/1001`），后者是「解出来的帧数 / 时长」的事后平均，
    在 VFR 或有丢帧的文件上是个不整齐的数（实测同一个文件 `1678552091/70009610`）。
    我们要的是「帧边界落在哪」，那是 r_frame_rate 的语义。

    值是**有理数字符串**，必须按分数解析：`float("24000/1001")` 直接 ValueError，
    而写成 `24000/1001 = 23.976…` 的十进制近似再去算帧号，长片尾部会累积到差一帧。

    `-select_streams v:0` 是必须的：真实源片里常有第二条「视频」轨（附图/封面，
    实测 work/saijo 的 mp4 就带一条 mjpeg 1200x800），它的 r_frame_rate 是
    `90000/1`。不选流的话 ffprobe 会把两条都打出来，取到哪一条纯看运气。

    `0/0` → 抛错：那是 ffprobe 对「这条流没有帧率」的常规回答（附图流就是它）。
    帧率 0 会让 render/timeline.py 的帧对齐把每一段都算成 0 秒，是典型的静默毒化。
    """
    raw = _probe_field(
        path, "stream=r_frame_rate", "帧率", ffprobe=ffprobe, stream="v:0"
    )
    numerator, _, denominator = raw.partition("/")
    try:
        rate = float(numerator) / float(denominator) if denominator else float(numerator)
    except (ValueError, ZeroDivisionError) as error:
        raise FFmpegError(
            f"ffprobe 读不出 {path} 的帧率，输出是 {raw!r}"
            "（`0/0` = 这条流没有帧率声明）"
        ) from error
    if rate <= 0:
        raise FFmpegError(
            f"ffprobe 报 {path} 的帧率是 {raw!r}（{rate}），这不可能是条能用的视频轨。"
            "帧率会被用来把 timeline 的每一段对齐到帧边界，0 会让每段都变成零长。"
        )
    return rate


def probe_video_size(path: Path, *, ffprobe: str = FFPROBE) -> tuple[int, int]:
    """第一条视频轨的 (宽, 高)，像素。读不出、或不是两个正整数，一律抛错。

    `-select_streams v:0` 的理由同 probe_frame_rate：真实源片常带一条附图「视频」轨，
    不选流的话取到哪一条纯看运气。

    消费者是硬字幕 OCR 的抽帧（ingest/ocr.py）：它要按真实像素算出裁剪区与缩放后的高度，
    才知道 rawvideo 管道里一帧有多少字节。
    """
    raw = _probe_field(path, "stream=width,height", "画面尺寸", ffprobe=ffprobe, stream="v:0")
    try:
        width, height = (int(part) for part in raw.split(","))
    except ValueError as error:
        raise FFmpegError(f"ffprobe 读不出 {path} 的画面尺寸，输出是 {raw!r}") from error
    if width <= 0 or height <= 0:
        raise FFmpegError(f"ffprobe 报 {path} 的画面尺寸是 {raw!r}，这不可能是条能用的视频轨")
    return width, height


# maxsize 从 1 提到 8：key 是可执行文件路径，而 preflight 在批量模式下每集都调。
# 写死 1 的话，只要有人在同一个进程里交替问两个 ffmpeg，缓存就退化成每次重探。
@lru_cache(maxsize=8)
def available_filters(ffmpeg: str = FFMPEG) -> frozenset[str]:
    """这个 ffmpeg 编进了哪些滤镜。**按可执行文件路径缓存**，两个 ffmpeg 不会互相冒充。"""
    return _probe_capabilities(ffmpeg, "-filters")


@lru_cache(maxsize=8)
def available_encoders(ffmpeg: str = FFMPEG) -> frozenset[str]:
    """这个 ffmpeg 编进了哪些编码器。同样按可执行文件路径缓存。"""
    return _probe_capabilities(ffmpeg, "-encoders")


def _require_binary(binary: str) -> None:
    """二进制不存在就给一句专门的人话，而不是让 subprocess 抛裸 FileNotFoundError。

    shutil.which 对裸名字走 PATH 查找、对绝对路径检查存在性与可执行位，两种形态都覆盖。

    **ffmpeg 与 ffprobe 两条路都必须调它。** 原来只有 `_probe_capabilities`（ffmpeg 侧）
    调，ffprobe 侧一次都没调 —— 实测 `probe_duration(p, ffprobe='不存在')` 与
    `has_audio_stream(p, ffprobe='不存在')` 都抛裸 `FileNotFoundError`，而它是 OSError
    子类，正好落进 `pipeline._source_duration` 那条**刻意的静默降级**里。叠加效应见
    FFmpegBinaryError 的 docstring。
    """
    if shutil.which(binary) is None:
        raise FFmpegBinaryError(
            f"找不到可执行文件 {binary!r}。\n"
            "装一个（brew install homebrew-ffmpeg/ffmpeg/ffmpeg --with-libass），"
            "或用 project.yaml 的 render.ffmpeg_path / render.ffprobe_path 指定完整路径。"
        )


def _probe_capabilities(ffmpeg: str, flag: str) -> frozenset[str]:
    """问这个 ffmpeg 编了哪些滤镜/编码器。**任何一种读不到都必须抛**，不能返回空集合。

    原来这里完全不看 returncode，失败一律返回空集合。后果是错误诊断：preflight 看到
    空集合就自信地报「你的 ffmpeg 没编 libass」，而真正的原因可能是这个 ffmpeg 根本
    跑不起来（dyld 缺库）或者压根不存在 —— 用户于是去重装 libass，方向全错。

    失败走异常而不是返回空值，顺带把 lru_cache 的问题一并解决：lru_cache **不缓存
    异常**，所以一次瞬时失败不会被永久钉在进程里，只有成功的结果才进缓存。
    """
    _require_binary(ffmpeg)
    argv = [ffmpeg, "-nostdin", "-hide_banner", flag]
    try:
        completed = capture_run(
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=CAPABILITY_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise FFmpegError(
            f"探测 ffmpeg 能力超时（超过 {CAPABILITY_TIMEOUT_SECONDS} 秒）："
            f"\n{shlex.join(argv)}\n\n"
            f"{flag} 只是进程内枚举，正常是毫秒级 —— 这个 ffmpeg 大概率有问题。"
        ) from error
    if completed.returncode != 0:
        raise FFmpegError(
            f"探测 ffmpeg 能力失败（退出码 {completed.returncode}）：\n"
            f"{shlex.join(argv)}\n\n"
            f"stderr 末尾 {STDERR_TAIL_LINES} 行：\n{tail(completed.stderr)}"
        )
    names = parse_names(completed.stdout)
    if not names:
        # 退出码 0 却一个名字都没解析出来 = 结论不可信，绝不能当成「什么都没有」。
        # 历史事故：_NAME_LINE 的标志列宽度写死成 3 起，-filters 一个都没解析出来，
        # has_filter("subtitles") 恒为 False，preflight 谎报没编 libass 整整一个版本。
        raise FFmpegError(
            f"{shlex.join(argv)} 退出码 0，但一个名字都没解析出来。\n"
            f"输出末尾 {STDERR_TAIL_LINES} 行：\n{tail(completed.stdout)}"
        )
    return frozenset(names)


def has_filter(name: str, *, ffmpeg: str = FFMPEG) -> bool:
    return name in available_filters(ffmpeg)


def has_encoder(name: str, *, ffmpeg: str = FFMPEG) -> bool:
    return name in available_encoders(ffmpeg)


def has_audio_stream(path: Path, *, ffprobe: str = FFPROBE) -> bool:
    """源片里有没有音轨。

    render/audio.py 的 filtergraph 用 `[0:a]`，一个视频-only 的源（remux 出来的、
    或者只拿了视频轨的下载）会让混音直接失败 —— 而那是在跑完几分钟 TTS **之后**。

    实测：`-select_streams a` 在没有音轨时退出码仍然是 **0**、stdout 是空的。所以判据
    只能看 stdout 有没有内容，看 returncode 会永远判成「有音轨」。而 `_probe_field`
    的返回值正好就是那份 strip 过的 stdout，所以 `bool(...)` 就是这条判据本身 ——
    不需要第三份手写的 subprocess.run（原来那份漏了 TimeoutExpired 与 is_file 检查，
    后者靠「preflight 前一行刚查过」才没显形，也就是靠调用顺序而不是靠函数自己）。
    """
    return bool(_probe_field(path, "stream=index", "音轨", ffprobe=ffprobe, stream="a"))


def has_subtitle_stream(path: Path, *, ffprobe: str = FFPROBE) -> bool:
    """视频里有没有软字幕轨。

    跟 has_audio_stream 逐字同形（连判据的坑都一样）：实测 ffprobe 9.0.1 对一个没有字幕
    轨的 mkv 跑 `-select_streams s` 退出码仍然是 **0**、stdout 是空的，所以判据只能是
    **stdout 有没有内容**。看 returncode 会让「生肉」永远被判成「有内嵌字幕」，于是抽出
    一个空 SRT，语音转写那条路一次都走不到。

    **已知限制：位图字幕轨会被判成「有字幕」，然后在抽取那一步硬失败。** 这里只看
    `-select_streams s` 有没有输出、不看 codec，所以 Blu-ray remux（`hdmv_pgs_subtitle`）
    与 DVD rip（`dvd_subtitle`）这类**位图**字幕轨同样返回 True。后果是 ingest 走进
    extract_subtitle_track，而它的 `-c:s srt` 会被 ffmpeg 的跨族转码守卫拦下
    （`Subtitle encoding currently only possible from text to text or bitmap to bitmap`），
    抛 FFmpegError —— 于是这一集拿不到对白轨，尽管语音转写那条路本来跑得通。

    那条守卫的消息是**实测**的（ffmpeg 9.0.1，从反方向撞出来的：`-c:s dvdsub` 喂一份
    SRT 被同一句话拦住，而 `-c:s mov_text` 通过）。位图**源**那一侧没实测 —— 手上没有
    PGS/VobSub 样本，而本机造不出一份：ffmpeg 9 的位图字幕编码器是有的（`dvdsub` =
    dvd_subtitle/VOBSUB、`dvbsub`、`xsub`），但从我们手上仅有的文本字幕出发，唯一的
    入口是 text→bitmap，而它被**同一条守卫**以同一句话拦住 —— 也就是说那条守卫既是
    要记的现象、也是造不出反例的原因。消息本身列举了允许的组合（text→text、
    bitmap→bitmap），bitmap→text 不在其中。

    现在不修的理由：本项目的片源全是 WEB-DL，字幕轨要么没有、要么是文本轨，这条路一次
    没走到过；而失败是响亮的（FFmpegError 在 cli.PIPELINE_ERRORS 里，用户看到一行红字），
    不是静默错数据。真要修，方向是把这里的探测从 `stream=index` 收窄成
    `stream=codec_name` 再按文本类 codec 白名单（subrip / ass / ssa / mov_text / webvtt…）
    过滤，让位图轨走到语音转写那条路上去 —— 那需要一个位图样本来验，不然白名单本身没法测。
    """
    return bool(_probe_field(path, "stream=index", "字幕轨", ffprobe=ffprobe, stream="s"))


def _require_source_video(video: Path) -> None:
    """抽取类函数的源文件前置检查。抛 FFmpegError 而不是 FileNotFoundError。

    `run` 自己不做这件事（只有 `_probe_field` 做），所以两个 extract_* 各自都得做。
    没有它也**不是**静默失败：实测 ffmpeg 9 对不存在的输入退出码 254、stderr 里有
    `No such file or directory`，`run` 照样会抛 FFmpegError。这个前置检查换来的是
    两件小事 —— 报错里点名「源视频」而不是一句通用的 ENOENT（真因往往是 project.yaml
    里的路径写错或外置盘没挂上），以及省掉一次注定失败的 spawn。

    这里刻意**不**沿用 `_probe_field` 那边的 FileNotFoundError：那个类型是为了让
    `pipeline._source_duration` 的静默降级接住它（见 FFmpegBinaryError 的 docstring），
    而「要抽素材但源片不在」压根没有合理的降级 —— 没有对白轨整条管线做不下去，必须
    响亮失败。FFmpegError 已在 cli.PIPELINE_ERRORS 里，用户看到的是一行红字。
    """
    if not Path(video).is_file():
        raise FFmpegError(f"找不到源视频: {video}")


def extract_subtitle_track(video: Path, dest: Path, *, ffmpeg: str = FFMPEG) -> None:
    """把第一条软字幕轨抽成 SRT。

    只抽第一条（`0:s:0`）：多语字幕的片源要选哪一条是个需要人判断的问题，而本项目遇到
    的片源要么零字幕轨、要么正好一条。真碰到多轨时宁可让人手传 --srt，也不猜。

    容器里可能是 ASS/SSA，`-c:s srt` 让 ffmpeg 负责转成 SRT（特效标记会被丢掉，而
    ingest 的清洗层本来就要剥掉它们）。

    `-y` 不是图省事，它挡的是一次**静默无操作**：实测 ffmpeg 9 在 dest 已存在且没有
    `-y` 时打一句 `File '...' already exists. Exiting.`、什么都不写，然后**退出码 0**。
    而 `run` 只在非零退出时抛错 —— 于是重跑会「成功」地把上一次的旧文件留在原地，
    下游拿到的是过期对白轨，一句警告都没有。

    **dest 不是原子落盘，这一层刻意不做。** ffmpeg 自己流式写 dest，中途 Ctrl-C 留下的
    半份文件会是**语法合法**的 —— 不是实测，是 SRT 的格式决定的：它没有文件尾结构，
    一串顺序 cue 块的前缀本身就是一份能解析的 SRT，所以解析器不会报错，只是对白少了一半。
    要原子就得在这里用 tenmin.atomic 包住 dest 再 os.replace，但那样「产物叫什么名字、
    什么情况下算可复用」这套策略就漏进了一个纯命令封装里，而这一层刻意不含业务判断。
    所以责任转移给调用方：**绝对不要拿「dest 存在」当复用判据**，要么每次重抽（这两条
    命令都是幂等的，代价只是一次解码），要么自己走 atomic_path + 完整性体检（参照
    render/tts.py 的 synthesize：`atomic_path` 暂存 + probe_duration 体检通过才 os.replace）。
    """
    _require_source_video(video)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            "-y",
            "-i",
            str(video),
            "-map",
            "0:s:0",
            "-c:s",
            "srt",
            str(dest),
        ],
        ffmpeg=ffmpeg,
    )


def extract_audio_track(video: Path, dest: Path, *, ffmpeg: str = FFMPEG) -> None:
    """抽一条 16kHz 单声道 PCM wav，喂给语音转写。

    这三个参数是 whisper 系模型的原生输入格式：它内部无论如何都要重采样到 16k 单声道，
    在这里一次做完比让模型库自己去解 mp4 更快也更可控（也顺手绕开「模型库找不到
    ffmpeg」这类环境问题 —— 本项目已经有一份 ffmpeg 路径配置了）。

    `-vn` 只是省掉一次白解码：实测不加它 wav 也照样出（wav muxer 把视频轨丢掉，
    `video:0KiB`，出来的字节数与加了 `-vn` 完全一致），但那会让 ffmpeg 白解一整条
    24 分钟的视频流。

    `-y` 与「dest 不是原子落盘」两件事的**结论**跟 extract_subtitle_track 一样（被打断
    留下的半份文件在下游看不出是残骸，所以不许拿 dest 存在当复用判据），但**机制不同**，
    别把那边的理由逐字搬过来：那边是「SRT 没有文件尾结构，一串 cue 块的前缀本身就是一份
    合法 SRT」，而 wav 有文件头、头里还声明了 data 块长度。真正的原因是 demuxer **容忍
    声明长度与实际字节数不符**：实测一份 10 秒 16k 单声道的 wav 共 320078 字节、
    `ffprobe -v error` 报 10.000000；截断到 40%（128031 字节）之后它退出码仍是 0、报
    3.998563 秒、一条警告都没有。也就是说这里同样拿不到一个能区分「完整」与「截断」的
    廉价体检，dest 存在与否不构成可用判据。
    """
    _require_source_video(video)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            "-y",
            "-i",
            str(video),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(dest),
        ],
        ffmpeg=ffmpeg,
    )


def font_available(name: str) -> bool | None:
    """fontconfig 认不认这个字体家族。**None = 查不了**（不是「不可用」）。

    为什么只能靠 fc-list，不能靠 ffmpeg 自己试一遍：实测 ffmpeg 9.0.1 拿一个根本不存在
    的 font family 跑 drawtext 依然**退出码 0** —— fontconfig 静默替换成 PingFang 并
    正常渲染完。也就是说 ffmpeg 这条路在原理上就测不出「字体没装」。

    `fc-list "<family>" family` 命中时打出家族名（含本地化别名），没命中时 stdout 是空的，
    两种情况退出码都是 0，所以同样只能看 stdout。fc-list 不一定装，那时返回 None，让调用方
    如实说「跳过了这项检查」而不是谎报可用。
    """
    if shutil.which(FC_LIST) is None:
        return None
    try:
        completed = capture_run(
            [FC_LIST, name, "family"],
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=CAPABILITY_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        # 查不了就说查不了。字体只影响外观，绝不值得为它把渲染打死。
        return None
    if completed.returncode != 0:
        return None
    return bool(completed.stdout.strip())


def _warn_once(warnings: list[str] | None, message: str) -> None:
    """批量模式下 preflight 每集跑一次，而字体是全项目共享的，别刷 10 遍同一句。"""
    if warnings is None or message in warnings:
        return
    warnings.append(message)


def preflight(
    video: Path,
    video_encoder: str,
    *,
    ffmpeg: str = FFMPEG,
    ffprobe: str = FFPROBE,
    needs_drawtext: bool = False,
    font_names: Sequence[str] = (),
    warnings: list[str] | None = None,
) -> float:
    """开跑前一次性检查，返回源片时长。任一**致命**项不满足立刻抛错。

    **返回值在生产路径上目前没有消费者**（`run_pipeline` 丢掉它，理由见
    `pipeline.run_timeline` 的 docstring：复用它要么省不到东西、要么静默关掉帧对齐）。
    末尾那次 `probe_duration` 仍然必须跑 —— 它本身就是一项检查：时长 <= 0 会抛错，
    挡住截断/0 字节的容器（见 probe_duration 的 docstring）。返回值只是顺手交出来的。

    渲染动辄几分钟，而 voice 阶段之前还有一轮 LLM，绝不能跑完 TTS 才在最后一步炸掉。
    所以这里要覆盖真实渲染会用到的**全部**外部依赖，尤其是最后一公里那几样：

    - subtitles 滤镜（libass）：烧字幕，必需。
    - 视频编码器：必需。
    - drawtext 滤镜（+libfreetype/fontconfig）：**只在片尾黑卡开着时**才用到
      （render/video.py 的 outro 分支），所以由 needs_drawtext 控制，关掉卡片的用户
      不该被它挡住。
    - 源片有音轨：render/audio.py 用 `[0:a]`，视频-only 的源会在跑完 TTS + 混音之后
      才炸 —— 正是 preflight 最该拦的那一类。
    - 字体：只发 warning，见下。

    抛的一律是 FFmpegError 而不是裸 RuntimeError：裸 RuntimeError **不在**
    cli.PIPELINE_ERRORS 里，于是「你的 ffmpeg 没编 libass」这句本来写得很清楚的人话，
    用户实际看到的是一整页 traceback。FFmpegError 是 RuntimeError 子类且已在表里。

    字体为什么是 warning 而不是 error：实测 fontconfig 会**静默替换**成别的字体并正常
    渲染完（ffmpeg 9.0.1 拿不存在的 family 跑 drawtext 退出码 0）。所以字体不对的后果
    是「字体长得不一样」这种纯外观问题，不是失败；为它拦住整次渲染是本末倒置。而且检测
    本身依赖 fc-list（不一定装），查不了的时候如实说查不了 —— 不假装检查过。
    """
    if not has_filter("subtitles", ffmpeg=ffmpeg):
        raise FFmpegError(
            "你的 ffmpeg 没编 libass，subtitles 滤镜不可用，烧不了字幕。\n"
            "请重装：brew install homebrew-ffmpeg/ffmpeg/ffmpeg --with-libass"
        )
    if not has_encoder(video_encoder, ffmpeg=ffmpeg):
        raise FFmpegError(
            f"你的 ffmpeg 没有编码器 {video_encoder}，请改 project.yaml 的 render.video_encoder，"
            "或重装 ffmpeg"
        )
    if needs_drawtext and not has_filter("drawtext", ffmpeg=ffmpeg):
        raise FFmpegError(
            "你的 ffmpeg 没编 drawtext 滤镜（需要 libfreetype + fontconfig），"
            "画不了片尾黑卡。\n"
            "请重装 ffmpeg，或把 project.yaml 的 render.outro_card_seconds 设成 0 关掉卡片。"
        )
    if not Path(video).is_file():
        raise FileNotFoundError(f"找不到源视频 {video}，请检查 project.yaml 的 episodes[].video")
    if not has_audio_stream(Path(video), ffprobe=ffprobe):
        raise FFmpegError(
            f"源视频 {video} 里没有音轨，混音这一步（原声 ducking）没法做。\n"
            "这个源大概率是只拿了视频轨的 remux，请换一个带音轨的源片。"
        )
    for name in font_names:
        state = font_available(name)
        if state is True:
            continue
        if state is None:
            _warn_once(
                warnings,
                f"没装 fc-list，跳过了字体可用性检查（配的是 {name!r}）。"
                "字体真的缺了的话 fontconfig 会静默换一个，成片字体会跟预期不一样。",
            )
        else:
            _warn_once(
                warnings,
                f"fontconfig 里找不到字体 {name!r}，fontconfig 会静默替换成别的字体，"
                "成片的字幕/片尾卡字体会跟预期不一样（不影响出片）。",
            )
    return probe_duration(Path(video), ffprobe=ffprobe)


def _drain(stream: IO[str], sink: list[str]) -> None:
    """把一条管道读到 EOF。给 run_with_progress 的 stderr 排空线程用。

    读到一半管道被关掉（异常路径上 Popen.__exit__ 会关）会抛 ValueError / OSError，
    那时我们已经不要这份 stderr 了，静默收工就行 —— 让线程里冒异常只会往 stderr 打一段
    与真正错因无关的 traceback，把用户的注意力引错方向。
    """
    try:
        sink.append(stream.read())
    except (ValueError, OSError):  # pragma: no cover - 只在异常清理路径上走到
        pass


def run_with_progress(
    args: list[str],
    *,
    total_seconds: float,
    on_progress: Callable[[float], None] | None = None,
    ffmpeg: str = FFMPEG,
) -> str:
    """跟 run() 一样跑 ffmpeg，但额外加 -progress pipe:1，流式解析进度，
    每读完一个 progress 块就换算成 0.0~1.0 的比例回调 on_progress。

    时间字段的回退链见 progress_seconds。按「块」而不是按「行」回调，是因为一个块里
    out_time_us / out_time_ms / out_time 三个字段都会发，逐行处理会把回调打三遍。

    stderr 必须**并发**排空，不能等 stdout 读到 EOF 再读（原来就是这么写的）：管道容量
    只有 64KB，实测一次 60 秒编码就产生 6520 字节 stderr、240 秒成片约 26KB，一段
    per-frame warning（`Past duration ... too large`、HEVC 解码器抱怨）就能突破上限
    —— 然后 ffmpeg 阻塞在写 stderr、Python 阻塞在读 stdout，永久挂死且没有任何输出。
    -nostats 只是把噪音（实测 506 字节 + 4 个搅乱 tail 的 `\\r`）拿掉，**不能**当成
    修复：真正兜住这件事的是那个排空线程。
    """
    # -progress 是全局选项，放到 -i 之前才是它该在的位置（原来追加在输出文件名之后，
    # 碰巧能用而已）。argv 只拼一次，Popen 与出错消息共用同一个变量：原来出错分支自己
    # 重建了一遍字符串、且漏了 -progress pipe:1，报出来的命令不是真正跑的那条。
    argv = [ffmpeg, "-nostdin", "-nostats", "-progress", "pipe:1", *args]

    def report(fields: dict[str, str]) -> None:
        seconds = progress_seconds(fields)
        if seconds is None or on_progress is None or total_seconds <= 0:
            return
        on_progress(max(0.0, min(1.0, seconds / total_seconds)))

    # with + 异常路径上显式 kill：原来 Popen 既没进 with 也没 try/finally，on_progress
    # 一抛（reporter/rich 出错）或用户 Ctrl-C，ffmpeg 就变成孤儿继续烧 CPU、管道泄漏。
    # kill 必须在 __exit__ 之前：__exit__ 先关管道再 wait()，对一个还在跑的几分钟编码
    # 来说那个 wait() 自己就是一次挂死。
    with owned_popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    ) as process:
        try:
            drained: list[str] = []
            drainer = threading.Thread(
                target=_drain, args=(process.stderr, drained), daemon=True
            )
            drainer.start()

            block: dict[str, str] = {}
            for line in process.stdout:
                checkpoint()
                line = line.strip()
                if "=" not in line:
                    continue
                key, _, value = line.partition("=")
                block[key] = value
                if key != "progress":
                    continue
                # `progress=continue` / `progress=end` 是块的结束标记
                report(block)
                if value == "end" and on_progress is not None:
                    on_progress(1.0)
                checkpoint()
                block.clear()
            # 没有以 progress= 收尾的残块也要报一次：ffmpeg 被 kill / 提前断流时最后
            # 那个块是不完整的，丢掉它等于把「实际跑到哪」这条信息扔了。
            report(block)

            returncode = process.wait()
            # stdout 已经 EOF、进程已经退出，stderr 必然也到 EOF，这个 join 立刻返回。
            # 仍然给上限：宁可丢掉诊断信息，也不要把「出片」卡成永久挂死。
            drainer.join(STDERR_DRAIN_TIMEOUT_SECONDS)
            stderr = "".join(drained)
        except BaseException:
            process.kill()
            process.wait()
            if "drainer" in locals():
                drainer.join(STDERR_DRAIN_TIMEOUT_SECONDS)
            raise
    if returncode != 0:
        raise FFmpegError(
            f"ffmpeg 执行失败（退出码 {returncode}）：{shlex.join(argv)}\n"
            f"stderr 末尾 {STDERR_TAIL_LINES} 行：\n{tail(stderr)}"
        )
    return stderr


class _FrameTimeAssociation:
    """Pair monotonic showinfo ordinals with completed callbacks, never wait for PTS.

    Only metadata is retained, at most 64 entries TOTAL. Monotonic watermarks
    reject duplicates without retaining an ever-growing set of delivered frames.
    Overflow evicts the oldest unmatched ordinal, not recognition input.
    """

    def __init__(self, sink: Callable[[int, float], None]) -> None:
        self._sink = sink
        self._guard = threading.Lock()
        self._times: dict[int, float] = {}
        self._processed: set[int] = set()
        self._last_time = self._last_processed = self._floor = -1
        self.notified_count = 0
        self.error: BaseException | None = None

    @property
    def pending_count(self) -> int:
        with self._guard:
            return len(self._times) + len(self._processed)

    def timestamp(self, index: int, pts: float) -> None:
        self._accept(index, pts)

    def processed(self, index: int) -> None:
        self._accept(index, None)

    def _accept(self, index: int, pts: float | None) -> None:
        event = None
        with self._guard:
            if pts is None:
                if index <= self._last_processed:
                    return
                self._last_processed = index
            else:
                if index <= self._last_time or not math.isfinite(pts):
                    return
                self._last_time = index
            if index <= self._floor:
                return
            if pts is None:
                if index in self._times:
                    event = (index, self._times.pop(index))
                else:
                    self._processed.add(index)
            elif index in self._processed:
                self._processed.remove(index)
                event = (index, pts)
            else:
                self._times[index] = pts
            if len(self._times) + len(self._processed) > 64:
                oldest = min(self._times.keys() | self._processed)
                self._times.pop(oldest, None)
                self._processed.discard(oldest)
                self._floor = oldest
        if event is not None:
            try:
                self._sink(*event)
            except Exception:
                return
            with self._guard:
                self.notified_count += 1

    def check_error(self) -> None:
        if self.error is not None:
            raise self.error


_LIVE_SHOWINFO = re.compile(
    r"\[(?P<instance>Parsed_showinfo_\d+ @ [^\]]+)\]\s+"
    r"n:\s*(?P<index>\d+)\s+pts:\s*\S+\s+pts_time:(?P<pts>\S+)"
)


def _drain_frame_times(
    stream: IO[str], sink: list[str], association: _FrameTimeAssociation,
    interrupt: Callable[[], None] | None = None,
) -> None:
    """Preserve full stderr while observing one output showinfo instance.

    The caller supplies a single output showinfo. Other filter instances and
    duplicate frame lines cannot create notifications. Reader-thread cancellation
    is handed back to the owner AND interrupts its exact decoder's read/wait,
    while the pipe continues to be drained for cleanup. Never request scope-wide
    Stop: other children in the same media task are not owned by this operation.
    """
    instance = None
    try:
        for line in stream:
            sink.append(line)
            match = _LIVE_SHOWINFO.search(line)
            if match is None or association.error is not None:
                continue
            if instance is None:
                instance = match["instance"]
            if match["instance"] != instance:
                continue
            try:
                pts = float(match["pts"])
            except ValueError:
                continue
            try:
                association.timestamp(int(match["index"]), pts)
            except BaseException as error:
                association.error = error
                if interrupt is not None:
                    try:
                        interrupt()
                    except OSError:
                        pass  # Keep the original exception and continue draining.
    except (ValueError, OSError):  # same shutdown policy as the original _drain
        pass


def run_raw_frames(
    args: list[str],
    *,
    frame_size: int,
    on_frame: Callable[[bytes], None],
    on_frame_time: Callable[[int, float], None] | None = None,
    ffmpeg: str = FFMPEG,
) -> str:
    """跑一条把 rawvideo 写到 stdout 的 ffmpeg，每凑满 frame_size 字节就回调一次 on_frame。

    返回 stderr 全文（已按 UTF-8 + errors="replace" 解码，理由同 run）。参数怎么拼（滤镜、
    输出格式、`-` 作为输出）是调用方的事，这一层只管管道与错误处理。

    帧是**流式**交出去的，不在内存里攒：一集 24 分钟按每秒 4 帧取、每帧 1280×202 灰度，
    合计约 1.5 GB。

    stderr 必须**并发**排空，理由同 run_with_progress：调用方往往开着 showinfo（每帧一行，
    一集几千行），一旦写满 64KB 的管道，ffmpeg 阻塞在写 stderr、这里阻塞在读 stdout，
    永久挂死。stdout 是二进制，所以 Popen 不开 text 模式，stderr 单独套一层 TextIOWrapper
    再交给 _drain。

    stdout 末尾剩下不足一帧的字节时抛 FFmpegError：那是「帧大小算错了」或「输出格式不是
    调用方以为的那个」，静默丢掉会让后面每一帧都错位。on_frame 抛异常（包括 Ctrl-C）时
    先 kill 子进程再往外抛，理由同 run_with_progress。
    """
    if frame_size <= 0:
        raise ValueError(f"frame_size 必须是正数，收到 {frame_size}")
    _require_binary(ffmpeg)
    argv = [ffmpeg, "-nostdin", "-nostats", *args]
    with owned_popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        try:
            drained: list[str] = []
            stderr_text = io.TextIOWrapper(process.stderr, encoding="utf-8", errors="replace")
            association = None if on_frame_time is None else _FrameTimeAssociation(on_frame_time)
            if association is None:
                drainer = threading.Thread(target=_drain, args=(stderr_text, drained), daemon=True)
            else:
                context = copy_context()
                drainer = threading.Thread(
                    target=context.run,
                    args=(_drain_frame_times, stderr_text, drained, association, process.kill),
                    daemon=True,
                )
            drainer.start()

            leftover = 0
            ordinal = 0
            while True:
                checkpoint()
                if association is not None:
                    association.check_error()
                frame = process.stdout.read(frame_size)
                checkpoint()
                if len(frame) < frame_size:
                    leftover = len(frame)
                    break
                on_frame(frame)
                checkpoint()
                if association is not None:
                    association.processed(ordinal)
                ordinal += 1

            returncode = process.wait()
            drainer.join(STDERR_DRAIN_TIMEOUT_SECONDS)
            stderr = "".join(drained)
            if association is not None:
                association.check_error()
        except BaseException:
            process.kill()
            process.wait()
            if "drainer" in locals():
                drainer.join(STDERR_DRAIN_TIMEOUT_SECONDS)
            raise
    if returncode != 0:
        raise FFmpegError(
            f"ffmpeg 执行失败（退出码 {returncode}）：{shlex.join(argv)}\n"
            f"stderr 末尾 {STDERR_TAIL_LINES} 行：\n{tail(stderr)}"
        )
    if leftover:
        raise FFmpegError(
            f"ffmpeg 的帧管道末尾剩下 {leftover} 字节，不足一帧（每帧 {frame_size} 字节）。"
            f"帧大小与输出格式对不上：{shlex.join(argv)}"
        )
    return stderr


def run_pcm(
    video: Path,
    *,
    start: float,
    duration: float,
    sample_rate: int,
    ffmpeg: str = FFMPEG,
) -> bytes:
    """读取指定片段的单声道 s16le PCM，返回二进制 stdout。

    AV 匹配只读有界片段：150 秒、8kHz、16 位单声道约 2.4 MB，适合一次捕获。
    stdout 是原始音频字节，不能开 text 模式；只有报错时才解码 stderr。
    """
    _require_binary(ffmpeg)
    _require_source_video(video)
    argv = [
        ffmpeg,
        "-nostdin",
        "-nostats",
        "-hide_banner",
        "-v",
        "error",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(video),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "s16le",
        "-c:a",
        "pcm_s16le",
        "-",
    ]
    completed = capture_run(argv, capture_output=True, stdin=subprocess.DEVNULL)
    if completed.returncode != 0:
        raise FFmpegError(
            f"ffmpeg 退出码 {completed.returncode}，命令：\n"
            f"{shlex.join(argv)}\n\n"
            f"stderr 末尾 {STDERR_TAIL_LINES} 行：\n{tail(_decode(completed.stderr))}"
        )
    return completed.stdout


def escape_filter_arg(value: str) -> str:
    """把任意字符串包成 filtergraph 里安全的一个 AVOption 值（含外层单引号）。

    值要过**两层**反转义，两层的规则不一样，这是这个函数唯一的难点：

    - **层 1：filtergraph 描述解析器。** 用 av_get_token 找 filter 参数的结尾，终止符
      是 `[],;`。它对引号的处理是「见到 `'` 就一路原样拷贝到下一个 `'`」——注意是
      *原样*，引号里的反斜杠**不**在这一层被消耗。代价是引号里放不进字面单引号。
    - **层 2：filter 自己的 AVOption 分词器。** 拿到层 1 的输出，按 `:` 切 key=value，
      同样用 av_get_token，这一层才会把 `\\X` 还原成 `X`、把裸的 `'` 当引号吃掉。

    所以规则是「先按层 2 转义，再用层 1 的引号把结果整体裹住」：

    1. 给层 2：`\\` → `\\\\`、`'` → `\\'`、`:` → `\\:`
    2. 给层 1：把上一步结果里剩下的字面 `'` 写成 `'\\''`（闭引号 + 转义引号 + 重开引号）

    于是一个字面单引号最终展开成 `\\'\\''`：`\\'` 是给层 2 的，`'...'` 的开合是给层 1 的。

    空格、`[]`、`,`、`;`、中文都不用管：层 1 的引号已经护住它们，层 2 也不拿它们当分隔符
    （实测 ffmpeg 9.0.1 这几类本来就 rc=0）。留着引号还顺带护住路径首尾的空白。

    实测（ffmpeg 9.0.1，真跑 subtitles 与 drawtext）：
    - 只做第 1 步 → 冒号让层 1 就地报 `Error parsing a filter description`
    - 只做第 2 步 → `\\` 会被层 2 吃掉，`a\\b` 变成 `ab`
    - 两步都做 → `' : \\ [ ] , ; = % 中文` 全部 rc=0

    已知局限：层 2 会掐掉**值本身**首尾的空白（首尾要保住得在层 2 再套一层引号）。
    路径不受影响（以 `/` 开头、以 `.ass` 结尾），drawtext 文案首尾空白会丢，但居中
    渲染时看不出来，所以不为它把转义再复杂化。
    """
    inner = value.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
    return "'" + inner.replace("'", "'\\''") + "'"


def escape_filter_path(path: Path) -> str:
    """filtergraph 里的文件路径。源片名常带方括号和空格，撇号目录（`O'Brien/`）也不罕见。"""
    return escape_filter_arg(str(path))
