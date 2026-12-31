"""单集剧本生成：结构重试、预算择优后执行有界事实审稿。"""

from __future__ import annotations

from collections.abc import Mapping

from tenmin.character_graph.context import CharacterContext
from tenmin.config import LLMConfig, ProjectConfig
from tenmin.models import (
    SPEECH_KINDS,
    AudioDirection,
    Beat,
    Clip,
    DialogueTrack,
    LLMBeat,
    LLMClip,
    LLMScript,
    Script,
    SignalReport,
)
from tenmin.progress import NullProgressReporter, ProgressReporter
from tenmin.script.budget import (
    SPEECH_RATE_CPS,
    apply_estimates,
    budget_deviation,
    narration_chars_for_seconds,
    needs_rewrite,
    rewrite_instruction,
)
from tenmin.script.factual_evidence import build_screen_text_block
from tenmin.script.factual_models import ReviewRun
from tenmin.script.factual_review import build_character_context_block, review_and_repair
from tenmin.script.llm import LLMProvider
from tenmin.script.prompt import load_prompt, render_prompt
from tenmin.script.usage import RoundKind, UsageRecord, track_call
from tenmin.script.validate import ScriptValidationError, validate_script
from tenmin.timecode import readable_seconds

# 提示词一律住在 prompts/*.md（全项目策略），这句原来硬编码在代码里。
SYSTEM_PROMPT = load_prompt("system.md").strip()

_TEMPLATE = "single_episode.md"  # 同时当 render_prompt 的模板名（只进报错消息）

# few-shot 范例那一节的标题与引子。**整节（含标题）都是注进 {{example_block}} 的**，
# 模板里不写它 —— 返工轮要摘掉范例，原来那种 `template.split("## 参考范例")[0]` 的字符串
# 切割只在「范例恰好是模板最后一节」时才成立，而现在它后面还跟着「输出前自检」。
# 让「有没有这一节」变成一个变量的取值，就不需要任何切割。
#
# **它排在全部本集素材之后是刻意的**，别为了「静态内容前置」把它挪到前面去。
# 实测（work/saijo 10 集真实产物，每集算首轮 + 1 轮返工，返工轮驮上一版 JSON 约 11275
# 字符，一次批处理共发出约 74 万字符）：
#
#     排布                                   跨集共同前缀   首轮↔返工轮共同前缀   可缓存占比
#     范例在末尾（现行）                          2385           31661           43.0%
#     范例跟静态段一起前置                        5626            2388            9.9%
#
# 差了 4 倍，而且是反的。原因：真正被反复发送的那份前缀不是「跨集共享的静态段」，而是
# 「同一集首轮与返工轮之间共享的整份素材」——返工轮除了摘掉范例什么都没动，所以只要
# 范例排在最后，返工轮的 prompt 就是首轮的一个**严格前缀**，31.6k 字符全部可缓存；一旦
# 把范例挪到前面，两轮就在第 2388 个字符处分叉，后面 29k 素材白发一遍。何况跨集那 5.6k
# 前缀在默认模型（gemini-3.6-flash，implicit caching 门槛 4096 token）上大概率根本够不到
# 门槛，而 31.6k 稳稳超过。
#
# 结尾那两个换行是这一节**自己**的分隔符（模板里写的是 `{{example_block}}## 输出前自检`，
# 中间不留空行）：只有这样，摘掉范例之后返工轮才**逐字节**等于首轮的前缀，否则会多出
# 两个空行 —— 一个字节的差异就足以让这个位置之后的缓存前缀全部失效。
_EXAMPLE_SECTION = """## 参考范例

下面是另一部作品的单集示例，只参考结构与格式。注意它的旁白语气、节点划分粒度、\
画面描述写法、以及 ★ 标记的片段是怎么用无台词间隙的：

{example}

"""

# 首轮 prompt 里给留白预留多少秒。首轮还没有稿子，所以算不出真实留白（budget.budget_chars
# 是拿成稿的 script_hold_seconds 去扣的），只能按提示词自己要求的「3–6 处 hold、一般
# 2–4 秒」预留一个规划值：6–24 秒，取中段。实测 13 份真实 script.json 的全片留白是
# 10.5–21.0 秒（中位 17），15 落在这个区间里。
# 刻意不做成 config 旋钮：它不是「这部番想要什么」，而是「提示词自己那条 3–6 处 × 2–4 秒
# 的要求折算成秒是多少」——改了 hold 的数量要求才该动它，而那是提示词模板的事。
HOLD_RESERVE_SECONDS = 15.0

# LLMBeat 上这三个字段在内部模型里住在 Beat.audio 底下，是两个模型形状上唯一的差异。
# 从 AudioDirection 自己的字段表推导，不写死字面量：给 AudioDirection 加字段时只要
# LLMBeat 也加了同名字段，映射自动跟上；没加就自动留默认值。
_AUDIO_FIELDS = tuple(
    name for name in AudioDirection.model_fields if name in LLMBeat.model_fields
)


def build_dialogue_block(track: DialogueTrack) -> str:
    rows = []
    for line in track.lines:
        # 刻意不用 intervals.is_spoken：那个谓词还要求 duration > 0，是给区间运算用的。
        # 这里是「给 LLM 看的台词清单」，一条被坏时间码夹成零时长的行，正文照样是
        # 剧情内容，不能从上下文里抹掉。
        if line.kind not in SPEECH_KINDS or not line.text:
            continue
        mark = " ?" if line.suspect else ""
        # 合并来源必须写出来：validate.py 的 _anchor_matches **会认** merged_from 里的
        # 旧行号（anchor_lines=[8] 能匹配到 idx=7 这一行），而这个清单原来只印 idx，
        # 模型根本看不见 8 和 9 —— 双向信息不对称，模型没法主动引用那些号。
        # 格式 `7(+8,9)`。
        extra = ",".join(str(m) for m in line.merged_from if m != line.idx)
        number = f"{line.idx}(+{extra})" if extra else str(line.idx)
        rows.append(
            f"{number} | {line.start:.1f} - {line.end:.1f}"
            f" | {line.speaker or '-'} | {line.kind}{mark} | {line.text}"
        )
    return "\n".join(rows)


def build_highlight_block(report: SignalReport) -> str:
    if not report.highlights:
        return "（本集未检出高能点，无）"
    rows = []
    for highlight in report.highlights:
        triggers = "、".join(highlight.triggers) or "-"
        # anchor_lines 是 signals/gaps.py 的 _piece_anchors 已经算好的「紧邻这段间隙前后
        # 的对白行号」。原来一个字都不印，而提示词又让模型自己去几百行对白轨里找同一份
        # 东西 —— 找错的后果是 clip 被 validate 的 anchor 校正搬到别处。
        # 两头都被 OP/ED 裁掉的间隙拿不到锚点行（_piece_anchors 要求端点浮点相等），
        # 那种情况下整列省掉，别留一个空列当噪声。
        anchors = ",".join(str(idx) for idx in highlight.anchor_lines)
        anchor_col = f" | 锚点行 {anchors}" if anchors else ""
        rows.append(
            f"- {highlight.start:.1f} - {highlight.end:.1f}"
            f" | 强度 {highlight.strength} | {triggers}{anchor_col} | {highlight.summary}"
        )
    return "\n".join(rows)


def build_alias_block(aliases: Mapping[str, list[str]]) -> str:
    rows = [
        f"- {'、'.join(cleaned)} → {name}"
        for name, nicknames in aliases.items()
        if (cleaned := [n.strip() for n in nicknames if n.strip()])
    ]
    return "\n".join(rows) if rows else "（无外号）"


def build_glossary_block(glossary: dict[str, str]) -> str:
    if not glossary:
        return "（无术语表）"
    return "\n".join(f"- {key} → {value}" for key, value in glossary.items())


def build_credits_block(track: DialogueTrack) -> str:
    """片头曲/片尾曲区间，秒数，跟 clip 时间戳同一个单位。

    提示词里两处（clips 那节与输出前自检）都要求「避开片头曲/片尾曲」，而这份区间
    原来一个字都没进过 prompt —— 模型只能靠对白轨里一段没有解释的行号断层去猜。
    猜错的代价是静默的：validate 的 R7 对与 OP/ED 重叠 ≥50% 的 clip 直接丢弃，
    一个节点的 clip 全丢光就抛 ScriptValidationError、烧掉一整轮重试。

    区间缺失时刻意仍然印一行「未识别」而不是整条省掉：ingest 的三级回退里
    OP 推断与静音兜底共用 [30,300] 搜索窗，片头从 0 秒开始的番两条路都摸不到，
    这种时候得让模型知道「没有数据」而不是让它以为这一集没有片头曲。
    """
    lines = []
    for label, span in (("片头曲", track.op_range), ("片尾曲", track.ed_range)):
        if span is None:
            lines.append(f"- {label}：未识别（本集没能定出区间，按常规位置自行回避）")
        else:
            lines.append(f"- {label}：{span[0]:.1f} - {span[1]:.1f} 秒")
    if track.preview_range is not None:
        s, e = track.preview_range
        lines.append(f"- 下集预告：{s:.1f}s – {e:.1f}s（禁止选用）")
    for s, e in track.exclude_ranges:
        lines.append(f"- 剔除区间：{s:.1f}s – {e:.1f}s（禁止选用）")
    return "\n".join(lines)


def build_example_section(*, with_example: bool) -> str:
    """few-shot 范例整节（含 `## 参考范例` 标题）。返工轮传 False，拿到空串。

    为什么它必须排在全部素材之后（而不是跟其余静态段一起前置）见 _EXAMPLE_SECTION
    上面那段实测数据。
    """
    if not with_example:
        return ""
    return _EXAMPLE_SECTION.format(example=load_prompt("examples/saijo_e02.md").rstrip())


def build_user_prompt(
    cfg: ProjectConfig,
    track: DialogueTrack,
    report: SignalReport,
    *,
    with_example: bool = True,
    glossary: Mapping[str, str] | None = None,
    character_context: CharacterContext | None = None,
    event_block: str = '',
) -> str:
    """拼首轮的 user prompt。

    `with_example=False` 用于**返工轮**：把 few-shot 范例整段摘掉（连它上面那个
    `## 参考范例` 小节标题一起）。取舍依据见 _followup_prompt 的 docstring。

    `glossary` 是喂进术语表那一节的表。日语片源下它是「日语原文 → 中文译法」，由翻译
    阶段跨集攒出来、pipeline.run_script 读盘后叠上手写表传进来。不传就退回
    project.yaml 里手写的那份（中文片源那条路，同语言的用词归一）—— 这个回退让
    `build_user_prompt` 的既有调用点（含测试）零改动。
    """
    return render_prompt(
        load_prompt(_TEMPLATE),
        _TEMPLATE,
        show=cfg.show,
        episode_number=track.episode,
        target_seconds=f"{cfg.target_seconds:.0f}",
        duration_readable=readable_seconds(track.duration),
        # 纯秒数，给 clip 时间戳的合法上界用。**向下取整**：validate.py 判的是
        # `clip.end > track.duration` 就丢弃，四舍五入到 1417 会让模型以为 1416.6–1417
        # 这段合法，写出来的 clip 直接被丢。duration_readable 只用在「本期素材」那一行，
        # 给人看；原来它也被填进 clip 上界那句话里，跟同一句的「正片秒数」单位冲突。
        duration_seconds=int(track.duration),
        speech_rate=f"{SPEECH_RATE_CPS:g}",
        tolerance=f"{cfg.llm.budget_tolerance:.0%}",
        hold_reserve=f"{HOLD_RESERVE_SECONDS:.0f}",
        narration_char_budget=narration_chars_for_seconds(
            cfg.target_seconds - HOLD_RESERVE_SECONDS, rate=cfg.render.rate
        ),
        glossary_block=build_glossary_block(
            dict(cfg.glossary) if glossary is None else dict(glossary)
        ),
        alias_block=build_alias_block(cfg.aliases),
        credits_block=build_credits_block(track),
        highlight_block=build_highlight_block(report),
        dialogue_block=build_dialogue_block(track),
        screen_text_block=build_screen_text_block(track),
        character_context_block=build_character_context_block(character_context),
        gap_guidance='判断间隙是否有叙事作用' if event_block else '优先考虑有叙事作用的间隙',
        clip_guidance=(
            '选 clip 时剧情价值优先，`gap` 仅辅助定位。按对白和叙事需要选镜头。'
            if event_block else
            '有与本节点剧情相关的 `gap` 区间时，优先考虑从中选 clip；'
            '没有合适的间隙时，按对白和叙事需要选镜头，不必强凑。'
        ),
        gap_check=(
            '确认镜头服务于剧情，`gap` 仅辅助定位'
            if event_block else '优先选与剧情相关的 `gap`，没有合适的就不强凑'
        ),
        event_block=(
            '## 剧情事件候选\n\n'
            '高 hook 的事件可用于制造悬念，主线保留必要的铺垫与回收，不强制逐条入稿。'
            '事件摘要不能充当新证据，须回到对白轨核实。`clip.anchor_lines` 填对白的 idx，'
            '不要填事件编号或行位置。\n\n'
            f'{event_block}\n\n'
            if event_block else ''
        ),
        example_block=build_example_section(with_example=with_example),
    )


def to_llm_script(script: Script) -> LLMScript:
    """`to_script` 的逆映射：把内部 Script 还原成模型自己那套 schema 的形状。

    返工轮要把上一版交回模型，交的必须是**它自己会输出的形状**（不能带 est_seconds /
    is_silent_highlight 这些内部字段，那只会教它去填不该填的东西）。而且交回去的是
    **repair 之后**的版本：坏 clip 已经丢掉、偏差过大的时间戳已按字幕校准，所以模型
    不会把上一轮已经修掉的错再写回来。
    """
    beats = []
    for beat in script.beats:
        data = {
            name: getattr(beat, name)
            for name in LLMBeat.model_fields
            if name not in _AUDIO_FIELDS and name != "clips"
        }
        data.update({name: getattr(beat.audio, name) for name in _AUDIO_FIELDS})
        data["clips"] = [
            {name: getattr(clip, name) for name in LLMClip.model_fields}
            for clip in beat.clips
        ]
        beats.append(LLMBeat.model_validate(data))
    return LLMScript(beats=beats)


def _followup_prompt(base: str, previous: Script, heading: str, instruction: str) -> str:
    """返工轮的 prompt：素材 + **上一版的 JSON** + 本轮要求。

    原来两个返工轮（校验重试、预算重写）都只是在整份 prompt 后面缀一行要求，**从不把
    上一版交回模型**——于是 budget.rewrite_instruction 里那句「不要改动节点划分、clip
    时间戳、留白金句」是个模型物理上做不到的要求（它手上根本没有上一版），所以重写轮
    几乎必然打乱时间戳、再走一遍 validate。

    哪些部分重发、哪些不重发（实测 saijo E02 的一份真实 prompt 共 34628 字符）：

    - 对白轨 27077 字（78.2%）：**必须重发**。重试要修的语义错误（时间戳越界、人物
      关系写反、事件顺序与时间戳不一致）全部只能对着对白原文才判得出来；预算重写要
      改的是旁白正文，而提示词里 5 条废稿条件有 4 条是「以对白原文为准」——把源材料
      撤掉再让它改写散文，正是制造幻觉的做法。所以这里**不能**照搬 llm.py 的
      `complete_with_schema_repair` 那种「schema 修复轮完全不重发正文」的省法：
      那一层的报错是纯格式问题，不需要上下文。
    - 高能点清单 2067 字（6.0%）：必须重发。返工时补充画面仍须根据本集高能点
      与对白选择合适片段，不能凭空编造时间戳。
    - few-shot 范例 3049 字（8.8%）：**不重发**。它唯一的作用是教「格式、语气、节奏」，
      而走到返工轮时模型已经交出过一份合 schema 的稿子，格式显然学会了；范例自己还带
      着「只用来学格式，不要学它的内容，写出来的画面描述在范例里出现过就是抄错了」的
      警告，撤掉只会降低污染风险。
    - 上一版 JSON 11275 字：新增的成本。

    净效果：返工轮的 prompt 从 34628 涨到约 42854 字符（+23.8%）。这是让那条指令从
    「不可能完成」变成「可以完成」的代价，值得。
    """
    payload = to_llm_script(previous).model_dump_json(indent=2)
    return (
        f"{base}\n\n## 上一版输出\n\n"
        f"下面是你上一轮交的稿子，本轮请在它的基础上**局部修改**，不要从头重写：\n\n"
        f"```json\n{payload}\n```\n\n"
        f"## {heading}\n\n{instruction}"
    )


def to_script(llm_script: LLMScript, cfg: ProjectConfig, episode: int) -> Script:
    """把 LLM 输出转成内部 Script。episode 是**本次生成的那一集**。

    原来这里写的是 `[e.number for e in cfg.episodes]`，把 project.yaml 登记的全部集数都
    塞进单集的 Script.episodes；配上 docgen/table.py 的 `len(script.episodes) == 1` 判断，
    project 只要登记了 ≥2 集，每一集的对照表标题都会变成「整季 解说方案」。

    字段映射走 `model_dump` 而不是手工逐字段搬运：原来是后者，给 Clip / Beat 新增一个
    LLM 也该填的字段时会**静默丢失**（不报错、不传值，默认值一路漂到成片）。

    刻意**不**做「全字段对拷」：`LLM*` 镜像模型不含 est_seconds / est_total_seconds /
    is_silent_highlight（models.py 里 `--- 以下三个模型只用于喂 LLM 的 response_schema ---`
    那段注释说明这是设计意图，那三个由 budget.py 与 validate.py 计算），所以这里只搬
    LLMBeat / LLMClip **自己声明过**的字段，其余留默认值。
    """
    beats = []
    for llm_beat in llm_script.beats:
        data = llm_beat.model_dump()
        clips = [Clip.model_validate(clip) for clip in data.pop("clips")]
        audio = AudioDirection.model_validate(
            {name: data.pop(name) for name in _AUDIO_FIELDS}
        )
        beats.append(Beat(**data, clips=clips, audio=audio))
    return Script(
        show=cfg.show,
        mode="single_episode",
        episodes=[episode],
        target_seconds=cfg.target_seconds,
        beats=beats,
    )


async def generate_script(
    cfg: ProjectConfig,
    track: DialogueTrack,
    report: SignalReport,
    provider: LLMProvider,
    *,
    reporter: ProgressReporter | None = None,
    glossary: Mapping[str, str] | None = None,
    usage: list[UsageRecord] | None = None,
    review_runs: list[ReviewRun] | None = None,
    reviewer: LLMProvider | None = None,
    character_context: CharacterContext | None = None,
    event_block: str = '',
) -> tuple[Script, list[str]]:
    """生成一集的剧本：首稿、结构重试、预算返工，最后事实审稿与局部修复。

    N / M / 预算容差全部从 `cfg.llm` 取（validation_retries / budget_rewrite_rounds /
    budget_tolerance），原来是写死在函数体里的 1 / 1 / DEFAULT_TOLERANCE。

    `glossary` 原样转给 build_user_prompt（含「不传就退回 cfg.glossary」那条回退），
    首轮与返工轮共用同一份 —— 返工轮摘掉的只有 few-shot 范例，而返工改的恰好是旁白
    正文，正是最会把专有名词写飘的那一轮。

    `usage` 按实际调用记录用量；`review_runs` 收集本集唯一审稿结果，省略仍照常审稿。
    """
    reporter = reporter or NullProgressReporter()
    llm = cfg.llm
    if llm.factual_review_enabled and llm.factual_reviewer is not None and reviewer is None:
        raise ValueError("配置了独立事实审稿，必须传入 reviewer provider")
    rate = cfg.render.rate
    tracks = {track.episode: track}
    reports = {report.episode: report}
    first_prompt = build_user_prompt(
        cfg, track, report, glossary=glossary, character_context=character_context,
        event_block=event_block,
    )
    followup_base = build_user_prompt(
        cfg, track, report, with_example=False, glossary=glossary,
        character_context=character_context, event_block=event_block,
    )
    warnings: list[str] = []

    # 一轮 = 一次 LLM 调用。上界用于给进度条一个确定的 total（rich 的 substep 行有
    # TimeElapsedColumn，用户就能区分「在跑」与「卡死」——一次真实调用可达 561 秒）。
    total_rounds = 1 + llm.validation_retries + llm.budget_rewrite_rounds
    if llm.factual_review_enabled:
        total_rounds += 1 + 2 * llm.factual_repair_rounds
    round_index = 0

    def report_step(label: str) -> None:
        nonlocal round_index
        round_index += 1
        reporter.substep("script", round_index, total_rounds, label)

    def review_step(step: str) -> None:
        report_step({
            "factual_review": "事实审稿",
            "factual_repair": "事实修复",
            "factual_recheck": "事实复核",
        }[step])

    async def draft(prompt: str, label: str, kind: RoundKind) -> tuple[Script, list[str]]:
        report_step(label)
        llm_script = await track_call(
            usage, provider, llm, kind, provider.complete(SYSTEM_PROMPT, prompt, LLMScript)
        )
        result = validate_script(
            to_script(llm_script, cfg, track.episode),
            tracks,
            reports,
            cfg=cfg.validate_script,
            # validate 里两条按秒数判的检查（hold/sfx 落点上界、画面/旁白拉伸倍率）
            # 必须跟 voice 阶段同口径，见 validate.check_script 的 docstring。
            rate=rate,
        )
        return (
            apply_estimates(result.script, rate=rate),
            list(result.warnings),
        )

    # while True + break 而不是 for + assert：src/ 里不许有 assert（python -O 会把它整句
    # 剥掉，见 tests/test_source_hygiene.py），而这个循环只有 break 与 raise 两个出口。
    # 退避重试的同款写法见 render/tts.py 的 synthesize_with_retry。
    prompt, label = first_prompt, "生成初稿"
    kind: RoundKind = "draft"
    attempts = llm.validation_retries + 1
    attempt = 0
    while True:
        attempt += 1
        try:
            script, stage_warnings = await draft(prompt, label, kind)
            break
        except ScriptValidationError as error:
            if attempt >= attempts:
                raise
            warnings.append(f"第 {attempt} 轮剧本校验失败，重试：{error}")
            label = f"校验失败，第 {attempt} 次重试"
            kind = "validation_retry"
            # 校验失败的现场（哪些 clip 被丢了）已经在 error.script 里，交回去让模型
            # 只改那几处，而不是整篇重生成。
            prompt = (
                _followup_prompt(
                    followup_base,
                    error.script,
                    "上一轮的问题",
                    f"{error}\n请在上一版基础上修掉这个问题，"
                    f"确保每个节点至少有一个有效 clip，且所有时间戳都落在正片范围内。",
                )
                if error.script is not None
                else f"{followup_base}\n\n## 上一轮的问题\n\n{error}\n请重新输出。"
            )

    # `stage_warnings`（这一版的 validate warning）**刻意先不进 warnings**：返工轮可能
    # 把这一版整个换掉，提前放进去就会变成「在描述一份不存在的稿子」。统一等到下面
    # 确定了采纳哪一版再一起 extend。

    for round_number in range(1, llm.budget_rewrite_rounds + 1):
        if not needs_rewrite(script, llm.budget_tolerance, rate=rate):
            break
        instruction = rewrite_instruction(
            script, llm.budget_tolerance, rate=rate,
            retry_stretch_max=cfg.validate_script.retry_stretch_max,
        )
        warnings.append(
            f"第 {round_number} 轮时长超出容差，触发返工：{instruction.splitlines()[0]}"
        )
        try:
            candidate, candidate_warnings = await draft(
                _followup_prompt(followup_base, script, "时长返工要求", instruction),
                f"时长返工第 {round_number} 轮",
                "budget_rewrite",
            )
        except ScriptValidationError as error:
            # 返工轮把稿子写坏了：上一版是通过校验的，留着它比整次失败好。
            warnings.append(f"时长返工第 {round_number} 轮的稿子没通过校验，保留上一版：{error}")
            break
        script, stage_warnings = _pick_better(
            script, stage_warnings, candidate, candidate_warnings, llm, rate, warnings
        )

    run = await review_and_repair(
        cfg, track, report, provider, script,
        glossary=cfg.glossary if glossary is None else glossary,
        stage_warnings=stage_warnings, usage=usage, on_step=review_step,
        reviewer=reviewer,
        character_context=character_context,
    )
    script, stage_warnings = run.final, run.warnings
    if review_runs is not None:
        review_runs.append(run)

    # warnings 必须跟着**被采纳的那一版**：原来首版的 validate warning（比如
    # 「clip 落在片头曲内，丢弃」）在触发返工时就已经进了列表，而那份稿子随后被丢弃，
    # 用户看到的是在描述一份**不存在的稿子**。
    warnings.extend(stage_warnings)
    if needs_rewrite(script, llm.budget_tolerance, rate=rate):
        warnings.append(
            f"估算时长 {script.est_total_seconds:.1f} 秒仍超出容差 "
            f"±{llm.budget_tolerance:.0%}，已接受该版本，请人工调整 script.json"
        )
    return script, warnings


def _pick_better(
    current: Script,
    current_warnings: list[str],
    candidate: Script,
    candidate_warnings: list[str],
    llm: LLMConfig,
    rate: str,
    warnings: list[str],
) -> tuple[Script, list[str]]:
    """两版取偏差绝对值小的那个。

    原来是**无条件**用新稿替换旧稿，即使新稿偏差更大；第二轮 needs_rewrite 仍为真时也
    只加一条 warning 就接受了可能更差的版本。
    """
    current_deviation = abs(budget_deviation(current, rate=rate))
    candidate_deviation = abs(budget_deviation(candidate, rate=rate))
    if candidate_deviation < current_deviation:
        warnings.append(
            f"采纳重写版（偏差 {candidate_deviation:+.1%}），"
            f"首版偏差 {current_deviation:+.1%}"
        )
        return candidate, candidate_warnings
    warnings.append(
        f"重写版偏差 {candidate_deviation:+.1%} 不优于首版 {current_deviation:+.1%}，"
        f"采纳首版"
    )
    return current, current_warnings
