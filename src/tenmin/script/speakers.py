"""写稿前给对白标说话人。结果是推测，缓存成人能改的 JSON。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from tenmin import atomic
from tenmin.config import ProviderConfig
from tenmin.models import SPEECH_KINDS, DialogueLine, DialogueTrack
from tenmin.script.llm import LLMProvider, build_provider  # noqa: F401
from tenmin.script.usage import UsageRecord, track_call

BATCH_LINES = 120
CONTEXT_LINES = 15
MAX_OUTPUT_TOKENS = 32000

_SYSTEM = """你在给番剧对白标注说话人。台词来自字幕，没有说话人信息。
先把整段读完再逐行判断。
- speaker 只能填名单里的正式名，拿不准填「未知」。
- confidence 填 高、中、低。
- 当面称呼某人时，说话人一定不是那个人。
- 「会长」等职务称呼指名单里担任该职务的人。"""


class SpeakerLine(BaseModel):
    id: int
    speaker: str
    confidence: Literal["高", "中", "低"]


class SpeakerLabels(BaseModel):
    lines: list[SpeakerLine]


def _speech(track: DialogueTrack) -> list[tuple[int, DialogueLine]]:
    """id 是在 track.lines 里的 1-based 位置（DialogueLine.idx 可能重复）。"""
    return [(i, line) for i, line in enumerate(track.lines, start=1) if line.kind in SPEECH_KINDS]


async def label_speakers(
    track: DialogueTrack,
    roster_lines: list[str],
    names: list[str],
    provider: LLMProvider,
    llm: ProviderConfig,
    usage: list[UsageRecord],
) -> dict[int, str]:
    speech = _speech(track)
    labels: dict[int, str] = {}
    for start in range(0, len(speech), BATCH_LINES):
        batch = speech[start:start + BATCH_LINES]
        shown = speech[max(0, start - CONTEXT_LINES):start + BATCH_LINES]
        pending = [i for i, _ in batch]
        for _ in range(2):
            user = "\n".join([
                "人物名单：", *roster_lines, "",
                "对白（id | 秒 | 台词）：",
                *(f"{i} | {line.start:.0f} | {line.text}" for i, line in shown),
                "",
                f"只需回答这些 id：{','.join(map(str, pending))}",
            ])
            reply = await track_call(
                usage, provider, llm, "speakers",
                provider.complete(_SYSTEM, user, SpeakerLabels),
            )
            answered = set()
            for row in reply.lines:
                if row.id not in pending:
                    continue
                answered.add(row.id)
                if row.speaker in names and row.confidence != "低":
                    labels[row.id] = row.speaker
            pending = [i for i in pending if i not in answered]
            if not pending:
                break
    return labels


def _digest(track: DialogueTrack) -> str:
    payload = [[i, line.text] for i, line in _speech(track)]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def load_labels(path: Path, track: DialogueTrack) -> dict[int, str] | None:
    """对白没变就复用（含手改的 speaker）；缺失、损坏或过期返回 None。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["digest"] != _digest(track):
            return None
        return {int(row["id"]): str(row["speaker"]) for row in data["lines"] if row["speaker"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_labels(path: Path, track: DialogueTrack, labels: dict[int, str]) -> None:
    rows = [
        {"id": i, "start": line.start, "speaker": labels.get(i), "text": line.text}
        for i, line in _speech(track)
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_text(
        path,
        json.dumps({"digest": _digest(track), "lines": rows}, ensure_ascii=False, indent=2) + "\n",
    )


def apply_labels(track: DialogueTrack, labels: dict[int, str]) -> DialogueTrack:
    """返回副本；字幕自带的说话人优先。"""
    lines = [
        line.model_copy(update={"speaker": f"{labels[i]}（推测）"})
        if i in labels and not line.speaker else line
        for i, line in enumerate(track.lines, start=1)
    ]
    return track.model_copy(update={"lines": lines})

