"""全部数据模型。阶段之间只通过这些模型的 JSON 序列化通信。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictInt, model_validator

LineKind = Literal["dialogue", "monologue", "screen_text", "credits", "noise"]

# 「这一行算有人在说话」的唯一 kind 白名单。screen_text / credits / noise 都不算，
# 所以它们不会打断静默间隙、也不进字密度统计。曾经在 signals 与 ingest 里各有一份
# 平行定义，导致过滤规则悄悄分叉；判定逻辑本身见 tenmin.intervals.is_spoken。
SPEECH_KINDS: frozenset[LineKind] = frozenset({"dialogue", "monologue"})

# 信号/高光强度的取值范围。signals/aggregate.py 的强度上限与 config.SignalsConfig
# 的强度字段约束都从这里取，三处不会再各写一份字面量（曾经 aggregate.MAX_STRENGTH=5
# 与下面两个 Field(le=...) 是隐式耦合，改一处不改另一处就直接 ValidationError）。
STRENGTH_MIN = 1
STRENGTH_MAX = 5

# Hold.duration 的硬上界（秒）。这是「物理合法性」边界，不是「写得好不好」的判断：
# 实测 work/ 下 11 份 + tests/ 下 1 份真实 script.json 共 69 个 hold，duration 全部落在
# 2.0–4.0 秒（直方图 2.0×7 / 2.5×19 / 3.0×34 / 3.5×4 / 4.0×5），prompt
# （script/prompts/single_episode.md 的「留白（holds）」一节）要求的也是「一般 2–4 秒」。
# 这里取 15 秒 ≈ 实测
# 上界的 3.75 倍，只拦「模型把 3 写成 30」这类既往成片里插一整段死寂（render/chunks.py
# 把它变成真静音）、又让时长预算彻底失真（script/budget.py 直接把它计入总时长）的离谱值，
# 正常创作空间一律放过。
# 「超过 N 秒就该给个 warning」是业务合理性判断，属于 script/validate.py 的职责，不在这里管。
HOLD_MAX_SECONDS = 15.0


def _reject_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("不能是纯空白字符串")
    return value


def _reject_non_positive(value: float) -> float:
    if value <= 0:
        raise ValueError("必须大于 0")
    return value


# 非空、且不能只有空白的字符串。
# JSON schema 里只体现为 minLength: 1，纯空白的那一半由 AfterValidator 兜住 —— 后者不进
# schema，所以不会给 Gemini 的 response_schema 引入它不认识的关键字（见下面 _StageModel
# 的注释）。
NonBlankStr = Annotated[str, Field(min_length=1), AfterValidator(_reject_blank)]

# 「大于 0 的秒数」。刻意用 ge=0 + AfterValidator 而不是 pydantic 的 gt=0：
# gt 会在 JSON schema 里生成 exclusiveMinimum，而 google.genai 的 types.Schema 没有这个
# 字段（只有 minimum/maximum/min_length/additional_properties），于是 GeminiProvider 在
# 发请求时 t_schema(LLMScript) 会直接 ValidationError。Hold 是 LLM schema 的一部分，
# 所以这条约束必须用 Gemini 认识的关键字来表达。
PositiveSeconds = Annotated[float, Field(ge=0), AfterValidator(_reject_non_positive)]


def _reject_duplicate_beat_ids(beats: Sequence[Beat] | Sequence[LLMBeat]) -> None:
    """beat.id 是渲染阶段的连接键，重复了会静默串台，必须直接判错。

    render/timeline.py 的 chunks_by_beat 把配音 chunk 按 chunk.beat_id 收进一个 dict，
    build_timeline 再 grouped.get(beat.id) 取回 —— 两个同 id 的 beat 会各自拿到两段的
    **全部** chunk，
    第二段静默复读第一段的音频。下游没有任何办法察觉或恢复，而重复 id 也不可能是有意的
    人工编辑，所以这里不做降级。
    """
    seen: set[str] = set()
    duplicates: list[str] = []
    for beat in beats:
        if beat.id in seen and beat.id not in duplicates:
            duplicates.append(beat.id)
        seen.add(beat.id)
    if duplicates:
        raise ValueError(f"beat id 重复：{'、'.join(duplicates)}")


class _StageModel(BaseModel):
    """所有阶段间模型的公共基类，只做一件事：extra="forbid"。

    阶段产物 JSON 一半是 LLM 写的、一半是允许人手改的（script.json 与 timeline.json 都是
    文档里写明的人工编辑面）。pydantic 默认的 extra="ignore" 会把 `dur` / `duraton` 这类
    拼错的键静默丢掉，字段悄悄退回默认值，错误一路漂到成片里才以「人眼才能发现」的形式爆
    出来。forbid 让拼错的键在读入那一刻就报错；对 LLM 输出来说，这个 ValidationError 正好
    会触发已有的 schema 修复重试（script/llm.py 的 complete_with_schema_repair）。

    实测 work/ 下 42 份真实产物（script/voice/timeline/dialogue/signals）与
    tests/fixtures、tests/snapshots 里的样本，键集与模型字段完全一致，不会误伤旧产物。

    刻意**不**设 frozen=True。这条在 script/validate.py 与 script/budget.py 都改成
    「深拷贝后再改、返回新对象」之后重新评估过一次，结论仍然是不设，三条理由：

    1. **它拦不住真正要防的东西。** pydantic 的 frozen 只挡 `__setattr__`，
       `beat.clips.append(...)` / `beat.audio.holds.clear()` 这类就地改列表照样通过
       （实测确认）。而「返回新对象」这个契约本身已经把数据流写明白了，frozen 只会额外
       给一层「看着安全其实不安全」的错觉。
    2. **代价落在测试面上，而且很宽。** 全仓 13 处测试是「先构造再改字段」的写法
       （test_single 的 `llm.beats[0].original_audio = "mute"`、test_validate 的
       `script.beats[i].audio.holds = [...]`、test_budget 的 `s.est_total_seconds = 999`、
       test_e2e / test_pipeline / test_render_tts 的「模拟人工改 script.json」等）。
       它们要的是「随手捏一个变体」，改成 model_copy(update=...) 只会让测试更难读。
    3. **人工编辑面本来就要求可变。** script.json 与 timeline.json 是文档写明的人工编辑
       面，读进来之后被脚本改一改再写回去是预期用法。

    「不要就地改上游传进来的对象」这条纪律现在由两个具体函数的契约来保证：
    validate.repair_script 与 budget.apply_estimates 都先 model_copy(deep=True)，
    并各有一条「入参一字未改」的测试锁着。
    """

    model_config = ConfigDict(extra="forbid")


SignalSource = Literal["gap", "low_density", "density_shift"]
SfxKind = Literal["impact", "whoosh", "comedy", "suspense", "uplift"]
BeatRole = Literal["hook", "act", "climax", "outro"]
OriginalAudio = Literal["duck", "mute", "full"]


class RawCue(_StageModel):
    """SRT 解析器的直接产物，未经任何清洗。text 保留内部换行。

    纯内部模型，不进任何阶段产物 JSON。
    """

    # 「第几个成功解析的 cue」，从 1 开始单调递增，因此天然唯一。
    idx: int
    # 文件里那一行序号原样保留。坏字幕里它可能重复、乱序、或干脆不存在（None），
    # 所以它只用来跟原始 SRT 人工对照，不参与任何定位。
    src_idx: int | None = None
    start: float
    end: float
    text: str
    # `end < start` 的坏 cue 被夹成零时长（end = start）。normalize 会把它翻译成
    # DialogueLine.suspect，parse_srt_detailed 会把它计入 clamped_cues。
    clamped: bool = False


class DialogueLine(_StageModel):
    """标准化后的一行对白。不删任何行，只打标，由下游按 kind 过滤。

    定位键的分工（这里曾经只有 idx 一个字段，而它并不唯一）：

    - `idx` 是 **cue 级** 的键，等于「第几个 cue」。它是喂给 LLM 的对白清单里那一列
      （script/single.py 的 build_dialogue_block），LLM 回填的 `anchor_lines` 就是这些
      数字，所以它的取值是对外契约的一部分，不能随便改。
    - 一条 cue 被 `split_dual_track` 拆成多段时，各段沿用同一个 idx，靠 `segment_index`
      区分；`(idx, segment_index)` 才是行级唯一键。刻意**不**给拆出来的段重新编号：
      同 cue 各段的时间码完全相同，而 idx 的每一个下游消费者（validate 的 _anchor_time
      / _anchor_matches、aggregate 的 summary 选行）要的都是「这个锚点对应哪段时间」，
      重复段给出的答案一致。重新编号既会让存量 script.json 的 anchor_lines 全部错位，
      又会静默破坏 normalize._can_merge 里靠 `prev.idx == nxt.idx` 拦住的
      「同一 cue 的两段不能合并」守卫。
    - `src_idx` 是文件里写的那个序号，只用于跟原始 SRT 人工对照。
    """

    idx: int
    src_idx: int | None = None
    segment_index: int = Field(
        default=0, ge=0, description="本行是所属 cue 拆出的第几段，未拆则为 0"
    )
    start: float
    end: float
    text: str
    raw: str
    speaker: str | None = None
    kind: LineKind = "dialogue"
    suspect: bool = False
    merged_from: list[int] = Field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.end - self.start


class DialogueTrack(_StageModel):
    episode: int
    source: Literal["srt", "asr", "ocr"] = "srt"
    duration: float
    op_range: tuple[float, float] | None = None
    ed_range: tuple[float, float] | None = None
    lines: list[DialogueLine] = Field(default_factory=list)
    # 解析期丢掉/修补过的数据量。默认 0，所以缺这两个键的旧 dialogue.json 照样读得进来
    # （_StageModel 是 extra="forbid"，但缺字段走默认值不受影响）。
    # 暴露渠道：dialogue.json -> `tenmin inspect` 的第一行 + run_pipeline 的 warnings。
    skipped_blocks: int = Field(default=0, ge=0, description="没有时间戳行、被整块跳过的块数")
    clamped_cues: int = Field(default=0, ge=0, description="end < start 被夹成零时长的 cue 数")


class TranslatedLine(_StageModel):
    """一条对白的中文译文。

    id 是这条对白在 DialogueTrack.lines 里的位置（从 1 起），刻意**不是**
    DialogueLine.idx —— 后者是 cue 级的键，一条 cue 被 split_dual_track 拆成多段时各段
    沿用同一个 idx（见 DialogueLine 的 docstring），拿它当翻译对齐的键会让两段互相覆盖。
    位置下标天然唯一，而且让「进去多少条就该出来多少条」这条校验变成一次集合相等判断。
    """

    id: int
    zh: str


class TranslatedTrack(_StageModel):
    """一集的中文译文轨，加这一集认出来的专有名词译法。

    glossary 跟译文放在同一个模型里、由同一次模型调用产出，是刻意的：分成两次调用就
    没法保证译文里用的就是它报上来的那个译名。
    """

    episode: int
    lines: list[TranslatedLine] = Field(default_factory=list)
    glossary: dict[str, str] = Field(default_factory=dict)


class Signal(_StageModel):
    """单条检测规则的原始输出，聚类前的中间产物。"""

    start: float
    end: float
    source: SignalSource
    strength: int = Field(ge=STRENGTH_MIN, le=STRENGTH_MAX)
    detail: str
    anchor_lines: list[int] = Field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.end - self.start


class Highlight(_StageModel):
    """多路信号聚类后的高能点。"""

    start: float
    end: float
    strength: int = Field(ge=STRENGTH_MIN, le=STRENGTH_MAX)
    triggers: list[str] = Field(default_factory=list)
    summary: str = ""
    anchor_lines: list[int] = Field(default_factory=list)


class SignalReport(_StageModel):
    episode: int
    silent_gaps: list[Signal] = Field(default_factory=list)
    median_char_rate: float = 0.0
    highlights: list[Highlight] = Field(default_factory=list)


class Clip(_StageModel):
    """一段要截取的原片。visual 是「建议画面特征」列，v5 会当视觉检索 query。

    刻意**不**给 start/end 加 ge=0 或 end > start 的硬约束：坏 clip 的拦网在
    script/validate.py 的 _reject_reason，那里是「丢弃这一条、保留其余、附一条 warning」
    的优雅降级。而 script/single.py 的 to_script() 是直接拿 LLM 的原始数字构造本模型的，
    跑在 validate_script() 之前；一旦这里抛 ValidationError，single.generate_script 的
    重试循环只 catch ScriptValidationError，异常会直接逃出去把整次运行打死 ——
    18 个 clip 里坏 1 个就全盘报废。
    """

    episode: int
    start: float
    end: float
    visual: str = ""
    anchor_lines: list[int] = Field(default_factory=list)
    is_silent_highlight: bool = False

    @property
    def duration(self) -> float:
        return self.end - self.start


class Hold(_StageModel):
    """旁白让位、原声顶上的留白。at 相对本 beat 旁白起点。必须计入时长预算。"""

    at: float = Field(ge=0, description="相对本节点旁白起点的秒数，不能为负")
    duration: PositiveSeconds = Field(
        ge=0,
        le=HOLD_MAX_SECONDS,
        description=f"留白时长（秒），必须大于 0 且不超过 {HOLD_MAX_SECONDS:.0f}，一般 2–4 秒",
    )
    quote: str
    note: str = ""


class SfxCue(_StageModel):
    at: float = Field(ge=0, description="相对本节点旁白起点的秒数，不能为负")
    cue: SfxKind
    note: str = ""


class AudioDirection(_StageModel):
    original_audio: OriginalAudio = "duck"
    sfx: list[SfxCue] = Field(default_factory=list)
    holds: list[Hold] = Field(default_factory=list)


class Beat(_StageModel):
    """对照表的一行。clips 是列表，支持跨时间点拼接（对照表里用「接」连起来）。

    narration 刻意**不**加非空约束（与 LLMBeat 相反）：人手改 script.json 时清空某段旁白
    是合法编辑（只要画面不要解说），render/tts.py 的 _plan_pronounceable 会给出 warning
    并跳过配音。
    """

    id: NonBlankStr
    label: str
    role: BeatRole
    narration: str
    clips: list[Clip] = Field(default_factory=list)
    audio: AudioDirection = Field(default_factory=AudioDirection)
    est_seconds: float = 0.0


class ScriptEvent(_StageModel):
    """同稿的事件选择依据；有限区间及引用的语义问题留给事件诊断。"""

    id: NonBlankStr
    episode: StrictInt
    summary: NonBlankStr
    reasons: list[Literal["plot", "reveal", "relationship", "emotion", "comedy"]] = Field(
        min_length=1
    )
    priority: Literal["must", "optional", "omit"]
    priority_reason: NonBlankStr
    understanding_start: float = Field(allow_inf_nan=False)
    understanding_end: float = Field(allow_inf_nan=False)
    evidence_lines: list[StrictInt]
    context_note: str
    visual_pending: list[str]
    beat_ids: list[NonBlankStr]
    omission_reason: str


def _reject_duplicate_event_ids(events: Sequence[ScriptEvent]) -> None:
    seen: set[str] = set()
    duplicates: list[str] = []
    for event in events:
        if event.id in seen and event.id not in duplicates:
            duplicates.append(event.id)
        seen.add(event.id)
    if duplicates:
        raise ValueError(f"event id 重复：{'、'.join(duplicates)}")


class Script(_StageModel):
    show: str
    mode: Literal["single_episode", "season"] = "single_episode"
    episodes: list[int] = Field(default_factory=list)
    # gt=0：预算这一整套机制全靠它做分母。原来无约束，而 budget.budget_deviation 对
    # `<= 0` 返回 0.0（也就是「达标」），于是一个配错的目标时长被静默当成完美达标。
    # 用 gt 而不是全项目那套 ge + AfterValidator：Script 不进 LLM 的 response_schema，
    # 不受 google.genai types.Schema 不认 exclusiveMinimum 的限制（ProjectConfig
    # .target_seconds 也是直接用 gt=0）。实测 work/ 下 11 份真实 script.json 与
    # tests/ 下 2 份样本的 target_seconds 全是 240.0，不会误伤存量。
    target_seconds: float = Field(default=240.0, gt=0)
    est_total_seconds: float = 0.0
    beats: list[Beat] = Field(default_factory=list)
    events: list[ScriptEvent] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_unique_beat_ids(self) -> Script:
        _reject_duplicate_beat_ids(self.beats)
        _reject_duplicate_event_ids(self.events)
        return self


# --- 以下三个模型只用于喂 LLM 的 response_schema ---
# 刻意不含 est_seconds / est_total_seconds / is_silent_highlight：
# 这三个字段由 budget.py 与 validate.py 计算，让 LLM 填只会引入噪声。
#
# 严格度分工：能被「丢弃单条、保留其余」优雅降级的错误（clip 时间窗越界／倒挂）留给
# validate.py，这里保持宽松；无法降级、只能重来的错误（空 id、空 narration、重复 id、
# 拼错的键）在这里就判死 —— OpenAICompatibleProvider 会 catch 这个 ValidationError 并把
# 报错文本回灌给模型重试（script/llm.py 的 complete_with_schema_repair），
# 比放过去更省一轮返工。


class LLMClip(_StageModel):
    episode: int
    start: float
    end: float
    visual: str
    anchor_lines: list[int] = Field(default_factory=list)


class LLMBeat(_StageModel):
    id: NonBlankStr
    label: str
    role: BeatRole
    narration: NonBlankStr
    clips: list[LLMClip] = Field(default_factory=list)
    original_audio: OriginalAudio = "duck"
    holds: list[Hold] = Field(default_factory=list)
    sfx: list[SfxCue] = Field(default_factory=list)


class LLMScript(_StageModel):
    beats: list[LLMBeat] = Field(default_factory=list)
    events: list[ScriptEvent]

    @model_validator(mode="after")
    def _check_unique_beat_ids(self) -> LLMScript:
        _reject_duplicate_beat_ids(self.beats)
        _reject_duplicate_event_ids(self.events)
        return self


# --- v2 渲染阶段的模型 ---


class VoiceChunk(_StageModel):
    """一段独立合成的旁白。duration 是 TTS 出来后实测的，不是估算。"""

    beat_id: str
    index: int
    text: str
    path: str
    duration: float
    hold_after: float = 0.0


class VoiceTrack(_StageModel):
    """一集的全部旁白 chunk。total_seconds 含 hold 静音。"""

    episode: int
    chunks: list[VoiceChunk] = Field(default_factory=list)
    total_seconds: float = 0.0


class TimelineSegment(_StageModel):
    """一段画面。source_* 是原片坐标，timeline_* 是成片坐标。"""

    beat_id: str
    source_start: float
    source_end: float
    timeline_start: float
    timeline_end: float

    @property
    def duration(self) -> float:
        return self.source_end - self.source_start


class SubtitleCue(_StageModel):
    """一条烧进画面的旁白字幕。坐标是成片坐标。"""

    start: float
    end: float
    text: str


class HoldWindow(_StageModel):
    beat_id: str
    hold_index: int = Field(ge=0)
    quote: str
    episode: int
    source_start: float
    source_end: float
    start: float
    end: float


class Timeline(_StageModel):
    """v2 的人工编辑面。改完它跑 --from audio 就能重出片。"""

    episode: int
    segments: list[TimelineSegment] = Field(default_factory=list)
    subtitles: list[SubtitleCue] = Field(default_factory=list)
    narration_offsets: list[float] = Field(default_factory=list)
    hold_windows: list[HoldWindow] = Field(default_factory=list)
    total_seconds: float = 0.0
    # 源片帧率（fps）。**None = 上游没探到**（只有 SRT 没有视频的降级路径，或者调用方
    # 自己注入了 source_duration 却没给帧率），不是「帧率是 0」。
    #
    # 为什么记在产物里而不是让 render 阶段自己再探一次：segments 的 source_start/
    # source_end 就是**按这个帧率**对齐到帧边界的（见 render/timeline.py），而
    # render/video.py 的片尾黑卡要跟正片同帧率。两处用同一个数字才谈得上「对齐」；
    # 各自探一次的话，中途换了源片就会静默错位，而这个字段让 timeline.json 自证
    # 它是按哪个帧率算的。存量 timeline.json 没有这个键 → None → 退回老行为。
    frame_rate: float | None = None

    def output_seconds(self, outro_seconds: float) -> float:
        """成片总长：正片（total_seconds）+ 片尾卡片。**全项目唯一定义。**

        原来 render/video.py 与 render/audio.py 各写一份 `total_seconds + outro`
        （前者还漏了对负数的钳制），而这个数字同时是：混音产物被 apad+atrim 钉死的
        长度、两边淡出起点的参照、两个进度条的分母。三处一致才谈得上「进度到 100%
        时文件正好写完」，所以它只能有一处定义。

        为什么正片长度的真相是 total_seconds（= 音频游标）而不是画面总长：
        见 render/audio.py 里 apad+atrim 那段注释。
        """
        return self.total_seconds + max(outro_seconds, 0.0)
