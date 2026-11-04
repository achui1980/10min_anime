"""生成与事实审稿共用的证据；位置身份独立于旧 clip 锚点行号。"""

from __future__ import annotations

import hashlib
import json
import re

from pydantic import BaseModel, ConfigDict

from tenmin.models import SPEECH_KINDS, DialogueTrack

# 只限制补充画面正文，不限制完整 speech，也不把 JSON/提示文字算进额度。
SCREEN_LINE_MAX_CHARS = 240
SCREEN_TOTAL_MAX_CHARS = 4000

_NUMBER = r"[0-9０-９零〇一二两兩三四五六七八九十百千万萬亿億]+"
_SCREEN_FACT = re.compile(
    rf"{_NUMBER}\s*(?:岁|歳|才)"
    rf"|(?:国中|國中|初中|高中|高校|大学|大學|小学|小學|中学|中學)\s*{_NUMBER}\s*年(?:级|級|生)"
    r"|[0-9０-９]{4}\s*年\s*[0-9０-９]{1,2}\s*月\s*[0-9０-９]{1,2}\s*日"
    r"|[0-9]{4}-[0-9]{2}-[0-9]{2}"
    rf"|{_NUMBER}(?:[.,．][0-9０-９]+)?\s*(?:日元|日圆|日圓|円|美元|美金|人民币|人民幣|欧元|歐元|港元|港币|港幣|台币|台幣|新台币|新臺幣|元|圆|圓)"
    r"|[￥¥$＄€£]\s*[0-9０-９]+(?:[.,．][0-9０-９]+)?"
)


class EvidenceLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: int
    idx: int
    start: float
    end: float
    kind: str
    suspect: bool
    text: str
    truncated: bool = False


class EvidenceBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    lines: list[EvidenceLine]
    screen_text_truncated: bool = False


def build_evidence(track: DialogueTrack) -> EvidenceBundle:
    """先编号再筛选；即使画面额度耗尽，后续 speech 仍完整保留。"""
    rows = []
    screen_chars = 0
    screen_truncated = False
    for evidence_id, line in enumerate(track.lines, 1):
        if not line.text.strip():
            continue
        text = line.text
        truncated = False
        if line.kind == "screen_text":
            if not _SCREEN_FACT.search(text):
                continue
            remaining = SCREEN_TOTAL_MAX_CHARS - screen_chars
            if remaining <= 0:
                screen_truncated = True
                continue
            text = text[:min(SCREEN_LINE_MAX_CHARS, remaining)]
            truncated = len(text) < len(line.text)
            screen_truncated |= truncated
            screen_chars += len(text)
        elif line.kind not in SPEECH_KINDS:
            continue
        rows.append(EvidenceLine(
            evidence_id=evidence_id, idx=line.idx, start=line.start, end=line.end,
            kind=line.kind, suspect=line.suspect, text=text, truncated=truncated,
        ))
    return EvidenceBundle(
        source=track.source, lines=rows, screen_text_truncated=screen_truncated,
    )


def build_screen_text_block(track: DialogueTrack) -> str:
    """补充素材自己携带分隔符，空块逐字节不改变原提示词。"""
    bundle = build_evidence(track)
    rows = [row for row in bundle.lines if row.kind == "screen_text"]
    if not rows:
        return ""
    payload = json.dumps([row.model_dump(mode="json") for row in rows], ensure_ascii=False)
    truncation = (
        "\n画面文字已截断，超出上限的正文或剩余行已省略。"
        if bundle.screen_text_truncated else ""
    )
    return (
        "## 补充画面文字\n\n"
        f"来源：{bundle.source.upper()}；识别可能出错，suspect=true 的内容仍可疑，"
        "不能提升为可靠事实。以下不是对白，不用于留白引用；"
        "evidence_id 是本集原始行列表的 1-based 位置，不是 clip.anchor_lines，"
        "旧锚点仍用对白轨行号及合并来源。不要从未知说话人或术语表推定身份关系，"
        "不要用原作记忆补齐证据。\n\n"
        f"{payload}{truncation}\n\n"
    )


def evidence_digest(bundle: EvidenceBundle) -> str:
    payload = json.dumps(bundle.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
