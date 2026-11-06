"""LLM provider。目前支持 Gemini、MiniMax，以及任意 OpenAI 兼容接口
（如 DeepSeek，通过 provider: openai_compatible 配置）。"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol, overload, runtime_checkable

import aiohttp
import httpx
from pydantic import BaseModel, ValidationError

from tenmin.config import DEFAULT_LLM, ProviderConfig, ReviewerConfig, Settings

MINIMAX_BASE_URL = "https://api.minimax.cn/v1"

# httpx.Timeout 里不由 LLMConfig 管的两格。它们是「建连」与「等连接池空位」的上限，
# 跟模型有多慢、prompt 有多长完全无关，没有调它们的场景。
CONNECT_TIMEOUT_SECONDS = 30.0
POOL_TIMEOUT_SECONDS = 30.0

# --- 传输层退避 ---
# 基数 1 秒：429 的正常恢复窗是秒级，第一次重试等太久纯属浪费。
# 上限 30 秒：单集 script 阶段本来就是分钟级，30 秒的单次等待还在「用户愿意等」的
# 范围内，而再往上翻只会把一次注定失败的运行拖成十几分钟。
# 抖动是**乘性**的 [1, 1.25)：只会加不会减（不缩短退避），同时打散批量模式下 10 集
# 连着撞同一个限流窗时的同相重试。
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_MAX_SECONDS = 30.0
BACKOFF_JITTER_RATIO = 0.25
# Retry-After 说多久就等多久，但要夹住：服务端（或中间的代理）给一个离谱的值时，
# 一次 429 能把整条流水线钉死几小时。
RETRY_AFTER_MAX_SECONDS = 120.0
# OpenAI 兼容路径现有的退避状态码；Gemini 单独覆盖完整 500–599 区间。
# 其余 4xx（401/403/400/404）重试是纯浪费：key 与请求体不会自己变对。
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
# HTTP 200 + base_resp.status_code 的业务错误码里，只有限流值得重试：它就是 429 的
# 业务码版本。1008（余额不足）、2013（参数错）重试三遍只是把同一个必错的请求发三遍。
RETRYABLE_BUSINESS_CODES = frozenset({1002})
# 连接/读取类的传输异常。刻意不用 httpx.TransportError 这个大父类：
# UnsupportedProtocol（base_url 写成了 ftp://）与 LocalProtocolError（我们自己拼错了
# 请求）也在它底下，重试它们只是把同一个必错的请求发四遍。
_RETRYABLE_TRANSPORT_ERRORS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)

# google-genai 可走 aiohttp 或 httpx；只网连接/读取错误，不网泛 ClientError（含 4xx）。
_GEMINI_TRANSPORT_ERRORS = (
    *_RETRYABLE_TRANSPORT_ERRORS,
    aiohttp.ClientConnectionError,
    aiohttp.ClientPayloadError,
    TimeoutError,
)

# 错误响应体拼进异常消息时的上限。1000 字符足够看清 JSON 错误体里的 code/message，
# 又不会在终端里刷屏（有些网关的 4xx 会返回一整页 HTML）。
HTTP_ERROR_BODY_MAX_CHARS = 1000

# 回灌给模型的两段文本各自的上限。坏输出可能是一整份坏剧本（几万字符），报错也可能是
# 一长串 pydantic 逐字段清单，原样回灌等于把纠错轮的 token 成本推回到首轮量级。
REPAIR_ERROR_MAX_CHARS = 1500
REPAIR_OUTPUT_MAX_CHARS = 4000

_THINK_BLOCK = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.S)
_THINK_OPEN = re.compile(r"<think\b[^>]*>")
_FENCE = re.compile(r"^```(?:json)?[ \t]*\n?|\n?```[ \t]*$", re.M)


async def _sleep(seconds: float) -> None:
    """退避用的 sleep。**刻意做成模块级函数**，测试 monkeypatch 掉它就既不真睡、
    又能把整条退避序列的时长逐个断言出来。"""
    await asyncio.sleep(seconds)


def _rand() -> float:
    """[0, 1) 的抖动源。同样是模块级函数，为的是让退避序列在测试里可确定。"""
    return random.random()


def _backoff_delay(attempt: int, retry_after: float | None = None) -> float:
    """第 attempt 次尝试失败后要等多久（attempt 从 1 开始）。

    Retry-After 优先（服务端最清楚还要等多久），只做上限夹取、不叠抖动；
    否则指数退避 base * 2^(attempt-1)，夹到上限后再叠一个乘性抖动。
    """
    if retry_after is not None:
        return max(0.0, min(retry_after, RETRY_AFTER_MAX_SECONDS))
    delay = min(BACKOFF_BASE_SECONDS * 2 ** (attempt - 1), BACKOFF_MAX_SECONDS)
    return delay * (1.0 + BACKOFF_JITTER_RATIO * _rand())


def _parse_retry_after(value: str | None) -> float | None:
    """只认秒数形式的 Retry-After。

    HTTP-date 形式（`Wed, 21 Oct 2015 07:28:00 GMT`）一律返回 None 退化成指数退避：
    解析它要处理时区与本机时钟漂移，而实测的 LLM 网关（MiniMax / DeepSeek / OpenAI）
    给的都是秒数，为一个没人发的形态引入时钟依赖不划算。
    """
    if not value:
        return None
    try:
        return float(value.strip())
    except ValueError:
        return None


def _truncate(text: str, limit: int) -> str:
    """超长就截断并注明原长度，免得读报错的人以为模型只输出了这么点。"""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n…（已截断，原输出共 {len(text)} 字符，这里只保留前 {limit} 个）"


def _schema_spec(schema: type[BaseModel]) -> str:
    """schema 的 JSON 文本。ensure_ascii=False：中文枚举/描述不能被转义成 \\uXXXX。"""
    return json.dumps(schema.model_json_schema(), ensure_ascii=False, indent=2)


class LLMError(RuntimeError):
    """provider 抛出、且已经自带一句人话的异常的基类。

    继承 RuntimeError 而不是 Exception 是为了跟 script.validate.ScriptValidationError
    保持同一形态。**这个基类必须在 cli.py 的 PIPELINE_ERRORS 里**，否则用户看到的是
    一整页 traceback 而不是一行红字。
    """


class LLMResponseFormatError(LLMError, ValueError):
    """模型输出的**形态**不对：找不到 JSON 对象、`<think>` 没闭合、一个字都没返回。

    刻意同时继承 ValueError 两个理由：
    1. `_extract_json` 抛 ValueError 是既有契约（有测试锁着），而 cli.py 的
       PIPELINE_ERRORS 里那条 ValueError 也一直兜着它。
    2. 让「校验失败 → 回灌报错重试」那一层可以写成
       `except (ValidationError, LLMResponseFormatError)` 这种窄网。原来写的是
       `except (ValidationError, ValueError)`，`_extract_json` 之外任何偶发的
       ValueError（比如 provider 自己的 bug）都会被误判成「模型输出不合 schema」，
       白白触发两轮 ~35k 字符的昂贵重试，最后报一个完全指错方向的错。
    """


class LLMConfigurationError(LLMError):
    """Known provider configuration failure, suitable for a concise CLI diagnostic."""


class LLMSchemaError(LLMError):
    """连续 max_attempts 轮都没拿到合 schema 的 JSON。

    raw_output 挂着**最后一次的原始模型输出**（未截断）。这类失败最需要现场，而原
    实现只把 last_error 的前 1500 字符塞进消息、原始输出全部丢弃。落盘的事交给
    pipeline.run_script（那一层才知道 Paths），见 03_script/E{NN}.raw.txt。
    """

    def __init__(self, message: str, *, raw_output: str = "") -> None:
        super().__init__(message)
        self.raw_output = raw_output


class LLMHTTPError(LLMError):
    """HTTP 4xx/5xx。**响应体摘要直接进异常消息**。

    原实现只是 `await response.aread()` 之后 `raise_for_status()`：httpx 的
    HTTPStatusError 消息里不含 body（body 只挂在 exc.response 上），而 single.py /
    pipeline.py / cli.py 没有任何一处去读它，用户实际看到的仍然只是一句
    「429 Too Many Requests for url ...」——一个字的诊断信息都没有。
    """

    def __init__(
        self,
        *,
        status_code: int,
        body: str,
        url: str = "",
        retry_after: float | None = None,
        attempts: int = 1,
    ) -> None:
        self.status_code = status_code
        self.body = body
        self.url = url
        self.retry_after = retry_after
        self.attempts = attempts
        tries = f"（已尝试 {attempts} 次）" if attempts > 1 else ""
        super().__init__(
            f"LLM 接口返回 HTTP {status_code}{tries}：{url}\n"
            f"响应体：{_truncate(body, HTTP_ERROR_BODY_MAX_CHARS)}"
        )


class LLMTransportError(LLMError):
    """连不上 / 建连超时 / chunk 间隔超时 / 服务端提前断流 / 撞到总截止。"""


class LLMBusinessError(LLMError):
    """HTTP 200，但流里的数据行带着业务错误码。

    MiniMax 的限流/欠费/参数错全是这个形态（HTTP 200 + `base_resp.status_code != 0`，
    1002 限流 / 1008 余额不足 / 2013 参数错），通用 OpenAI 兼容实现则塞在 `error`
    字段里。原实现对「没有 choices 的数据行」一律返回空串，于是整条流一个 delta 都
    没有 → 累积文本为空 → _extract_json("") 抛「找不到 JSON」→ 白跑 3 次 ~35k 字符
    的 prompt，最后给出一个指向完全错误方向的 schema 报错。
    """

    def __init__(self, *, code: Any, message: str, attempts: int = 1) -> None:
        self.code = code
        self.message = message
        self.attempts = attempts
        tries = f"（已尝试 {attempts} 次）" if attempts > 1 else ""
        super().__init__(
            f"LLM 接口返回 HTTP 200 但带着业务错误码 {code}{tries}：{message}"
        )


class LLMFinishReasonError(LLMError):
    """模型报了一个「没有可用输出」的 finish_reason（或 prompt 级别的 block_reason）。

    **两条 provider 路径共用这一族**：

    - Gemini（`_check_gemini_finish`）：原实现完全不看它，直接
      `schema.model_validate_json(response.text)`；而 text 在「被安全策略拦下」与
      「撞 max output tokens 被截断」两种情形下都是 None，用户拿到的是一句 `TypeError`。
      这两种情形的处置还完全不同（改提示词 vs 调高 max_output_tokens），所以必须分开报。
    - OpenAI 兼容（`_stream_once`）：原实现同样不看 `choices[0].finish_reason`，于是
      「输出被截断」只表现成「连续 N 次输出不符合 LLMScript」—— 一个指向完全错误方向的
      报错，而 `_payload` 现在会传 `max_tokens`，正好让这个失败模式更容易发生。

    刻意**不**被 `complete_with_schema_repair` 的 except 网住：同一个 max_tokens 只会
    再截断一次，重试是纯浪费（Gemini 那条路的行为一直如此，这里保持一致）。
    """


@dataclass(frozen=True)
class RepairContext:
    """纠错轮的输入：上一轮的坏输出与校验报错，**两者都已截断**。

    刻意不含首轮那份正文：模型要做的只是「把刚才那段 JSON 改成合 schema 的样子」，
    对白轨/高能点/few-shot 示例对这件事零增量信息。
    """

    bad_output: str
    error: str


async def complete_with_schema_repair[T: BaseModel](
    send: Callable[[RepairContext | None], Awaitable[str]],
    schema: type[T],
    *,
    max_attempts: int,
    label: str,
    diagnostics: Callable[[], str] | None = None,
    check: Callable[[T], None] | None = None,
) -> T:
    """provider 无关的「校验失败 → 把报错回灌 → 重试」包装层。

    原先这段逻辑只长在 OpenAICompatibleProvider.complete 里，Gemini 一次自修复都
    没有（字段名一错就把 pydantic 报错直接冒给用户）。提到这里之后两条路径共用。

    send 收到 None 表示首轮（发完整 prompt），收到 RepairContext 表示纠错轮；
    「纠错轮的请求长什么样」是 provider 的事（messages 列表 vs 单个 contents 串），
    所以留给闭包决定，这一层只管计数、校验、回灌与耗尽后的报错。

    diagnostics 是可选的「补充现场」回调，耗尽时拼进错误消息（目前用来报告流里跳过
    了几条畸形 SSE 行、传输层重试了几次）。

    check 是校验通过 schema 之后、返回之前的一道额外关卡。用途是 schema 表达不了的
    跨条目约束 —— 比如「输入多少条就必须输出多少条、id 一条不漏」这种。让它抛
    LLMResponseFormatError 就会走同一套回灌重试，而且回灌的消息由它自己写（能写成
    「你漏了第 137、298 行」这种模型照着就能改的具体话）。它抛别的异常会原样冒出去：
    下面那条 except 刻意按窄类型捕获，否则 send 内部任何一个 ValueError 都会被误当成
    「输出形态不对」白重试几轮。

    check 必须是只读的 —— 只做校验、抛错或放行，不要就地改 parsed。签名是 -> None、
    返回值被丢弃，所以就地修改虽然**会**被保留下来（返回的是同一个对象），但那是隐式
    副作用，不是这个钩子的契约。

    check 抛出的异常经 str() 后会被截到 REPAIR_ERROR_MAX_CHARS（今天是 1500）个字符
    才进 RepairContext.error。上面那种「漏了哪几条」的清单在几百条译文轨上很容易超
    上限、被静默砍掉半截，所以调用方要自己先摘要（写「缺 137,298 等共 N 条」而不是
    硬拼全量清单）。

    去掉前导下划线是为了让 provider 之外的调用方也能用（翻译阶段会是第一个）。此前
    它只被两个 provider 自己调用。
    """
    repair: RepairContext | None = None
    last_error = ""
    last_raw = ""
    for _ in range(max_attempts):
        # send 也在 try 里面：「一个字都没返回」跟「返回了但不合 schema」同属输出形态
        # 问题，都值得再试一次。每轮先清空 last_raw，免得把上一轮的坏输出当成本轮的。
        last_raw = ""
        try:
            last_raw = await send(repair)
            parsed = schema.model_validate_json(_extract_json(last_raw))
            if check is not None:
                check(parsed)
            return parsed
        except (ValidationError, LLMResponseFormatError) as exc:
            last_error = str(exc)[:REPAIR_ERROR_MAX_CHARS]
            repair = RepairContext(
                bad_output=_truncate(last_raw, REPAIR_OUTPUT_MAX_CHARS),
                error=last_error,
            )
    note = diagnostics() if diagnostics is not None else ""
    suffix = f"（{note}）" if note else ""
    raise LLMSchemaError(
        f"{label} 连续 {max_attempts} 次输出不符合 {schema.__name__}{suffix}：{last_error}",
        raw_output=last_raw,
    )


def _strip_reasoning(text: str) -> str:
    """MiniMax-M3 每次都在正文前吐一个 <think>…</think> 推理块，必须剥掉。

    只有闭合的块会被剥掉；剥完还剩一个裸的 `<think>` 说明这一段是**被截断的**推理，
    此时整段推理内容都还在文本里，交给 _extract_json 只会让它从推理里抓到第一个
    `{`，最后给出一个指向完全错误方向的 schema 报错。所以这里单独报错。
    """
    stripped = _THINK_BLOCK.sub("", text)
    if _THINK_OPEN.search(stripped):
        raise LLMResponseFormatError(
            "模型输出里有 <think> 却没有闭合的 </think>，推理块很可能被截断了"
            f"（收到 {len(text)} 字符）。这通常是流提前断掉或撞到输出上限，"
            f"原始输出开头：{text[:200]!r}"
        )
    return stripped.strip()


def _extract_json(text: str) -> str:
    """剥掉推理块与 markdown 围栅，再取第一个 { 到最后一个 }。

    模型偶尔会在 JSON 前后加解释文字，所以不能直接 json.loads 整个 content。
    """
    cleaned = _FENCE.sub("", _strip_reasoning(text)).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise LLMResponseFormatError(f"模型返回里找不到 JSON 对象：{cleaned[:200]!r}")
    return cleaned[start : end + 1]


class _MalformedSSELine(Exception):
    """内部信号：`data:` 后面不是合法 JSON。调用方计数后继续读下一行。"""


def _sse_event(line: str) -> dict[str, Any] | None:
    """把一行 SSE 解析成事件 dict；不是可用的数据行返回 None。

    容忍这些真实形态：空行/心跳行、`data: [DONE]`、以及个别实现插进来的非 JSON 行
    （后者抛 _MalformedSSELine，由调用方计数——原实现在这里静默 return ""，整条流
    全畸形时一点痕迹都不留）。
    """
    line = line.strip()
    if not line.startswith("data:"):
        return None
    data = line[len("data:") :].strip()
    if not data or data == "[DONE]":
        return None
    try:
        event = json.loads(data)
    except json.JSONDecodeError as exc:
        raise _MalformedSSELine(data[:200]) from exc
    return event if isinstance(event, dict) else None


def _event_delta(event: dict[str, Any]) -> str:
    """取增量文本。

    容忍：只带 finish_reason 而 delta 为空的收尾 chunk、delta.content 为 null、
    choices 为空列表。
    """
    choices = event.get("choices") or []
    if not choices:
        return ""
    delta = choices[0].get("delta") or {}
    return delta.get("content") or ""


# 「输出撞到 token 上限被截断」的 finish_reason 字面量。**用宽松包含匹配**，因为各厂商
# 不统一（下面的依据都是查过文档/源码的，不是猜的）：
#
# - **OpenAI**：`"length"` —— "incomplete model output due to max_tokens parameter"。
# - **MiniMax**：`"length"`。它的 OpenAI 兼容接口文档（platform.minimax.io/docs/
#   api-reference/text-chat-openai）把流式 chunk 的 finish_reason 枚举写成
#   `stop | length`，并注明 `length` = "reached `max_completion_tokens` limit"；
#   原生 text-post 那份也是 `stop | length | tool_calls`。spring-ai 的
#   `MiniMaxApi.ChatCompletionFinishReason` 同样是 STOP/LENGTH/CONTENT_FILTER/TOOL_CALLS。
# - **DeepSeek**：`"length"`（api-docs.deepseek.com 的 create-chat-completion）。
# - **Anthropic 兼容层 / Gemini 原生**：`"max_tokens"` / `"MAX_TOKENS"`。虽然本 provider
#   目前不走那两条，但网关/代理转译时这两个值会原样漏出来，认它零成本。
#
# 匹配用「小写后 substring」而不是精确集合：新厂商大概率还是这几个词的变体
# （`max_output_tokens` / `max_completion_tokens`），而误判的代价只是把一次**本来就
# 不合 schema** 的输出报成截断 —— 提示的动作（调高上限）恰好也是对的。
_TRUNCATED_FINISH_MARKERS = ("length", "max_token", "max_output", "max_completion")


def _finish_reason(event: dict[str, Any]) -> str | None:
    """一个 SSE 事件里的 `choices[0].finish_reason`；没有/为 null 时返回 None。"""
    choices = event.get("choices") or []
    if not choices:
        return None
    reason = choices[0].get("finish_reason")
    return reason if isinstance(reason, str) and reason else None


def _is_truncated_finish(reason: str | None) -> bool:
    if reason is None:
        return False
    lowered = reason.lower()
    return any(marker in lowered for marker in _TRUNCATED_FINISH_MARKERS)


def _business_error(event: dict[str, Any]) -> tuple[Any, str] | None:
    """从一个事件里找业务错误，返回 (错误码, message)；没有就返回 None。

    注意 **status_code == 0 不是错误**：真实的成功 chunk 每一条都带
    `base_resp: {"status_code": 0, "status_msg": ""}`。
    """
    base = event.get("base_resp")
    if isinstance(base, dict):
        code = base.get("status_code")
        if isinstance(code, int) and code != 0:
            return code, str(base.get("status_msg") or base.get("msg") or "(无 message)")
    error = event.get("error")
    # 空 dict / None 不算错误：有些实现在每个 chunk 里都塞一个 error 占位。
    if isinstance(error, dict) and error:
        return (
            error.get("code") or error.get("type") or "(无错误码)",
            str(error.get("message") or "(无 message)"),
        )
    if isinstance(error, str) and error:
        return "(无错误码)", error
    return None


@dataclass(frozen=True)
class LLMUsage:
    """上一次 complete() 底下全部 HTTP 请求的合计用量与耗时。

    None 表示服务端没给这个数；cached_tokens 是 prompt 中命中服务端缓存的部分。
    script/usage.py 的 track_call 在 await complete() 后立即读取，中间没有 await，
    因而并发任务不会插进来。其它时刻读 last_usage 只能得到最后完成的那次调用，
    既不是总量，也未必属于当前集。
    """

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    elapsed_seconds: float = 0.0
    requests: int = 1


def _as_int(value: Any) -> int | None:
    """usage 里的数字偶尔是字符串，也可能整个字段缺失。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _total(values: Iterable[int | None]) -> int | None:
    """没有任何请求报告这个字段时返回 None，而不是伪造的零。"""
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _cached_tokens(usage: dict[str, Any]) -> int | None:
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict) and details.get("cached_tokens") is not None:
        return _as_int(details.get("cached_tokens"))
    return _as_int(usage.get("prompt_cache_hit_tokens"))


@dataclass
class _StreamTally:
    """一次 complete() 期间跨轮累计的「值得报告但不该拿去日志」的现场。

    本项目刻意不引入 logging，所以这些数字只走异常消息（见 _StreamTally.summary
    被当作 complete_with_schema_repair 的 diagnostics 传进去）。
    """

    malformed_lines: int = 0
    transport_retries: int = 0
    requests: int = 0
    usages: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> str:
        notes = []
        if self.malformed_lines:
            notes.append(f"流里跳过了 {self.malformed_lines} 条畸形 data: 行")
        if self.transport_retries:
            notes.append(f"传输层重试 {self.transport_retries} 次")
        return "；".join(notes)

    def to_usage(self, elapsed_seconds: float) -> LLMUsage:
        return LLMUsage(
            prompt_tokens=_total(_as_int(u.get("prompt_tokens")) for u in self.usages),
            completion_tokens=_total(_as_int(u.get("completion_tokens")) for u in self.usages),
            total_tokens=_total(_as_int(u.get("total_tokens")) for u in self.usages),
            cached_tokens=_total(_cached_tokens(u) for u in self.usages),
            elapsed_seconds=elapsed_seconds,
            requests=self.requests,
        )


@runtime_checkable
class LLMProvider(Protocol):
    """两条重载让「传 schema 时返回该 schema 的实例」成为静态可知的事实。

    原来只有一个返回 Any 的签名，于是 single.py 里的 llm_script 毫无类型，
    改错字段名要等运行时才炸。PEP 695 的方法级类型参数（`[T: BaseModel]`）在
    py312 起可用，也避开了 ruff UP047 对旧式 TypeVar 的抱怨。
    """

    @overload
    async def complete(self, system: str, user: str, schema: None = None) -> str: ...

    @overload
    async def complete[T: BaseModel](self, system: str, user: str, schema: type[T]) -> T: ...

    async def complete(
        self, system: str, user: str, schema: type[BaseModel] | None = None
    ) -> Any:
        """schema 非空时返回该 schema 的实例，否则返回纯文本。"""
        ...


_REPAIR_HEADER = (
    "你刚才为一个任务输出了 JSON，但不符合要求的 schema。"
    "任务正文这里**刻意不重复**，你只需要把输出改成合 schema 的样子。"
)

# 正常收尾。FINISH_REASON_UNSPECIFIED 也放行：某些代理/旧版本会回这个值，把它当错误
# 会把本来能用的输出打死。
_GEMINI_OK_FINISH_REASONS = frozenset({"STOP", "FINISH_REASON_UNSPECIFIED"})
_GEMINI_SAFETY_FINISH_REASONS = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"}
)


def _enum_name(value: Any) -> str:
    """真实 SDK 给的是 types.FinishReason 枚举，测试与某些代理给的是裸字符串。"""
    if value is None:
        return ""
    return str(getattr(value, "name", None) or value)


def _check_gemini_finish(response: Any) -> None:
    """显式检查 finish_reason，不合格就抛一句能照着做的中文错误。

    用 getattr 逐层探测而不是直接 response.candidates[0].finish_reason：这个函数要能
    在「假 response 只有 text/parsed 两个属性」时安静放行，否则每个测试替身都得把
    SDK 的整棵响应树补全。
    """
    candidates = getattr(response, "candidates", None)
    if not candidates:
        feedback = getattr(response, "prompt_feedback", None)
        block = _enum_name(getattr(feedback, "block_reason", None))
        if block:
            raise LLMFinishReasonError(
                f"Gemini 直接拒绝了这次请求：prompt 被安全策略拦下（block_reason={block}），"
                "一个候选输出都没返回。请检查提示词与字幕正文里是否有触发安全策略的内容。"
            )
        return
    reason = _enum_name(getattr(candidates[0], "finish_reason", None))
    if not reason or reason in _GEMINI_OK_FINISH_REASONS:
        return
    if reason == "MAX_TOKENS":
        raise LLMFinishReasonError(
            "Gemini 的输出撞到了模型的输出上限，被截断了（finish_reason=MAX_TOKENS）。"
            "一份完整剧本 JSON 很长，请在 project.yaml 里调高 llm.max_output_tokens，"
            "或者把 target_seconds 调小让剧本本身变短。"
        )
    if reason in _GEMINI_SAFETY_FINISH_REASONS:
        raise LLMFinishReasonError(
            f"Gemini 的输出被安全策略拦下了（finish_reason={reason}），没有可用内容。"
            "请检查提示词与字幕正文里是否有触发安全策略的内容。"
        )
    raise LLMFinishReasonError(
        f"Gemini 异常终止了生成（finish_reason={reason}），没有可用输出。"
    )


def _gemini_retry_after(error: Any) -> float | None:
    """从 SDK 保留的原始响应里读取 Retry-After（httpx/aiohttp 均可）。"""
    headers = getattr(getattr(error, "response", None), "headers", None)
    if headers is None:
        return None
    try:
        return _parse_retry_after(headers.get("retry-after"))
    except (AttributeError, TypeError):
        return None


def _gemini_http_error(error: Any, model: str) -> LLMHTTPError:
    """把 google-genai 的 APIError 转成 CLI 可展示的错误，保留响应摘要。"""
    details = getattr(error, "details", None)
    body = (
        str(getattr(error, "message", None) or error)
        if details is None
        else json.dumps(details, ensure_ascii=False, default=str)
    )
    return LLMHTTPError(
        status_code=int(getattr(error, "code", 0) or 0),
        body=body,
        url=f"Gemini {model}",
        retry_after=_gemini_retry_after(error),
    )


class GeminiProvider:
    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.6-flash",
        *,
        max_attempts: int = DEFAULT_LLM.max_attempts,
        transport_max_attempts: int = DEFAULT_LLM.transport_max_attempts,
        temperature: float | None = DEFAULT_LLM.temperature,
        max_output_tokens: int | None = DEFAULT_LLM.max_output_tokens,
    ):
        from google import genai
        from google.genai import types

        self.model = model
        self.max_attempts = max_attempts
        self.transport_max_attempts = transport_max_attempts
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.last_usage: LLMUsage | None = None
        # SDK 的 aiohttp 路径在 tenacity 的 attempts=1 *内部*仍会对连接错误
        # sleep(1..10s) 并重发一次。传自持有的 httpx.AsyncClient 禁用 aiohttp
        # 路径，同时保留 httpx 默认的环境代理；外层次数才是实际 HTTP 请求上限。
        self._httpx_client = httpx.AsyncClient()
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(httpx_async_client=self._httpx_client),
        )

    async def aclose(self) -> None:
        """显式关闭 SDK 的 async 连接池（CLI 会在流水线结束时调用）。"""
        await self._client.aio.aclose()
        await self._httpx_client.aclose()

    async def _generate(
        self, system: str, contents: str, schema: type[BaseModel] | None, tally: _StreamTally
    ) -> Any:
        from google.genai import types

        # temperature / max_output_tokens 传 None 就是 GenerateContentConfig 自己的
        # 「不设置」默认值，所以这里无条件传，不用像 OpenAI 兼容那边那样挑着塞。
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json" if schema else None,
            response_schema=schema,
            temperature=self.temperature,
            max_output_tokens=self.max_output_tokens,
        )
        tally.requests += 1
        response = await self._client.aio.models.generate_content(
            model=self.model, contents=contents, config=config
        )
        meta = getattr(response, "usage_metadata", None)
        if meta is not None:
            tally.usages.append(
                {
                    "prompt_tokens": getattr(meta, "prompt_token_count", None),
                    "completion_tokens": getattr(meta, "candidates_token_count", None),
                    "total_tokens": getattr(meta, "total_token_count", None),
                    "prompt_tokens_details": {
                        "cached_tokens": getattr(meta, "cached_content_token_count", None)
                    },
                }
            )
        return response

    async def _generate_with_retries(
        self,
        system: str,
        contents: str,
        schema: type[BaseModel] | None,
        tally: _StreamTally,
    ) -> Any:
        """429/5xx 和连接类异常走传输退避；其他 APIError 立即抛出。"""
        from google.genai import errors as genai_errors

        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._generate(system, contents, schema, tally)
            except genai_errors.APIError as exc:
                cause: BaseException = exc
                http_error = _gemini_http_error(exc, self.model)
                error: Exception = http_error
                retryable = http_error.status_code == 429 or 500 <= http_error.status_code <= 599
                retry_after = http_error.retry_after
            except _GEMINI_TRANSPORT_ERRORS as exc:
                cause = exc
                error = exc
                retryable = True
                retry_after = None
            if not retryable or attempt >= self.transport_max_attempts:
                raise self._exhausted(error, attempt) from cause
            tally.transport_retries += 1
            await _sleep(_backoff_delay(attempt, retry_after))

    def _exhausted(self, error: Exception, attempt: int) -> LLMError:
        if isinstance(error, LLMHTTPError):
            return LLMHTTPError(
                status_code=error.status_code,
                body=error.body,
                url=error.url,
                retry_after=error.retry_after,
                attempts=attempt,
            )
        detail = str(error) or type(error).__name__
        return LLMTransportError(
            f"连接 Gemini 接口失败，已尝试 {attempt} 次仍不通"
            f"（model={self.model}）：{type(error).__name__}: {detail}"
        )

    async def _generate_checked(
        self, system: str, contents: str, schema: type[BaseModel] | None, tally: _StreamTally
    ) -> Any:
        response = await self._generate_with_retries(system, contents, schema, tally)
        _check_gemini_finish(response)
        return response

    def _repair_contents(self, schema: type[BaseModel], repair: RepairContext) -> str:
        return (
            f"{_REPAIR_HEADER}\n\n"
            "## 输出 JSON Schema（必须严格遵守）\n\n"
            f"```json\n{_schema_spec(schema)}\n```\n\n"
            "## 上一轮的输出\n\n"
            f"{repair.bad_output}\n\n"
            "## 校验报错\n\n"
            f"{repair.error}\n\n"
            "只输出修正后的完整 JSON 对象，不要解释，不要加 markdown 围栅。"
        )

    @overload
    async def complete(self, system: str, user: str, schema: None = None) -> str: ...

    @overload
    async def complete[T: BaseModel](self, system: str, user: str, schema: type[T]) -> T: ...

    async def complete(
        self, system: str, user: str, schema: type[BaseModel] | None = None
    ) -> Any:
        tally = _StreamTally()
        started = time.monotonic()
        try:
            if schema is None:
                response = await self._generate_checked(system, user, None, tally)
                return response.text

            async def send(repair: RepairContext | None) -> str:
                contents = (
                    user if repair is None else self._repair_contents(schema, repair)
                )
                response = await self._generate_checked(system, contents, schema, tally)
                text = response.text
                if text is None:
                    raise LLMResponseFormatError(
                        "Gemini 一个字都没返回（response.text is None），没有可校验的内容。"
                    )
                return text

            return await complete_with_schema_repair(
                send,
                schema,
                max_attempts=self.max_attempts,
                label=type(self).__name__,
                diagnostics=tally.summary,
            )
        finally:
            self.last_usage = tally.to_usage(time.monotonic() - started)


class OpenAICompatibleProvider:
    """通用 OpenAI 兼容 provider：走 chat/completions 流式接口，
    schema 统一写进 prompt 文本（不依赖 response_format=json_schema），
    用 pydantic 校验 + 报错重试。"""

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str,
        *,
        max_attempts: int = DEFAULT_LLM.max_attempts,
        transport_max_attempts: int = DEFAULT_LLM.transport_max_attempts,
        timeout_seconds: float = DEFAULT_LLM.timeout_seconds,
        read_timeout_seconds: float = DEFAULT_LLM.read_timeout_seconds,
        total_timeout_seconds: float = DEFAULT_LLM.total_timeout_seconds,
        temperature: float | None = DEFAULT_LLM.temperature,
        max_output_tokens: int | None = DEFAULT_LLM.max_output_tokens,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.max_attempts = max_attempts
        self.transport_max_attempts = transport_max_attempts
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.last_usage: LLMUsage | None = None
        self._api_key = api_key
        self._total_timeout_seconds = total_timeout_seconds
        # read 是**相邻两个 chunk 之间**最多等多久，不是整段生成时长——流式下每个
        # SSE chunk 都会刷新读活性，所以给它一个有限上限并不会误杀「思考了 9 分钟
        # 才吐完」的长请求，只会杀掉「吐了首字节之后 stall」的死流。原来这里是
        # read=None，等于把 chunk 间隔的活性检测整个关掉，一旦 stall 就永久挂着。
        self._timeout = httpx.Timeout(
            connect=CONNECT_TIMEOUT_SECONDS,
            read=read_timeout_seconds,
            write=timeout_seconds,
            pool=POOL_TIMEOUT_SECONDS,
        )
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        """provider 持有 client，生命周期跟 provider 一致。

        原实现每次 complete 都 `async with httpx.AsyncClient(...)`，于是同一次
        script 阶段的每一轮重试都要重做一遍 TLS 握手，批量模式下 10 集就是 10 份。
        """
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    async def aclose(self) -> None:
        """关掉持有的连接池。cli.py 在 run_pipeline 之后调它。幂等。"""
        client, self._client = self._client, None
        if client is not None and not client.is_closed:
            await client.aclose()

    def _extra_payload_fields(self) -> dict[str, Any]:
        """子类可覆写，往请求体里加自己专属的字段（比如 MiniMax 的 thinking）。"""
        return {}

    def _schema_prompt(self, user: str, schema: type[BaseModel]) -> str:
        return (
            f"{user}\n\n"
            "## 输出 JSON Schema（必须严格遵守）\n\n"
            f"```json\n{_schema_spec(schema)}\n```\n\n"
            "只输出符合上面 schema 的 JSON 对象本身。字段名一个字都不能改，"
            "不要在外面再套一层包裹对象，不要加解释文字，不要加 markdown 围栅。"
        )

    def _repair_messages(
        self, system: str, schema: type[BaseModel], repair: RepairContext
    ) -> list[dict[str, str]]:
        """纠错轮的 messages。形状跟原来一样是「system + user + assistant + user」，
        差别只在 **messages[1] 不再是首轮那份 ~35k 字符的正文**，而是一段只含 schema
        的提醒。原实现把首轮 messages 原地 append，于是第 3 次请求 ≈ 完整 prompt +
        2 份坏输出，纠错轮的 token 成本接近翻倍。
        """
        return [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": (
                    f"{_REPAIR_HEADER}\n\n"
                    "## 输出 JSON Schema（必须严格遵守）\n\n"
                    f"```json\n{_schema_spec(schema)}\n```"
                ),
            },
            {"role": "assistant", "content": repair.bad_output},
            {
                "role": "user",
                "content": (
                    "上面的输出不符合 schema，校验报错如下。"
                    "请只输出修正后的完整 JSON 对象，不要解释。\n\n"
                    f"{repair.error}"
                ),
            },
        ]

    def _payload(
        self, messages: list[dict[str, str]], *, json_mode: bool
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            **self._extra_payload_fields(),
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        # None = 不塞这个字段，用服务端自己的默认值（保持接线前的行为逐字节不变）。
        # 特别是 max_tokens：payload 原先根本不带它，长剧本可能被服务端的默认输出
        # 上限静默截断，而截断的 JSON 只会表现成一句「不合 schema」。
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_output_tokens is not None:
            payload["max_tokens"] = self.max_output_tokens
        return payload

    @property
    def _endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"

    async def _stream_once(self, payload: dict[str, Any], tally: _StreamTally) -> str:
        """发一次流式请求，把所有 delta.content 拼成完整文本。

        整次请求外面套一个 asyncio.timeout：read 只管**相邻两个 chunk**的间隔，
        「每 100 秒吐一个字节」这种半死不活的流照样能挂到天荒地老，所以还要一个
        整体截止。
        """
        parts: list[str] = []
        finish_reason: str | None = None
        stream_usage: dict[str, Any] | None = None
        tally.requests += 1
        try:
            async with asyncio.timeout(self._total_timeout_seconds):
                async with self._get_client().stream(
                    "POST",
                    self._endpoint,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=payload,
                ) as response:
                    if response.is_error:
                        # 流式响应在读 body 之前拿不到错误体，必须先 aread。
                        body = (await response.aread()).decode("utf-8", "replace")
                        raise LLMHTTPError(
                            status_code=response.status_code,
                            body=body,
                            url=self._endpoint,
                            retry_after=_parse_retry_after(
                                response.headers.get("retry-after")
                            ),
                        )
                    async for line in response.aiter_lines():
                        try:
                            event = _sse_event(line)
                        except _MalformedSSELine:
                            tally.malformed_lines += 1
                            continue
                        if event is None:
                            continue
                        business = _business_error(event)
                        if business is not None:
                            code, message = business
                            raise LLMBusinessError(code=code, message=message)
                        if isinstance(event.get("usage"), dict):
                            # 个别实现每个 chunk 都报累计值，一条流只留最后一个。
                            stream_usage = event["usage"]
                        # 最后一个非空的赢：收尾 chunk 带 finish_reason 而 delta 为空，
                        # 而个别实现会在**每个** chunk 上带一个 null。
                        finish_reason = _finish_reason(event) or finish_reason
                        parts.append(_event_delta(event))
        except TimeoutError as exc:
            # asyncio.timeout 到点抛的是内置 TimeoutError（httpx 自己的超时是
            # httpx.TimeoutException，两者没有继承关系，不会互相误吞）。
            raise LLMTransportError(
                f"一次 LLM 请求超过了总时长上限 {self._total_timeout_seconds} 秒"
                f"（{self._endpoint}）。确实需要更久的话调高 llm.total_timeout_seconds。"
            ) from exc
        finally:
            # 流中已收到的累计用量在后续业务报错、断流或超时时仍然有效；每条流只记一次。
            if stream_usage is not None:
                tally.usages.append(stream_usage)
        # 判在读完整条流之后：这样 `parts` 已经收全，报错里能带上「收到多少字符」。
        if _is_truncated_finish(finish_reason):
            raise LLMFinishReasonError(
                f"模型的输出撞到了 token 上限，被截断了"
                f"（finish_reason={finish_reason!r}，已收到 {len(''.join(parts))} 字符）。"
                "一份完整剧本 JSON 很长，请在 project.yaml 里调高 llm.max_output_tokens"
                "（没配过的话它就是服务端自己的默认上限，配一个更大的值），"
                "或者把 target_seconds 调小让剧本本身变短。"
            )
        return "".join(parts)

    async def _stream_with_retries(
        self, payload: dict[str, Any], tally: _StreamTally
    ) -> str:
        """在 _stream_once 外面套传输层重试。

        **跟 schema 修复重试分开计数**：原实现只有一个 3 次的循环、且只覆盖 schema
        校验失败，_stream_once 抛的 HTTPStatusError(429/5xx) / ConnectError /
        ReadTimeout / RemoteProtocolError 全部在 try 之外，直接冲出循环，传输层等于
        零重试零退避——一个 429 就把整集的 script 阶段打死。
        """
        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._stream_once(payload, tally)
            except LLMHTTPError as exc:
                retryable = exc.status_code in RETRYABLE_STATUS_CODES
                retry_after = exc.retry_after
                error: Exception = exc
            except LLMBusinessError as exc:
                # 限流码值得等一等；余额不足/参数错重试是纯浪费。
                retryable = exc.code in RETRYABLE_BUSINESS_CODES
                retry_after = None
                error = exc
            except _RETRYABLE_TRANSPORT_ERRORS as exc:
                retryable = True
                retry_after = None
                error = exc
            if not retryable or attempt >= self.transport_max_attempts:
                raise self._exhausted(error, attempt) from error
            tally.transport_retries += 1
            await _sleep(_backoff_delay(attempt, retry_after))

    def _exhausted(self, error: Exception, attempt: int) -> LLMError:
        """把最后一次失败翻译成带现场的 LLMError。

        httpx 的传输类异常必须包一层：它们的 str() 经常是空串（ReadTimeout('')），
        而且不在 cli.py 那张「已经自带一句人话」的表所覆盖的语义里。
        """
        if isinstance(error, LLMHTTPError):
            return LLMHTTPError(
                status_code=error.status_code,
                body=error.body,
                url=error.url,
                retry_after=error.retry_after,
                attempts=attempt,
            )
        if isinstance(error, LLMBusinessError):
            return LLMBusinessError(
                code=error.code, message=error.message, attempts=attempt
            )
        detail = str(error) or type(error).__name__
        return LLMTransportError(
            f"连接 LLM 接口失败，已尝试 {attempt} 次仍不通"
            f"（{self._endpoint}）：{type(error).__name__}: {detail}"
        )

    @overload
    async def complete(self, system: str, user: str, schema: None = None) -> str: ...

    @overload
    async def complete[T: BaseModel](self, system: str, user: str, schema: type[T]) -> T: ...

    async def complete(
        self, system: str, user: str, schema: type[BaseModel] | None = None
    ) -> Any:
        tally = _StreamTally()
        started = time.monotonic()
        try:
            if schema is None:
                messages = [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ]
                text = await self._stream_with_retries(
                    self._payload(messages, json_mode=False), tally
                )
                return _strip_reasoning(text)

            first = [
                {"role": "system", "content": system},
                {"role": "user", "content": self._schema_prompt(user, schema)},
            ]

            async def send(repair: RepairContext | None) -> str:
                messages = (
                    first
                    if repair is None
                    else self._repair_messages(system, schema, repair)
                )
                return await self._stream_with_retries(
                    self._payload(messages, json_mode=True), tally
                )

            return await complete_with_schema_repair(
                send,
                schema,
                max_attempts=self.max_attempts,
                label=type(self).__name__,
                diagnostics=tally.summary,
            )
        finally:
            # 失败路径也记：「白烧了多少 token」正是这时候最想知道的数。
            self.last_usage = tally.to_usage(time.monotonic() - started)


class MiniMaxProvider(OpenAICompatibleProvider):
    """MiniMax 的 OpenAI 兼容接口。

    与 GeminiProvider 的关键差别：MiniMax 接受 response_format=json_schema 却完全
    不执行它（实测传严格嵌套 schema 后，返回的字段名全是模型自己编的），所以 schema
    只能写进提示词正文，再靠 pydantic 校验 + 带着报错重试来兜住。
    """

    def __init__(
        self,
        api_key: str,
        model: str = "MiniMax-M3",
        base_url: str = MINIMAX_BASE_URL,
        thinking: str = "disabled",
        **kwargs: Any,
    ) -> None:
        # kwargs 原样转给基类（max_attempts / transport_max_attempts / 三个超时）。
        # 这里刻意不逐个重列：本类跟基类的唯一差别就是 thinking 这一个字段，重列 5 个
        # 参数只会多出一处随基类演进而漂移的拷贝。
        super().__init__(api_key=api_key, model=model, base_url=base_url, **kwargs)
        self.thinking = thinking

    def _extra_payload_fields(self) -> dict[str, Any]:
        return {"thinking": {"type": self.thinking}}


class OpenAIResponsesProvider(OpenAICompatibleProvider):
    """独立审稿器专用的 OpenAI Responses API adapter。

    与现有 chat/completions provider 分开实现，避免改变 MiniMax 或默认 OpenAI-compatible
    调用的请求形态。保留共同的 client 生命周期、超时、传输重试与用量接口。
    """

    @property
    def _endpoint(self) -> str:
        return f"{self.base_url}/responses"

    @staticmethod
    def _strict_schema(schema: type[BaseModel]) -> dict[str, Any]:
        document = schema.model_json_schema()

        def normalize(node: Any) -> None:
            if isinstance(node, list):
                for child in node:
                    normalize(child)
            elif isinstance(node, dict):
                node.pop("default", None)
                if "prefixItems" in node:
                    # Responses requires homogeneous array items. Retain tuple
                    # length here; Pydantic still enforces positional types locally.
                    node["items"] = {"anyOf": node.pop("prefixItems")}
                if node.get("type") == "object" and "properties" in node:
                    node["additionalProperties"] = False
                    node["required"] = list(node["properties"])
                for child in node.values():
                    normalize(child)

        normalize(document)
        return document

    def _responses_payload(
        self,
        system: str,
        user: str,
        schema: type[BaseModel] | None,
        repair: RepairContext | None,
    ) -> dict[str, Any]:
        instructions = system
        input_text = user
        if repair is not None:
            instructions = (
                f"{system}\n\n{_REPAIR_HEADER}\n"
                f"输出必须符合以下 JSON Schema：\n{_schema_spec(schema)}"
            )
            input_text = (
                f"上一次输出：\n{repair.bad_output}\n\n"
                f"校验错误：\n{repair.error}\n\n"
                "请只输出修正后的完整 JSON 对象，不要解释。"
            )
        payload: dict[str, Any] = {
            "model": self.model,
            "instructions": instructions,
            "input": input_text,
            "stream": True,
        }
        if schema is not None:
            payload["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": schema.__name__,
                    "strict": True,
                    "schema": self._strict_schema(schema),
                }
            }
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_output_tokens is not None:
            payload["max_output_tokens"] = self.max_output_tokens
        return payload

    @staticmethod
    def _responses_usage(response: Any) -> dict[str, Any] | None:
        usage = response.get("usage") if isinstance(response, dict) else None
        if not isinstance(usage, dict):
            return None
        details = usage.get("input_tokens_details")
        return {
            "prompt_tokens": usage.get("input_tokens"),
            "completion_tokens": usage.get("output_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "prompt_tokens_details": details,
        }

    async def _responses_stream_once(
        self, payload: dict[str, Any], tally: _StreamTally
    ) -> str:
        parts: list[str] = []
        event_name = ""
        completed = False
        tally.requests += 1
        try:
            async with asyncio.timeout(self._total_timeout_seconds):
                async with self._get_client().stream(
                    "POST", self._endpoint,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=payload,
                ) as response:
                    if response.is_error:
                        body = (await response.aread()).decode("utf-8", "replace")
                        raise LLMHTTPError(
                            status_code=response.status_code,
                            body=body,
                            url=self._endpoint,
                            retry_after=_parse_retry_after(response.headers.get("retry-after")),
                        )
                    async for line in response.aiter_lines():
                        if line.startswith("event:"):
                            event_name = line[len("event:"):].strip()
                            continue
                        if not line.startswith("data:"):
                            continue
                        data = line[len("data:"):].strip()
                        if not data or data == "[DONE]":
                            continue
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            tally.malformed_lines += 1
                            continue
                        if not isinstance(event, dict):
                            tally.malformed_lines += 1
                            continue
                        event_type = event.get("type") or event_name
                        if event_type == "response.output_text.delta":
                            delta = event.get("delta")
                            if isinstance(delta, str):
                                parts.append(delta)
                        elif event_type == "response.completed":
                            completed = True
                            usage = self._responses_usage(event.get("response"))
                            if usage is not None:
                                tally.usages.append(usage)
                        elif event_type in {
                            "response.incomplete", "response.refusal.delta",
                            "response.refusal.done",
                        }:
                            usage = self._responses_usage(event.get("response"))
                            if usage is not None:
                                tally.usages.append(usage)
                            raise LLMFinishReasonError(
                                f"Responses 输出不可用（{event_type}）；请检查输出额度或拒绝原因。"
                            )
                        elif event_type in {"response.failed", "error"}:
                            response_body = event.get("response")
                            response_error = (
                                response_body.get("error")
                                if isinstance(response_body, dict)
                                else None
                            )
                            error = event.get("error") or response_error
                            if isinstance(error, dict):
                                raise LLMBusinessError(
                                    code=(error.get("code") or error.get("type")
                                          or "response_failed"),
                                    message=str(error.get("message") or "Responses 请求失败"),
                                )
                            raise LLMBusinessError(
                                code="response_failed", message="Responses 请求失败"
                            )
                        event_name = ""
        except TimeoutError as exc:
            raise LLMTransportError(
                f"一次 LLM 请求超过了总时长上限 {self._total_timeout_seconds} 秒"
                f"（{self._endpoint}）。"
            ) from exc
        if not completed:
            raise LLMFinishReasonError("Responses 流未收到 response.completed，输出未确认完整。")
        return "".join(parts)

    async def _responses_with_retries(
        self, payload: dict[str, Any], tally: _StreamTally
    ) -> str:
        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._responses_stream_once(payload, tally)
            except LLMHTTPError as exc:
                retryable = exc.status_code in RETRYABLE_STATUS_CODES
                retry_after = exc.retry_after
                error: Exception = exc
            except LLMBusinessError as exc:
                retryable = exc.code in RETRYABLE_BUSINESS_CODES
                retry_after = None
                error = exc
            except _RETRYABLE_TRANSPORT_ERRORS as exc:
                retryable = True
                retry_after = None
                error = exc
            if not retryable or attempt >= self.transport_max_attempts:
                raise self._exhausted(error, attempt) from error
            tally.transport_retries += 1
            await _sleep(_backoff_delay(attempt, retry_after))

    @overload
    async def complete(self, system: str, user: str, schema: None = None) -> str: ...

    @overload
    async def complete[T: BaseModel](self, system: str, user: str, schema: type[T]) -> T: ...

    async def complete(
        self, system: str, user: str, schema: type[BaseModel] | None = None
    ) -> Any:
        tally = _StreamTally()
        started = time.monotonic()
        try:
            if schema is None:
                text = await self._responses_with_retries(
                    self._responses_payload(system, user, None, None), tally
                )
                return _strip_reasoning(text)

            async def send(repair: RepairContext | None) -> str:
                payload = self._responses_payload(system, user, schema, repair)
                return await self._responses_with_retries(payload, tally)

            return await complete_with_schema_repair(
                send, schema, max_attempts=self.max_attempts,
                label=type(self).__name__, diagnostics=tally.summary,
            )
        finally:
            self.last_usage = tally.to_usage(time.monotonic() - started)


def _transport_kwargs(cfg: ProviderConfig) -> dict[str, Any]:
    """LLMConfig -> OpenAICompatibleProvider 的传输层参数。

    超时的最终映射（刻意**不**把 timeout_seconds 当成单一整体超时塞进
    httpx.Timeout(timeout_seconds)——那会让 read 从「无上限」一步跳到 120 秒，
    是一个没人声明过的行为变更）：

    - timeout_seconds        -> httpx.Timeout(write=...)   逐字对齐它原本的出处
    - read_timeout_seconds   -> httpx.Timeout(read=...)    chunk 间隔上限
    - total_timeout_seconds  -> asyncio.timeout(...)       一次请求的总截止
    - connect / pool 不可配，见 CONNECT_TIMEOUT_SECONDS / POOL_TIMEOUT_SECONDS
    """
    return {
        "temperature": cfg.temperature,
        "max_output_tokens": cfg.max_output_tokens,
        "max_attempts": cfg.max_attempts,
        "transport_max_attempts": cfg.transport_max_attempts,
        "timeout_seconds": cfg.timeout_seconds,
        "read_timeout_seconds": cfg.read_timeout_seconds,
        "total_timeout_seconds": cfg.total_timeout_seconds,
    }


def build_provider(cfg: ProviderConfig, settings: Settings) -> LLMProvider:
    """Settings 里的 API key 是 SecretStr（防止误打进日志），
    交给各 provider 前在这里统一 get_secret_value() 取明文。
    """
    if cfg.provider == "gemini":
        if not settings.gemini_api_key:
            raise LLMConfigurationError(
                "缺少 Gemini API key，请设置环境变量 TENMIN_GEMINI_API_KEY"
            )
        return GeminiProvider(
            api_key=settings.gemini_api_key.get_secret_value(),
            model=cfg.model,
            max_attempts=cfg.max_attempts,
            transport_max_attempts=cfg.transport_max_attempts,
            temperature=cfg.temperature,
            max_output_tokens=cfg.max_output_tokens,
        )
    if cfg.provider == "minimax":
        if not settings.minimax_api_key:
            raise LLMConfigurationError(
                "缺少 MiniMax API key，请设置环境变量 TENMIN_MINIMAX_API_KEY"
            )
        return MiniMaxProvider(
            api_key=settings.minimax_api_key.get_secret_value(),
            model=cfg.model,
            base_url=cfg.base_url or MINIMAX_BASE_URL,
            thinking=cfg.thinking,
            **_transport_kwargs(cfg),
        )
    if cfg.provider == "openai_compatible":
        if not settings.openai_compatible_api_key:
            raise LLMConfigurationError(
                "缺少 API key，请设置环境变量 TENMIN_OPENAI_COMPATIBLE_API_KEY"
            )
        if not cfg.base_url:
            raise ValueError(
                "openai_compatible provider 必须在 project.yaml 里配置 llm.base_url"
            )
        return OpenAICompatibleProvider(
            api_key=settings.openai_compatible_api_key.get_secret_value(),
            model=cfg.model,
            base_url=cfg.base_url,
            **_transport_kwargs(cfg),
        )

    raise ValueError(f"不支持的 LLM provider：{cfg.provider}")


def build_reviewer_provider(cfg: ReviewerConfig, settings: Settings) -> LLMProvider:
    """构造独立审稿器；Responses 路由不暴露给主生成 provider。"""
    if cfg.api_type == "responses":
        if cfg.provider != "openai_compatible":
            raise ValueError("Responses API 仅支持 openai_compatible 独立审稿器")
        if not settings.openai_compatible_api_key:
            raise LLMConfigurationError(
                "缺少 API key，请设置环境变量 TENMIN_OPENAI_COMPATIBLE_API_KEY"
            )
        if not cfg.base_url:
            raise ValueError(
                "openai_compatible reviewer 必须配置 factual_reviewer.base_url"
            )
        return OpenAIResponsesProvider(
            api_key=settings.openai_compatible_api_key.get_secret_value(),
            model=cfg.model,
            base_url=cfg.base_url,
            **_transport_kwargs(cfg),
        )
    return build_provider(cfg, settings)
