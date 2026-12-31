"""逐集机器事件缓存与只读人工评分。"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter, ValidationError

from tenmin import atomic
from tenmin.character_graph.context import CharacterContext
from tenmin.config import LLMConfig
from tenmin.models import DialogueLine, DialogueTrack
from tenmin.script.events import (
    SYSTEM,
    Candidate,
    Event,
    EventError,
    EventReply,
    Score,
    bind,
    collect,
    dialogue,
    prompt,
)
from tenmin.script.llm import LLMError, LLMProvider
from tenmin.script.usage import UsageRecord, track_call


@dataclass
class EventResult:
    events: list[Event]
    warnings: list[str]
    cached: bool


class _Cache(BaseModel, strict=True, extra='forbid'):
    version: Literal[1]
    episode: int
    digest: str
    events: list[Event]
    events_sha256: str


def _digest(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def _checksum(events: list[Event]) -> str:
    return _digest([event.model_dump() for event in events])


def _load(
    path: Path, episode: int, digest: str, lines: dict[int, DialogueLine],
) -> list[Event] | None:
    try:
        cache = _Cache.model_validate_json(path.read_bytes())
        if cache.episode != episode or cache.digest != digest:
            return None
        events = cache.events
        if cache.events_sha256 != _checksum(events):
            return None
        if len({e.key for e in events}) != len(events) or events != sorted(
            events, key=lambda e: -e.score
        ):
            return None
        for event in events:
            row = Candidate.model_validate(event.model_dump())
            if bind(row, episode, lines) != event:
                return None
        return events
    except (FileNotFoundError, ValidationError, EventError):
        return None


_score = TypeAdapter(Score)


def _apply(path: Path, events: list[Event], warnings: list[str]) -> list[Event]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return events
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = None
    if not isinstance(data, dict):
        warnings.append(f'{path.name} 格式错误，已忽略')
        return events
    by_id = {event.id: event for event in events}
    for name, changes in data.items():
        if name not in by_id:
            warnings.append(f'未知事件 ID {name}，已忽略')
            continue
        if not isinstance(changes, dict) or not changes:
            warnings.append(f'{name} 评分格式错误，已忽略')
            continue
        validated_scores = {}
        for field, value in changes.items():
            if field not in ('score', 'hook'):
                warnings.append(f'{name} 未知评分字段 {field}，已忽略')
                continue
            try:
                validated_scores[field] = _score.validate_python(value)
            except ValidationError:
                warnings.append(f'{name} 的 {field} 必须是 0–10 的有限数，已忽略')
        event = by_id[name]
        by_id[name] = event.model_copy(update=validated_scores)
    return sorted(by_id.values(), key=lambda e: -e.score)


async def prepare_events(
    *, path: Path, track: DialogueTrack, glossary: dict[str, str], aliases: dict[str, list[str]],
    character_context: CharacterContext | None, provider: LLMProvider, llm: LLMConfig,
    usage: list[UsageRecord], force: bool,
) -> EventResult:
    lines = dialogue(track)
    if not lines:
        return EventResult([], ['无可用对白，跳过事件提取'], False)
    episode = track.episode
    user = prompt(episode, lines, glossary, aliases, character_context)
    digest = _digest({
        'rules': 1, 'prompt_version': 1, 'system': SYSTEM, 'user': user,
        'schema': EventReply.model_json_schema(),
        'idx': [line.idx for line in lines.values()],
        'ranges': [track.op_range, track.ed_range, track.preview_range, track.exclude_ranges],
        'llm': llm.model_dump(include={'provider', 'model', 'base_url', 'thinking', 'temperature',
                                       'max_output_tokens', 'max_attempts'}),
    })
    warnings: list[str] = []
    retry = path.with_suffix('.retry')
    events = None if force or retry.exists() else _load(path, episode, digest, lines)
    cached = events is not None
    if events is None:
        # 刷新失败或被取消时保留旧缓存，但下次不得命中它。
        atomic.write_text(retry, '1\n')

        async def extract() -> list[Event]:
            try:
                reply = EventReply.model_validate(await provider.complete(SYSTEM, user, EventReply))
            except (LLMError, ValidationError) as exc:
                raise EventError(f'E{episode:02d} 事件提取失败：{exc}') from exc
            return collect(reply, episode, lines, warnings)

        events = await track_call(usage, provider, llm, 'events', extract())
        cache = _Cache(version=1, episode=episode, digest=digest, events=events,
                       events_sha256=_checksum(events))
        atomic.write_text_if_changed(path, cache.model_dump_json(indent=2) + '\n')
        retry.unlink()
    effective = _apply(path.with_suffix('.overrides.json'), events, warnings)
    return EventResult(effective, warnings, cached)
