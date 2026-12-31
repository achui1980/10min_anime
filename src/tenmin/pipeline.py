"""阶段编排。每个阶段读上游文件、写自己的文件，靠 mtime 决定是否跳过。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.util import load_yaml_guess_indent

from tenmin import atomic, config_slices
from tenmin.character_graph.aliases import discover_aliases
from tenmin.character_graph.service import GraphPreparation, prepare_character_graph
from tenmin.config import (
    EpisodeConfig,
    ProjectConfig,
    Settings,
    _parse_project_yaml,
    load_project,
)
from tenmin.content_check.models import CheckOutcome, ContentCheckError
from tenmin.content_check.service import check_video
from tenmin.docgen.narration import render_narration
from tenmin.docgen.table import render_table
from tenmin.ingest.normalize import build_track, credit_range_source
from tenmin.ingest.ocr_correction import prepare_asr, select_corrected
from tenmin.ingest.resolve import _is_usable_cache, resolve_subtitle_source
from tenmin.mask import DEFAULT_SIGMA, load_mask
from tenmin.models import (
    SPEECH_KINDS,
    DialogueTrack,
    Script,
    SignalReport,
    Timeline,
    TranslatedTrack,
    VoiceTrack,
)
from tenmin.progress import NullProgressReporter, ProgressReporter
from tenmin.render.alignment import apply_alignment
from tenmin.render.audio import mix_audio
from tenmin.render.ffmpeg import (
    FFmpegBinaryError,
    FFmpegError,
    preflight,
    probe_duration,
    probe_frame_rate,
)
from tenmin.render.subtitles import check_cue_legibility, render_ass
from tenmin.render.timeline import build_timeline, detect_voice_pauses, sentence_cues
from tenmin.render.tts import TTSEngine, synthesize_track
from tenmin.render.video import render_video
from tenmin.script import llm, speakers
from tenmin.script.alignment import AlignmentError, Bindings, CueRef
from tenmin.script.alignment_cache import prepare_alignment
from tenmin.script.event_cache import prepare_events
from tenmin.script.events import EventError, format_events
from tenmin.script.factual_models import PersistedReviewReport, ReviewRun
from tenmin.script.llm import (
    LLMConfigurationError,
    LLMError,
    LLMProvider,
    LLMSchemaError,
)
from tenmin.script.single import generate_script
from tenmin.script.usage import UsageRecord, write_usage
from tenmin.script.validate import ScriptValidationError
from tenmin.signals.aggregate import build_report
from tenmin.translate.glossary import (
    effective_glossary,
    load_glossary,
    merge_glossary,
    save_glossary,
)
from tenmin.translate.lines import passthrough_track, translate_track
from tenmin.translate.srt_writer import render_zh_srt

# translate 紧跟 ingest：它吃对白轨，而下游的解说稿要用它回写的累积术语表。
#
# **已知的顺序错位，已知且无害**：signals 是全局阶段（run_pipeline 在按集纵向循环
# **之前**就把所有集跑完），而 translate 住在纵向循环里 —— 所以真实执行顺序是 signals
# 先于 translate。这不违反任何依赖：signals 不读对白文本，只看时间戳与字数，跟语言无关。
# 这张表里的位置表达的是「逻辑上它紧跟 ingest」以及 --only / --from 的语义顺序。
# GUI 默认全选 STAGES；仅 CLI 展开可选的收费提取阶段。
CLI_STAGES = [
    "ingest",
    "translate",
    "signals",
    "events",
    "script",
    "docgen",
    "voice",
    "alignment",
    "timeline",
    "audio",
    "render",
    "check",
]
_OPTIONAL_STAGES = {"events", "alignment"}
STAGES = [stage for stage in CLI_STAGES if stage not in _OPTIONAL_STAGES]


def episode_stem(episode: int) -> str:
    """全项目所有按集产物的统一文件名前缀。至少两位，三位集号不截断。"""
    return f"E{episode:02d}"


# 产物布局的唯一权威表：方法名 -> (子目录, 文件名后缀)。后缀为空串表示产物是目录本身。
#
# 这些字符串是**磁盘上的存量契约**：work/ 下有 100 多个已生成的产物，改一个字符就等于
# 全部存量失效（流水线会认为什么都没跑过，重新调 LLM、重新 TTS、重新渲染几十分钟）。
# tests/test_pipeline.py 的 FROZEN_LAYOUT 按字面量逐条锁死这张表拼出来的结果。
#
# 目录名带序号前缀（01_/02_/…）是刻意的：`ls work/<slug>` 就能按流水线顺序读出来。
# 三个例外：out/ 不带序号，因为它是给人看的交付物目录，不是中间产物；srt/ 是输入目录，
# 理由见 asr_cache 那条；zh/ 是翻译阶段的中间产物目录，理由见 zh_lines 那条。
_ARTIFACTS: dict[str, tuple[str, str]] = {
    "dialogue": ("01_dialogue", ".dialogue.json"),
    "signals": ("02_signals", ".signals.json"),
    "events": ("02_signals", ".events.json"),
    "events_usage": ("02_signals", ".events.usage.json"),
    "events_overrides": ("02_signals", ".events.overrides.json"),
    # 推测的说话人；对白没变就复用，手改保留。
    "speakers": ("01_dialogue", ".speakers.json"),
    "script": ("03_script", ".script.json"),
    # 诊断产物，不参与 script 新鲜度；报告用正式 script 字节摘要绑定。
    "script_review": ("03_script", ".review.json"),
    "script_review_drafts": ("03_script", ".review-drafts.json"),
    # 只在 LLM 连续 N 轮都没输出合 schema 的 JSON 时才写：存最后一次的**原始**模型
    # 输出。刻意跟 script.json 同目录：出事时用户看的就是 03_script/，把现场放在别处
    # 只会让人找不到。它不是任何阶段的输入或输出，不参与 _is_fresh。
    "script_raw": ("03_script", ".raw.txt"),
    # 只在语义校验（script/validate.py）连续 N 轮都没过时才写：存最后一次那份
    # **schema 合法但语义没过**的 Script。刻意跟 script_raw 分开一个槽位而不是复用它：
    # raw.txt 存的是「连 schema 都不合法的原始文本」，两者形态完全不同（一个是 JSON、
    # 一个可能是任意垃圾），共用一个文件名会让用户打开它时不知道该期待什么。
    # 它不是任何阶段的输入或输出，不参与 _is_fresh。
    "script_rejected": ("03_script", ".rejected.json"),
    # script 阶段**每次真正跑完都写**（哪怕一条 warning 都没有，写空列表）：
    # 原来 warnings 只在内存里攒着、运行末尾由 cli.py 打一次黄字，既不落盘也不进
    # 对照表；而阶段一旦 fresh 就被跳过，重跑连那次黄字都不再出现。于是 validate.py
    # 里那批「只给 warning」的检查（锚点落窗外、画面拉伸超界、留白引不到原声、时间线
    # 倒退）在「没人盯终端」的用法下等于空转。
    # 空列表与文件缺失刻意区分开：空 = 查过了没发现问题，缺失 = 从没跑过。每次都写
    # 也顺带避免上一跑的警告文件变成过期的谎言。
    # 它不是任何阶段的输入或输出，不参与 _is_fresh。
    "script_warnings": ("03_script", ".warnings.json"),
    # 诊断产物，不参与 _is_fresh；失败也写下本次已耗的用量。
    "script_usage": ("03_script", ".usage.json"),
    "table": ("out", ".解说方案.md"),
    "narration": ("out", ".narration.txt"),
    # 翻译阶段。目录刻意不占 0N 编号：现有的 01_dialogue → 07_render 是连续的，
    # 真按执行顺序插进去要把后面六个目录全部改名，而这些字符串是磁盘上的存量契约
    # （改一个字符，work/ 下已有的全部产物路径失配），同时全仓大量注释按名字引用它们。
    # docgen 把给人看的东西写进 out/ 已经立了「编号不等于执行顺序」这个先例。
    # 项目级的累积术语表也住这个目录，但它不带集号，所以不在本表里（见 Paths.glossary）。
    "zh_lines": ("zh", ".zh.json"),
    # 中文字幕是交付物，跟解说方案、配音文本并排放 out/：那个目录的约定是
    # 「给人看的东西都在这」，标准 SRT 可以直接拖进播放器。
    "zh_subtitles": ("out", ".zh.srt"),
    # 只有 source=asr 且真正翻译时才写；不是新鲜度输入或输出。
    "zh_usage": ("zh", ".usage.json"),
    "voice_dir": ("04_voice", ""),
    "voice": ("04_voice", ".voice.json"),
    "alignment": ("04_voice", ".alignment.json"),
    "alignment_usage": ("04_voice", ".alignment.usage.json"),
    "alignment_overrides": ("04_voice", ".alignment.overrides.json"),
    "timeline": ("05_timeline", ".timeline.json"),
    "subtitles": ("05_timeline", ".ass"),
    "mixed_audio": ("06_audio", ".mixed.m4a"),
    "video": ("07_render", ".mp4"),
    "check_dir": ("08_check", ""),
    # 人工审核后写下的遮罩标注（哪些成片时刻要打马赛克/模糊）。它是 render 阶段的
    # **输入**，所以改了它就会触发重渲染。
    #
    # 落点是 08_check/ 下的**兄弟文件**（E02.mask.json），不是 08_check/E02/ 目录里面。
    # 原因只有一个：content_check 对 08_check/E{NN}/ 目录有所有权标记的约定
    # （非空目录里必须有 .tenmin-content-check 且内容是 "1\n"，否则报「非本工具拥有的
    # 非空输出目录」）。标注要是落在那个目录里、且先于 check 写入，后面的 check 就
    # 会被自己人写的目录挡在门外。做成兄弟文件就没有这层耦合。
    "mask": ("08_check", ".mask.json"),
    # 语音转写的落点。它（连同下面的 ocr_cache）是本表里仅有的落在 srt/（输入目录）里的条目，也是
    # 仅有的既不在带序号的阶段目录、也不在 out/ 交付目录里的，刻意的：这份 SRT 是双重身份的
    # —— 它是 ingest 自己产出的缓存，同时也是下一次运行的**输入**（转差了就手改，
    # _is_usable_cache 会按 mtime 认它、照样按 kind="asr" 复用，所以手改的结果仍然
    # 被当成机器听写，下游该繁转简还是该翻译不因手改而变，见 resolve 的 SubtitleSource
    # docstring；它**不会**走 resolve 的「手传 SRT」那条分枝 —— 手改一份缓存文件不会
    # 往 project.yaml 的 episodes[].srt 里放任何东西）。放进 srt/ 才让「手传的字幕和
    # 机器听写的字幕在同一个抽屉里、名字上一眼分得开」这件事成立。
    #
    # 后缀 `.asr.srt` 应当跟 ingest/resolve.py 的 _ASR_SUFFIX 保持一致，而这里是那个
    # 名字的**唯一权威**：resolve 只收一个现成的 cache 路径、对它的名字形状不作任何
    # 要求。所以不一致只丢观感（改成 `.transcribed.srt` 会得到 `E11.transcribed.embedded.srt`
    # 这种名字，而规范名得到的是干净的 `E11.embedded.srt`），不会撞车 —— 防撞车全靠
    # _embedded_dest 的 `Path(name).stem`。
    "asr_cache": ("srt", ".asr.srt"),
    # 画面 OCR 的落点。跟 asr_cache 同样的双重身份（ingest 自己产出的缓存 + 下一次运行的
    # 输入，认错了就手改，按 mtime 复用、照样按 kind="ocr" 处置），同样住 srt/。后缀跟
    # ingest/resolve.py 的 _OCR_SUFFIX 保持一致，这里是唯一权威。
    "ocr_cache": ("srt", ".ocr.srt"),
}


class Paths:
    """一个 project 的全部阶段产物路径。

    每个方法都是 _ARTIFACTS 表的一行薄包装。刻意保留显式方法而不是 __getattr__
    动态派发：调用点（pipeline / cli / 一堆测试）到处在用 paths.script(2)，
    动态派发会让拼错的名字变成运行时 AttributeError、IDE 跳转与补全全失效。
    这里要的是「布局知识只有一份」，不是「代码行数最少」。
    （这段原来写着方法个数，而那个数字在加第 14 个条目时就已经过期了 ——
    真正锁住「表与方法一一对应」的是 test_paths_exposes_exactly_the_frozen_artifacts。）

    表外还挂着一个 property（glossary）：项目级产物不带集号，_artifact() 拼不出来，
    理由见它自己的 docstring。
    """

    def __init__(self, root: Path):
        self.root = Path(root)

    def _artifact(self, kind: str, episode: int) -> Path:
        subdir, suffix = _ARTIFACTS[kind]
        return self.root / subdir / f"{episode_stem(episode)}{suffix}"

    def dialogue(self, episode: int) -> Path:
        return self._artifact("dialogue", episode)

    def speakers(self, episode: int) -> Path:
        return self._artifact("speakers", episode)

    def signals(self, episode: int) -> Path:
        return self._artifact("signals", episode)

    def events(self, episode: int) -> Path:
        return self._artifact("events", episode)

    def events_usage(self, episode: int) -> Path:
        return self._artifact("events_usage", episode)

    def events_overrides(self, episode: int) -> Path:
        return self._artifact("events_overrides", episode)

    def script(self, episode: int) -> Path:
        return self._artifact("script", episode)

    def script_review(self, episode: int) -> Path:
        return self._artifact("script_review", episode)

    def script_review_drafts(self, episode: int) -> Path:
        return self._artifact("script_review_drafts", episode)

    def script_raw(self, episode: int) -> Path:
        return self._artifact("script_raw", episode)

    def script_rejected(self, episode: int) -> Path:
        return self._artifact("script_rejected", episode)

    def script_warnings(self, episode: int) -> Path:
        return self._artifact("script_warnings", episode)

    def script_usage(self, episode: int) -> Path:
        return self._artifact("script_usage", episode)

    def table(self, episode: int) -> Path:
        return self._artifact("table", episode)

    def narration(self, episode: int) -> Path:
        return self._artifact("narration", episode)

    def zh_lines(self, episode: int) -> Path:
        return self._artifact("zh_lines", episode)

    def zh_subtitles(self, episode: int) -> Path:
        return self._artifact("zh_subtitles", episode)

    def zh_usage(self, episode: int) -> Path:
        return self._artifact("zh_usage", episode)

    @property
    def glossary(self) -> Path:
        """跨集累积的专有名词表。

        项目级、不带集号 —— 它的全部意义就是让第 2 集知道第 1 集把人名译成了什么。
        所以它进不了 _ARTIFACTS：那张表的每一行都要靠集号才拼得出文件名。
        刻意是 property 而不是方法：按集产物那张表有个测试断言 Paths 上可调用的公开
        名字集合正好等于表里的键，property 不是 callable，自动落在那个集合之外。

        目录名刻意从 _ARTIFACTS["zh_lines"] 上取而不是再写一个 "zh" 字面量：术语表跟
        逐集译文必须同目录（`ls work/<slug>/zh` 要能一眼看全翻译阶段的中间产物），
        而两份字面量之间没有任何机制能防止它们分叉。
        """
        return self.root / _ARTIFACTS["zh_lines"][0] / "glossary.json"

    def voice_dir(self, episode: int) -> Path:
        return self._artifact("voice_dir", episode)

    def voice(self, episode: int) -> Path:
        return self._artifact("voice", episode)

    def alignment(self, episode: int) -> Path:
        return self._artifact("alignment", episode)

    def alignment_usage(self, episode: int) -> Path:
        return self._artifact("alignment_usage", episode)

    def alignment_overrides(self, episode: int) -> Path:
        return self._artifact("alignment_overrides", episode)

    def timeline(self, episode: int) -> Path:
        return self._artifact("timeline", episode)

    def subtitles(self, episode: int) -> Path:
        return self._artifact("subtitles", episode)

    def mixed_audio(self, episode: int) -> Path:
        return self._artifact("mixed_audio", episode)

    def video(self, episode: int) -> Path:
        return self._artifact("video", episode)

    def check_dir(self, episode: int) -> Path:
        return self._artifact("check_dir", episode)

    def mask(self, episode: int) -> Path:
        """人工审核写下的遮罩标注，是 render 阶段的输入之一。"""
        return self._artifact("mask", episode)

    def asr_cache(self, episode: int) -> Path:
        """语音转写结果的落点，也是 resolve_subtitle_source 的 cache 参数。"""
        return self._artifact("asr_cache", episode)

    def ocr_cache(self, episode: int) -> Path:
        """画面 OCR 结果的落点，也是 resolve_subtitle_source 的 ocr_cache 参数。"""
        return self._artifact("ocr_cache", episode)


def stages_from(stage: str, *, include_events: bool = False) -> list[str]:
    stages = CLI_STAGES if include_events or stage in _OPTIONAL_STAGES else STAGES
    if stage not in stages:
        raise ValueError(f"未知阶段 {stage!r}，可选：{', '.join(stages)}")
    return stages[stages.index(stage) :]


def events_enabled(
    cfg: ProjectConfig, *, only: Sequence[str] | None = None, from_stage: str = "ingest"
) -> bool:
    """传原始选择；从上游展开的阶段列表也含 events，但不代表显式启用。"""
    explicit = "events" in only if only is not None else from_stage == "events"
    return cfg.events.enabled or explicit


def resolve_stages(
    *, from_stage: str = "ingest", only: Sequence[str] | None = None, include_events: bool = False
) -> list[str]:
    """按流水线顺序解析阶段。默认保留旧视图，显式选可选阶段或 include_events 时展开 CLI 表。

    CLI 与 run_pipeline 共用这一份实现。原先两边各算一遍（cli.py 算出来只为校验，
    再把 only/from_stage 原样传给 run_pipeline 让它重算），两份逻辑随时会分叉。

    only 给了就忽略 from_stage。只过滤阶段表，所以传进来的顺序无所谓、重复也无所谓；
    含未知阶段则抛 ValueError。only 传空序列（不是 None）表示「什么都不跑」，
    这个语义是刻意保留的既有行为。
    """
    if only is not None:
        stages = CLI_STAGES if include_events or _OPTIONAL_STAGES.intersection(only) else STAGES
        unknown = [stage for stage in only if stage not in stages]
        if unknown:
            raise ValueError(f"未知阶段 {unknown[0]!r}，可选：{', '.join(stages)}")
        return [stage for stage in stages if stage in only]
    return stages_from(from_stage, include_events=include_events)


# 两个都走 atomic.write_text：产物半途被打断时，正式路径上要么是完整的旧内容、
# 要么根本不存在，绝不会留下一个 mtime 最新的半截文件让 _is_fresh 判成「已最新」。
def _write_json(path: Path, payload: str) -> None:
    atomic.write_text(path, payload)


def _write_text(path: Path, text: str) -> None:
    atomic.write_text(path, text)


def _is_fresh(outputs: list[Path], inputs: list[Path]) -> bool:
    """产物是否已经比输入新，可以整段跳过。

    语义与已知局限（改这个函数前先读完）：

    1. **前提是「产物要么不存在、要么完整」，而这个前提现在是被兜住的**。判据只有
       mtime，而被 Ctrl-C 打断的 ffmpeg / TTS 曾经会留下一个 mtime 恰好最新的半截文件，
       纯 mtime 比较必然把它当成最新产物直接跳过，坏产物一路进成片。**现在全部产物写入
       都走 `tenmin.atomic`**（临时 `.part` + `os.replace`，正式路径上永远只有完整
       内容；tests/test_source_hygiene.py 有一条审计守着「不许直接 write_text」），
       所以「写了一半」这一类已经到不了这里。
       这里另外还留着一条最低成本的兜底：**0 字节产物一律视为不新鲜**。本流水线没有
       任何一个阶段会合法地产出空文件（json/md/txt/m4a/mp4 都有内容），所以这条规则
       不会误伤；它挡的是「刚 open 就被打断」这一类，跟原子写是两层独立的保险。
    2. **inputs 必须包含这个阶段的配置切片**（run_pipeline 里的 is_fresh 包装自动加上，
       见 tenmin.config_slices）。漏了它就等于这个阶段的配置旋钮改了都不生效。原来这里
       放的是整个 project.yaml，结果是改任何一个旋钮、登记任何一集，全部阶段一起过期。
    3. **inputs 一个都不存在时返回 True（跳过）**，见下面的注释。
    """
    if not outputs:
        return False
    for path in outputs:
        try:
            stat = path.stat()
        except FileNotFoundError:
            return False
        if stat.st_size == 0:
            return False
    existing_inputs = [p for p in inputs if p.exists()]
    if not existing_inputs:
        # 刻意跳过而不是重跑：一个输入都不存在时重跑只可能崩（run_ingest 读不到 SRT）
        # 或产出垃圾，而跳过至少保住磁盘上已有的产物。配置切片进了 inputs 之后这个分支在
        # run_pipeline 里已经走不到（切片在开跑前必然已落盘），留着只为不给库调用方/单测
        # 埋 FileNotFoundError。
        return True
    newest_input = max(p.stat().st_mtime_ns for p in existing_inputs)
    oldest_output = min(p.stat().st_mtime_ns for p in outputs)
    return oldest_output >= newest_input


def _timeline_inputs(
    paths: Paths, episode: int, track: VoiceTrack, video_inputs: list[Path]
) -> list[Path]:
    """timeline 会读取的 voice 元数据、缓存音频、对白轨与源片。"""
    return [
        paths.script(episode),
        paths.voice(episode),
        paths.dialogue(episode),
        *(paths.voice_dir(episode) / chunk.path for chunk in track.chunks),
        *video_inputs,
    ]


def _is_fresh_stamped(outputs: list[Path], inputs: list[Path], stamp: Path) -> bool:
    """给「内容不变就不写」的全局阶段（ingest / signals）用的新鲜度判据。

    这两个阶段在产出跟盘上逐字节相同时不改写产物、保住旧 mtime，下游才不会因为「内容
    没变、mtime 变了」被连带判过期（登记一集新番时 ingest 会把全部集重跑一遍，这条就是
    让已有的集纹丝不动的关键）。代价是产物的 mtime 不再代表「这个阶段上次跑完的时刻」：
    改一个不影响产出的阈值，重跑之后产物照样比切片旧，纯按产物判就会**每次**都重跑。
    所以这里按「上次跑完」的戳子判输入，同时核对产物的字节身份。失败的运行留下空戳子，
    不能退回按可能只写了一部分的产物判新鲜。

    戳子不存在（升级前的项目）或是旧版纯文本时退回按产物判，避免升级后白跑一遍。
    """
    if not _is_fresh(outputs, []):
        return False
    if not stamp.is_file():
        return _is_fresh(outputs, inputs)
    try:
        payload = stamp.read_text(encoding="utf-8")
        if not payload:
            return False
        recorded = json.loads(payload)
    except (OSError, UnicodeError):
        return False
    except ValueError:
        # 旧版戳子只有阶段名；仅它们可以按产物 mtime 退回判定。
        if payload == f"{stamp.stem}\n":
            return _is_fresh(outputs, inputs)
        return False
    if not isinstance(recorded, dict) or recorded != config_slices.output_digests(outputs):
        return False
    return _is_fresh([stamp], inputs)


def _active_episodes(cfg: ProjectConfig) -> list[EpisodeConfig]:
    """登记过来源（srt 或 video）的集。预填条目（只写了 op/ed）不参与任何阶段。"""
    return [episode for episode in cfg.episodes if episode.has_source]


def _source_duration(cfg: ProjectConfig, episode: EpisodeConfig) -> float | None:
    """尽力拿这一集源视频的真实片长；拿不到就返回 None（让调用方退化到字幕末尾）。

    刻意把**探测**类失败都吞成 None：ingest 是唯一不需要视频的阶段，「只有 SRT」是
    文档里写明的合法用法（`tenmin run <slug> --only ingest` 就能出对白轨与信号），
    绝不能因为视频缺失就把它打死。三类被吞掉的失败：

    - ValueError：project.yaml 的这一集没写 video（video_path 自己抛的）。
    - 文件不在：写了 video 但文件还没到位（下载中、换过外置盘）。
    - FFmpegError / OSError：文件在但 ffprobe 读不出（0 字节壳子、不是视频、
      容器元数据坏掉）。

    **`FFmpegBinaryError` 例外，它必须响亮地抛出去。** 「`render.ffprobe_path` 配错了」
    跟「这个文件探不出时长」是两件完全不同的事：前者一路降级下去的后果是 ingest 阶段
    **完全静默地**用字幕末尾当片长，而那会系统性挪动整个 ED 窗（实测真实片长比字幕
    末尾长 1.8~24.3 秒）—— 用户既没有报错也没有 warning，只有一个 OP/ED 判得不对的
    成片。它是 FFmpegError 子类，所以 except 的顺序（窄的在前）就是全部机制。

    剩下的降级是静默的：退化后的 duration 会照常写进 dialogue.json，`tenmin inspect`
    第一行就打它，对着片长一眼能看出是不是字幕末尾。
    """
    try:
        path = cfg.video_path(episode)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        return probe_duration(path, ffprobe=cfg.render.ffprobe_path)
    except FFmpegBinaryError:
        raise
    except (FFmpegError, OSError):
        return None


def _ingest_inputs(cfg: ProjectConfig) -> list[Path]:
    """ingest 阶段的新鲜度输入。

    每集取「手传字幕」与「源视频」里**配置了**的那些 —— 判据是字段不是 None，这一层
    压根不查文件在不在（存在性过滤在 _is_fresh 里做：`[p for p in inputs if p.exists()]`）。
    原来只取字幕，对一个只有视频的集会得到空列表 —— 而空输入在新鲜度判据里等于
    「跳过」，于是换了片源也不会重跑。
    反过来也别顺手把整份列表滤空：那样 ingest 就只盯配置切片，「改了字幕再重跑」
    会被静默 stage_skip，下游各阶段因为 dialogue.json 没变而跟着一起跳过。
    两条不变量各有一条测试守着。

    刻意**不**把 ingest 自己落在 srt/ 里的那三份产物算进来 —— 语音转写的缓存
    （Paths.asr_cache，`E{NN}.asr.srt`）、画面 OCR 的缓存（Paths.ocr_cache，
    `E{NN}.ocr.srt`）与软字幕轨抽出来的那份（`E{NN}.embedded.srt`，
    见 ingest.resolve 的 _embedded_dest）：算进输入会让「解析完写出这份 SRT」这个动作
    立刻使 ingest 变得不新鲜，每次都重跑。两者各自的失效判据都在 ingest.resolve 里对着
    源视频判（缓存按 mtime 复用，抽出来那份每次重写）。当前实现三份都进不来（输入只来自
    episodes[].srt），所以这一段不是在描述一层真实过滤，而是给「顺手 glob 一下 srt/
    目录」这个改法留的警告 —— 三份都得排除，不是只排除转写缓存那一份。

    也别把 None 留在返回值里：唯一的消费者是 run_pipeline 的 ingest 分枝，而
    _is_fresh 对每个输入调 Path.exists，一个 None 会把它崩成 AttributeError ——
    指不到「这一集是生肉」这个根因。
    """
    inputs: list[Path] = []
    for episode in _active_episodes(cfg):
        srt = cfg.srt_path(episode)
        if srt is not None:
            inputs.append(srt)
        if episode.video is not None:
            inputs.append(cfg.video_path(episode))
    return inputs


def _translate_inputs(paths: Paths, episode: int) -> list[Path]:
    """翻译阶段的新鲜度输入。

    只看对白轨。累积术语表刻意**不**在里面：它既是这个阶段的输入（喂给模型的「已定
    术语」）又是它的输出（回写新认出来的词），算进输入集会让这个阶段永远不新鲜 ——
    每一次运行都重跑，每一次都重新付一集的翻译费。

    代价是：手改了术语表不会让已经翻好的集自动重翻（要 --force）。这是有意的取舍 ——
    改译名的主要目的是让**后面**几集用对写法，而那条路是通的（下一集的 translate 会读到
    改后的表）。解说稿那边不一样：那张表是它 prompt 的一部分，所以它把表算进了输入，
    见 _script_inputs。
    """
    return [paths.dialogue(episode)]


def _script_inputs(paths: Paths, episode: int) -> list[Path]:
    """解说稿阶段的新鲜度输入。

    累积术语表（zh/glossary.json）在里面，因为它是 prompt 的一部分：run_script 把它叠上
    project.yaml 手写的那份喂给模型。表变了旧解说稿里的译名就对不上了，必须重跑。

    「表变了」得是真的变了：save_glossary 在内容与盘上逐字节相同时不碰文件，所以一集
    translate 跑完并不必然刷这张表的 mtime。少了那一条，批处理里最后几集的 translate 会
    把前面几集刚写好的解说稿全部判旧、下次运行白重跑一遍。

    文件不存在时会被 _is_fresh 自己过滤掉（它只看存在的那些输入），所以无条件列进来是
    安全的 —— 现有的繁中片源压根不会有这个文件。
    """
    inputs = [paths.dialogue(episode), paths.signals(episode), paths.glossary]
    # Only the service's content identity matters, never cache/diagnostic mtimes.
    identity = paths.root / ".config/character-graph.json"
    if identity.exists():
        inputs.append(identity)
    if paths.speakers(episode).exists():
        inputs.append(paths.speakers(episode))
    return inputs


def _maybe_write_stage_b_preview(
    cfg: ProjectConfig, episode: EpisodeConfig, track: DialogueTrack
) -> None:
    if (
        episode.preview_range is None
        and cfg.credits.default_preview_range is None
        and cfg.credits.auto_detect
        and track.preview_range is not None
        and cfg.config_path is not None
        and cfg.config_path.is_file()
    ):
        pv = track.preview_range
        if _write_preview_range(cfg.config_path, episode.number, pv):
            episode.preview_range = pv
            print(
                f"E{episode.number:02d}：下集预告 {pv[0]:g}–{pv[1]:g} 秒"
                "（字幕锚点），已写入 project.yaml"
            )


def run_ingest(cfg: ProjectConfig) -> list[DialogueTrack]:
    paths = Paths(cfg.root)
    tracks = []
    for episode in _active_episodes(cfg):
        # 四条来源路径（手传 SRT / 视频内嵌软字幕轨 / 画面 OCR / 语音转写）都归一成一份 SRT，
        # 所以 build_track 拿到的东西形态不变。这里每集**只解析一次**：软字幕轨那条
        # 分枝每次调用都会重抽一遍（见 ingest/resolve.py 里那段注释），多调一次就多
        # 一次 demux。
        source = resolve_subtitle_source(
            cfg.srt_path(episode),
            cfg.video_path(episode) if episode.video is not None else None,
            cache=paths.asr_cache(episode.number),
            asr_config=cfg.asr,
            hardsub=cfg.hardsub_enabled(episode),
            ocr_cache=paths.ocr_cache(episode.number),
            ocr_config=cfg.ocr,
            ffmpeg_path=cfg.render.ffmpeg_path,
            ffprobe_path=cfg.render.ffprobe_path,
        )
        track = build_track(
            source.path,
            episode=episode.number,
            source=source.kind,
            glossary=cfg.glossary,
            convert_traditional=cfg.locale.convert_traditional,
            show_title=cfg.show,
            op_range=episode.op_range,
            ed_range=episode.ed_range,
            duration=_source_duration(cfg, episode),
            ingest=cfg.ingest,
            credits=cfg.credits,
            preview_range=episode.preview_range,
            exclude_ranges=episode.exclude_ranges,
        )
        _maybe_write_stage_b_preview(cfg, episode, track)
        # 内容不变就不写：保住旧 mtime，下游 signals/script 才不会被连带判过期。
        atomic.write_text_if_changed(
            paths.dialogue(episode.number), track.model_dump_json(indent=2)
        )
        tracks.append(track)
    return tracks


async def run_ingest_corrected(
    cfg: ProjectConfig, *, provider_factory: Callable[[], LLMProvider]
) -> tuple[list[DialogueTrack], list[str], bool]:
    """异步校对入口，保留同步 run_ingest 的既有调用契约。"""
    paths = Paths(cfg.root)
    tracks = []
    warnings = []
    pending = False
    for episode in _active_episodes(cfg):
        source = resolve_subtitle_source(
            cfg.srt_path(episode),
            cfg.video_path(episode) if episode.video is not None else None,
            cache=paths.asr_cache(episode.number),
            asr_config=cfg.asr,
            hardsub=cfg.hardsub_enabled(episode),
            ocr_cache=paths.ocr_cache(episode.number),
            ocr_config=cfg.ocr,
            ffmpeg_path=cfg.render.ffmpeg_path,
            ffprobe_path=cfg.render.ffprobe_path,
        )
        selected = source.path
        if source.kind == "ocr":
            asr_path = None
            if cfg.ocr.asr_assist and episode.video is not None:
                asr_path, asr_warning = prepare_asr(
                    cfg.video_path(episode), paths.asr_cache(episode.number),
                    asr_config=cfg.asr, ffmpeg_path=cfg.render.ffmpeg_path,
                )
                if asr_warning:
                    warnings.append(f"E{episode.number:02d}：{asr_warning}")
            selected, messages, retry = await select_corrected(
                source.path,
                source.path.with_suffix(".corrected.srt"),
                source.path.with_suffix(".ai-state.json"),
                source.path.with_suffix(".review.json"),
                provider_factory=provider_factory,
                cfg=cfg.llm,
                source_identity=_ocr_source_identity(cfg, episode),
                asr=asr_path,
                glossary=cfg.glossary,
            )
            warnings.extend(f"E{episode.number:02d}：{message}" for message in messages)
            pending |= retry
        track = build_track(
            selected, episode=episode.number, source=source.kind,
            glossary=cfg.glossary, convert_traditional=cfg.locale.convert_traditional,
            show_title=cfg.show, op_range=episode.op_range, ed_range=episode.ed_range,
            duration=_source_duration(cfg, episode), ingest=cfg.ingest, credits=cfg.credits,
            preview_range=episode.preview_range, exclude_ranges=episode.exclude_ranges,
        )
        _maybe_write_stage_b_preview(cfg, episode, track)
        atomic.write_text_if_changed(
            paths.dialogue(episode.number), track.model_dump_json(indent=2)
        )
        tracks.append(track)
    return tracks, warnings, pending


def _ocr_source_identity(cfg: ProjectConfig, episode: EpisodeConfig) -> str:
    video = cfg.video_path(episode)
    stat = video.stat()
    return f"{video.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"


def ingest_warnings(tracks: Sequence[DialogueTrack]) -> list[str]:
    """把解析期悄悄丢掉/修补过的数据翻译成 warnings。

    本项目刻意不引入 logging，所以坏数据走的是已有的 warnings 通道（与 script /
    voice / timeline 三个阶段一致），另外这两个数字也常驻 dialogue.json，
    `tenmin inspect` 会打出来。run_ingest 的返回类型刻意不改成 tuple ——
    它有 4 个既有调用点把返回值直接当 list 用。
    """
    out: list[str] = []
    for track in tracks:
        if track.skipped_blocks:
            out.append(
                f"E{track.episode:02d}：SRT 里有 {track.skipped_blocks} 个块找不到时间戳行，"
                "已整块跳过（对白可能缺失，建议检查字幕源格式）"
            )
        if track.clamped_cues:
            out.append(
                f"E{track.episode:02d}：SRT 里有 {track.clamped_cues} 条 cue 的终点早于起点，"
                "已夹成零时长并标记 suspect"
            )
    return out


def _load_tracks(cfg: ProjectConfig) -> list[DialogueTrack]:
    paths = Paths(cfg.root)
    tracks = []
    for episode in _active_episodes(cfg):
        path = paths.dialogue(episode.number)
        if not path.exists():
            raise FileNotFoundError(f"缺少对白轨产物 {path}，请先跑 ingest 阶段")
        tracks.append(DialogueTrack.model_validate_json(path.read_text(encoding="utf-8")))
    return tracks


async def run_translate(
    cfg: ProjectConfig, provider: LLMProvider | None, episode: int
) -> tuple[TranslatedTrack, list[str]]:
    """翻译一集：落译文轨、中文字幕，并把新认出的术语并回累积表。

    按对白轨的 source 字段分三路，刻意不做语言自动检测 —— 那是个会错的猜测，而 source
    是一个确定的事实：

    - "srt"：手传的字幕与从视频里抽出来的软字幕轨都是片源自带的，本来就是观众能读的
      语言，整个阶段跳过（见下一段）。
    - "ocr"：画面上认出来的中文字幕，ingest 已经繁转简。**不调 LLM**，按
      passthrough_track 原样交付 `zh/E{NN}.zh.json` 与简体的 `out/E{NN}.zh.srt`
      （产物集合与 run_pipeline 里 translate 的 outputs 一致，新鲜度照常）。这条路不碰
      累积术语表、不写 `zh/E{NN}.usage.json`，也压根不碰 provider —— 传 None 也行。
    - "asr"：听写来的日语对白，真的翻译。

    跳过时连 `zh/` 目录都不建（早退发生在任何写盘之前），所以现有的繁中片源在磁盘上
    看不出这个阶段存在过。代价是这个函数每次运行都会被叫一遍：那一集的产物永远不会出现，
    而新鲜度判据（_translate_inputs + _is_fresh）只看文件 mtime、拿不到 source 字段，
    于是它每次都判「不新鲜」。一次读盘换「判据不必认识对白轨的内容」，划得来。
    读的量是 _load_tracks 的全量（cfg.episodes 里每一集的对白轨），跟 run_script 同一个
    口径 —— 十几集的 json 相对一次 LLM 调用可以忽略。

    已知边界：手传一份日语 SRT（或者软字幕轨恰好是日语）时，这一阶段不会跑，而且那份
    对白还会被繁转简改字。目前的片源都不是这种情况，真碰上了再说。

    返回 `(译文轨, warnings)`，与 `run_voice`/`run_timeline` 同一模式：warnings 目前
    只来自 `merge_glossary` 的语气词剪裁/丢弃提示，方便人工发现「本集新词被自动修正
    过」。srt 来源跳过、ocr 来源直通时都返回空列表，不产生任何提示噪音。
    """
    track = next(t for t in _load_tracks(cfg) if t.episode == episode)
    if track.source == "srt":
        return TranslatedTrack(episode=episode), []

    paths = Paths(cfg.root)
    if track.source == "ocr":
        translated = passthrough_track(track)
        _write_json(paths.zh_lines(episode), translated.model_dump_json(indent=2))
        _write_text(paths.zh_subtitles(episode), render_zh_srt(track, translated))
        return translated, []
    if provider is None:
        raise ValueError(
            f"第 {episode} 集的对白轨来自语音转写，translate 阶段要调 LLM 翻译，"
            "但调用方没给 provider"
        )
    accumulated = load_glossary(paths.glossary)
    usage: list[UsageRecord] = []
    try:
        translated = await translate_track(
            cfg, track, provider, accumulated=accumulated, usage=usage
        )
    finally:
        write_usage(paths.zh_usage(episode), episode, usage)

    _write_json(paths.zh_lines(episode), translated.model_dump_json(indent=2))
    _write_text(paths.zh_subtitles(episode), render_zh_srt(track, translated))
    # merge 的方向是「累积的赢」：已经定下的译名不许被后面某一集改掉。喂给模型的那份表
    # 另有一个方向（手写的赢），那一步在 translate_track 内部做。
    notices: list[str] = []
    save_glossary(
        paths.glossary, merge_glossary(accumulated, translated.glossary, warnings=notices)
    )
    return translated, notices


def run_signals(cfg: ProjectConfig) -> list[SignalReport]:
    paths = Paths(cfg.root)
    reports = []
    for track in _load_tracks(cfg):
        report = build_report(track, cfg=cfg.signals)
        # 同 run_ingest：内容不变就不写，别让 script 因为 mtime 刷新白跑。
        atomic.write_text_if_changed(
            paths.signals(track.episode), report.model_dump_json(indent=2)
        )
        reports.append(report)
    return reports


def _load_reports(cfg: ProjectConfig) -> list[SignalReport]:
    paths = Paths(cfg.root)
    reports = []
    for episode in _active_episodes(cfg):
        path = paths.signals(episode.number)
        if not path.exists():
            raise FileNotFoundError(f"缺少信号产物 {path}，请先跑 signals 阶段")
        reports.append(SignalReport.model_validate_json(path.read_text(encoding="utf-8")))
    return reports


def _load_matching_script_review(paths: Paths, episode: int) -> dict | None:
    """只认与当前正式稿字节绑定的已知版本报告；缺诊断不触发模型调用。"""
    try:
        report_path = paths.script_review(episode)
        script_path = paths.script(episode)
        # FIFO 等非普通文件不能读：异常兜底挡不住永久阻塞。
        if not report_path.is_file() or not script_path.is_file():
            return None
        validated = PersistedReviewReport.model_validate_json(
            report_path.read_text(encoding="utf-8"), strict=True,
        )
        report = validated.model_dump(mode="json", exclude_unset=True)
        if report["episode"] != episode:
            return None
        script_bytes = script_path.read_bytes()
        if report.get("script_sha256") != hashlib.sha256(script_bytes).hexdigest():
            return None
        if validated.schema_version == 4:
            drafts_path = paths.script_review_drafts(episode)
            if not drafts_path.is_file():
                return None
            drafts_bytes = drafts_path.read_bytes()
            if hashlib.sha256(drafts_bytes).hexdigest() != validated.drafts_sha256:
                return None
            validated.bind_scripts(
                Script.model_validate_json(script_bytes), json.loads(drafts_bytes),
            )
        return report
    except (OSError, ValueError):
        return None


async def _prepare_script_graph(
    cfg: ProjectConfig, reporter: ProgressReporter | None, warnings: list[str],
) -> GraphPreparation:
    def on_event(message: str) -> None:
        if reporter is not None:
            reporter.substep("script", 0, 0, message)
        notices = ("--force", "本次未使用人物图谱，已回退原流程", "身份（role）未提取")
        if any(notice in message for notice in notices):
            warnings.append(message)

    return await prepare_character_graph(cfg, on_event=on_event)


def _with_auto_aliases(
    cfg: ProjectConfig,
    graph: GraphPreparation,
    track: DialogueTrack,
    glossary: dict[str, str],
    warnings: list[str],
) -> ProjectConfig:
    """把图谱推出的称呼并进本次写稿用的 aliases；不回写 project.yaml。"""
    if graph.context is None:
        return cfg
    found = discover_aliases(
        graph.nodes, graph.context.facts, glossary,
        (line.text for line in track.lines if line.kind in SPEECH_KINDS), cfg.aliases,
    )
    if not found:
        return cfg
    aliases = dict(cfg.aliases)
    for name, terms in found.items():
        aliases[name] = [*aliases.get(name, []), *terms]
        warnings.append(f"自动别名：{name} ← {'、'.join(terms)}")
    return cfg.model_copy(update={"aliases": aliases})


async def _with_speakers(
    cfg: ProjectConfig,
    graph: GraphPreparation,
    track: DialogueTrack,
    glossary: dict[str, str],
    usage: list[UsageRecord],
    warnings: list[str],
) -> DialogueTrack:
    """给写稿用的对白轨副本补推测说话人；失败只警告，照原样写稿。"""
    if not cfg.speaker_labels.enabled:
        return track
    path = Paths(cfg.root).speakers(track.episode)
    cached = speakers.load_labels(path, track)
    if cached is not None:
        return speakers.apply_labels(track, cached)
    facts: dict[int, list[str]] = {}
    if graph.context is not None:
        for fact in graph.context.facts:
            if fact.predicate in ("gender", "role"):
                facts.setdefault(fact.character_id, []).append(fact.value)
    names = []
    roster = []
    for node in graph.nodes if facts else []:
        if node.id not in facts:
            continue
        name = glossary.get(node.name) or node.name_cn or node.name
        names.append(name)
        roster.append(f"- {name}：{'，'.join(facts[node.id])}")
    if not names:
        warnings.append("说话人标注跳过：没有可用的人物图谱")
        return track
    model_cfg = cfg.llm.model_copy(update={
        "model": cfg.speaker_labels.model,
        "thinking": "adaptive",
        "max_output_tokens": cfg.llm.max_output_tokens or speakers.MAX_OUTPUT_TOKENS,
    })
    provider = None
    try:
        provider = speakers.build_provider(model_cfg, Settings())
        labels = await speakers.label_speakers(
            track, roster, names, provider, model_cfg, usage,
        )
    except (LLMError, LLMConfigurationError) as error:
        warnings.append(f"说话人标注失败：{error}")
        return track
    finally:
        aclose = getattr(provider, "aclose", None)
        if aclose is not None:
            await aclose()
    speakers.save_labels(path, track, labels)
    return speakers.apply_labels(track, labels)


@dataclass
class _EpisodeInputs:
    cfg: ProjectConfig
    track: DialogueTrack
    glossary: dict[str, str]
    graph: GraphPreparation
    warnings: list[str]
    event_block: str = ''
    event_digest: str | None = None


def _consumption(paths: Paths, episode: int) -> Path:
    return paths.root / '.config' / f'E{episode:02d}.script-events.sha256'


def _consumption_matches(marker: Path, digest: str | None) -> bool:
    """无标记只匹配关闭状态；空标记表示发布中断，任何状态都需重跑。"""
    try:
        previous = marker.read_bytes()
    except FileNotFoundError:
        return digest is None
    return digest is not None and previous == digest.encode()


def _event_track(paths: Paths, episode: int) -> DialogueTrack:
    path = paths.dialogue(episode)
    if not path.exists():
        raise FileNotFoundError(f'E{episode:02d} 缺少对白轨产物 {path}，请先跑 --only ingest')
    track = DialogueTrack.model_validate_json(path.read_bytes())
    if track.episode != episode:
        raise ValueError(f'{path} 对白轨集号不符：{track.episode}')
    return track


async def _episode_inputs(
    cfg: ProjectConfig, track: DialogueTrack, graph: GraphPreparation, usage: list[UsageRecord],
) -> _EpisodeInputs:
    warnings: list[str] = []
    glossary = effective_glossary(load_glossary(Paths(cfg.root).glossary), cfg.glossary)
    script_cfg = _with_auto_aliases(cfg, graph, track, glossary, warnings)
    track = await _with_speakers(cfg, graph, track, glossary, usage, warnings)
    return _EpisodeInputs(script_cfg, track, glossary, graph, warnings)


async def _prepare_episode_events(
    cfg: ProjectConfig, provider: LLMProvider, track: DialogueTrack, graph: GraphPreparation,
    *, force: bool, fallback: bool, display: Callable[[str], None] | None,
) -> _EpisodeInputs:
    paths = Paths(cfg.root)
    episode = track.episode
    path = paths.events(episode)
    usage: list[UsageRecord] = []
    try:
        inputs = await _episode_inputs(cfg, track, graph, usage)
        try:
            result = await prepare_events(
                path=path, track=inputs.track, glossary=inputs.glossary, aliases=inputs.cfg.aliases,
                character_context=graph.context, provider=provider, llm=cfg.llm, usage=usage,
                force=force,
            )
        except EventError as exc:
            if not fallback:
                raise
            inputs.warnings.append(f'E{episode:02d} 事件提取失败，本次按原提示词写稿：{exc}')
            inputs.event_digest = 'fallback'
            return inputs
    finally:
        if usage:
            write_usage(paths.events_usage(episode), episode, usage)

    inputs.warnings.extend(result.warnings)
    inputs.event_block = format_events(result.events, inputs.track)
    payload = [event.model_dump(mode='json') for event in result.events]
    inputs.event_digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    if display is not None:
        status = '缓存命中' if result.cached else '缓存未命中'
        rows = [f'E{episode:02d} 事件（{status}，{len(payload)} 项）：{path}']
        rows.extend(f'{i}. {format_events([event], inputs.track)}'
                    for i, event in enumerate(result.events, 1))
        display('\n'.join(rows))
    return inputs


async def run_script(
    cfg: ProjectConfig,
    provider: LLMProvider,
    episode: int,
    *,
    reporter: ProgressReporter | None = None,
    reviewer: LLMProvider | None = None,
    character_graph: GraphPreparation | None = None,
    prepared: _EpisodeInputs | None = None,
) -> tuple[Script, list[str]]:
    paths = Paths(cfg.root)
    preparation_warnings: list[str] = []
    usage: list[UsageRecord] = []
    track = None
    if prepared is None:
        track = (
            _event_track(paths, episode) if cfg.events.enabled
            else next(t for t in _load_tracks(cfg) if t.episode == episode)
        )
    report = next(r for r in _load_reports(cfg) if r.episode == episode)
    if prepared is None:
        if character_graph is None:
            character_graph = await _prepare_script_graph(cfg, reporter, preparation_warnings)
        if cfg.events.enabled:
            prepared = await _prepare_episode_events(
                cfg, provider, track, character_graph, force=False, fallback=True, display=None,
            )
    review_runs: list[ReviewRun] = []
    owned_reviewer = None
    if cfg.llm.factual_review_enabled and cfg.llm.factual_reviewer is not None and reviewer is None:
        from tenmin.config import Settings
        from tenmin.script.llm import build_reviewer_provider

        reviewer = build_reviewer_provider(cfg.llm.factual_reviewer, Settings())
        owned_reviewer = reviewer
    try:
        if prepared is None:
            prepared = await _episode_inputs(cfg, track, character_graph, usage)
        preparation_warnings.extend(prepared.warnings)
        character_graph = prepared.graph
        script, warnings = await generate_script(
            prepared.cfg, prepared.track, report, provider, reporter=reporter,
            glossary=prepared.glossary, usage=usage,
            **({'event_block': prepared.event_block} if prepared.event_block else {}),
            review_runs=review_runs,
            **({"reviewer": reviewer} if reviewer is not None else {}),
            **({"character_context": character_graph.context}
               if character_graph.context is not None else {}),
        )
    except ScriptValidationError as error:
        # 跟下面 LLMSchemaError 的落盘同理：pipeline 是唯一知道产物往哪写的一层。
        # 一次真实调用可达 561 秒，重试耗尽后原来什么都不留。
        if error.script is None:
            raise
        rejected_path = paths.script_rejected(episode)
        _write_json(rejected_path, error.script.model_dump_json(indent=2))
        raise ScriptValidationError(
            f"{error}\n最后一版没通过校验的剧本已存到 {rejected_path}",
            script=error.script,
        ) from error
    except LLMSchemaError as error:
        # 落盘选在这一层：llm.py 不该知道 Paths（它是纯 provider 层，被单测直接实例化），
        # 而 single.py 只是拼 prompt 的无状态函数、同样拿不到项目根目录。pipeline 是
        # 「知道产物往哪写」的唯一一层，所以现场也在这里落。
        if not error.raw_output:
            raise
        raw_path = paths.script_raw(episode)
        _write_text(raw_path, error.raw_output)
        raise LLMSchemaError(
            f"{error}\n最后一次的原始模型输出已存到 {raw_path}",
            raw_output=error.raw_output,
        ) from error
    finally:
        try:
            write_usage(paths.script_usage(episode), episode, usage)
        finally:
            # Only the locally constructed provider is ours; injected reviewers may be shared.
            aclose = getattr(owned_reviewer, "aclose", None)
            if aclose is not None:
                await aclose()
    if len(review_runs) != 1:
        raise RuntimeError(f"generate_script review_runs 必须恰好一份，实际 {len(review_runs)}")
    review = review_runs[0]
    # 正式稿先于诊断文件发布；中途失败时，旧摘要不能替新稿证明已消费。
    # 关闭事件也要覆盖先前的消费记录；从未启用的项目不创建标记。
    consumption = _consumption(paths, episode)
    if prepared.event_digest is not None or consumption.exists():
        atomic.write_text(consumption, 'pending')
    _write_json(paths.script(episode), script.model_dump_json(indent=2))
    # 正式稿只序列化一次。读取落盘字节，连写入层的编码/换行也纳入身份。
    metadata = {
        "schema_version": review.schema_version,
        "episode": episode,
        "input_sha256": review.input_sha256,
        "script_sha256": hashlib.sha256(paths.script(episode).read_bytes()).hexdigest(),
        "provider": review.provider,
        "model": review.model,
    }
    if review.reviewer_provider is not None and review.reviewer_model is not None:
        metadata.update(
            reviewer_provider=review.reviewer_provider, reviewer_model=review.reviewer_model,
        )
    graph_fields = {"character_graph_sha256", "character_graph_subject_id", "character_context"}
    if review.schema_version == 4:
        metadata.update(review.model_dump(mode="json", include=graph_fields))
    draft_fields = {"before", "candidate", "final"}
    _write_json(
        paths.script_review_drafts(episode),
        json.dumps({**review.model_dump(mode="json", include=draft_fields), **metadata,
                    "rounds": [r.model_dump(mode="json", include={"number", "candidate"})
                               for r in review.rounds]},
                   ensure_ascii=False, indent=2),
    )
    if review.schema_version == 4:
        metadata["drafts_sha256"] = hashlib.sha256(
            paths.script_review_drafts(episode).read_bytes(),
        ).hexdigest()
    # 各文件分别原子发布，不是跨文件事务；报告最后写，旧报告不能凭旧 clean 冒充新稿。
    _write_json(
        paths.script_review(episode),
        json.dumps({**review.model_dump(mode="json", exclude={
            **dict.fromkeys(draft_fields, True), "rounds": {"__all__": {"candidate"}},
            **({"reviewer_provider": True, "reviewer_model": True}
               if review.reviewer_provider is None else {}),
            **(dict.fromkeys(graph_fields, True) if review.schema_version < 4 else {}),
        }), **metadata},
                   ensure_ascii=False, indent=2),
    )
    associated = _load_matching_script_review(paths, episode)
    warnings = [*preparation_warnings, *warnings]
    if associated is not None:
        report_path = paths.script_review(episode)
        majors = sum(issue["severity"] == "major" for issue in associated["final_issues"])
        if majors:
            warnings.append(
                f"E{episode:02d}：事实审稿仍有 {majors} 项未解决 major（含待看片项），"
                f"继续交付；报告：{report_path}"
            )
        if associated["status"] == "review_failed":
            warnings.append(f"E{episode:02d}：审稿未完成，继续交付；报告：{report_path}")
    # 每次跑完都写，哪怕 warnings 是空的（理由见 _ARTIFACTS["script_warnings"]）。
    # 写在 script 落盘之后：warnings 描述的是刚写下去那一份剧本，顺序反了会出现
    # 「警告文件指向一份还没落盘的剧本」这种中间态。
    _write_json(
        paths.script_warnings(episode),
        json.dumps(
            {"episode": episode, "warnings": list(warnings)},
            ensure_ascii=False,
            indent=2,
        ),
    )
    # 独立提取不改变旧稿的消费记录。仅在正式稿及诊断文件全部写完后更新。
    if prepared.event_digest is None:
        consumption.unlink(missing_ok=True)
    else:
        atomic.write_text_if_changed(consumption, prepared.event_digest)
    return script, warnings


def run_docgen(cfg: ProjectConfig, episode: int) -> Script:
    paths = Paths(cfg.root)
    script_path = paths.script(episode)
    if not script_path.exists():
        raise FileNotFoundError(f"缺少剧本 {script_path}，请先跑 script 阶段")
    script = Script.model_validate_json(script_path.read_text(encoding="utf-8"))
    _write_text(paths.table(episode), render_table(script))
    _write_text(paths.narration(episode), render_narration(script))
    return script


def _find_episode(cfg: ProjectConfig, episode_number: int) -> EpisodeConfig:
    """按集数查找已注册的 episode 配置。

    找不到时报错并提示用户先用 --srt/--video/--episode 注册。
    """
    for episode in cfg.episodes:
        if episode.number == episode_number:
            if not episode.has_source:
                raise ValueError(
                    f"第 {episode_number} 集在 project.yaml 里只是预填条目（还没有 video）。"
                    f"请用 `tenmin run {cfg.slug} --episode {episode_number} "
                    "--video <视频路径>` 登记源片，已填的 op_range/ed_range 会保留。"
                )
            return episode
    raise ValueError(
        f"第 {episode_number} 集还没有注册。"
        f"请先用 `tenmin run <slug> --episode {episode_number} "
        "--srt <srt路径> --video <视频路径>` 注册这一集。"
    )


def _round_preview_endpoint(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return value
    return round(float(value), 1)


def _write_back_episode(
    yaml_path: Path,
    entry: EpisodeConfig,
    *,
    write_ranges: bool = False,
    write_preview: bool = False,
) -> None:
    """只更新这一集的来源字段（可选连同 OP/ED 或下集预告区间），保留其它节点的注释、顺序与格式。

    从原文件猜序列缩进，兼容 init 的顶格列表和手写的缩进列表；
    长路径不折行。整份结果经原子写替换，避免中断损坏已登记的集数。
    """
    round_trip, data = load_round_trip(yaml_path)
    if data is None:
        data = CommentedMap()
    episodes = data.get("episodes")
    if episodes is None:
        episodes = CommentedSeq()
        data["episodes"] = episodes
    target = next(
        (
            item
            for item in episodes
            if isinstance(item, dict) and item.get("number") == entry.number
        ),
        None,
    )
    if target is None:
        # init 的 episodes: [] 是 flow style；新增映射时必须改回块式。
        if not episodes:
            episodes.fa.set_block_style()
        target = CommentedMap()
        target["number"] = entry.number
        episodes.append(target)
    if entry.srt is None:
        target.pop("srt", None)
    else:
        target["srt"] = entry.srt.as_posix()
    target["video"] = str(entry.video)
    if write_ranges:
        # flow 序列写成 `op_range: [153.5, 224.7]`，跟手写的形状一致；单侧写入时只写非空键。
        for key in ("op_range", "ed_range"):
            raw_range = getattr(entry, key)
            if raw_range is None:
                continue
            value = CommentedSeq(list(raw_range))
            value.fa.set_flow_style()
            target[key] = value
    if (
        write_preview
        and entry.preview_range is not None
        and target.get("preview_range") is None
    ):
        pv_seq = CommentedSeq(
            [
                _round_preview_endpoint(entry.preview_range[0]),
                _round_preview_endpoint(entry.preview_range[1]),
            ]
        )
        pv_seq.fa.set_flow_style()
        target["preview_range"] = pv_seq
    dump_round_trip(yaml_path, round_trip, data)


def _write_credit_ranges(
    yaml_path: Path,
    number: int,
    op_range: tuple[float, float] | None,
    ed_range: tuple[float, float] | None,
) -> bool:
    """只把非空的 OP/ED 区间补写进这一集；磁盘上任一字段已填或两侧都空就不动。"""
    if op_range is None and ed_range is None:
        return False
    round_trip, data = load_round_trip(yaml_path)
    episodes = data.get("episodes") if isinstance(data, dict) else None
    target = next(
        (
            item
            for item in episodes or []
            if isinstance(item, dict) and item.get("number") == number
        ),
        None,
    )
    if target is None or target.get("op_range") is not None or target.get("ed_range") is not None:
        return False
    for key, value in (("op_range", op_range), ("ed_range", ed_range)):
        if value is None:
            continue
        seq = CommentedSeq(list(value))
        seq.fa.set_flow_style()
        target[key] = seq
    dump_round_trip(yaml_path, round_trip, data)
    return True


def _write_preview_range(
    yaml_path: Path,
    number: int,
    preview_range: tuple[float, float],
) -> bool:
    """只在磁盘上该集的 preview_range 仍为空时写入 flow 序列，绝不覆盖人工值。"""
    round_trip, data = load_round_trip(yaml_path)
    episodes = data.get("episodes") if isinstance(data, dict) else None
    target = next(
        (
            item
            for item in episodes or []
            if isinstance(item, dict) and item.get("number") == number
        ),
        None,
    )
    if target is None or target.get("preview_range") is not None:
        return False
    seq = CommentedSeq([round(preview_range[0], 1), round(preview_range[1], 1)])
    seq.fa.set_flow_style()
    target["preview_range"] = seq
    dump_round_trip(yaml_path, round_trip, data)
    return True


def _existing_srt_for_preview(
    cfg: ProjectConfig, ep: EpisodeConfig, paths: Paths
) -> tuple[Path, Literal["srt", "ocr", "asr"]] | None:
    """仅查找当前已就绪的字幕文件（手传 SRT 或未过期的 OCR/ASR 缓存），绝不在 ingest 前抽软字幕。"""
    if ep.srt is not None:
        srt_path = cfg.srt_path(ep)
        return (srt_path, "srt") if srt_path is not None and srt_path.is_file() else None
    if ep.video is None:
        return None
    vpath = cfg.video_path(ep)
    if not vpath.is_file():
        return None
    if cfg.hardsub_enabled(ep):
        ocr_path = paths.ocr_cache(ep.number)
        return (ocr_path, "ocr") if _is_usable_cache(ocr_path, vpath) else None
    asr_path = paths.asr_cache(ep.number)
    return (asr_path, "asr") if _is_usable_cache(asr_path, vpath) else None


def _short_error(error: BaseException) -> str:
    return (str(error) or type(error).__name__).splitlines()[0]


def auto_fetch_glossary(cfg: ProjectConfig) -> tuple[ProjectConfig, list[str]]:
    """配了 ``animeko_subject`` 就把 animeko 角色名追加进 glossary；没配直接返回。

    只追加、不覆盖已有条目；缓存优先；网络或数据出错只警告，不中断运行。
    """
    subject = cfg.animeko_subject
    if subject is None:
        return cfg, []
    from tenmin import animeko
    from tenmin.config import load_project

    try:
        data = animeko.load(cfg.root, subject)
        result = animeko.plan(cfg.glossary, animeko.build_names(data["characters"]))
        if not result.added:
            return cfg, []
        animeko.write_glossary(cfg.config_path, result.added)
    except (ValueError, OSError, KeyError, TypeError) as error:
        return cfg, [f"animeko 人物名表获取失败，本次沿用现有 glossary：{error}"]
    print(f"人物名表：从 animeko {subject} 新增 {len(result.added)} 条，已写入 project.yaml")
    return load_project(cfg.config_path), []


def _auto_match_op_ed(
    cfg: ProjectConfig,
    numbers: Sequence[int],
    *,
    durations: dict[int, float | None],
    chapters_by_ep: dict[int, Any],
) -> tuple[ProjectConfig, list[str]]:
    """OP/ED 自动定位与写回；返回 (cfg, warnings)。"""
    from tenmin import importer
    from tenmin.ingest import audio_themes

    credits = cfg.credits
    if credits.default_op_range is not None or credits.default_ed_range is not None:
        return cfg, []

    overrides = {
        side: cfg.root / path
        for side in ("op", "ed")
        if (path := getattr(credits, f"{side}_reference")) is not None
    }
    need_auto = credits.auto_detect and len(overrides) < 2
    if not overrides and not need_auto:
        return cfg, []

    wanted = set(numbers)
    targets = [
        ep
        for ep in cfg.episodes
        if ep.number in wanted
        and ep.has_source
        and ep.video is not None
        and ep.op_range is None
        and ep.ed_range is None
    ]
    video_episodes = [ep for ep in cfg.episodes if ep.has_source and ep.video is not None]
    if not targets and not (need_auto and video_episodes):
        return cfg, []

    warnings: list[str] = []
    references: dict[str, int] = {}
    if overrides and targets:
        try:
            references = importer.reference_hashes(cfg, overrides)
        except FFmpegBinaryError:
            raise
        except (FFmpegError, FileNotFoundError, OSError, ValueError) as error:
            warnings.append(f"OP/ED 参考截图读取失败，按未手填区间继续：{_short_error(error)}")
            return cfg, warnings

    av_matched: dict[int, tuple[importer.AvSide | None, importer.AvSide | None]] = {}
    if references and targets:
        candidates = [
            (ep.number, importer.Pair(video=cfg.video_path(ep), srt=cfg.video_path(ep)), ep)
            for ep in targets
        ]
        av_matched = importer.match_credits(cfg, candidates, references)

    if not need_auto:
        wrote = False
        for ep in targets:
            op_av, ed_av = av_matched.get(ep.number, (None, None))
            op = importer.round_range(op_av.range) if op_av and op_av.range else None
            ed = importer.round_range(ed_av.range) if ed_av and ed_av.range else None
            if op is None or ed is None or op[1] > ed[0]:
                reasons = [
                    f"{label}：{side.reason}"
                    for label, side in (("OP", op_av), ("ED", ed_av))
                    if side is not None and side.reason
                ]
                detail = f"（{'；'.join(reasons)}）" if reasons else ""
                warnings.append(
                    f"E{ep.number:02d}：截图未能同时识别 OP 与 ED{detail}，本次按字幕推断"
                )
                continue
            if _write_credit_ranges(cfg.config_path, ep.number, op, ed):
                wrote = True
                op_note = "（估计）" if op_av and op_av.estimated else ""
                ed_note = "（估计）" if ed_av and ed_av.estimated else ""
                print(
                    f"E{ep.number:02d}：OP {op[0]:g}–{op[1]:g} 秒{op_note}／"
                    f"ED {ed[0]:g}–{ed[1]:g} 秒{ed_note}，已写入 project.yaml"
                )
        if wrote:
            cfg = load_project(cfg.config_path)
        return cfg, warnings

    target_nums = {ep.number for ep in targets}
    video_by_ep: dict[int, Path | None] = {}
    for ep in cfg.episodes:
        if ep.video is None:
            video_by_ep[ep.number] = None
            durations[ep.number] = None
            continue
        vpath = cfg.video_path(ep)
        video_by_ep[ep.number] = vpath
        if not vpath.is_file():
            durations[ep.number] = None
        elif ep.number not in target_nums and (
            cached := audio_themes.load_cached_fingerprint(
                audio_themes.fingerprint_cache_path(cfg.root, ep.number),
                expected_episode=ep.number,
                video=vpath,
            )
        ) is not None:
            durations[ep.number] = cached.duration
        else:
            durations[ep.number] = _source_duration(cfg, ep)

    for ep in targets:
        vpath = video_by_ep.get(ep.number)
        dur = durations.get(ep.number)
        if vpath is None or not vpath.is_file() or dur is None:
            continue
        try:
            chapters_by_ep[ep.number] = audio_themes.probe_chapters(
                vpath, dur, ffprobe_path=cfg.render.ffprobe_path
            )
        except FFmpegBinaryError:
            raise
        except (FFmpegError, OSError, ValueError):
            chapters_by_ep[ep.number] = audio_themes.ChapterResult(None, None, False)
            continue

    sources = [
        (ep.number, video_by_ep.get(ep.number), durations.get(ep.number))
        for ep in cfg.episodes
    ]
    fingerprints, _ = audio_themes.collect_fingerprints(
        cfg.root,
        sources,
        ffmpeg_path=cfg.render.ffmpeg_path,
        persist=True,
        warnings=warnings,
    )
    theme_solution = (
        audio_themes.solve_episode_themes(fingerprints)
        if targets
        else audio_themes.ThemeSolution(op_locked=False, ed_locked=False, ranges={})
    )

    both_themes_locked = theme_solution.op_locked and theme_solution.ed_locked
    wrote = False
    for ep in targets:
        dur = durations.get(ep.number)
        if dur is None:
            if references:
                warnings.append(f"E{ep.number:02d} 片长未知，跳过 OP/ED 自动匹配")
            continue
        if {
            credit_range_source(None, credits.default_op_range, dur),
            credit_range_source(None, credits.default_ed_range, dur),
        } != {"inferred"}:
            continue

        op_av, ed_av = av_matched.get(ep.number, (None, None))
        chap = chapters_by_ep.get(
            ep.number, audio_themes.ChapterResult(None, None, False)
        )
        theme_op, theme_ed = theme_solution.ranges.get(ep.number, (None, None))
        ep_themes_locked = both_themes_locked and ep.number in fingerprints

        # OP 侧按优先级选择：手工截图（含显式失败不回落） > 容器章节 > 跨集音频
        op_failed_reason: str | None = None
        op_src: str | None = None
        if "op" in overrides:
            op_val = op_av.range if op_av is not None else None
            if op_val is None:
                op_failed_reason = (
                    op_av.reason
                    if op_av is not None and op_av.reason
                    else "OP 参考截图未命中"
                )
                op_single_ok = False
            else:
                op_src = "截图+音频，估计" if op_av is not None and op_av.estimated else "截图+音频"
                op_single_ok = ep_themes_locked or (
                    chap.catalog_complete and chap.ed_range is None
                )
        elif chap.op_range is not None:
            op_val = chap.op_range
            op_src = "章节"
            op_single_ok = chap.catalog_complete or ep_themes_locked
        else:
            op_val = theme_op
            op_src = "跨集音频" if theme_op is not None else None
            op_single_ok = ep_themes_locked or (
                chap.catalog_complete and chap.ed_range is None
            )

        # ED 侧按优先级选择：手工截图（含显式失败不回落） > 容器章节 > 跨集音频
        ed_failed_reason: str | None = None
        ed_src: str | None = None
        if "ed" in overrides:
            ed_val = ed_av.range if ed_av is not None else None
            if ed_val is None:
                ed_failed_reason = (
                    ed_av.reason
                    if ed_av is not None and ed_av.reason
                    else "ED 参考截图未命中"
                )
                ed_single_ok = False
            else:
                ed_src = "截图+音频，估计" if ed_av is not None and ed_av.estimated else "截图+音频"
                ed_single_ok = ep_themes_locked or (
                    chap.catalog_complete and chap.op_range is None
                )
        elif chap.ed_range is not None:
            ed_val = chap.ed_range
            ed_src = "章节"
            ed_single_ok = chap.catalog_complete or ep_themes_locked
        else:
            ed_val = theme_ed
            ed_src = "跨集音频" if theme_ed is not None else None
            ed_single_ok = ep_themes_locked or (
                chap.catalog_complete and chap.op_range is None
            )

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
            elif ep.number in fingerprints and len(fingerprints) >= 2:
                if op_val is None and ed_val is None:
                    print(f"E{ep.number:02d}：未检出共同主题曲，本次按字幕推断")
                elif op_val is None or ed_val is None:
                    print(
                        f"E{ep.number:02d}：仅检出单侧主题曲且尚未锁定双侧主曲，"
                        "暂不写入区间（退回字幕推断）"
                    )
                else:
                    print(f"E{ep.number:02d}：检出区间取整后无效，暂不写入区间（退回字幕推断）")
            continue

        op_write, ed_write = decision
        if _write_credit_ranges(cfg.config_path, ep.number, op_write, ed_write):
            wrote = True
            if op_write is not None and ed_write is not None:
                print(
                    f"E{ep.number:02d}：OP {op_write[0]:g}–{op_write[1]:g} 秒（{op_src}）／"
                    f"ED {ed_write[0]:g}–{ed_write[1]:g} 秒（{ed_src}），已写入 project.yaml"
                )
            elif op_write is not None:
                print(
                    f"E{ep.number:02d}：OP {op_write[0]:g}–{op_write[1]:g} 秒"
                    f"（{op_src}；ED 未检出共同主题曲），已写入 project.yaml"
                )
            elif ed_write is not None:
                print(
                    f"E{ep.number:02d}：ED {ed_write[0]:g}–{ed_write[1]:g} 秒"
                    f"（{ed_src}；OP 未检出共同主题曲），已写入 project.yaml"
                )

    if wrote:
        cfg = load_project(cfg.config_path)
    return cfg, warnings


def _auto_match_previews(
    cfg: ProjectConfig,
    numbers: Sequence[int],
    *,
    durations: dict[int, float | None],
    chapters_by_ep: dict[int, Any],
) -> ProjectConfig:
    """独立于 OP/ED，在写配置切片前按三级优先级为未填 preview_range 的目标集预检并写回。"""
    from tenmin.ingest import audio_themes

    credits = cfg.credits
    if not credits.auto_detect or credits.default_preview_range is not None:
        return cfg
    if cfg.config_path is None or not cfg.config_path.is_file():
        return cfg

    wanted = set(numbers)
    preview_targets = [
        ep
        for ep in cfg.episodes
        if ep.number in wanted and ep.has_source and ep.preview_range is None
    ]
    if not preview_targets:
        return cfg

    paths = Paths(cfg.root)
    wrote_pv = False
    for ep in preview_targets:
        if ep.number in durations:
            dur = durations[ep.number]
        else:
            dur = _source_duration(cfg, ep)
            durations[ep.number] = dur
        if dur is None:
            continue

        if ep.number in chapters_by_ep:
            chap = chapters_by_ep[ep.number]
        else:
            vpath = cfg.video_path(ep) if ep.video is not None else None
            if vpath is not None and vpath.is_file():
                try:
                    chap = audio_themes.probe_chapters(
                        vpath, dur, ffprobe_path=cfg.render.ffprobe_path
                    )
                except FFmpegBinaryError:
                    raise
                except (FFmpegError, OSError, ValueError):
                    chap = audio_themes.ChapterResult(None, None, False)
            else:
                chap = audio_themes.ChapterResult(None, None, False)
            chapters_by_ep[ep.number] = chap

        if chap.preview_range is not None:
            pv = chap.preview_range
            pv_src = "章节"
        else:
            existing_srt = _existing_srt_for_preview(cfg, ep, paths)
            if existing_srt is None:
                continue
            srt_path, srt_kind = existing_srt
            try:
                track = build_track(
                    srt_path,
                    episode=ep.number,
                    source=srt_kind,
                    glossary=cfg.glossary,
                    convert_traditional=cfg.locale.convert_traditional,
                    show_title=cfg.show,
                    op_range=ep.op_range,
                    ed_range=ep.ed_range or chap.ed_range,
                    duration=dur,
                    ingest=cfg.ingest,
                    credits=cfg.credits,
                    exclude_ranges=ep.exclude_ranges,
                )
            except (OSError, ValueError):
                continue
            if track.preview_range is None:
                continue
            pv = track.preview_range
            pv_src = "字幕锚点"

        if _write_preview_range(cfg.config_path, ep.number, pv):
            wrote_pv = True
            print(
                f"E{ep.number:02d}：下集预告 {pv[0]:g}–{pv[1]:g} 秒（{pv_src}），已写入 project.yaml"
            )

    if wrote_pv:
        cfg = load_project(cfg.config_path)
    return cfg


def auto_match_credits(
    cfg: ProjectConfig, numbers: Sequence[int]
) -> tuple[ProjectConfig, list[str]]:
    """在写配置切片前为无手填区间的目标集自动定位并写回 OP/ED 与下集预告区间。"""
    durations: dict[int, float | None] = {}
    chapters_by_ep: dict[int, Any] = {}
    cfg, warnings = _auto_match_op_ed(
        cfg, numbers, durations=durations, chapters_by_ep=chapters_by_ep
    )
    cfg = _auto_match_previews(
        cfg, numbers, durations=durations, chapters_by_ep=chapters_by_ep
    )
    return cfg, warnings


def load_round_trip(yaml_path: Path) -> tuple[YAML, Any]:
    """按原文件的缩进配置好 ruamel，返回 (yaml, data)，供只改局部节点的写回使用。"""
    text = yaml_path.read_text(encoding="utf-8")
    round_trip = YAML()
    round_trip.preserve_quotes = True
    round_trip.width = 4096
    data, sequence_indent, sequence_offset = load_yaml_guess_indent(text, yaml=round_trip)
    # The helper stops at the first block sequence, so its indent describes
    # the position after `- ` rather than earlier nested maps. The parser's
    # key columns also handle `render: # settings` and intervening comments.
    mapping_indent = sequence_indent
    if isinstance(data, CommentedMap):
        mapping_indent = next(
            (
                value.lc.key(next(iter(value)))[1] - data.lc.key(key)[1]
                for key, value in data.items()
                if isinstance(value, CommentedMap) and value and not value.fa.flow_style()
            ),
            (sequence_indent - 2) if sequence_indent and sequence_offset else sequence_indent,
        )
    round_trip.indent(
        mapping=mapping_indent or 2,
        sequence=sequence_indent or 2,
        offset=sequence_offset or 0,
    )
    return round_trip, data


def dump_round_trip(yaml_path: Path, round_trip: YAML, data: Any) -> None:
    """把 load_round_trip 得到的数据原子写回原文件。"""
    buffer = io.StringIO()
    round_trip.dump(data, buffer)
    atomic.write_text(yaml_path, buffer.getvalue())


def register_episode(
    cfg: ProjectConfig,
    *,
    episode: int,
    srt: Path | None,
    video: Path,
    op_range: tuple[float, float] | None = None,
    ed_range: tuple[float, float] | None = None,
    allow_single_range: bool = False,
    preview_range: tuple[float, float] | None = None,
) -> ProjectConfig:
    """把这一集登记进 project.yaml：SRT 拷进项目目录，视频只记路径不拷。

    srt 传 None 就是生肉入口：yaml 里这一集只有 video，对白轨留给 ingest 那边的
    resolve_subtitle_source 去解（软字幕轨抽取或语音转写）。重登记一集时传 None
    会把已有的 srt 字段**清掉** —— 那正是「这一集改走生肉路线」的意思，留着旧值
    会让解析继续走「手传 SRT」那条路、对着一份用户已经不想用的字幕出片。

    如果这一集已经注册过，就覆盖 srt/video 路径（保留其它字段）；
    否则追加一条新的 episode 记录。返回更新后的 ProjectConfig（root 已绑定）。

    为什么 SRT 拷、视频不拷：
    - SRT 是几十 KB，而且是主要的人工编辑面（清洗规则调不好时要就地改字幕），
      拷进 srt/E{NN}.srt 让项目自洽、路径统一，成本可以忽略。
    - 源片实测 300MB~1.4GB。原实现 shutil.copyfile 整份拷进 video/，10 集就是
      3~14GB 的纯冗余 + 一次全量读写，而 config.video_path 本来就支持绝对路径。
      所以这里只把源片的绝对路径记进 yaml。

    为什么记绝对路径而不是 hardlink/symlink 到 video/E{NN}.mkv：
    - 零 I/O、零磁盘、零文件系统能力假设。hardlink 跨卷/跨网络挂载直接失败，
      symlink 在 Windows 上要额外权限，而本项目的源片常年住在外置盘与网络共享上。
    - 失败模式是响的：源片被移走/删掉时 render.ffmpeg.preflight 会抛
      「找不到源视频 …，请检查 project.yaml 的 episodes[].video」，
      而 symlink 只会留下一个悬空链接、错误信息指向 work/ 里那个假身份。
    - 用户在 project.yaml 里直接看到源片真实位置，可查可改。

    向后兼容：只有**本次登记的这一集**的 srt/video 两个字段会被改写（video 写成绝对路径）。
    其余集、以及 yaml 里别的一切（注释、键序、引号）都由 _write_back_episode 原样保留，
    存量的相对路径（work/saijo/ 下 10 个已经拷好的 mp4）逐字节不变，video_path() 照旧按
    project.yaml 所在目录解析。

    op_range / ed_range 是 `tenmin import` 用的推断建议，默认必须成对给：这两个字段直接
    驱动 credits 识别窗，只写一半会把另一半的窗彻底关掉；只有经完整章节编目或跨集双曲模板
    确认另一侧确实缺席的特殊集，才显式传 `allow_single_range=True` 单侧写入。只有这一集
    现有的 op_range 与 ed_range **都为空**时才写入；任一已有手填值时两个都不动，绝不覆盖人工配置。
    """
    # cfg 可能在载入后被人手改了文件；再次校验磁盘上的 YAML，避免拷好字幕
    # 才由 round-trip parser 报错，留下没有登记成功的 SRT。
    current = _parse_project_yaml(cfg.config_path)
    # 在拷贝字幕或改写配置之前检查输入，给出可读的错误并避免部分登记。
    if not allow_single_range and (op_range is None) != (ed_range is None):
        raise ValueError("op_range 与 ed_range 必须成对同时给出：只写一半会关掉另一半的识别窗")
    if preview_range is not None:
        preview_range = (
            _round_preview_endpoint(preview_range[0]),
            _round_preview_endpoint(preview_range[1]),
        )
    has_ranges = op_range is not None or ed_range is not None
    has_preview = preview_range is not None
    if has_ranges or has_preview:
        # 跟加载 project.yaml 时同一套区间校验（起点 < 终点、不为负），抛 ValueError。
        EpisodeConfig(
            number=episode,
            op_range=op_range,
            ed_range=ed_range,
            preview_range=preview_range,
        )
        # 建议区间的手填保护必须看磁盘上的最新条目，不能相信预览时的 cfg。
        cfg.episodes = [EpisodeConfig.model_validate(e) for e in current.get("episodes", [])]
    if srt is not None and not Path(srt).is_file():
        raise FileNotFoundError(f"找不到要登记的字幕文件：{srt}")

    relative_srt: Path | None = None
    if srt is not None:
        srt_dest = cfg.root / "srt" / f"E{episode:02d}.srt"
        # 原子拷：这份 SRT 是 ingest 阶段的输入，半截字幕会静默产出一条缺对白的对白轨
        # （srt_parser 对截断输入不报错），而它的 mtime 是最新的，_is_fresh 不会重跑。
        atomic.copy_file(srt, srt_dest)
        relative_srt = srt_dest.relative_to(cfg.root)

    # 绝对化：CLI 传进来的 --video 通常是相对当前工作目录的，而 project.yaml 里的
    # 相对路径是相对 work/<slug>/ 解析的，原样存进去会指向完全不同的位置。
    video_source = Path(video).resolve()

    existing = next((e for e in cfg.episodes if e.number == episode), None)
    write_ranges = False
    write_preview = False
    if existing is not None:
        # 预填条目也走这条：只改 srt/video，已有的 op_range/ed_range 原样留着；
        # 两个都空时才接受这次给的建议。preview_range 独立按其自身是否为空决定写不写。
        existing.srt = relative_srt
        existing.video = video_source
        if has_ranges and existing.op_range is None and existing.ed_range is None:
            existing.op_range = op_range
            existing.ed_range = ed_range
            write_ranges = True
        if has_preview and existing.preview_range is None:
            existing.preview_range = preview_range
            write_preview = True
        entry = existing
    else:
        entry = EpisodeConfig(
            number=episode,
            srt=relative_srt,
            video=video_source,
            op_range=op_range,
            ed_range=ed_range,
            preview_range=preview_range,
        )
        write_ranges = has_ranges
        write_preview = has_preview
        cfg.episodes.append(entry)

    _write_back_episode(
        cfg.config_path, entry, write_ranges=write_ranges, write_preview=write_preview
    )

    return cfg


def _load_script(cfg: ProjectConfig, episode: int) -> Script:
    path = Paths(cfg.root).script(episode)
    if not path.exists():
        raise FileNotFoundError(f"缺少剧本 {path}，请先跑 script 阶段")
    return Script.model_validate_json(path.read_text(encoding="utf-8"))


def _load_voice(cfg: ProjectConfig, episode: int) -> VoiceTrack:
    path = Paths(cfg.root).voice(episode)
    if not path.exists():
        raise FileNotFoundError(f"缺少配音产物 {path}，请先跑 voice 阶段")
    return VoiceTrack.model_validate_json(path.read_text(encoding="utf-8"))


def _load_dialogue(cfg: ProjectConfig, episode: int) -> DialogueTrack:
    path = Paths(cfg.root).dialogue(episode)
    if not path.exists():
        raise FileNotFoundError(f"缺少对白轨产物 {path}，请先跑 ingest 阶段")
    return DialogueTrack.model_validate_json(path.read_text(encoding="utf-8"))


def _load_timeline(cfg: ProjectConfig, episode: int) -> Timeline:
    path = Paths(cfg.root).timeline(episode)
    if not path.exists():
        raise FileNotFoundError(f"缺少时间轴产物 {path}，请先跑 timeline 阶段")
    return Timeline.model_validate_json(path.read_text(encoding="utf-8"))


def _load_previous_voice(cfg: ProjectConfig, episode: int) -> tuple[VoiceTrack | None, str | None]:
    """读上一轮的 voice.json，纯粹为了拿里面记下的 chunk 时长（省 ffprobe 子进程）。

    读不动就返回 None：voice 阶段马上就要整份覆写它，一份坏的旧产物不该挡住重新合成。
    但也不能吞掉不吭声 —— 它是文档里写明的人工编辑面，所以带一条 warning 出去。
    """
    path = Paths(cfg.root).voice(episode)
    if not path.is_file():
        return None, None
    try:
        return VoiceTrack.model_validate_json(path.read_text(encoding="utf-8")), None
    except (ValueError, UnicodeDecodeError) as error:
        return None, (
            f"读不动上一轮的 {path.name}（{type(error).__name__}），"
            "本轮复用的 chunk 会重新用 ffprobe 量时长"
        )


async def run_voice(
    cfg: ProjectConfig,
    engine: TTSEngine,
    episode: int,
    reporter: ProgressReporter | None = None,
) -> tuple[VoiceTrack, list[str]]:
    paths = Paths(cfg.root)
    script = _load_script(cfg, episode)
    previous, previous_warning = _load_previous_voice(cfg, episode)
    track, warnings = await synthesize_track(
        script,
        episode,
        paths.voice_dir(episode),
        engine,
        reporter=reporter,
        max_attempts=cfg.render.tts_max_attempts,
        previous=previous,
        concurrency=cfg.render.tts_concurrency,
        rate=cfg.render.rate,
        ffprobe=cfg.render.ffprobe_path,
    )
    if previous_warning is not None:
        warnings.insert(0, previous_warning)
    _write_json(paths.voice(episode), track.model_dump_json(indent=2))
    return track, warnings


def _voice_pauses(
    cfg: ProjectConfig, episode: int, track: VoiceTrack,
) -> dict[int, list[tuple[float, float]]]:
    paths = Paths(cfg.root)
    pause_evidence: dict[int, list[tuple[float, float]]] = {}
    for chunk in track.chunks:
        pause_evidence[id(chunk)] = []
        # 无证据时能拆出的 cue 比“已核验但无停顿”多，才需要分析音轨。
        if len(sentence_cues(chunk, 0.0, cfg=cfg.render)) == len(
            sentence_cues(chunk, 0.0, cfg=cfg.render, pauses=[])
        ):
            continue
        audio = paths.voice_dir(episode) / chunk.path
        try:
            if audio.is_file():
                pause_evidence[id(chunk)] = detect_voice_pauses(
                    audio, ffmpeg=cfg.render.ffmpeg_path
                )
        except (FFmpegError, OSError, ValueError):
            pass  # 缺失/损坏的缓存保留原句；check_cue_legibility 会提示改稿
    return pause_evidence


@dataclass
class _PreparedAlignment:
    # 停顿证据按对象身份索引，绑定与基础时间轴必须共用同一批 chunk。
    script: Script
    voice: VoiceTrack
    dialogue: DialogueTrack
    pauses: dict[int, list[tuple[float, float]]]
    cues: list[CueRef]
    bindings: Bindings
    digest: str


async def _prepare_episode_alignment(
    cfg: ProjectConfig, episode: int, voice: VoiceTrack, warnings: list[str], *,
    explicit: bool, force: bool,
) -> _PreparedAlignment:
    paths = Paths(cfg.root)
    script = _load_script(cfg, episode)
    dialogue = _load_dialogue(cfg, episode)
    if script.episodes != [episode] or any(
        clip.episode != episode for beat in script.beats for clip in beat.clips
    ):
        raise ValueError(f"{paths.script(episode)} 剧本或片段集号与目标集 {episode} 不一致")
    for path, actual in [
        (paths.voice(episode), voice.episode),
        (paths.dialogue(episode), dialogue.episode),
    ]:
        if actual != episode:
            raise ValueError(f"{path} 集号 {actual} 与目标集 {episode} 不一致")

    evidence = _voice_pauses(cfg, episode, voice)
    cues: list[CueRef] = []
    for position, chunk in enumerate(voice.chunks, 1):
        pauses = evidence[id(chunk)]
        sentences = sentence_cues(chunk, 0.0, cfg=cfg.render, pauses=pauses)
        for ordinal, cue in enumerate(sentences, 1):
            cues.append(CueRef(len(cues) + 1, position, ordinal, cue.text))
    try:
        result = await prepare_alignment(
            cues=cues, track=dialogue, llm=cfg.llm, cache_path=paths.alignment(episode),
            overrides_path=paths.alignment_overrides(episode),
            usage_path=paths.alignment_usage(episode),
            provider_factory=lambda: llm.build_provider(cfg.llm, Settings()),
            force=force and explicit,
        )
    except (AlignmentError, LLMError, httpx.HTTPError, httpx.InvalidURL) as error:
        invalid_url = isinstance(error, httpx.InvalidURL)
        message = '逐句绑定模型 URL 无效，请检查 llm.base_url' if invalid_url else str(error)
        if explicit:
            if invalid_url:
                raise AlignmentError(message) from error
            raise
        warnings.append(f"E{episode:02d} 逐句绑定失败，使用原时间轴：{message}")
        return _PreparedAlignment(script, voice, dialogue, evidence, cues, {}, 'fallback')

    warnings.extend(result.warnings)
    # 机器摘要不含人工替换和模型重算的输出。按实际消费的内容决定重剪。
    payload = {
        'timeline_version': 2,  # 旧绑定时间轴缺少逐帧渲染标记；复用机器绑定，重建时间轴。
        'input': result.digest,
        'bindings': {i: [part.model_dump() for part in parts]
                     for i, parts in result.bindings.items()},
        'min_clip_seconds': cfg.validate_script.min_clip_seconds,
        'max_backtrack_seconds': cfg.alignment.max_backtrack_seconds,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return _PreparedAlignment(script, voice, dialogue, evidence, cues, result.bindings, digest)


def _alignment_marker(paths: Paths, episode: int) -> Path:
    return paths.root / '.config' / f'E{episode:02d}.timeline-alignment.sha256'


def run_timeline(
    cfg: ProjectConfig,
    episode: int,
    *,
    source_duration: float | None = None,
    frame_rate: float | None = None,
    alignment: _PreparedAlignment | None = None,
) -> tuple[Timeline, list[str]]:
    """重算时间轴并落盘 timeline.json + ASS 字幕。

    source_duration 与 frame_rate 是**同一次源片探测的两半**，所以它们共享一个开关：
    传了 source_duration 就说明「调用方自己在管源片探测」（只有 SRT 没有视频的降级
    路径、单测手上只有一个空壳文件），那时不再去碰 video_path —— 那条路上压根没有可探
    的视频。

    **`run_pipeline` 刻意什么都不传，让这个函数自己探。** 它上面那轮 preflight 确实刚
    读过同一个源片的时长（而且返回值被整个丢弃），但复用它买不到什么：

    - 实测一次真实单集运行（work/saijo E02，346MB mp4，`--only
      ingest,timeline,audio,render --force`）对源片一共发 **5 次 ffprobe**：ingest 的
      `_source_duration` 1 次、preflight 的 has_audio_stream + probe_duration 2 次、
      本函数的 probe_duration + probe_frame_rate 2 次。复用 preflight 的结果只省掉
      其中 1 次，而单次 ffprobe 实测 31–33ms —— 对照 script 阶段一次 LLM 调用实测
      561 秒，收益是 0.006%。
    - 代价是一个真实的正确性陷阱：`frame_rate` 跟着同一个开关走，而 preflight **不探
      帧率**。只把 source_duration 递进来会让帧对齐**静默关掉**（段边界退回「ffmpeg
      自己按帧取整」），要保住它就得让 run_pipeline 自己去探帧率 —— 也就是把探测从这里
      搬到那里，帧率那一次一次都没省。而「忘了递 frame_rate 那一半」是个不会报错、
      只在成片首尾差不到一帧的失效模式。

    preflight 里那次 probe_duration 也不是白跑的：它同时是一项**检查**（时长 <= 0 就
    抛错，挡住截断/0 字节的容器），所以它该留在 preflight 里，只是返回值在生产路径上
    没有消费者。

    frame_rate 是 None 的后果是段边界不做帧对齐（见 render/timeline.py），成片退回
    「ffmpeg 自己按帧取整」的老行为：能出片，只是首尾各差不到一帧。
    """
    paths = Paths(cfg.root)
    episode_cfg = _find_episode(cfg, episode)
    script = alignment.script if alignment else _load_script(cfg, episode)
    track = alignment.voice if alignment else _load_voice(cfg, episode)
    dialogue = alignment.dialogue if alignment else _load_dialogue(cfg, episode)
    if dialogue.episode != episode:
        raise ValueError(f"对白轨集号 {dialogue.episode} 与目标集 {episode} 不一致")
    if source_duration is None:
        video = cfg.video_path(episode_cfg)
        source_duration = probe_duration(video, ffprobe=cfg.render.ffprobe_path)
        if frame_rate is None:
            frame_rate = probe_frame_rate(video, ffprobe=cfg.render.ffprobe_path)
    pause_evidence = alignment.pauses if alignment else _voice_pauses(cfg, episode, track)
    timeline, warnings = build_timeline(
        script, track, source_duration, dialogue=dialogue, frame_rate=frame_rate,
        cfg=cfg.render, pause_evidence=pause_evidence,
    )
    if alignment and alignment.bindings:
        timeline, summary = apply_alignment(
            timeline, alignment.cues, alignment.bindings, dialogue,
            source_duration=source_duration, min_clip_seconds=cfg.validate_script.min_clip_seconds,
            max_backtrack_seconds=cfg.alignment.max_backtrack_seconds,
        )
        warnings.extend(summary)
    # 可读性检查住在 render/subtitles.py 的 check_cue_legibility —— 只有它知道字号与画布宽度算出来
    # 的行数。接在这里而不是 build_timeline 里：render/timeline.py 压根不认识字体，而
    # 这个函数手上同时有 cfg.render 与 warnings。
    warnings.extend(
        check_cue_legibility(
            timeline.subtitles,
            font_size=cfg.render.font_size,
            width=cfg.render.width,
            max_lines=cfg.render.subtitle_max_lines,
            min_seconds=cfg.render.subtitle_min_seconds,
            max_chars=cfg.render.subtitle_soft_max_chars,
        )
    )
    marker = _alignment_marker(paths, episode)
    # 关闭绑定时也可能只写完 JSON 就中断；空标记不能与未启用过的项目混淆。
    publishing_alignment = alignment is not None or marker.exists()
    if publishing_alignment:
        config_slices.invalidate_stamp(marker)
    _write_json(paths.timeline(episode), timeline.model_dump_json(indent=2))
    _write_text(
        paths.subtitles(episode),
        render_ass(
            timeline.subtitles,
            font_size=cfg.render.font_size,
            font_name=cfg.render.subtitle_font_name,
            width=cfg.render.width,
            height=cfg.render.height,
        ),
    )
    if alignment:
        atomic.write_text(marker, alignment.digest)
    elif publishing_alignment:
        marker.unlink(missing_ok=True)
    return timeline, warnings


def run_audio(
    cfg: ProjectConfig,
    episode: int,
    reporter: ProgressReporter | None = None,
    warnings: list[str] | None = None,
) -> Path:
    """混音一集，返回产物路径。

    `warnings` 是聚合出参，但本函数**不**把它原样传给 `mix_audio`——而是用一个
    局部列表接住 mix_audio 的 notices，逐条按 `f"E{episode:02d}：{msg}"` 补上集号
    前缀（与 `ingest_warnings` 同一套约定）后再 `.extend()` 进调用方的聚合列表。
    动因：mix_audio 的警告文案里带的是 beat_id（`"beat1".."beat7"`），这套 id 在
    本项目每一集都是原样复用、不带集号，批量跑多集时若不加前缀，两集内容完全一样
    的警告在扁平化的聚合列表里会变成两条字节相同、无法区分是哪一集的字符串。这跟
    run_script/run_voice/run_timeline 的「返回 (result, warnings) 元组」也不是
    同一套接口：那三个阶段的 warnings 由 run_pipeline 事后 `.extend()`，而这里跟
    preflight 一样直接收一个共享的可变列表，只是多了这一步集号前缀。
    """
    paths = Paths(cfg.root)
    episode_cfg = _find_episode(cfg, episode)
    timeline = _load_timeline(cfg, episode)
    track = _load_voice(cfg, episode)
    mix_notices: list[str] = []
    result = mix_audio(
        video=cfg.video_path(episode_cfg),
        timeline=timeline,
        track=track,
        voice_dir=paths.voice_dir(episode),
        out_path=paths.mixed_audio(episode),
        duck_db=cfg.render.duck_db,
        fade_out_seconds=cfg.render.fade_out_seconds,
        outro_seconds=cfg.render.outro_card_seconds,
        audio_codec=cfg.render.audio_codec,
        audio_bitrate=cfg.render.audio_bitrate,
        limiter_ceiling=cfg.render.limiter_ceiling,
        cfg=cfg.render,
        ffprobe=cfg.render.ffprobe_path,
        reporter=reporter,
        ffmpeg=cfg.render.ffmpeg_path,
        warnings=mix_notices,
    )
    if warnings is not None:
        warnings.extend(f"E{episode:02d}：{msg}" for msg in mix_notices)
    return result


def run_render(
    cfg: ProjectConfig, episode: int, reporter: ProgressReporter | None = None
) -> Path:
    paths = Paths(cfg.root)
    episode_cfg = _find_episode(cfg, episode)
    timeline = _load_timeline(cfg, episode)
    audio = paths.mixed_audio(episode)
    if not audio.exists():
        raise FileNotFoundError(f"缺少混音产物 {audio}，请先跑 audio 阶段")
    ass = paths.subtitles(episode)
    if not ass.exists():
        raise FileNotFoundError(f"缺少字幕产物 {ass}，请先跑 timeline 阶段")
    # 人工审核写下的遮罩标注。没有标注文件、或标注里一个区间都没有，就当没这回事：
    # render/video.py 那边的 filtergraph 会逐字节保持原样（不加 gblur）。
    mask = load_mask(paths.mask(episode))
    mask_ranges = mask.ranges if mask is not None else []
    mask_sigma = mask.sigma if mask is not None else DEFAULT_SIGMA
    return render_video(
        video=cfg.video_path(episode_cfg),
        timeline=timeline,
        audio=audio,
        ass=ass,
        out_path=paths.video(episode),
        encoder=cfg.render.video_encoder,
        width=cfg.render.width,
        height=cfg.render.height,
        crf=cfg.render.crf,
        preset=cfg.render.preset,
        tune=cfg.render.tune,
        videotoolbox_bitrate=cfg.render.videotoolbox_bitrate,
        # 遮罩区间的时间轴是**成片时间轴**（concat 之后从 0 开始的那条），跟
        # content_check 报告里 f.time 记的是同一条轴 —— 所以审核时看到的帧时间
        # 可以直接抄进标注，不用换算。
        mask_ranges=mask_ranges,
        mask_sigma=mask_sigma,
        # 片尾黑卡要跟正片同帧率，否则成片是 VFR（见 render/video.py 那段注释）。
        # 帧率取 timeline 产物里记的那个 —— segments 的边界就是按它对齐的，
        # 这里再探一次只会引入「万一中途换了源片」的错位空间。
        frame_rate=timeline.frame_rate,
        fade_out_seconds=cfg.render.fade_out_seconds,
        outro_seconds=cfg.render.outro_card_seconds,
        outro_title=f"{cfg.show} · EP{episode:02d}",
        outro_message=cfg.render.outro_message,
        # 必须跟上面 preflight 递给 font_names 的是**同一个值**：preflight 查的字体
        # 与 drawtext 用的字体分叉过一次（前者读 config、后者读模块级默认值），
        # 结果是「查了一个用不到的字体、用了一个没查过的字体」。
        outro_font_name=cfg.render.outro_font_name,
        reporter=reporter,
        ffmpeg=cfg.render.ffmpeg_path,
    )


def run_check(cfg: ProjectConfig, episode: int, *, force: bool = False) -> CheckOutcome:
    """检查最终成片；完整性与缓存复用由共享服务决定。"""
    paths = Paths(cfg.root)
    video = paths.video(episode)
    if not video.is_file():
        raise ContentCheckError(f"缺少最终成片 {video}，请先跑 render 阶段")
    return check_video(
        video, paths.check_dir(episode), cfg=cfg.content_check,
        ffmpeg=cfg.render.ffmpeg_path, ffprobe=cfg.render.ffprobe_path, force=force,
        episode=episode,
    )


class _EpisodeLabelledReporter:
    """把 substep 的 label 打上集号前缀，其余 5 个方法原样转发。

    批量并发跑 script 时，N 集的 substep 全打在同一个 stage 名（"script"）上，而
    rich_progress 的 `_substep_tasks` 是按 stage 做 key 的 —— 不带集号的话那一行会在
    几集之间来回跳，却不告诉你现在跳的是谁。

    刻意**不**改成「每集一个 stage 名」（`substep("script E02", …)`）：那样每集会多出
    一个 rich 任务行，而 `stage_done("script")` 只 pop 得掉 `_substep_tasks["script"]`，
    其余几行会一直堆在终端里（`_add_row` 只有在 `_in_episode` 为真时才登记进
    `_episode_rows`，而预取的 task 可能在第一次 episode_start 之前就开始上报了）。
    一行共享、靠 label 说清是谁，是这里唯一不引入行泄漏的选择。
    """

    def __init__(self, inner: ProgressReporter, episode: int) -> None:
        self._inner = inner
        self._prefix = episode_stem(episode)

    def stage_start(self, stage: str) -> None:
        self._inner.stage_start(stage)

    def stage_skip(self, stage: str) -> None:
        self._inner.stage_skip(stage)

    def stage_done(self, stage: str) -> None:
        self._inner.stage_done(stage)

    def substep(self, stage: str, current: int, total: int, label: str) -> None:
        self._inner.substep(stage, current, total, f"{self._prefix} {label}".rstrip())

    def episode_start(self, number: int, index: int, total: int) -> None:
        self._inner.episode_start(number, index, total)

    def episode_done(self, number: int, index: int, total: int) -> None:
        self._inner.episode_done(number, index, total)


async def _drain_script_tasks(
    tasks: dict[int, asyncio.Task[tuple[Script | None, list[str]]] | None],
) -> None:
    """收摊：取消还在飞的 script task，并把每个 task 的结果/异常都取回来。

    两件事都必须做，漏一件都会在用户终端上留下噪音：

    - **取消未完成的**。run_pipeline 抛出去之后它们还在后台烧 token，事件循环关闭时
      asyncio 会印一串 "Task was destroyed but it is pending"。
    - **把已完成但没人 await 的异常取回来**。预取窗口里某一集先炸了、而循环还没走到
      它就因为别的原因退出时，那个异常会一直挂在 task 上，GC 时 asyncio 印
      "Task exception was never retrieved" —— 用户以为又炸了第二次。

    gather(return_exceptions=True) 一次把两类都吃掉。正常跑完的情况下每个 task 都已经
    被 await 过，gather 立刻返回缓存好的结果。
    """
    live = [task for task in tasks.values() if task is not None]
    for task in live:
        if not task.done():
            task.cancel()
    if live:
        await asyncio.gather(*live, return_exceptions=True)


def _ingest_already_fresh(cfg: ProjectConfig, active: Sequence[EpisodeConfig]) -> bool:
    """检查 ingest 阶段在当前配置与输入下是否已处于新鲜完成态。

    当 ingest 本次本就会跳过（全部对白轨已存在、配置切片未改动且输入未变新）时，
    免截图自动检测不重复探测媒体，既避免升级后改写存量已完成集的配置，也避免空跑时启动 ffprobe。
    """
    paths = Paths(cfg.root)
    numbers = [ep.number for ep in active]
    outputs = [paths.dialogue(n) for n in numbers]
    for ep in active:
        sp = config_slices.slice_path(cfg.root, "ingest", ep.number)
        if sp.is_file():
            try:
                if sp.read_text(encoding="utf-8") != config_slices.slice_payload(cfg, "ingest", ep):
                    return False
            except OSError:
                return False
    inputs = [
        *_ingest_inputs(cfg),
        *(config_slices.slice_path(cfg.root, "ingest", n) for n in numbers),
    ]
    return _is_fresh_stamped(outputs, inputs, config_slices.stamp_path(cfg.root, "ingest"))


async def run_pipeline(
    cfg: ProjectConfig,
    provider: LLMProvider | None,
    *,
    from_stage: str = "ingest",
    only: Sequence[str] | None = None,
    force: bool = False,
    tts_engine: TTSEngine | None = None,
    episode: int | None = None,
    reporter: ProgressReporter | None = None,
    correction_provider_factory: Callable[[], LLMProvider] | None = None,
    check_results: dict[int, CheckOutcome] | None = None,
    check_errors: list[Exception] | None = None,
    reviewer: LLMProvider | None = None,
    display_events: Callable[[str], None] | None = None,
    cli_auto_alignment: bool = False,
) -> list[str]:
    """返回本次运行累积的 warnings。

    check_errors 可收集检查执行中原样抛出的未知异常，供 CLI 判定错误来源；
    不包含已转为 warnings 的 ContentCheckError，每次运行开始清空。

    only 传阶段名序列，只跑这些阶段（CLI 的 --only 传单元素列表，
    端到端测试会传 ["ingest", "signals"] 这样的多元素列表）。

    episode 不传（None）时是批量模式：script/docgen/voice/timeline/audio/render
    都会对 cfg.episodes 里注册的每一集分别跑一遍。传了具体集数时是单集模式：
    只处理这一集（ingest/signals 仍然是全局阶段，一直处理所有已注册的集）。
    批量模式下，script 校验重试耗尽会记录 warning 并跳过该集后续阶段；其他错误仍会中止运行。

    **script 阶段的多集并发**（`llm.script_concurrency`）：编排保持「按集纵向」，
    只给 script 加一个**有界预取窗口** —— 走到第 i 集时确保前 `i + concurrency` 集的
    script task 都已经起了，然后 await 第 i 集那个。本次运行含 translate 时窗口被钳到 1
    （术语表是 script 的输入却由循环里的 translate 写）。取舍见 `_launch_scripts` 的注释。
    """
    if check_results is not None:
        check_results.clear()
    if check_errors is not None:
        check_errors.clear()
    if cfg.mode == "season":
        raise NotImplementedError("整季模式尚未实现，请使用 mode: single_episode")

    reporter = reporter or NullProgressReporter()

    enabled = events_enabled(cfg, only=only, from_stage=from_stage)
    wanted = resolve_stages(from_stage=from_stage, only=only, include_events=enabled)
    if not wanted:
        return []
    explicit_alignment = 'alignment' in only if only is not None else from_stage == 'alignment'
    # GUI 也调用本入口。只有 CLI run/import 主动授权按项目设置自动发起付费绑定。
    align = explicit_alignment or (
        cli_auto_alignment and cfg.alignment.enabled and 'timeline' in wanted
    )
    explicit_check = (
        (only is not None and "check" in only)
        or (only is None and from_stage == "check")
    )

    paths = Paths(cfg.root)
    active = _active_episodes(cfg)
    numbers = [ep.number for ep in active]
    ingest_inputs = _ingest_inputs(cfg) if "ingest" in wanted else []
    warnings: list[str] = []

    if episode is None:
        # 预填条目在批处理里跳过，但不能静默：用户会以为那一集跑过了。只在批处理模式下
        # 提示 —— 单集模式跑的是别的集，报一句无关的集号只是噪音。
        warnings.extend(
            f"第 {ep.number} 集还没有 video，已跳过"
            for ep in cfg.episodes
            if not ep.has_source
        )
        target_numbers = numbers
    else:
        _find_episode(cfg, episode)  # 找不到会抛 ValueError（"没有注册"）
        target_numbers = [episode]

    if "ingest" in wanted:
        cfg, glossary_warnings = auto_fetch_glossary(cfg)
        warnings.extend(glossary_warnings)
        active = _active_episodes(cfg)
        has_credit_refs = (
            cfg.credits.op_reference is not None or cfg.credits.ed_reference is not None
        )
        if force or has_credit_refs or not _ingest_already_fresh(cfg, active):
            cfg, match_warnings = auto_match_credits(cfg, target_numbers)
            warnings.extend(match_warnings)
        paths = Paths(cfg.root)
        active = _active_episodes(cfg)
        numbers = [ep.number for ep in active]
        ingest_inputs = _ingest_inputs(cfg)

    # 开跑前把每个阶段读到的那部分配置落成切片（内容没变不碰文件）。放在集号解析之后：
    # --episode 指到一个没注册 / 预填的集时应该先报错，而不是先往磁盘上写东西。
    config_slices.write_slices(cfg, active)

    def is_fresh(
        stage: str, number: int | None, outputs: list[Path], inputs: list[Path]
    ) -> bool:
        """每个阶段的判据都自动带上它自己的配置切片（替换原来的整个 project.yaml）。

        漏掉切片的话「改配置再重跑」会被 stage_skip，用户拿到的产物跟改动前一模一样且
        没有任何提示；反过来把整个 project.yaml 放进来，则是改任何一个旋钮都整季重跑。
        """
        return _is_fresh(
            outputs, [config_slices.slice_path(cfg.root, stage, number), *inputs]
        )

    number_to_index = {number: idx for idx, number in enumerate(target_numbers, start=1)}

    if "ingest" in wanted:
        outputs = [paths.dialogue(n) for n in numbers]
        # ingest 是全局阶段，但切片按集：每一集的切片都是它的输入。
        inputs = [
            *ingest_inputs,
            *(config_slices.slice_path(cfg.root, "ingest", n) for n in numbers),
        ]
        stamp = config_slices.stamp_path(cfg.root, "ingest")
        if force or cfg.ocr.ai_correct or not _is_fresh_stamped(outputs, inputs, stamp):
            reporter.stage_start("ingest")
            config_slices.invalidate_stamp(stamp)
            pending = False
            before_previews = {ep.number: ep.preview_range for ep in active}
            if cfg.ocr.ai_correct:
                if correction_provider_factory is None:
                    from tenmin.config import Settings
                    from tenmin.script.llm import build_provider

                    def correction_provider_factory():
                        return build_provider(cfg.llm, Settings())
                tracks, correction_warnings, pending = await run_ingest_corrected(
                    cfg, provider_factory=correction_provider_factory
                )
                warnings.extend(correction_warnings)
            else:
                tracks = run_ingest(cfg)
            warnings.extend(ingest_warnings(tracks))
            if (
                any(ep.preview_range != before_previews.get(ep.number) for ep in _active_episodes(cfg))
                and cfg.config_path is not None
                and cfg.config_path.is_file()
            ):
                cfg = load_project(cfg.config_path)
                active = _active_episodes(cfg)
                config_slices.write_slices(cfg, active)
            if not pending:
                config_slices.touch_stamp(stamp, outputs)
            reporter.stage_done("ingest")
        else:
            reporter.stage_skip("ingest")

    if "signals" in wanted:
        outputs = [paths.signals(n) for n in numbers]
        inputs = [
            config_slices.slice_path(cfg.root, "signals", None),
            *(paths.dialogue(n) for n in numbers),
        ]
        stamp = config_slices.stamp_path(cfg.root, "signals")
        if force or not _is_fresh_stamped(outputs, inputs, stamp):
            reporter.stage_start("signals")
            config_slices.invalidate_stamp(stamp)
            run_signals(cfg)
            config_slices.touch_stamp(stamp, outputs)
            reporter.stage_done("signals")
        else:
            reporter.stage_skip("signals")

    # 前置检查放在**所有**按集阶段之前：绝不能跑完几分钟 TTS（更别说一轮 LLM），最后
    # 一步才发现 ffmpeg 没编 libass 或某一集的源视频缺失。
    # 只在真的要跑 audio/render 时才做（跟原逻辑一致：单独跑 voice 不该触发 ffmpeg 检查）。
    # 批量模式下要给每一集都做前置检查，不能只查第一集——否则第二集视频缺失/坏掉
    # 要等它自己的 voice 阶段（几分钟 TTS）跑完才会在 audio/render 阶段炸出来，
    # 失去 preflight 本来该有的「快速失败」意义。
    #
    # 位置从「script/docgen 循环之后、voice 循环之前」提到了循环之前：原先那两个循环
    # 各自调 reporter.episode_start，批量模式下每集被报两次，总进度条先 0→N 再跳回
    # 0→N。合并成单循环就必须把 preflight 挪出去，而挪到前面严格更好——检查本身很便宜
    # （ffmpeg -filters/-encoders 有 lru_cache，加一次 ffprobe），却能在花掉任何 LLM
    # token 之前就把「ffmpeg 不行」喊出来。
    if {"audio", "render"} & set(wanted):
        # drawtext 与片尾卡字体都只在卡片开着时才用到，关掉卡片的用户不该被它们挡住。
        needs_outro = cfg.render.outro_card_seconds > 0
        font_names = [cfg.render.subtitle_font_name]
        if needs_outro:
            font_names.append(cfg.render.outro_font_name)
        for number in target_numbers:
            preflight(
                cfg.video_path(_find_episode(cfg, number)),
                cfg.render.video_encoder,
                ffmpeg=cfg.render.ffmpeg_path,
                ffprobe=cfg.render.ffprobe_path,
                needs_drawtext=needs_outro,
                font_names=font_names,
                # 字体缺失只是 warning（fontconfig 会静默替换，纯外观问题）。本项目不引入
                # logging，warnings 是这类诊断唯一的出口，所以必须把列表递进去。
                warnings=warnings,
            )
    elif "timeline" in wanted:
        # timeline 也读源片（时长和帧率）；只跑 timeline 时不会进上面的 preflight。
        # 必须在 script/voice 之前检查，并且即使已有新鲜产物也要检查，不能让
        # _is_fresh 对缺失输入的过滤把坏片源变成 stage_skip。只探一次时长确认可读，
        # 不重复做音轨/编码器/字体等仅 audio/render 需要的前置检查。
        for number in target_numbers:
            episode_cfg = _find_episode(cfg, number)
            if episode_cfg.video is not None:
                video = cfg.video_path(episode_cfg)
                if not video.is_file():
                    raise FileNotFoundError(
                        f"找不到源视频 {video}，请检查 project.yaml 的 episodes[].video"
                    )
                probe_duration(video, ffprobe=cfg.render.ffprobe_path)

    # One immutable snapshot, after all media preflight and before any freshness check.
    # Empty batches (pre-filled episodes without sources) have nothing to generate.
    character_graph = None
    if ("script" in wanted or (enabled and "events" in wanted)) and target_numbers:
        graph_reporter = reporter if 'script' in wanted else None
        character_graph = await _prepare_script_graph(cfg, graph_reporter, warnings)

    # --- script 阶段的有界预取 ---
    # 值为 None 表示「这一集的 script 已经最新，不用跑」（跟「还没决定」区分开，
    # 后者是 key 压根不在 dict 里）。
    script_tasks: dict[int, asyncio.Task[tuple[Script | None, list[str]]] | None] = {}

    async def prepare(number: int) -> _EpisodeInputs:
        if provider is None:
            raise ValueError(f'E{number:02d} 事件提取需要 LLM provider')
        return await _prepare_episode_events(
            cfg, provider, _event_track(paths, number), character_graph,
            force=force and 'events' in wanted,
            fallback='script' in wanted, display=display_events,
        )

    def script_fresh(number: int, digest: str | None) -> bool:
        return (
            not force and _consumption_matches(_consumption(paths, number), digest)
            and is_fresh('script', number, [paths.script(number)], _script_inputs(paths, number))
        )

    # 事件准备后才知道是否需要写稿。预取集的开始通知留到纵向循环走到该集。
    prefetched_scripts: set[int] = set()
    current_script: int | None = None

    async def write_episode(number: int) -> tuple[Script | None, list[str]]:
        prepared = None
        if enabled:
            prepared = await prepare(number)
            # _is_fresh 会忽略缺失的输入，但写稿必须有本集的 signals。
            signals = paths.signals(number)
            if not signals.is_file():
                raise FileNotFoundError(f'缺少信号产物 {signals}，请先跑 signals 阶段')
            if script_fresh(number, prepared.event_digest):
                return None, prepared.warnings
            if number == current_script:
                reporter.stage_start('script')
            else:
                prefetched_scripts.add(number)
        return await run_script(
            cfg, provider, episode=number, reporter=_EpisodeLabelledReporter(reporter, number),
            character_graph=character_graph,
            **({'prepared': prepared} if prepared is not None else {}),
            **({'reviewer': reviewer} if reviewer is not None else {}),
        )

    def _launch_scripts(through: int) -> None:
        """给 target_numbers 的前 through 集把 script task 起起来（已起过的跳过）。

        为什么是「有界预取」而不是「把 script 整个抽成横向阶段」：

        批量模式刻意是「按集纵向」而不是「按阶段横向」，理由是**中途失败要留下
        完整交付物、而不是一堆半成品**。把 script 抽成横向的并发阶段会直接
        推翻它：全部集的 script 跑完之前一集成片都不会有，而 script 恰好是最容易失败、
        也最慢的那一个阶段（实测单次调用 561 秒）—— 十集批量跑到第九集炸掉，用户手上
        是 8 份 script.json 和 0 个 mp4。

        有界预取两头都要：**纵向循环的顺序一个字没改**（第 i 集的 docgen/voice/…/render
        仍然紧跟着它自己的 script，所以第 k 集失败时前 k-1 集都是完整成片），同时前面几集
        跑 ffmpeg 的时候后面几集的 LLM 会话已经在飞了。窗口宽度就是并发度，所以
        concurrency=1 时窗口只有「当前这一集」，等价于原来那句直接 await。

        代价（只在 concurrency > 1 时付）：失败时预取窗口里在飞的那几集会被取消，
        那几次 LLM 调用的 token 白花了。串行下它们压根不会发出去。这也是默认值取 1 的
        三条依据之一，另两条见 config.LLMConfig.script_concurrency。

        新鲜度在**起 task 的时刻**判，比原来早了几集。这只在「这一集的判据与产物没有
        任何别的集能动」时才等价：dialogue/signals 都由循环之前的全局阶段写完了，
        配置切片在开跑前就写完了，paths.script(n) 也只会被第 n 集自己的 task 写。

        累积术语表是这条等价性唯一的破口 —— 它在 _script_inputs 里，却是**纵向循环里**
        的 translate 写的。所以本次运行含 translate 时窗口被钳到 1（见调用处）：不钳的话
        后面几集的 script 会在自己的 translate 之前既判新鲜度又执行，可能被判 fresh 而
        跳过（解说稿用旧译名），也可能 load_glossary 读到还缺本集术语的表 —— 非确定性。
        """
        for number in target_numbers[:through]:
            if number in script_tasks:
                continue
            if enabled or not script_fresh(number, None):
                script_tasks[number] = asyncio.create_task(write_episode(number))
            else:
                script_tasks[number] = None

    # 含 translate 的运行里预取窗口只能是「当前这一集」：术语表由纵向循环里的 translate
    # 写，而它是 script 的新鲜度输入之一，跨集预取会让判据取决于「循环走到哪了」。
    # 钳成 1 是保守的（繁中片源上 translate 是零动作，术语表压根不会出现），但换来的是
    # 确定性；想在批量重跑解说稿时拿回并发就用 --from script / --only script。
    script_window = 1 if "translate" in wanted else max(1, cfg.llm.script_concurrency)

    # 预取的 task 必须被这个 try/finally 完整包住：循环里**任何**阶段抛异常时
    # （不只是 script 自己），还在飞的那几集都得取消掉。
    try:
        for position, number in enumerate(target_numbers):
            if episode is None:
                reporter.episode_start(number, number_to_index[number], len(target_numbers))

            # 原片可以缺席于只跑 SRT 的旧项目；配置了视频时，各消费它的阶段都要
            # 独立依赖它（--only audio/render 不一定会先跑 timeline）。
            episode_cfg = _find_episode(cfg, number)
            video_inputs = (
                [cfg.video_path(episode_cfg)]
                if episode_cfg.video is not None and {"timeline", "audio", "render"} & set(wanted)
                else []
            )

            if "translate" in wanted:
                # **刻意不做多集并发**（script 上面那个有界预取窗口不往这里搬）：第 1 集
                # 写完累积术语表、第 2 集才读到含第 1 集的版本，并发会让累积失去意义，
                # 而且两个 task 会同时回写同一个文件。
                outputs = [paths.zh_lines(number), paths.zh_subtitles(number)]
                if force or not is_fresh(
                    "translate", number, outputs, _translate_inputs(paths, number)
                ):
                    reporter.stage_start("translate")
                    _, stage_warnings = await run_translate(cfg, provider, number)
                    warnings.extend(f"E{number:02d}：{w}" for w in stage_warnings)
                    reporter.stage_done("translate")
                else:
                    reporter.stage_skip("translate")

            if enabled and 'events' in wanted and 'script' not in wanted:
                reporter.stage_start('events')
                prepared = await prepare(number)
                warnings.extend(prepared.warnings)
                reporter.stage_done('events')

            if "script" in wanted:
                _launch_scripts(position + script_window)
                current_script = number
                task = script_tasks[number]
                if task is None:
                    reporter.stage_skip("script")
                else:
                    if not enabled or number in prefetched_scripts:
                        reporter.stage_start("script")
                    try:
                        script, stage_warnings = await task
                    except ScriptValidationError as error:
                        if episode is not None:
                            raise
                        warnings.append(
                            f"E{number:02d}：script 校验重试耗尽，已跳过本集后续阶段：{error}"
                        )
                        reporter.episode_done(
                            number, number_to_index[number], len(target_numbers)
                        )
                        continue
                    warnings.extend(stage_warnings)
                    if enabled and script is None:
                        reporter.stage_skip("script")
                    else:
                        reporter.stage_done("script")

            if "docgen" in wanted:
                outputs = [paths.table(number), paths.narration(number)]
                if force or not is_fresh("docgen", number, outputs, [paths.script(number)]):
                    reporter.stage_start("docgen")
                    run_docgen(cfg, episode=number)
                    reporter.stage_done("docgen")
                else:
                    reporter.stage_skip("docgen")

            if "voice" in wanted:
                outputs = [paths.voice(number)]
                if force or not is_fresh("voice", number, outputs, [paths.script(number)]):
                    reporter.stage_start("voice")
                    if tts_engine is None:
                        # 刻意不用 assert：python -O 下 assert 整句被剥离，None 会一路漂
                        # 进 synthesize_track，最后炸成 render/tts.py 里的 AttributeError，
                        # 报错指不到真正的原因。ValueError 在 cli.py 的捕获列表里，用户看到
                        # 的是一行红字而不是一整页 traceback。
                        raise ValueError(
                            "要跑 voice 阶段必须传 tts_engine。"
                            "CLI 会在 --only/--from 覆盖到 voice 时自动构造，"
                            "库调用方请自己传 render.tts.build_tts_engine(cfg.render)。"
                        )
                    _, stage_warnings = await run_voice(
                        cfg, tts_engine, episode=number, reporter=reporter
                    )
                    warnings.extend(stage_warnings)
                    reporter.stage_done("voice")
                else:
                    reporter.stage_skip("voice")

            alignment = None
            if align or "timeline" in wanted:
                track = _load_voice(cfg, number)
                # _is_fresh 刻意忽略不存在的输入；此处的 MP3 却是 voice.json 明确引用的
                # 必需素材。缺失时既不能沿用旧字幕，也不能假装重新验证过切点。
                for chunk in track.chunks:
                    audio = paths.voice_dir(number) / chunk.path
                    if not audio.is_file():
                        raise FileNotFoundError(
                            f"第 {number} 集 voice.json 引用的配音文件不存在：{audio}。"
                            "请恢复缓存，或重跑 voice 阶段后再跑 timeline。"
                        )
                if align:
                    reporter.stage_start('alignment')
                    alignment = await _prepare_episode_alignment(
                        cfg, number, track, warnings, explicit=explicit_alignment, force=force,
                    )
                    reporter.stage_done('alignment')

            if "timeline" in wanted:
                outputs = [paths.timeline(number), paths.subtitles(number)]
                inputs = _timeline_inputs(paths, number, track, video_inputs)
                consumed = _consumption_matches(
                    _alignment_marker(paths, number), alignment.digest if alignment else None,
                )
                if force or not consumed or not is_fresh("timeline", number, outputs, inputs):
                    reporter.stage_start("timeline")
                    if alignment is None:
                        _, stage_warnings = run_timeline(cfg, episode=number)
                    else:
                        _, stage_warnings = run_timeline(cfg, episode=number, alignment=alignment)
                    warnings.extend(stage_warnings)
                    reporter.stage_done("timeline")
                else:
                    reporter.stage_skip("timeline")

            if "audio" in wanted:
                outputs = [paths.mixed_audio(number)]
                inputs = [paths.timeline(number), paths.voice(number), *video_inputs]
                if force or not is_fresh("audio", number, outputs, inputs):
                    reporter.stage_start("audio")
                    run_audio(cfg, episode=number, reporter=reporter, warnings=warnings)
                    reporter.stage_done("audio")
                else:
                    reporter.stage_skip("audio")

            if "render" in wanted:
                outputs = [paths.video(number)]
                inputs = [
                    paths.mixed_audio(number),
                    paths.subtitles(number),
                    paths.timeline(number),
                    # 人工审核写下的遮罩标注是 render 的输入：改了它就得重渲染。
                    # 文件不存在时 _is_fresh 会直接忽略它，所以没有标注的老项目
                    # 行为一点不变。
                    paths.mask(number),
                    *video_inputs,
                ]
                if force or not is_fresh("render", number, outputs, inputs):
                    reporter.stage_start("render")
                    run_render(cfg, episode=number, reporter=reporter)
                    reporter.stage_done("render")
                else:
                    reporter.stage_skip("render")

            if "check" in wanted:
                if cfg.content_check.enabled or explicit_check:
                    reporter.stage_start("check")
                    try:
                        outcome = run_check(cfg, number, force=force)
                    except ContentCheckError as error:
                        warnings.append(f"E{number:02d}：本次检查失败／报告未更新：{error}")
                    except Exception as error:
                        # 只记录来源并原样抛出，让 CLI 区分检查编程错误与其他阶段的
                        # 预期 ValueError；不包装异常，也不将未知错误当成批处理警告。
                        if check_errors is not None:
                            check_errors.append(error)
                        raise
                    else:
                        if check_results is not None:
                            check_results[number] = outcome
                        reporter.substep(
                            "check", outcome.frame_count, outcome.frame_count,
                            f"候选 {outcome.candidate_count} 帧；报告 {outcome.report_path}",
                        )
                        reporter.stage_done("check")
                else:
                    reporter.substep("check", 0, 0, "检查未启用")
                    reporter.stage_skip("check")

            if episode is None:
                reporter.episode_done(number, number_to_index[number], len(target_numbers))
    finally:
        await _drain_script_tasks(script_tasks)

    return warnings
