"""逐句绑定的机器缓存、独立人工覆盖和按需模型调用。"""

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from pydantic import BaseModel, ValidationError

from tenmin import atomic
from tenmin.config import LLMConfig
from tenmin.models import DialogueLine, DialogueTrack
from tenmin.script.alignment import (
    SYSTEM,
    AlignmentError,
    Bindings,
    CueRef,
    Reply,
    Row,
    dialogue,
    prompt,
    valid_parts,
    validate_rows,
)
from tenmin.script.llm import LLMProvider
from tenmin.script.usage import UsageRecord, track_call, write_usage

VERSION = 1


@dataclass
class AlignmentResult:
    bindings: Bindings
    warnings: list[str]
    digest: str  # 机器输入身份；消费方另计人工覆盖后的实际绑定。


class _SavedRow(Row):
    text: str


class _Cache(BaseModel, strict=True, extra='forbid'):
    version: int
    digest: str
    cues: list[_SavedRow]
    cues_sha256: str


class _Overrides(BaseModel, strict=True, extra='forbid'):
    digest: str
    cues: list[object]


def _digest(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def _checksum(rows: list[_SavedRow]) -> str:
    return _digest([row.model_dump() for row in rows])


def _load(path: Path, digest: str, cues: Sequence[CueRef],
          lines: dict[int, DialogueLine]) -> Bindings | None:
    try:
        cache = _Cache.model_validate_json(path.read_bytes())
    except (FileNotFoundError, ValidationError):
        return None
    if (cache.version != VERSION or cache.digest != digest or len(cache.cues) != len(cues)
            or cache.cues_sha256 != _checksum(cache.cues)):
        return None
    bindings = {}
    for row, cue in zip(cache.cues, cues, strict=True):
        if row.id != cue.id or row.text != cue.text or not valid_parts(row.parts, cue, lines):
            return None
        bindings[row.id] = row.parts
    return bindings if any(p.dialogue_id for row in cache.cues for p in row.parts) else None


def _overrides(path: Path, digest: str, cues: Sequence[CueRef],
               lines: dict[int, DialogueLine], warnings: list[str]) -> Bindings:
    try:
        changes = _Overrides.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return {}
    except ValidationError:
        warnings.append(f'{path.name} 格式错误，已忽略')
        return {}
    if changes.digest != digest:
        warnings.append(f'{path.name} 输入摘要不符，已忽略')
        return {}
    return validate_rows(changes.cues, cues, lines, warnings, manual=True)


async def prepare_alignment(
    *, cues: Sequence[CueRef], track: DialogueTrack, llm: LLMConfig, cache_path: Path,
    overrides_path: Path, usage_path: Path, provider_factory: Callable[[], LLMProvider],
    force: bool = False,
) -> AlignmentResult:
    lines = dialogue(track)
    user = prompt(cues, lines)
    digest = _digest({
        'version': VERSION, 'episode': track.episode, 'system': SYSTEM, 'user': user,
        'schema': Reply.model_json_schema(), 'cues': [asdict(cue) for cue in cues],
        'times': [(i, line.start, line.end) for i, line in lines.items()],
        'ranges': [track.op_range, track.ed_range, track.preview_range, track.exclude_ranges],
        'llm': llm.model_dump(include={'provider', 'model', 'base_url', 'thinking', 'temperature',
                                       'max_output_tokens', 'max_attempts'}),
    })
    if not lines or not cues:
        return AlignmentResult({}, ['无可用对白或解说字幕，跳过逐句绑定'], digest)
    warnings: list[str] = []
    retry = cache_path.with_suffix('.retry')
    bindings = None if force or retry.exists() else _load(cache_path, digest, cues, lines)
    if bindings is None:
        # 强制刷新失败或取消后，下一次普通运行也必须重试。
        atomic.write_text(retry, '1\n')
        try:
            provider = provider_factory()
        except ValueError as exc:
            # build_provider 在兼容接口缺 base_url 时抛 ValueError。
            raise AlignmentError(f'逐句绑定模型配置错误：{exc}') from exc
        records: list[UsageRecord] = []

        async def extract() -> Bindings:
            try:
                reply = Reply.model_validate(await provider.complete(SYSTEM, user, Reply))
            except ValidationError as exc:
                raise AlignmentError('逐句绑定响应格式错误') from exc
            return validate_rows(reply.cues, cues, lines, warnings)

        try:
            bindings = await track_call(records, provider, llm, 'alignment', extract())
        finally:
            try:
                if close := getattr(provider, 'aclose', None):
                    await close()
            finally:
                write_usage(usage_path, track.episode, records)
        rows = [_SavedRow(id=c.id, text=c.text, parts=bindings[c.id]) for c in cues]
        cache = _Cache(version=VERSION, digest=digest, cues=rows, cues_sha256=_checksum(rows))
        atomic.write_text_if_changed(cache_path, cache.model_dump_json(indent=2) + '\n')
        retry.unlink()
    bindings.update(_overrides(overrides_path, digest, cues, lines, warnings))
    return AlignmentResult(bindings, warnings, digest)
