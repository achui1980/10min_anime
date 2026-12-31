"""project.yaml 的模型与加载，以及环境变量读取。

这里是全项目所有"经验阈值"的唯一权威来源。各阶段模块只保留从这里派生的
模块级别名（给老调用点与文档用），不再自己写第二份字面量——历史上 ingest 的
片头窗、subtitles 的 PlayRes 与 video 的 scale 都各有一份拷贝，改一处另一处
静默失配。新增旋钮请一律加到本文件的对应子模型上。
"""

from __future__ import annotations

import difflib
import math
from pathlib import Path
from typing import Any, Literal, get_args

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from tenmin.models import STRENGTH_MAX, STRENGTH_MIN


def _reject_bool_in_range(value: Any) -> Any:
    if isinstance(value, (list, tuple)) and any(isinstance(item, bool) for item in value):
        raise ValueError(f"区间 {value} 的端点不能是布尔值")
    return value


def _validate_credit_range(value: tuple[float, float] | None) -> tuple[float, float] | None:
    """OP/ED 区间必须是 [start, end) 且 start < end、都不为负。

    写反的区间（end < start）在下游一路不报错：intervals.subtract 会把它当空集
    静默忽略，于是"我明明标了 OP"却完全不生效，只能靠肉眼看成片才发现。
    """
    if value is None:
        return None
    start, end = value
    if not (math.isfinite(start) and math.isfinite(end)):
        raise ValueError(f"区间 {value} 必须是有限数值")
    if start < 0 or end < 0:
        raise ValueError(f"区间 {value} 不能含负数，时间轴从 0 秒开始")
    if start >= end:
        raise ValueError(f"区间 {value} 的起点必须小于终点")
    return value


def _validate_open_credit_range(
    value: tuple[float, float | None] | None,
) -> tuple[float, float | None] | None:
    """终点允许 None（= 到片尾）的区间校验。

    给片尾区间（项目级的 ED 默认值、逐集或项目级的下集预告区间）用：片长逐集不同
    （实测 1315.94-1510.0 秒），而片尾起点是稳定结构，所以允许只钉起点。OP 刻意
    **不**享受这条 —— OP 的终点不是片尾，写成 None 会让 OP 区间吞掉整集（signals 把
    全片当 credits 扣掉、in_credit_window 对全片放开激进规则），那个脚枪要在加载期就挡住。
    """
    if value is None:
        return None
    start, end = value
    if not math.isfinite(start):
        raise ValueError(f"区间 {value} 必须是有限数值")
    if start < 0:
        raise ValueError(f"区间 {value} 不能含负数，时间轴从 0 秒开始")
    if end is None:
        return value
    return _validate_credit_range((start, end))


def _reject_bool_in_range_list(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        for item in value:
            _reject_bool_in_range(item)
    return value


def _validate_open_credit_ranges(
    value: list[tuple[float, float | None]] | None,
) -> list[tuple[float, float | None]] | None:
    if value is None:
        return None
    checked: list[tuple[float, float | None]] = []
    for item in value:
        validated = _validate_open_credit_range(item)
        if validated is not None:
            checked.append(validated)
    return checked


class StrictModel(BaseModel):
    """project.yaml 里的配置模型拒绝未知字段；Settings 独立保持 extra="ignore"。"""

    model_config = ConfigDict(extra="forbid")


class EpisodeConfig(StrictModel):
    number: int
    # 两个来源都可空，而且可以**同时**为空：那是「预填」条目 —— 用户先把这一集的
    # op_range/ed_range 写进 yaml，之后再用 `--episode N --video …` 登记源片（登记会并进
    # 这一条、保留 op/ed）。「至少有一个来源」是运行时判据（has_source），由 pipeline 的
    # 批处理跳过、单集模式报错，不在加载期拦 —— 拦在加载期的话整个项目都读不进来。
    # srt 可空是为了「只有生肉视频」那条路（对白轨靠软字幕轨抽取或语音转写拿到）；
    # video 可空是历史约定（v1 只吃字幕、压根不碰视频文件，`--only ingest` 至今还这么用）。
    srt: Path | None = None
    video: Path | None = None
    op_range: tuple[float, float] | None = None
    ed_range: tuple[float, float] | None = None
    # 片尾下集预告区间，支持 [start, end] 或 [start, null]（null = 直达片尾）。
    preview_range: tuple[float, float | None] | None = None
    # 手工强制剔除区间列表（如片头 0-5 秒运营商/电视台信息），None 表示沿用项目级 credits.exclude_ranges，写 [] 表示本集清空。
    exclude_ranges: list[tuple[float, float | None]] | None = None
    # 这一集的画面上有没有烧进去的字幕。None = 跟随项目级的 ocr.enabled；写 true/false
    # 就只管这一集（同一部番里混着别的字幕组片源时用）。判定只有一个入口：
    # ProjectConfig.hardsub_enabled。
    hardsub: bool | None = None

    @field_validator("op_range", "ed_range")
    @classmethod
    def _check_ranges(
        cls, value: tuple[float, float] | None
    ) -> tuple[float, float] | None:
        return _validate_credit_range(value)

    @field_validator("preview_range", mode="before")
    @classmethod
    def _reject_preview_bool(cls, value: Any) -> Any:
        return _reject_bool_in_range(value)

    @field_validator("preview_range")
    @classmethod
    def _check_preview_range(
        cls, value: tuple[float, float | None] | None
    ) -> tuple[float, float | None] | None:
        return _validate_open_credit_range(value)

    @field_validator("exclude_ranges", mode="before")
    @classmethod
    def _reject_exclude_ranges_bool(cls, value: Any) -> Any:
        return _reject_bool_in_range_list(value)

    @field_validator("exclude_ranges")
    @classmethod
    def _check_exclude_ranges(
        cls, value: list[tuple[float, float | None]] | None
    ) -> list[tuple[float, float | None]] | None:
        return _validate_open_credit_ranges(value)

    @property
    def has_source(self) -> bool:
        """srt 与 video 至少有一个。两个都没有 = 预填条目，不参与任何阶段。"""
        return self.srt is not None or self.video is not None


class LocaleConfig(StrictModel):
    convert_traditional: bool = True


class ProviderConfig(StrictModel):
    """Shared provider settings, without generation or recursive review policy."""

    provider: Literal["gemini", "minimax", "openai_compatible"] = "minimax"
    model: str = "MiniMax-M3"
    base_url: str | None = None
    # MiniMax-M3 默认打开"深度思考"，会先吐一大段 <think>…</think> 推理块再出正文，
    # 而这段推理内容目前直接被丢弃（见 script/llm.py 的 _strip_reasoning），纯粹是
    # 浪费掉的耗时（实测 ~35k 字符的 prompt 光推理阶段就能占大头）。默认关掉它。
    thinking: Literal["adaptive", "disabled"] = "disabled"

    # None = 不往请求里塞这个字段，用服务端自己的默认值。
    temperature: float | None = Field(default=None, ge=0)
    max_output_tokens: int | None = Field(default=None, gt=0)

    # --- 超时。三个字段各管一格，别把它们混成「一个整体超时」 ---
    # httpx.Timeout 的 write：把请求体（~35k 字符 prompt）推上去的上限。
    # 这个默认值就是它历史上的出处（script/llm.py 那个四元组里的 write=120.0）。
    timeout_seconds: float = Field(default=120.0, gt=0)
    # httpx.Timeout 的 read：**相邻两个 SSE chunk 之间**最多等多久，不是整段生成时长。
    # 流式下每个 chunk 都刷新读活性，所以 120 秒不会误杀「思考了 9 分钟才吐完」的长
    # 请求，只会杀掉「吐了首字节之后 stall」的死流。原来这里是 read=None，等于把
    # chunk 间隔的活性检测整个关掉，一旦 stall 就永久挂着、且没有任何整体截止。
    read_timeout_seconds: float = Field(default=120.0, gt=0)
    # 一次 HTTP 请求的总截止（asyncio.timeout）。实测 MiniMax-M3 处理 ~35k 字符
    # prompt 需要 561 秒，1200 秒留了两倍余量；再久基本可以断定是流卡死了。
    total_timeout_seconds: float = Field(default=1200.0, gt=0)

    # --- 重试。两类失败**分开计数** ---
    # schema 校验失败时「发出去几次」的**总**次数，**含首发**（口径与下面的
    # transport_max_attempts 一致；validation_retries 那个才是不含首发的「重试次数」）。
    # 实现是 `for _ in range(max_attempts)`，所以默认 3 = 首发 + 2 次自修复轮
    # （把 schema、报错与截断后的坏输出回灌给模型），报错文本也是「连续 3 次输出不符合」。
    # 设成 1 等于关掉自修复。
    max_attempts: int = Field(default=3, ge=1)
    # 传输层（429 / 5xx / 连接失败 / chunk 间隔超时 / 提前断流）的尝试次数，
    # 含首发。4 = 首发 + 3 次重试，配上 1 秒基数的指数退避总共只多等 ~7 秒，
    # 却能兜住绝大多数秒级的限流窗与网关抖动。设成 1 等于关掉传输层重试。
    transport_max_attempts: int = Field(default=4, ge=1)


class ReviewerConfig(ProviderConfig):
    provider: Literal["gemini", "minimax", "openai_compatible"] = "gemini"
    model: str = "gemini-flash-latest"
    api_type: Literal["chat_completions", "responses"] = "chat_completions"

    @model_validator(mode="after")
    def _responses_requires_openai_compatible(self) -> ReviewerConfig:
        if self.api_type == "responses" and self.provider != "openai_compatible":
            raise ValueError("Responses API 仅支持 openai_compatible 独立审稿器")
        return self


class LLMConfig(ProviderConfig):
    # 抄 script/budget.py 的 DEFAULT_TOLERANCE（那边现在反过来引用这里）。
    budget_tolerance: float = Field(default=0.12, ge=0)
    # 语义校验（script/validate.py）失败后的重试次数，**不含**首发。原来写死在
    # script/single.py 的函数体里，既不可配也不可在测试里调。0 = 首轮失败就直接抛。
    # 默认 2 而不是 1：ValidateConfig.max_holds 让「留白数量超标」也成了判错条件，
    # 而判错一次只剩一次机会就等于把剧本质量押在模型的单次运气上。耗尽后会写
    # 03_script/E{NN}.rejected.json；批处理跳过该集后续阶段并继续后面的集，单集运行则报错。
    # 一轮实测 29 秒（最坏 561 秒），多留一次仍比直接放弃该集划算。
    validation_retries: int = Field(default=2, ge=0)
    # 时长预算返工的轮数。0 = 只报 warning 不返工。每一轮都是一次完整的 LLM 调用
    # （实测 ~561 秒），所以默认只给 1 轮。
    budget_rewrite_rounds: int = Field(default=1, ge=0)

    # 事实审稿开关与有界修复预算；0 = 只审稿，默认 1，最多 3 轮修复和复核。
    factual_review_enabled: bool = True
    factual_repair_rounds: int = Field(default=1, ge=0, le=3)
    # None preserves the historical single-provider review path and slice bytes.
    factual_reviewer: ReviewerConfig | None = None

    # 批量模式下同时在跑的 script 阶段数（每集一个 LLM 会话）。1 = 完全不预取，
    # 跟改动前逐点等价。接线方式见 pipeline.run_pipeline 的「有界预取」那一段。
    #
    # **默认 1 是刻意的**，三条依据，一条比一条硬：
    # 1. **并发最容易撞 429**。三条 provider 路径现在都有我们自己的传输层退避
    #    （GeminiProvider 覆盖 429/全部 5xx/连接类异常；OpenAICompatibleProvider
    #    保持 429/选定的 5xx/连接类异常；两者都有 transport_max_attempts=4、抖动和
    #    Retry-After），但退避只兜得住秒级的限流窗，把 RPM 配额打满照样是整批失败。
    # 2. **并发会花掉可能白花的钱**。预取窗口里在飞的那几集，一旦前面某集的任何阶段
    #    失败就会被取消，那几次调用的 token 已经花了。串行下它们压根不会发出去。
    # 3. **run_audio / run_render 是同步的 ffmpeg 调用，会把事件循环整个堵住**，在飞的
    #    LLM 流式响应在那期间收不到任何 chunk。实测单集 audio+render 约 35 秒，而
    #    `read_timeout_seconds` 是 120 秒，所以现在还够；但这是个只在并发 >1 时才存在
    #    的隐患（源片更长/机器更慢就会踩到），修法是把那两个阶段挪进 to_thread，
    #    属于另一个任务。
    # 4. `provider.last_usage` 在并发下只是「最后一个完成的那次」。这条不是「不该调高」的
    #    理由：落盘的 03_script/E{NN}.usage.json 不受影响（script/usage.py 的 track_call 在
    #    每次调用返回后立刻读，中间没有 await），只是别在别处拿 last_usage 当总量。
    script_concurrency: int = Field(default=1, ge=1)


class IngestConfig(StrictModel):
    """ingest 阶段的续行合并阈值（原 ingest/normalize.py 的模块常量）。

    只收数值旋钮。TERMINAL_PUNCT 那类字符集合留在 normalize.py：它是"这门语言
    怎么断句"的语言学事实，不是调参旋钮，放进 yaml 只会被误改。
    """

    merge_max_gap: float = Field(default=0.3, ge=0)
    merge_max_chars: int = Field(default=40, gt=0)
    # 被硬折断的续行都很短；单行 >=4s 说明它本身就是完整的一句（往往是拖长音）。
    merge_max_line_seconds: float = Field(default=4.0, gt=0)


class CreditsConfig(StrictModel):
    """OP/ED 与 staff 行识别的阈值（原 ingest/credits.py 的模块常量）。"""

    # 仅 tenmin import 使用；相对路径由 importer 按项目根目录解析。
    op_reference: Path | None = None
    ed_reference: Path | None = None
    # 截图匹配时 OP 测不出长度（单集或跨集音频无证据）就按这个秒数估计。
    op_length: float = Field(default=90.0, gt=0)
    # 免参考图智能 OP/ED 检测开关（容器章节直读 + 跨集音频自相似对齐）。
    # 优先级低于逐集手填、default_*_range 与手工参考截图，高于纯字幕推断。
    auto_detect: bool = True

    # 聚簇法找 OP 时，簇起点必须落在 [op_search_start, op_search_end] 内。
    # 下界 30 秒：实测最早的 OP 起点是《恶女》第 2 集的 53.554 秒，取 30 留足余量。
    # 原来的 60 秒会把它挡在窗外，OP 就退化成「最长的演出高光」。
    op_search_start: float = Field(default=30.0, ge=0)
    op_search_end: float = Field(default=300.0, gt=0)
    # in_credit_window 的片头窗上界。历史上跟 op_search_end 共用同一个 tuple 的 [1]，
    # 但两者语义无关（一个是"聚簇起点候选区间"，一个是"给 is_credits 规则 4-5 开门的
    # 片头窗"），拆开后可以各自独立调。
    credit_head_window: float = Field(default=300.0, gt=0)
    # 合格 OP 簇的跨度区间。
    op_span_min: float = Field(default=40.0, ge=0)
    op_span_max: float = Field(default=120.0, gt=0)
    # ED 聚簇：簇起点距片尾不超过这么多秒才算 ED 候选（原 ED_TAIL_SECONDS）。
    ed_cluster_tail_seconds: float = Field(default=120.0, gt=0)
    # in_credit_window 的片尾窗（原 ED_WINDOW_SECONDS）。刻意比 ed_cluster_tail_seconds
    # 窄：黄金样本最后一句真台词在 1325.5s（片长 1416.6s，距片尾 91s），ED staff 第一行
    # 在 1348.2s。80s 落在两者之间的 19.8s 无字幕间隙里，两侧各留约 11s 余量。
    ed_keyword_window_seconds: float = Field(default=80.0, gt=0)
    # in_credit_window 的「片头窗 + 片尾窗」总覆盖率上限（占片长的比例）。
    # 没有这条约束时两个标称窗（300 + 80）在 duration <= 380 的短 track 上会把整条
    # 时间轴覆盖满，is_credits 的激进规则（通用中文词「演出」「制作」、纯人名罗列、
    # 拉丁占比）就对每一行生效，真台词被踢出语音轨、静默间隙虚假合并成假高光。
    # 0.5 = 至少一半时间轴必须留在窗外。duration >= 760 时预算 >= 380 >= 300+80，
    # 两个窗都按标称值生效，与这条约束加入前逐点等价（实测最短素材 1315.94 秒）。
    credit_window_max_ratio: float = Field(default=0.5, gt=0, le=1)
    # 相邻 credits 行间隔不超过这么多秒就并进同一个簇。
    cluster_max_gap: float = Field(default=35.0, ge=0)
    # 静区兜底的 OP 时长区间。实测 OP 静默长度 90.7-94.5 秒；
    # 下界 60 是为了不把 20 秒级的演出静场误判成 OP，
    # 上界 120 是为了不把整段无对白的过场误判成 OP。
    op_min_silent_span: float = Field(default=60.0, ge=0)
    op_max_silent_span: float = Field(default=120.0, gt=0)
    # is_credits 规则 3：书名号内文本与剧名的字符重合率门槛。
    title_overlap_threshold: float = Field(default=0.6, ge=0, le=1)
    # is_credits 规则 6：标题卡的长度上限。
    title_card_max_len: int = Field(default=24, gt=0)
    # is_credits 规则 4：纯人名罗列的 CJK 字数门槛。
    name_list_min_cjk: int = Field(default=6, gt=0)
    # 段数够多时放宽字数门槛：「慧 诹 访 郎」只有 4 个 CJK 字符，
    # 但切成 4 段本身就是 staff 罗列的形态，不可能是台词。
    name_list_many_segments: int = Field(default=4, gt=0)
    name_list_many_min_cjk: int = Field(default=4, gt=0)
    # is_credits 规则 5：拉丁字母占比门槛与生效所需的最小非空白长度。
    latin_ratio_threshold: float = Field(default=0.6, ge=0, le=1)
    latin_min_len: int = Field(default=6, gt=0)

    # --- 手填的 OP/ED 区间（项目级默认） ---
    # 区间解析是三级回退：EpisodeConfig.op_range/ed_range（逐集手填）→ 这里的两个
    # default_*（项目级手填，整季形态一致时只填一处）→ find_credit_ranges 的启发式推断。
    #
    # 这两个字段不只是「省掉逐集抄一遍」：拿到确定的区间之后，in_credit_window 就不再
    # 用 credit_head_window / ed_keyword_window_seconds 那对盲窗，而是直接用区间本身。
    # 实测（13 份真实产物）两个方向同时变好 —— 接住 3 条落在盲窗外的 staff 行
    # （saijo2/E01 的 355.0 `副监督`、358.5 `监督`、365.2 `制作`，OP 起点 281s 跑出
    # 300s 盲窗），并救回 5 条落在盲窗内被规则 4/5 误杀的真台词（saijo/E01 的
    # 31.1 `此花同学 早安`、51.9、185.2，saijo/E07 的 37.9 `欢迎回来 伊月`，
    # saijo/E08 的 35.9 `美丽 辛苦妳了`）。
    #
    # 代价也很明确：填错会在**你填的区间内**误杀（实测给 saijo/E01 乱填
    # ed=[1290,1420] 会误杀 1294.5s 的 `那种口吻 我不喜欢`）。这个范围比盲窗小得多，
    # 而且是显式的 —— 区间是你写下的，不是猜出来的。
    #
    # credit_window_max_ratio 刻意**不**约束手填区间：那条约束是给盲窗兜底用的
    # （防止短 track 上两个标称窗覆盖满整条时间轴），而手填区间的覆盖范围是用户的
    # 显式声明，不该被静默收缩成跟声明不一样的东西。
    default_op_range: tuple[float, float] | None = None
    # 终点可以写 null，表示「到片尾」——片长逐集不同，而 ED 起点是稳定结构。
    default_ed_range: tuple[float, float | None] | None = None
    # 项目级默认下集预告区间，同样允许终点写 null 直达片尾。
    default_preview_range: tuple[float, float | None] | None = None
    # 手工强制剔除区间列表（例如 [[0, 5]] 剔除片头运营商/电视台台标信息），允许终点写 null 直达片尾。
    exclude_ranges: list[tuple[float, float | None]] = Field(default_factory=list)
    # 手填区间两侧各留这么多秒余量。staff 名单常常比肉眼判断的「OP 结束」再多跑
    # 几秒，而手填值是按秒估的；实测 saijo2/E01 的 staff 行落在 [281,368] 内，
    # 5 秒余量足够吸收「按整秒估」带来的偏差，又不至于把真台词卷进来。
    manual_window_margin: float = Field(default=5.0, ge=0)

    @field_validator("default_op_range")
    @classmethod
    def _check_default_op(
        cls, value: tuple[float, float] | None
    ) -> tuple[float, float] | None:
        return _validate_credit_range(value)

    @field_validator("default_ed_range", "default_preview_range", mode="before")
    @classmethod
    def _reject_default_open_bool(cls, value: Any) -> Any:
        return _reject_bool_in_range(value)

    @field_validator("default_ed_range", "default_preview_range")
    @classmethod
    def _check_default_ed(
        cls, value: tuple[float, float | None] | None
    ) -> tuple[float, float | None] | None:
        return _validate_open_credit_range(value)

    @field_validator("exclude_ranges", mode="before")
    @classmethod
    def _reject_default_exclude_bool(cls, value: Any) -> Any:
        return _reject_bool_in_range_list(value)

    @field_validator("exclude_ranges")
    @classmethod
    def _check_default_exclude_ranges(
        cls, value: list[tuple[float, float | None]]
    ) -> list[tuple[float, float | None]]:
        checked = _validate_open_credit_ranges(value)
        return [] if checked is None else checked


class SignalsConfig(StrictModel):
    """signals 阶段的阈值（原 signals/{gaps,density,aggregate}.py 的模块常量）。

    强度字段的上下界跟 models.Signal.strength / models.Highlight.strength 的
    Field(ge=1, le=5) 绑在同一对常量上，不会再出现"配了 6 结果 pydantic 炸"。
    """

    # gaps
    min_gap_seconds: float = Field(default=3.0, ge=0)
    # 间隙强度分档：>= gap_strong_seconds → 4，>= gap_medium_seconds → 3，否则 2。
    gap_strong_seconds: float = Field(default=15.0, ge=0)
    gap_medium_seconds: float = Field(default=8.0, ge=0)
    # density
    low_density_ratio: float = Field(default=0.4, ge=0)
    low_density_min_seconds: float = Field(default=2.0, ge=0)
    low_density_strength: int = Field(default=3, ge=STRENGTH_MIN, le=STRENGTH_MAX)
    shift_window_seconds: float = Field(default=30.0, gt=0)
    shift_z_threshold: float = Field(default=1.5, ge=0)
    shift_strength: int = Field(default=2, ge=STRENGTH_MIN, le=STRENGTH_MAX)
    # aggregate
    min_separation: float = Field(default=2.0, ge=0)
    summary_max_chars: int = Field(default=30, gt=0)


class ValidateConfig(StrictModel):
    """script/validate.py 的创作旋钮（原来是那个文件里的四个硬编码字面量）。

    分家的判据沿用全项目一致的那一条：**「这部番想要什么」的创作旋钮进 config，
    「物理上不可能／数据坏了」的合法性边界留在模块级**。所以留在 validate.py 里的是
    ANCHOR_OUTSIDE_MAX_RATIO / CREDITS_OVERLAP_MAX_RATIO（两个都是「过半」这个**定义**，
    不是偏好）、SILENT_OVERLAP_SECONDS（「算不算命中静音间隙」的机械口径，跟 signals
    阶段同源）、ANCHOR_OVERWRITE_MAX_SECONDS（「超过这个幅度已经分不清谁对」的可信度
    边界）。它们四个都不是「换一部番会想改」的东西。
    """

    # --- 节点结构。提示词 single_episode.md 的「节点结构」一节要求 5–8 个节点 ---
    # 下限沿用历史值 3（低于它直接判错重试），刻意比提示词的 5 松：3 个节点的剧本
    # 虽然不合规格，但结构完整、能出片，不该烧掉一次几百秒的 LLM 调用。
    min_beats: int = Field(default=3, ge=1)
    # 上限只给 warning。实测 13 份样本的节点数是 6–7，全落在 5–8 内。
    max_beats: int = Field(default=8, ge=1)
    # 全片留白（hold）数量上限，**唯一一条会判错重试的创作约定**。提示词
    # single_episode.md 的「留白（holds）」一节要求 3–8 处；实测 4 份真实 script.json
    # 是 5 / 7 / 8 / 11，其中 7 与 8 出自人工确认过「质量达标」的样本，所以上限取 8
    # 而不是提示词原来写的 6（否则第一个被判错的就是自家的黄金快照）。
    # 之所以只有这一条判错：每处 hold 是 2–4 秒旁白静音，11 处就是 22–44 秒，占 240
    # 秒预算的 1/6 到 1/5，而且 hold 时长会从旁白字数预算里扣，直接挤掉解说内容——它
    # 是这批 off-spec 项里唯一真的改变成片的，且模型改一轮就能修。对照着放弃的三条：
    # 零个 climax 在 render/timeline/audio/tts/docgen 里**一个消费者都没有**（全项目
    # 只有 validate.py 自己读 role，且只用 hook/outro 豁免时间线检查）；节点数偏少与
    # 单节点 clip 偏多是节奏粗细的量变，照样出片。它们都只给 warning。
    max_holds: int = Field(default=8, ge=1)

    # clip 起点与 anchor 行字幕时间的容差：差得比这个多就以字幕时间为准。
    # 它取决于这部番的 SRT 时间码有多准，是数据质量旋钮。
    anchor_tolerance_seconds: float = Field(default=5.0, ge=0)

    # clip 的最短可用时长。比它短一律丢弃。实测 263 个真实 clip 最短 3.09 秒，
    # 取一半留两倍余量。做成旋钮是因为「最短能用的镜头有多长」本身是剪辑风格
    # （快切风格的番会想调低）。
    min_clip_seconds: float = Field(default=1.5, gt=0)
    hold_clip_max_gap_seconds: float = Field(default=3.0, ge=0)

    # A1 时间轴单调性：本节点画面起点比上一节点倒退超过这么多秒才报 warning。
    # 倒叙是合法创作手法，所以只报不拦。实测 13 份样本按「beat 内 clip 起点最小值」
    # 口径只有 1 处逆序（saijo E02，倒退 230 秒）；换成中位数口径会多抓一个只倒退
    # 5.0 秒的抖动，所以口径选最小值。60 秒 = 远高于那个 5 秒噪声、远低于 230 秒的
    # 真实逆序，而正常相邻节点的前进步长是 100–400 秒。
    timeline_regression_max_seconds: float = Field(default=60.0, ge=0)

    # A3 画面/旁白预算：render/timeline.py 会按 ratio = 旁白秒数 / 画面秒数 缩放每个
    # clip，比值就是这里的「拉伸倍率」。实测 85 个真实 beat 的倍率落在 0.193–2.526，
    # 上下界各留约 1.6 倍余量，只拦「一个数量级级别的配错」。
    stretch_max: float = Field(default=4.0, gt=0)
    stretch_min: float = Field(default=0.125, gt=0)

    # 比 stretch_max 更紧的门槛：超过它值得为这个节点重跑一次 LLM（走
    # validation_retries，跟 max_holds 同一条路），而不只是发个 warning。
    # stretch_max（4.0）依然是"数量级配错"的宽松上限，两条阈值刻意分层、互不影响。
    #
    # 取值依据真实缺陷案例（B 阶段人工评审 akujo E11 / saijo E02 成片）：akujo 28 段
    # clip 里 7 段拉伸超过 1.5 倍（最差 2.62 倍，画面被钳到片尾）；saijo beat7 拉伸
    # 1.88 倍。这些案例全部落在现有 stretch_max=4.0 之内、从未触发过 warning，
    # 说明"数量级配错"阈值拦不住真实可见的画面变形。
    #
    # 只拦拉伸过长方向：画面过剩被截断（stretch 过小）目前没有真实可见缺陷证据，
    # 继续只发 warning。
    retry_stretch_max: float = Field(default=1.5, gt=0)


class RenderConfig(StrictModel):
    """v2 渲染参数。voice 与 rate 直接喂 Edge-TTS。"""

    voice: str = "zh-CN-YunxiNeural"
    rate: str = "+0%"
    video_encoder: str = "libx264"
    duck_db: float = -24.0
    font_size: int = Field(default=52, gt=0)
    fade_out_seconds: float = Field(default=1.5, ge=0)
    outro_card_seconds: float = Field(default=3.0, ge=0)
    outro_message: str = "解说结束，谢谢观看"

    # --- 已接线：字幕的 PlayRes 与视频的 scale 必须同源，否则字幕会被静默缩放 ---
    width: int = Field(default=1920, gt=0)
    height: int = Field(default=1080, gt=0)
    subtitle_font_name: str = "Lantinghei SC"
    # 一条字幕最多折几行；超了报 warning（不改产物，理由见
    # render/subtitles.py 的 check_cue_legibility）。0 = 关掉这项检查。
    #
    # 默认 2 是字幕业界的通行上限，也卡着实测数据：work/saijo 10 集 360 条 cue 的行数
    # 分布是 {1 行: 233, 2 行: 119, 3 行: 8}，所以这个默认值每季报 8 条 —— 每集不到 1 条，
    # 而且那 8 条都是 54–79 字的**单句**（10.6–15.4 秒），warning 指向的动作（把这句
    # 旁白写短）同时修好字幕高度与配音节奏。
    subtitle_max_lines: int = Field(default=2, ge=0)
    # 一条字幕至少显示多久；短于它报 warning。0 = 关掉。
    #
    # 0.7 秒是卡着真实数据定的：全季最短的 cue 是 0.80 秒的「下集见。」，那是正常创作、
    # 绝不能报，所以下界必须落在它之下。结构上能到多短：cue 时长 ≈ 句字数 ×
    # (chunk 时长 / chunk 字数)，而 render/tts.py 的时长体检把后者压在 ≈0.11 秒/字以上，
    # 所以一两个字的句子落在 0.11–0.44 秒 —— 可达，只是这一季没出现（默认报 0 条）。
    subtitle_min_seconds: float = Field(default=0.7, ge=0)
    subtitle_soft_max_chars: int = Field(default=36, gt=0)

    # --- 已接线：视频编码质量（render/video.py 的 quality_args）---
    crf: str = "20"
    # 刻意保持 medium。实测真实 E02（217.4 秒成片，画质基准是同一条 filtergraph 的
    # 无损编码，PSNR-Y / SSIM 全片统计）：
    #
    # | preset+tune        | 耗时  | 体积   | PSNR-Y | SSIM    |
    # |--------------------|-------|--------|--------|---------|
    # | medium（现状）     | 24.1s | 60.0MB | 48.47  | 0.99664 |
    # | faster             | 16.8s | 58.6MB | 47.51  | 0.99544 |
    # | veryfast           | 11.7s | 53.2MB | 45.75  | 0.99413 |
    # | medium + animation | 28.5s | 56.7MB | 49.47  | 0.99677 |
    # | faster + animation | 17.2s | 56.4MB | 48.57  | 0.99565 |
    # | veryfast+animation | 12.1s | 50.5MB | 46.66  | 0.99428 |
    #
    # 不改默认值的依据：渲染压根不是这条流水线的瓶颈（script 阶段一次 LLM 调用实测
    # 561 秒，voice 阶段几分钟），拿 2.7dB PSNR 去换十几秒没有意义。想要快的人现在
    # 可以自己配 —— 这才是这个字段真正修掉的东西。
    preset: str = "medium"
    # x264 的 -tune。空字符串 = 不传这个参数（保持现状产物逐字节不变）。
    #
    # 番剧线条画面理论上该用 "animation"，实测也确实是「更小 + PSNR 更高」，但它
    # **不是** Pareto 更优，所以不做默认：E02 上 +14% 耗时、E01 上 +20% 耗时，而
    # SSIM 两集分别是 +0.0001 / −0.00004（等于打平）。也就是说它买到的是「体积
    # −6~8% + PSNR +0.6~1.0dB」，卖掉的是耗时 —— 值不值得由项目自己定。
    tune: str = ""
    # videotoolbox 不认 -crf/-preset，只能给码率。**这条不是提速路径**：实测
    # h264_videotoolbox @6000k 22.97 秒（libx264 medium 24.1 秒，差在噪声内），
    # 但产物 163.9MB（2.7 倍）、PSNR-Y 45.42（比 veryfast 还低）。它的用途是
    # 「机器没有可用的 libx264」，不是「渲染太慢」。
    videotoolbox_bitrate: str = "6000k"

    # --- 已接线：混音输出（render/audio.py）---
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    # alimiter 的天花板（线性幅度，1.0 = 满刻度）。1.0 时对没超标的信号完全透明，
    # 见 render/audio.py 里那段听感验证。想留 headroom 的项目可以调到 0.891（-1dB）。
    limiter_ceiling: float = Field(default=1.0, gt=0, le=1)
    hold_relative_lu: float = Field(default=3.0, ge=0)
    hold_gain_max_db: float = Field(default=6.0, ge=0)
    hold_silence_floor_lufs: float = Field(default=-40.0, le=0)
    hold_fade_seconds: float = Field(default=0.1, ge=0)
    loudness_i: float = Field(default=-14.0, lt=0)
    loudness_tp: float = Field(default=-1.5, le=0)
    loudness_lra: float = Field(default=11.0, gt=0)

    # --- 已接线：片尾黑卡、TTS 与外部二进制 ---
    # 片尾黑卡 drawtext 用的字体（走 pipeline.run_render → render/video.py 的
    # build_render_args(outro_font_name=...)，同一个值也递给 preflight 去 fc-list
    # 查）。跟 subtitle_font_name 是两个独立旋钮：字幕字体换了不代表片尾卡也要换
    # （卡片是纯 ASCII+中文标题，选择面更宽）。
    outro_font_name: str = "Lantinghei SC"
    # 抄 render/tts.py 的 TTS_MAX_ATTEMPTS。
    tts_max_attempts: int = Field(default=3, ge=1)
    # 同时在飞的 chunk 数。**4 是实测选出来的**，见 render/tts.py 的 synthesize_track。
    #
    # 标定素材：work/saijo 10 集的 beat 合成一份 115 个 chunk 的 script（等价于「一次
    # 批量跑 10 集」对 Edge TTS 的冲击 —— voice 阶段按集串行，在飞数永远不超过这个值），
    # 每轮往一个全新空目录里真合成，避开内容哈希缓存：
    #
    # | 并发度 | 墙钟   | 相对串行 | 重试 |
    # |--------|--------|----------|------|
    # | 1      | 297.3s | 1.0×     | 0    |
    # | 4      |  81.9s | 3.6×     | 0    |
    # | 8      |  36.2s | 8.2×     | 0    |
    # | 12     |  33.1s | 9.0×     | 0    |
    # | 24     |  12.8s | 23.2×    | 0    |
    #
    # 一直到 24 都没观察到任何限流（唯一一次失败是并发 4 那轮的 NoAudioReceived，
    # Edge TTS 的随机抽风，跟并发无关，退避重试一次就过了）。既然如此为什么不取更大：
    # - **收益的膝点在 4–8**：1→4 省 215 秒（占全部可省时间的 76%），4→8 只再省 46 秒，
    #   8→24 只再省 23 秒。voice 阶段本来就不是最长的那一段（script 一次 LLM 调用实测
    #   561 秒），把它从 5 分钟压到 1.4 分钟已经拿到了这条路上几乎全部的价值。
    # - **Edge TTS 是免费公共服务**，而且走的是没有公开契约的接口。24 路突发是那种
    #   「每个用户都这么干就会被封掉」的用法，而上面那张表只代表一个网络、一个时间窗，
    #   微软的限流策略没有文档、可能按区域/时段变。
    # - **失败代价不对称**：真撞上限流时兜底只有 TTS_MAX_ATTEMPTS=3 次、1/2 秒的退避，
    #   而一个 chunk 彻底失败会中止整次运行。
    #
    # 产物与并发度无关（已用真实素材逐字节验证：voice.json、chunk 文件名的内容哈希、
    # 每个 mp3 的 md5，在并发 1 与并发 4 下与改动前的实现完全一致），所以这个默认值
    # 只影响速度，不影响成片。
    tts_concurrency: int = Field(default=4, ge=1)
    # 新旋钮。edge-tts 走公司代理时需要；None = 不设代理。
    tts_proxy: str | None = None
    # edge_tts.Communicate 的 connect_timeout / receive_timeout（默认值就抄它的
    # communicate.py:338-339）。它们只是 aiohttp.ClientTimeout 的 sock_connect /
    # sock_read，**都是单次 socket 操作的上限**，不约束整段合成：一个每 50 秒吐一个
    # 字节的涓涓细流永远不会触发 sock_read=60。必须是 int，edge-tts 自己会 isinstance 检查。
    tts_connect_timeout: int = Field(default=10, gt=0)
    tts_receive_timeout: int = Field(default=60, gt=0)
    # 单个 chunk 的**整体**截止（asyncio.timeout），补上面两个单次超时的漏。
    # 实测 115 个真实 chunk 最长 25.6 秒音频，合成耗时是同一量级；300 秒留了十倍余量，
    # 再久基本可以断定是连接卡死了。语义与 llm.total_timeout_seconds 平行。
    tts_chunk_timeout_seconds: float = Field(default=300.0, gt=0)
    # 抄 render/timeline.py 的 DRIFT_TOLERANCE。
    drift_tolerance: float = Field(default=0.5, ge=0)
    # 抄 render/ffmpeg.py 的 FFMPEG / FFPROBE。
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"


class AsrConfig(StrictModel):
    """语音转写参数。只在「这一集既没有手传 SRT、视频里也没有软字幕轨」时才用得上。

    刻意没有 engine 字段：本项目只支持 mlx-whisper 一个引擎（作者只在 Apple Silicon
    Mac 上自用，faster-whisper 的跳平台优势买不到东西），多一层引擎抽象是为不存在的
    需求付复杂度。真要换引擎时再加这个字段，那时也才知道抽象该切在哪。

    mlx-whisper 是 optional extra（`uv sync --extra asr`，它会把 torch 一起拽进来，
    几个 G）。所以调用它的地方有两条硬约束：**import 必须写在函数体内**，而且
    **ImportError 必须翻成一句「跑 uv sync --extra asr」**。任一条破了，没装 extra 的
    人连 `tenmin --help` 都会挂 —— 而绝大多数用法（喂一份自带字幕的片源）压根不碰 ASR。
    """

    # 速度：**实测** 8 倍实时 —— 抽 120 秒单声道 16k wav，转写耗时 15 秒（Apple
    # Silicon；首次还要一次性下载约 1.6G 模型）。按这个倍率**推算**一集 24 分钟的番约
    # 3 分钟转完，全片没实跑过。
    # 质量：**实测**了两句 —— 抽帧拿画面硬字幕（繁中）交叉核对，语义级吻合、时间戳对得
    # 上；同一份输出里也看到了字面级听写误差（助词错听、词尾被截）。样本只有两句，别把
    # 它当准确率。对 tenmin 够用的理由是下游用法：对白只是喂给 script 阶段当剧情理解
    # 材料，不进成片。
    # 为什么不取更大的模型：这是**判断，没有实测** —— 没跟 large-v3 非 turbo 对比过。
    # 依据是上面那条「对白不进成片」，所以字面级精度的提升大概换不来可感知的收益；真要
    # 推翻它，需要的是一次对比实验，不是改这个默认值。
    model: str = "mlx-community/whisper-large-v3-turbo"
    # 源片语言。不做自动检测：这是「素材是什么」的事实，让人填一次比让机器每集猜一次可靠。
    language: str = "ja"


class OcrConfig(StrictModel):
    """硬字幕 OCR 参数。只在「这部番声明了硬字幕、这一集又没有手传 SRT 和软字幕轨」时才用得上。

    默认 Apple Vision；vision_rapid 在 Vision 合帧后逐条复识别文字，不改时间轴。
    两种模式都只支持 macOS，可选依赖必须惰性导入，缺失时给出安装 extras 的提示。

    下面的默认值全部出自一次实测：`[ANi] 我是不才惡女 - 11 [1080P][Baha][WEB-DL][CHT]`，
    h264 1920×1080、23.976 fps、1429.99 秒，macOS 26.6.2 arm64。整集 388 条（同集 ASR
    371 条）、随机抽 40 条 39 条逐字正确、墙钟 201 秒（约 7 倍实时）。

    不进配置的是物理上的实现细节，留作 ingest/ocr.py 的模块常量：缩放宽度 1280、允许夹在
    同一句里的空帧数 1、Vision 识别级别 accurate。

    **改了这里的任何参数都不会让已有的 `srt/E{NN}.ocr.srt` 失效**（新鲜度只比源视频
    mtime，理由见 ingest/resolve.py 的 _is_usable_cache），想重认必须自己删那份 SRT。
    """

    # 这部番的片源带硬字幕。不做自动探测：画面里本来就有字（片头 staff、招牌、信件），
    # 误判避免不了，而且每集都要多付一轮抽样。一部番的片源通常来自同一个字幕组，声明一次就够。
    enabled: bool = False
    engine: Literal["vision", "vision_rapid"] = "vision"
    # 只做文字校对；调用失败警告并使用原 OCR 字幕，下一次自动重试。
    ai_correct: bool = False
    # 目标取样密度（每秒帧数）。实际步长是 round(源帧率 / 这个值)，所以每次取到的都是
    # 真实存在的帧。实测字幕显示时长最短 0.75 秒、p5 为 1.0 秒；降到 2 fps 丢 6 条、另有
    # 50 条只被采到 2 帧（离 min_frames 只差一帧），4 fps 是合适的密度。
    sample_fps: float = Field(default=4.0, gt=0)
    # 裁剪区上沿占画面高度的比例。实测字幕纵向落在画面高度的 81%–95%，
    # 0.72 给上沿留了一整行的余量。
    crop_top: float = Field(default=0.72, gt=0, lt=1)
    # 可选的字幕带下沿（原片高度比例）：完整裁剪帧依旧交给 Vision，之后按文字框
    # 中心的位置筛掉下沿以下的下层日文。物理裁掉底部会让靠边的中文漏认。
    # None 沿用原行为，不按纵向位置过滤。需针对片源抽查字幕位置后再设置。
    crop_bottom: float | None = Field(default=None, gt=0, le=1)

    @model_validator(mode="after")
    def check_crop_bounds(self) -> OcrConfig:
        if self.crop_bottom is not None and self.crop_bottom <= self.crop_top:
            raise ValueError("ocr.crop_bottom 必须大于 crop_top")
        return self

    # 文字框中心离水平中线的最大距离（按画面宽度的比例）。字幕水平居中，而 OP/ED 的日文
    # staff 字大多在左右两侧；0.08 刚好把两侧那批挡在外面。挡不住的是居中的那部分
    # staff（监督、原作、ED 的大块），那批交给手填的 op_range / ed_range 去剔除。
    center_tolerance: float = Field(default=0.08, gt=0, le=0.5)
    # 相邻帧文本的 difflib 相似度达到多少算同一句。单帧错字（未/末、日/目）只改一两个字，
    # 0.6 能把它们并进同一条 cue，交给多帧投票修掉。
    similarity: float = Field(default=0.6, gt=0, le=1)
    # 一条 cue 至少出现几帧。实测只出现 1 帧的全是噪声（`7000\n找`、`/1/7`、`MIMM`）。
    min_frames: int = Field(default=2, ge=1)
    # Vision 默认按简体中文识别；繁体片源可显式设置 zh-Hant。
    language: str = "zh-Hans"
    # AI 校对时把日语语音转写（复用 E{NN}.asr.srt，没有就转写，需 asr extra）按时间
    # 放进提示词，只用来确认人名读音和形近字。转写失败只警告、照常不带日语校对。
    asr_assist: bool = False


class AlignmentConfig(StrictModel):
    enabled: bool = False
    max_backtrack_seconds: float = Field(default=5.0, ge=0, allow_inf_nan=False)


class EventsConfig(StrictModel):
    """写稿前使用主模型提取本集高能事件。"""

    enabled: bool = False


class SpeakerLabelConfig(StrictModel):
    """写稿前让模型推测每句对白的说话人。沿用 llm 的 provider，只换模型。"""

    enabled: bool = False
    model: str = "DeepSeek-Flash"


class ContentCheckConfig(StrictModel):
    """最终成片的采样间隔与候选评级阈值。"""

    enabled: bool = False
    sample_interval: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    sensitive_threshold: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    adult_threshold: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)


class ProjectConfig(StrictModel):
    show: str
    slug: str
    mode: Literal["single_episode", "season"] = "single_episode"
    target_seconds: float = Field(default=240.0, gt=0)
    locale: LocaleConfig = Field(default_factory=LocaleConfig)
    episodes: list[EpisodeConfig] = Field(default_factory=list)
    glossary: dict[str, str] = Field(default_factory=dict)
    # 人物外号：正式名 → 剧中别的叫法（如 猫猫: [雀斑女]）。只喂解说稿，不进 OCR 校对与翻译。
    aliases: dict[str, list[str]] = Field(default_factory=dict)
    # animeko 条目 ID：配了就在 run 前自动补人物名表（只追加），不配就不联网。
    animeko_subject: int | None = Field(default=None, gt=0)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    credits: CreditsConfig = Field(default_factory=CreditsConfig)
    signals: SignalsConfig = Field(default_factory=SignalsConfig)
    validate_script: ValidateConfig = Field(default_factory=ValidateConfig)
    render: RenderConfig = Field(default_factory=RenderConfig)
    asr: AsrConfig = Field(default_factory=AsrConfig)
    ocr: OcrConfig = Field(default_factory=OcrConfig)
    content_check: ContentCheckConfig = Field(default_factory=ContentCheckConfig)
    speaker_labels: SpeakerLabelConfig = Field(default_factory=SpeakerLabelConfig)
    events: EventsConfig = Field(default_factory=EventsConfig)
    alignment: AlignmentConfig = Field(default_factory=AlignmentConfig)

    _root: Path = PrivateAttr(default=Path("."))

    @property
    def root(self) -> Path:
        """project.yaml 所在目录，也就是 work/<slug>/。"""
        return self._root

    @property
    def config_path(self) -> Path:
        """project.yaml 自身的路径。

        register_episode 要改写它。它**不再**是任何阶段的新鲜度输入：每个阶段只看
        tenmin.config_slices 从解析后配置里切出来的那一份，改注释、改无关旋钮、登记新集
        都不会让别的阶段过期。

        文件名写死 "project.yaml"：CLI 的 _project_file 只会去找这个名字，
        register_episode 原本也是这么拼的，这里只是把这份假设收敛到一处。
        """
        return self._root / "project.yaml"

    def bind_root(self, root: Path) -> ProjectConfig:
        """绑定项目目录（work/<slug>/）。load_project 会自动调用，测试也可直接用。"""
        self._root = Path(root).resolve()
        return self

    def hardsub_enabled(self, episode: EpisodeConfig) -> bool:
        """这一集是否声明了硬字幕。逐集的 hardsub 写了就听它的，没写（None）跟随 ocr.enabled。

        这是全项目唯一的判定入口：ingest 选对白来源与 inspect 显示「是否声明了硬字幕」
        都调它，两处各写一遍迟早会分叉。
        """
        if episode.hardsub is not None:
            return episode.hardsub
        return self.ocr.enabled

    def srt_path(self, episode: EpisodeConfig) -> Path | None:
        """这一集的字幕路径；这一集没配字幕就返回 None。

        episode.srt 是相对 project.yaml 的路径；绝对路径原样返回。返回 None 意味着
        对白轨要从视频里拿（软字幕轨抽取或语音转写），由 ingest 那边的
        resolve_subtitle_source 决定走哪条。

        刻意返回 None 而不是像 video_path 那样抛 ValueError：「没有 srt」是生肉入口
        的**正常**状态（video_path 那边抛错是因为 render 阶段没视频真的没法继续），
        用异常表达一个合法状态会逼每个调用点包 try。
        """
        if episode.srt is None:
            return None
        if episode.srt.is_absolute():
            return episode.srt
        return self._root / episode.srt

    def video_path(self, episode: EpisodeConfig) -> Path:
        """源视频路径。相对路径按 project.yaml 所在目录解析。"""
        if episode.video is None:
            raise ValueError(
                f"第 {episode.number} 集没有配置 video，"
                "请在 project.yaml 的 episodes 里补上源视频路径"
            )
        if episode.video.is_absolute():
            return episode.video
        return self._root / episode.video


# 各阶段模块共用的默认实例。给不关心配置的调用点（单测、一次性脚本）当默认参数用，
# 免得每个模块各自 XxxConfig() 一份。注意它们是可变的 pydantic 模型：只读，别改。
DEFAULT_INGEST = IngestConfig()
DEFAULT_CREDITS = CreditsConfig()
DEFAULT_SIGNALS = SignalsConfig()
DEFAULT_VALIDATE = ValidateConfig()
DEFAULT_RENDER = RenderConfig()
DEFAULT_ASR = AsrConfig()
DEFAULT_OCR = OcrConfig()
DEFAULT_CONTENT_CHECK = ContentCheckConfig()
DEFAULT_LLM = LLMConfig()


class ProjectConfigError(ValueError):
    """project.yaml 的 YAML、字段或取值不合法。"""


class DuplicateKeyError(yaml.YAMLError):
    """同一层 mapping 重复定义了键，保留两处行号以便定位。"""

    def __init__(self, key: object, first_line: int, second_line: int) -> None:
        self.key = key
        self.first_line = first_line
        self.second_line = second_line
        super().__init__(
            f"键 {key} 在同一层出现了两次（第 {first_line} 行与第 {second_line} 行），"
            "后写的会把先写的整段盖掉，请合并成一处"
        )


class _UniqueKeyLoader(yaml.SafeLoader):
    """在 SafeLoader 构造 mapping 时拒绝重复键，保留单个合法的 YAML 合并键。"""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: dict[Any, int] = {}
        merge_line: int | None = None
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                line = key_node.start_mark.line + 1
                if merge_line is not None:
                    raise DuplicateKeyError("<<", merge_line, line)
                merge_line = line
                continue
            key = self.construct_object(key_node, deep=deep)
            try:
                first = seen.get(key)
            except TypeError:
                continue
            line = key_node.start_mark.line + 1
            if first is not None:
                raise DuplicateKeyError(key, first, line)
            seen[key] = line
        return super().construct_mapping(node, deep=deep)


def _field_path(loc: tuple[int | str, ...]) -> str:
    """pydantic 的 loc → `render.font_sise` / `episodes[0].op_rang`。"""
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out = f"{out}.{part}" if out else str(part)
    return out


def _submodel(annotation: Any) -> type[BaseModel] | None:
    """找到字段注解里的子模型（包括 list[EpisodeConfig]）。"""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for arg in get_args(annotation):
        found = _submodel(arg)
        if found is not None:
            return found
    return None


def _known_fields(loc: tuple[int | str, ...]) -> list[str]:
    """出错字段所在模型的字段名，用于生成拼写建议。"""
    model: type[BaseModel] | None = ProjectConfig
    for part in loc[:-1]:
        if isinstance(part, int):
            continue
        if model is None or part not in model.model_fields:
            return []
        model = _submodel(model.model_fields[part].annotation)
    return list(model.model_fields) if model is not None else []


def _describe_validation_error(name: str, error: ValidationError) -> str:
    """将每条 pydantic 报错翻成带文件名与完整字段路径的中文。"""
    lines: list[str] = []
    for item in error.errors():
        loc = tuple(item["loc"])
        where = _field_path(loc) or "顶层"
        if item["type"] == "extra_forbidden":
            message = f"{name} 里 {where} 不是已知字段"
            close = difflib.get_close_matches(str(loc[-1]), _known_fields(loc), n=1)
            if close:
                message += f"，是不是想写 {close[0]}？"
        elif item["type"] == "missing":
            message = f"{name} 里缺少必填字段 {where}"
        else:
            message = f"{name} 里 {where} 的值不合法：{item['msg']}"
        lines.append(message)
    return "\n".join(lines)


def _parse_project_yaml(path: Path) -> Any:
    """读 YAML 并校验语法与重复键，供加载配置及登记前检查共用。"""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"找不到项目配置: {path}")
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader) or {}
    except DuplicateKeyError as error:
        raise ProjectConfigError(f"{path.name} 里{error}") from error
    except yaml.YAMLError as error:
        raise ProjectConfigError(f"{path.name} 不是合法的 YAML：{error}") from error


def load_project(path: Path) -> ProjectConfig:
    """读 project.yaml；保留文件不存在异常，其余格式错误转成中文配置错误。"""
    path = Path(path)
    data = _parse_project_yaml(path)
    try:
        cfg = ProjectConfig.model_validate(data)
    except ValidationError as error:
        raise ProjectConfigError(_describe_validation_error(path.name, error)) from error
    return cfg.bind_root(path.parent)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TENMIN_", env_file=".env", extra="ignore"
    )

    gemini_api_key: SecretStr | None = None
    minimax_api_key: SecretStr | None = None
    openai_compatible_api_key: SecretStr | None = None
