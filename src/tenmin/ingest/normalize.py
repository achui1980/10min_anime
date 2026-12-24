"""把 SRT 汇聚成标准化 DialogueTrack。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from tenmin.config import DEFAULT_CREDITS, DEFAULT_INGEST, CreditsConfig, IngestConfig
from tenmin.ingest.clean import (
    clean_text,
    extract_prefix,
    is_noise,
    is_suspect,
    split_dual_track,
)
from tenmin.ingest.credits import find_credit_ranges, in_credit_window, is_credits
from tenmin.ingest.preview import detect_preview_range, is_in_preview_range
from tenmin.ingest.srt_parser import load_srt_detailed
from tenmin.models import DialogueLine, DialogueTrack

# 整行都被一对圆括号包住 —— 屏幕注释/拟声，不是台词。
# 中间刻意禁止再出现闭括号（`[^）)]*` 而不是 `.*`）：贪婪的 `.*` 会把
# 「（超过 40 字的长注释）真台词（小声）」整行匹配成功 → kind="screen_text" →
# 被 SPEECH_KINDS 过滤掉，真台词从语音轨消失、两侧静默间隙还被虚假拉长。
# 括号字符类与 clean._PAREN_PREFIX 保持一致（同样只认圆括号的全角/半角两种，
# 不含【】《》—— 那些交给 credits._BRACKET_WRAPPED 与 is_credits 处理）。
_FULL_PAREN = re.compile(r"^[（(][^）)]*[）)]$")

_NEWLINE_RUN = re.compile(r"\s*\n\s*")

# 句末标点集合。刻意不进 config：它是「中文/日文怎么断句」的语言学事实，
# 不是调参旋钮，放进 project.yaml 只会被误改。数值阈值见 config.IngestConfig。
TERMINAL_PUNCT = frozenset("。！？…」』、，,!?.")


def _fold(text: str) -> str:
    return _NEWLINE_RUN.sub(" ", text).strip()


def _classify(
    body: str,
    *,
    is_second_segment: bool,
    speaker: str | None,
    show_title: str,
    window: bool,
    credits: CreditsConfig,
) -> str:
    if is_noise(body):
        return "noise"
    if is_credits(body, show_title=show_title, in_credit_window=window, cfg=credits):
        return "credits"
    if _FULL_PAREN.match(body):
        return "screen_text"
    if is_second_segment and speaker is not None:
        return "monologue"
    return "dialogue"


def _can_merge(prev: DialogueLine, nxt: DialogueLine, cfg: IngestConfig) -> bool:
    if prev.kind != "dialogue" or nxt.kind != "dialogue":
        return False
    # 同一条 cue 被 split_dual_track 拆出的两段不能合并回去（它们是叠在同一时间区间的
    # 台词与内心独白，不是被硬折断的一句）。idx 是 cue 级的键，所以这个判断就是
    # 「来自同一条 cue 吗」。idx 改用 position 之后这个守卫的语义才真正准确：原先用
    # 文件序号时，两条不相关的 cue 只要序号撞了也会被误判成同 cue 而拒绝合并。
    if prev.idx == nxt.idx:
        return False
    if prev.speaker != nxt.speaker:
        return False
    if prev.suspect or nxt.suspect:
        return False
    if not prev.text or not nxt.text:
        return False
    if nxt.start - prev.end >= cfg.merge_max_gap:
        return False
    # 被硬折断的续行都很短；单行 >=4s 说明它本身就是完整的一句（往往是拖长音），
    # 合并它会破坏 signals/density.py 的字密度最小值锚点。
    if (
        prev.duration >= cfg.merge_max_line_seconds
        or nxt.duration >= cfg.merge_max_line_seconds
    ):
        return False
    if prev.text[-1] in TERMINAL_PUNCT:
        return False
    if len(prev.text) + len(nxt.text) > cfg.merge_max_chars:
        return False
    return True


def merge_continuations(
    lines: list[DialogueLine], cfg: IngestConfig = DEFAULT_INGEST
) -> list[DialogueLine]:
    """把被硬折成两块的同一句话合回去。被并入的 SRT 序号记进 merged_from。"""
    out: list[DialogueLine] = []
    for line in lines:
        if out and _can_merge(out[-1], line, cfg):
            prev = out[-1]
            out[-1] = prev.model_copy(
                update={
                    "end": line.end,
                    "text": prev.text + line.text,
                    "raw": f"{prev.raw}\n{line.raw}",
                    "merged_from": [*prev.merged_from, line.idx],
                }
            )
        else:
            out.append(line)
    return out


def _resolve_manual_range(
    episode_range: tuple[float, float] | None,
    project_default: tuple[float, float | None] | None,
    duration: float,
) -> tuple[float, float] | None:
    """OP/ED 区间三级回退的前两级：逐集手填 → 项目级手填。

    都没填就返回 None，交给第三级（find_credit_ranges 的启发式推断）。

    项目级默认的终点允许是 None（= 到片尾），在这里解析成**这一集**的真实片长 ——
    片长逐集不同（实测 1315.94-1510.0 秒），所以这个解析只能发生在知道 duration
    的地方，不能在 config 加载期就定下来。

    解析结果不合法时（duration 未知或早于区间起点，例如空字幕轨上写了
    `default_ed_range: [1290, null]`）返回 None 而不是一个起点晚于终点的区间：
    写反的区间在下游一路不报错，intervals.subtract 会把它当空集静默忽略。
    """
    if episode_range is not None:
        return episode_range
    if project_default is None:
        return None
    start, end = project_default
    resolved_end = duration if end is None else end
    if resolved_end <= start:
        return None
    return (start, resolved_end)


def credit_range_source(
    episode_range: tuple[float, float] | None,
    project_default: tuple[float, float | None] | None,
    duration: float,
) -> Literal["episode", "project", "inferred"]:
    """三级回退里实际生效的是哪一级。给 `tenmin inspect` 的显示用。

    刻意复用 `_resolve_manual_range` 而不是自己再判一遍「字段填了没」：项目级默认
    可能填了却在这一集上解析不出合法区间（例如空字幕轨上的 `[1290, null]`），
    那时实际走的是推断，显示也必须说推断。两处各写一遍判据就会静默分叉。
    """
    if episode_range is not None:
        return "episode"
    if _resolve_manual_range(None, project_default, duration) is not None:
        return "project"
    return "inferred"


def resolve_manual_preview_range(
    episode_range: tuple[float, float | None] | None,
    default_range: tuple[float, float | None] | None,
    *,
    duration: float | None = None,
) -> tuple[float, float] | None:
    """解析人工指定的下集预告区间（逐集手填优先于项目默认；支持开区间终点 None）。"""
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


def preview_range_source(
    episode_range: tuple[float, float | None] | None,
    project_default: tuple[float, float | None] | None,
    duration: float | None,
) -> Literal["episode", "project", "inferred"]:
    """下集预告三级优先级里实际生效的是哪一级。"""
    if episode_range is not None:
        return "episode"
    if resolve_manual_preview_range(None, project_default, duration=duration) is not None:
        return "project"
    return "inferred"


def resolve_exclude_ranges(
    episode_ranges: list[tuple[float, float | None]] | None,
    default_ranges: list[tuple[float, float | None]],
    *,
    duration: float | None = None,
) -> list[tuple[float, float]]:
    """解析手工剔除区间列表（单集非 None 整体覆盖项目级，写 [] 可显式清空）。"""
    if duration is not None and duration <= 0:
        return []
    raw_list = episode_ranges if episode_ranges is not None else default_ranges
    if not raw_list:
        return []
    resolved: list[tuple[float, float]] = []
    for raw_start, raw_end in raw_list:
        start = max(0.0, float(raw_start))
        if duration is not None:
            start = min(start, duration)
        end_val = duration if raw_end is None else float(raw_end)
        if end_val is None:
            continue
        if duration is not None:
            end_val = min(end_val, duration)
        if end_val > start:
            resolved.append((start, end_val))
    if not resolved:
        return []
    resolved.sort()
    merged: list[tuple[float, float]] = [resolved[0]]
    for start, end in resolved[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def exclude_ranges_source(
    episode_ranges: list[tuple[float, float | None]] | None,
    project_default: list[tuple[float, float | None]],
    duration: float | None,
) -> Literal["episode", "project"] | None:
    """报告当前生效的 exclude_ranges 来自哪一级；无生效区间返回 None。"""
    if episode_ranges is not None:
        if resolve_exclude_ranges(episode_ranges, [], duration=duration):
            return "episode"
        return None
    if resolve_exclude_ranges(None, project_default, duration=duration):
        return "project"
    return None


def build_track(
    srt_path: Path,
    *,
    episode: int,
    show_title: str = "",
    convert_traditional: bool = True,
    source: Literal["srt", "asr", "ocr"] = "srt",
    glossary: dict[str, str] | None = None,
    op_range: tuple[float, float] | None = None,
    ed_range: tuple[float, float] | None = None,
    merge_lines: bool = False,
    duration: float | None = None,
    ingest: IngestConfig | None = None,
    credits: CreditsConfig | None = None,
    preview_range: tuple[float, float | None] | None = None,
    exclude_ranges: list[tuple[float, float | None]] | None = None,
) -> DialogueTrack:
    """把 SRT 汇聚成标准化对白轨。

    merge_lines 默认关闭。番剧字幕的 cue 通常是背靠背排的（本项目黄金样本间隔中位数
    0.001 秒）且基本不打句读，跨 cue 合并会把不同说话人黏成一条。句内折行本来就在
    cue 内部用 \\n 表示，_fold 已经处理掉了。带可靠说话人标注的字幕源才适合开启。

    duration 是**这一集的真实片长**（秒），由调用方从源视频 probe 出来。传了就以它
    为准，没传（None）才退化到 `max(cue.end)`。这个值不是可选的装饰：ED 窗
    （in_credit_window 的 ed_keyword_window_seconds）、ED 聚簇（ed_cluster_tail_seconds）
    与静区兜底 OP 的判定全是「距片尾多少秒」，而字幕通常在 ED staff 名单跑完前就停了，
    用字幕末尾当片尾会把整个片尾窗系统性地往前挪。刻意**不**取两者较大值：视频比字幕
    短（片源被裁过、字幕对不上片源）时悄悄回退到字幕值只会把这个真问题永久隐藏。

    ingest / credits 收全部数值阈值。刻意传整个 config 对象而不是散装参数：
    两者加起来有近 20 个旋钮，摊平成关键字参数这个签名就没法看了。

    source 说的是这份对白从哪来（原生字幕 / 画面 OCR / 机器听写），不是文件格式 —— 四条
    来源路径给出的都是 SRT。它会被写进产物，下游靠它区分：听写（"asr"）必然是源片的原生
    语言（日语），所以强制绕开 OpenCC；画面 OCR（"ocr"）认出来的是繁体中文字幕，跟原生
    字幕一样照常繁转简。translate 阶段也按它判怎么处置。

    **反向不成立**，别把 "srt" 读成「这是中文」：它只说明来源是原生字幕轨。
    resolve_subtitle_source 的软字幕轨分枝也返回 "srt"，而那条分枝的适用对象恰好是
    生肉片源 —— 一个自带日语软字幕轨的 raw 会拿到 "srt"、于是照常过 OpenCC；手传
    `--srt srt/E11.asr.srt`（即上一次的转写缓存）同样被标成 "srt"。这两类目前不受保护。
    """
    ingest = ingest or DEFAULT_INGEST
    credits = credits or DEFAULT_CREDITS
    parsed = load_srt_detailed(srt_path)
    # merge_continuations 只比较相邻元素、in_credit_window 逐条按 duration 判断，
    # 两者都默认 cue 按时间有序。乱序 SRT（合并多个字幕源时常见）会导致错误合并与
    # 错误的 duration 归因，而且全程不报错。O(n log n) 相对整条流水线可以忽略。
    # 实测 work/ 下 11 集素材本来就有序，排序后产物逐字节不变。
    cues = sorted(parsed.cues, key=lambda cue: (cue.start, cue.end))
    if duration is None:
        duration = max((cue.end for cue in cues), default=0.0)
    # 区间必须在逐 cue 分类**之前**定下来：手填区间直接当 in_credit_window 的窗，
    # 而窗决定 is_credits 的规则 2b/4/5 是否开火、也就决定 kind=="credits"。
    # 手填那条路没有鸡生蛋问题（区间不需要先分类就知道）；只有落到第三级的推断
    # 才需要「先分类、再从 credits 行反推区间」的老顺序。
    manual_op = _resolve_manual_range(op_range, credits.default_op_range, duration)
    manual_ed = _resolve_manual_range(ed_range, credits.default_ed_range, duration)
    # 听写来的对白是源片的原生语言（日语），过一遍繁转简会被改字（实测 `製作の話`
    # → `制作の话`）。这里强制关掉而不是要求调用方记得传：source 是「数据是什么」的
    # 事实，而 convert_traditional 是「想怎么处理繁体中文」的创作旋钮，前者该压住后者。
    # OCR 认出来的是画面上的繁体中文字幕，跟原生字幕同样处置。
    convert = convert_traditional and source in ("srt", "ocr")
    lines: list[DialogueLine] = []

    for cue in cues:
        cleaned = clean_text(cue.text, convert=convert, glossary=glossary)
        window = in_credit_window(
            cue.start, duration, cfg=credits, op=manual_op, ed=manual_ed
        )
        for position, segment in enumerate(split_dual_track(cleaned)):
            speaker, body = extract_prefix(segment)
            # 被夹成零时长的坏 cue 一律算可疑行：DialogueLine.suspect 本来就是为这类
            # 「只打标不删除、交给有全局上下文的 LLM 判断」的行准备的。
            suspect = is_suspect(segment) or cue.clamped
            body = _fold(body)
            kind = _classify(
                body,
                is_second_segment=position > 0,
                speaker=speaker,
                show_title=show_title,
                window=window,
                credits=credits,
            )
            lines.append(
                DialogueLine(
                    idx=cue.idx,
                    src_idx=cue.src_idx,
                    segment_index=position,
                    start=cue.start,
                    end=cue.end,
                    text=body,
                    raw=cue.text,
                    speaker=speaker,
                    kind=kind,
                    suspect=suspect,
                )
            )

    if merge_lines:
        lines = merge_continuations(lines, ingest)
    inferred_op, inferred_ed = find_credit_ranges(lines, duration, cfg=credits)
    op_final = manual_op or inferred_op
    ed_final = manual_ed or inferred_ed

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
            cues, duration=duration, episode=episode, ed_range=ed_final
        )
    else:
        resolved_preview = None

    if resolved_preview is not None:
        lines = [
            ln.model_copy(update={"kind": "credits"})
            if is_in_preview_range(ln.start, ln.end, resolved_preview)
            and ln.kind not in ("credits", "noise")
            else ln
            for ln in lines
        ]

    resolved_excludes = resolve_exclude_ranges(
        exclude_ranges, credits.exclude_ranges, duration=duration
    )
    if resolved_excludes:
        lines = [
            ln.model_copy(update={"kind": "credits"})
            if any(
                is_in_preview_range(ln.start, ln.end, ex_range)
                for ex_range in resolved_excludes
            )
            and ln.kind not in ("credits", "noise")
            else ln
            for ln in lines
        ]

    return DialogueTrack(
        episode=episode,
        source=source,
        duration=duration,
        op_range=op_final,
        ed_range=ed_final,
        preview_range=resolved_preview,
        exclude_ranges=resolved_excludes,
        lines=lines,
        skipped_blocks=parsed.skipped_blocks,
        clamped_cues=parsed.clamped_cues,
    )
