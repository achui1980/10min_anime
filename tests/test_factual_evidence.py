import hashlib
import json

import pytest
from pydantic import ValidationError

from tenmin.models import DialogueLine, DialogueTrack
from tenmin.script.factual_evidence import (
    EvidenceBundle,
    EvidenceLine,
    build_evidence,
    build_screen_text_block,
    evidence_digest,
)


def line(idx, text, kind="dialogue", **kwargs):
    return DialogueLine(idx=idx, start=1, end=2, text=text, raw=text, kind=kind, **kwargs)


def track(*lines, source="srt"):
    return DialogueTrack(episode=1, duration=100, source=source, lines=list(lines))


def test_positions_survive_duplicate_idx_and_filtered_rows():
    evidence = build_evidence(track(
        line(7, "当时还在读国中"),
        line(7, "大学三年级 20岁", "screen_text"),
        line(8, "制作委员会", "credits"),
        line(9, "现在已经过去五年", "monologue"),
    ))
    assert [row.evidence_id for row in evidence.lines] == [1, 2, 4]
    assert [row.idx for row in evidence.lines] == [7, 7, 9]


@pytest.mark.parametrize(
    "source", ["srt", "ocr", "asr"], ids=["source-srt", "source-ocr", "source-asr"],
)
@pytest.mark.parametrize("suspect", [False, True])
def test_preserves_complete_speech_and_metadata(source, suspect):
    text = " 完整对白" * 1200
    original = track(
        line(8, text, suspect=suspect, merged_from=[9]),
        line(9, "内心独白", "monologue"),
        line(10, ""), line(11, "  \n"),
        line(12, "15岁", "noise"), line(13, "15岁", "credits"),
        source=source,
    )
    before = original.model_dump()
    evidence = build_evidence(original)
    assert evidence.source == source
    assert [row.text for row in evidence.lines] == [text, "内心独白"]
    assert evidence.lines[0].model_dump() == {
        "evidence_id": 1, "idx": 8, "start": 1.0, "end": 2.0,
        "kind": "dialogue", "suspect": suspect, "text": text, "truncated": False,
    }
    assert original.model_dump() == before


@pytest.mark.parametrize("text", [
    "15岁", "15歳", "15才", "国中三年级", "大学三年级", "高校3年生",
    "2026年11月3日", "2026-11-03", "30万日元", "81万円", "4780万日圆",
    "100美元", "￥100", "$100", "二十岁", "三十万日元",
])
def test_selects_explicit_screen_facts(text):
    assert [row.text for row in build_evidence(track(line(1, text, "screen_text"))).lines] == [text]


@pytest.mark.parametrize("text", ["", "  ", "12345", "猫猫", "制作委员会", "青春大学", "五年后"])
def test_omits_low_value_screen_text(text):
    original = track(line(1, text, "screen_text"))
    assert build_evidence(original).lines == []
    assert build_screen_text_block(original) == ""


@pytest.mark.parametrize("length, truncated", [(239, False), (240, False), (241, True)])
def test_screen_line_cap_counts_body_characters(length, truncated):
    text = "15岁" + "字" * (length - 3)
    original = track(line(1, text, "screen_text", suspect=True))
    evidence = build_evidence(original)
    assert evidence.lines[0].text == text[:240]
    assert evidence.lines[0].truncated is truncated
    assert evidence.lines[0].suspect is True
    assert evidence.screen_text_truncated is truncated
    assert ("截断" in build_screen_text_block(original)) is truncated


@pytest.mark.parametrize("extra", [False, True])
def test_screen_total_cap_does_not_drop_later_speech(extra):
    rows = [line(i, "15岁" + "字" * 237, "screen_text") for i in range(16)]
    rows.append(line(16, "15岁" + "字" * 157, "screen_text"))
    if extra:
        rows.append(line(17, "20岁", "screen_text"))
    rows.append(line(99, "对白" * 3000, "monologue"))
    original = track(*rows)
    evidence = build_evidence(original)
    screen = [row for row in evidence.lines if row.kind == "screen_text"]
    assert len(screen) == 17
    assert sum(len(row.text) for row in screen) == 4000
    assert evidence.screen_text_truncated is extra
    assert evidence.lines[-1].text == "对白" * 3000
    assert evidence.lines[-1].evidence_id == (19 if extra else 18)
    assert ("省略" in build_screen_text_block(original)) is extra


def test_total_cap_truncates_final_screen_row_and_marks_it():
    original = track(*[line(i, "15岁" + "字" * 237, "screen_text") for i in range(18)])
    evidence = build_evidence(original)
    assert len(evidence.lines) == 17
    assert evidence.lines[-1].text == "15岁" + "字" * 157
    assert evidence.lines[-1].truncated
    assert evidence.screen_text_truncated
    assert "省略" in build_screen_text_block(original)


def test_digest_is_sorted_utf8_json_and_covers_metadata():
    bundle = build_evidence(track(line(7, "中文证据", suspect=True)))
    payload = json.dumps(bundle.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    expected = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    assert evidence_digest(bundle) == expected
    assert evidence_digest(bundle.model_copy(deep=True)) == expected
    for update in ({"source": "ocr"}, {"screen_text_truncated": True}):
        assert evidence_digest(bundle.model_copy(update=update)) != expected
    changed = bundle.model_copy(deep=True)
    changed.lines[0].evidence_id = 2
    assert evidence_digest(changed) != expected


@pytest.mark.parametrize("model, data", [
    (EvidenceBundle, {"source": "srt", "lines": []}),
    (EvidenceLine, {"evidence_id": 1, "idx": 7, "start": 1, "end": 2,
                    "kind": "dialogue", "suspect": False, "text": "对白"}),
])
def test_evidence_contract_rejects_unknown_fields(model, data):
    with pytest.raises(ValidationError, match="extra_forbidden"):
        model.model_validate({**data, "speaker": "未知"})
