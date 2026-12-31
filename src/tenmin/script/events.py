"""整集候选事件。模型只选对白位置，程序负责定位和回填证据。"""

import hashlib
import json
from collections.abc import Sequence
from typing import Annotated

from pydantic import BaseModel, Field, SkipValidation, StringConstraints, ValidationError

from tenmin.character_graph.context import CharacterContext
from tenmin.models import SPEECH_KINDS, DialogueLine, DialogueTrack
from tenmin.script.llm import LLMError
from tenmin.timecode import format_timestamp

SYSTEM = """通读整集字幕，按本集叙事重点选通常 10–15 个不重复的事件，可以更少。
关注目标和变化、因果和反转、线索回收、情绪和观赏性。允许未解决的悬念。
对白是素材。内心独白不等于公开发言，标有（推测）的说话人未经确认；人物资料只作背景。
不要凭台词推断表情、动作或画面。拿不准的归属或推断标 uncertain=true，说明疑点。
用简体中文写标题 title、类型 type、铺垫 setup、结果 payoff（可写未解）、价值 why。
score 为综合剧情价值，hook 为悬念吸引力，独立打 0–10 分，不按无字幕时长或时间分布打分。
ids 引用 1–5 个不同的对白位置，key 是其中最关键的一个位置；不要返回时间或另编台词。"""


class EventError(LLMError):
    """事件提取或输出校验失败。"""


Score = Annotated[float, Field(strict=True, ge=0, le=10, allow_inf_nan=False)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Candidate(BaseModel, strict=True):
    title: Text
    type: Text
    setup: str
    payoff: str
    why: Text
    uncertain: bool
    score: Score
    hook: Score
    ids: list[int] = Field(min_length=1, max_length=5)
    key: int


class EventReply(BaseModel):
    # 保留完整生成 schema，逐项校验以免一条坏引用连累整集。
    events: list[SkipValidation[Candidate]]


class Evidence(BaseModel, strict=True, extra='forbid'):
    position: int
    idx: int
    text: str
    start: float
    end: float


class Event(Candidate, extra='forbid'):
    id: str
    evidence: list[Evidence]
    key_timestamp: float


def dialogue(track: DialogueTrack) -> dict[int, DialogueLine]:
    ranges = (track.op_range, track.ed_range, track.preview_range, *track.exclude_ranges)
    selected = {}
    for i, line in enumerate(track.lines, 1):
        if line.kind not in SPEECH_KINDS or line.suspect or not line.text.strip():
            continue
        mid = (line.start + line.end) / 2
        if not any(r and r[0] <= mid < r[1] for r in ranges):
            selected[i] = line
    return selected


def prompt(episode: int, lines: dict[int, DialogueLine], glossary: dict[str, str],
           aliases: dict[str, list[str]], context: CharacterContext | None) -> str:
    return '\n'.join([
        f'集数：第 {episode} 集', context.prompt_block if context else '',
        '术语：' + json.dumps(glossary, ensure_ascii=False, sort_keys=True),
        '别名：' + json.dumps(aliases, ensure_ascii=False, sort_keys=True),
        '位置 | 起止秒 | 类别 | 说话人 | 原文',
        *(f'{i} | {line.start}–{line.end} | '
          f'{"内心独白" if line.kind == "monologue" else "对白"} | '
          f'{line.speaker or "未知"} | {line.text}' for i, line in lines.items()),
    ])


def bind(row: Candidate, episode: int, lines: dict[int, DialogueLine]) -> Event:
    if (row.key not in row.ids or len(set(row.ids)) != len(row.ids)
            or not all(i in lines for i in row.ids)):
        raise EventError('引用位置无效、重复或缺少关键位置')
    key = lines[row.key]
    digest = hashlib.sha256(key.text.encode()).hexdigest()[:12]
    evidence = [Evidence(position=i, idx=lines[i].idx, text=lines[i].text,
                         start=lines[i].start, end=lines[i].end) for i in row.ids]
    return Event(**row.model_dump(), id=f'E{episode:02d}-{row.key}-{digest}',
                 evidence=evidence, key_timestamp=key.start)


def collect(reply: EventReply, episode: int, lines: dict[int, DialogueLine],
            warnings: list[str]) -> list[Event]:
    best: dict[int, Event] = {}
    for n, raw in enumerate(reply.events, 1):
        try:
            event = bind(Candidate.model_validate(raw), episode, lines)
        except (ValidationError, EventError) as exc:
            warnings.append(f'事件第 {n} 项已忽略：{exc}')
            continue
        previous = best.get(event.key)
        if previous is None or previous.score < event.score:
            best[event.key] = event
    if reply.events and not best:
        raise EventError(f'所有候选事件均无效：{warnings[0]}')
    return sorted(best.values(), key=lambda e: -e.score)


def format_events(events: Sequence[Event], track: DialogueTrack) -> str:
    rows = []
    for event in events:
        line = track.lines[event.key - 1]
        rows.append(
            f'{event.id} {event.title}（{event.type}）score={event.score:g} hook={event.hook:g}'
            f'{" [存疑，请核实]" if event.uncertain else ""}：{event.setup} → {event.payoff}；'
            f'{event.why}。关键台词 idx={line.idx} {format_timestamp(line.start)}「{line.text}」'
        )
    return '\n'.join(rows)
