"""The appended audit table preserves sources, unsafe text and erroneous references."""

import importlib
import sys

import pytest

from tenmin.docgen.table import render_table
from tenmin.models import Beat, DialogueLine, DialogueTrack, Script, ScriptEvent
from tenmin.script.events import EventContext, check_events


def event(id_="e1", **updates):
    fields = {
        "id": id_, "episode": 2, "summary": "身份揭示", "reasons": ["plot", "reveal"],
        "priority": "must", "priority_reason": "后文需要身份铺垫", "understanding_start": 0,
        "understanding_end": 10, "evidence_lines": [1, 2], "context_note": "保留随后的撤回",
        "visual_pending": ["是否苦笑"], "beat_ids": ["b1", "b2"], "omission_reason": "",
    }
    return ScriptEvent(**(fields | updates))


@pytest.fixture
def script():
    return Script(show="测试", episodes=[2], beats=[
        Beat(id="b1", label="开场", role="hook", narration="介绍"),
        Beat(id="b2", label="结果", role="outro", narration="结果"),
    ], events=[event()])


@pytest.fixture
def context():
    return EventContext(DialogueTrack(episode=2, duration=12, lines=[
        DialogueLine(idx=7, start=0, end=5, text="规范文本", raw="原始铺垫"),
        DialogueLine(idx=7, segment_index=1, start=5, end=10, text="撤回", raw="原始撤回"),
        DialogueLine(idx=8, start=10, end=11, text="staff", raw="staff", kind="credits"),
        DialogueLine(idx=9, start=12, end=12, text="坏时间", raw="坏时间"),
    ]), 20, frozenset({"b2"}))


def render(script, context):
    # A missing renderer must fail a running test, rather than interrupt collection.
    module = importlib.import_module("tenmin.docgen.events")
    return module.render_event_section(script, context)


def rows(markdown):
    return [line for line in markdown.splitlines() if line.startswith("| e")]


def test_event_section_shows_sources_and_omissions(script, context):
    script.events.append(event("e2", priority="omit", beat_ids=[],
                               omission_reason="重复信息", visual_pending=[]))
    output = render(script, context)
    assert output.startswith("## 本集事件选择\n")
    assert (
        "| 事件 | 优先级及理由 | 原片理解区间与对白依据 | 使用节点 / 省略原因 | 待看片确认 |"
    ) in output
    first, omitted = rows(output)
    for text in ["e1", "第 2 集", "身份揭示", "plot", "reveal", "must",
                 "后文需要身份铺垫", "保留随后的撤回", "00:00:00.000 - 00:00:10.000",
                 "pos=1", "0.0 - 5.0", "原始铺垫", "pos=2", "5.0 - 10.0",
                 "原始撤回", "b1", "b2", "是否苦笑"]:
        assert text in first
    assert "规范文本" not in first
    assert "omit" in omitted and "重复信息" in omitted
    assert "1-based" in output and "anchor_lines" in output and "cg:" in output
    assert "语义正确" in output and "不证明" in output
    assert "repair_recheck" in output and "b2" in output
    assert "visual_pending" in output
    assert render_table(script, event_context=context).endswith(output)


def test_events_sort_valid_then_invalid(script, context):
    script.events = [
        event("e9", understanding_start=-1, understanding_end=5),
        event("e3", understanding_start=4),
        event("e1", understanding_start=10, understanding_end=9),
        event("e2", understanding_start=4),
        event("e0", understanding_start=1, understanding_end=21),
    ]
    output = render(script, context)
    rendered = rows(output)
    assert [row.split("<br>")[0] for row in rendered] == ["| e2", "| e3", "| e0", "| e1", "| e9"]
    assert "00:00:04.000 - 00:00:10.000" in rendered[0]
    for row, raw in zip(rendered[2:], ["1.0 - 21.0", "10.0 - 9.0", "-1.0 - 5.0"], strict=True):
        assert raw in row and "invalid_window" in row
        assert "00:" not in row.split(" | ")[2].split("<br>")[0]


@pytest.mark.parametrize("start, end", [(0.0, 1e308), (1e307, sys.float_info.max)])
@pytest.mark.parametrize("with_track", [False, True])
def test_huge_finite_event_times_remain_auditable_with_unknown_duration(
    script, context, start, end, with_track,
):
    script.events = [event(understanding_start=start, understanding_end=end)]
    unknown = EventContext(context.track if with_track else None, None, frozenset())
    before = script.model_dump_json()
    diagnostics = check_events(script, unknown)
    assert "duration_unverified" in [item.code for item in diagnostics]
    assert "invalid_window" not in [item.code for item in diagnostics]

    output = render(script, unknown)
    assert f"{start!r} - {end!r} 秒" in rows(output)[0]
    assert "pos=1" in output and "pos=2" in output
    if with_track:
        assert "原始铺垫" in output and "原始撤回" in output
    for item in diagnostics:
        assert f"[{item.code}]" in output
    assert "invalid_window" not in output
    table = render_table(script, event_context=unknown)
    assert "| 开场 |" in table and "介绍" in table
    assert "| 结果 |" in table and "结果" in table
    assert table.endswith(output)
    assert output == render(script, unknown)
    assert script.model_dump_json() == before


def test_event_cells_escape_model_text(script, context):
    unsafe = "& <tag> | `code`\nnext"
    escaped = "&amp; &lt;tag&gt; \\| \\`code\\`<br>next"
    script.events = [event("e" + unsafe, summary=unsafe, priority_reason=unsafe,
                           context_note=unsafe, visual_pending=[unsafe],
                           beat_ids=[unsafe, unsafe], omission_reason=unsafe)]
    context.track.lines[0].raw = unsafe
    output = render(script, context)
    row = rows(output)[0]
    # Each authored field (including repeated links and raw source) is retained safely.
    # ID, summary, priority reason, raw cue, context, two links, omission, pending.
    assert row.count(escaped) == 9
    assert "<tag>" not in output and "`code`" not in output
    assert "duplicate_beat" in output and "unknown_beat" in output
    assert f"- 事件 e{escaped} [duplicate_beat]：重复关联节点 {escaped}。" in output


def test_bad_references_remain_visible_with_shared_diagnostics(script, context):
    script.events[0].evidence_lines = [0, -1, 99, 3, 4, 1, 1]
    script.events[0].beat_ids = ["b1", "absent", "b1", "absent"]
    script.events[0].omission_reason = "仍保留冲突理由"
    output = render(script, context)
    row = rows(output)[0]
    for pos in [0, -1, 99, 3, 4]:
        assert f"pos={pos}" in row
    assert "staff" in row and "坏时间" in row and "12.0 - 12.0" in row
    assert row.count("pos=1 ") == 2
    assert "b1、absent、b1、absent" in row
    assert "仍保留冲突理由" in row
    for item in check_events(script, context):
        assert f"- 事件 {item.event_id} [{item.code}]：{item.message}" in output


@pytest.mark.parametrize("times", [(-1, 5), (6, 5), (0, float("nan")), (0, float("inf"))])
def test_invalid_dialogue_times_display_raw_without_crashing(script, context, times):
    context.track.lines[0].start, context.track.lines[0].end = times
    output = render(script, context)
    assert f"{times[0]!r} - {times[1]!r}" in rows(output)[0]
    assert "原始铺垫" in rows(output)[0] and "invalid_evidence" in output


def test_missing_context_is_unknown_and_keeps_references(script):
    output = render_table(script)
    for text in [
        "duration_unverified", "dialogue_unverified", "repair_unverified", "pos=1", "pos=2",
    ]:
        assert text in output
    assert "已验证" not in output


def test_clean_structure_does_not_claim_semantic_verification(script, context):
    script.events[0].visual_pending = []
    verified = EventContext(context.track, 20, frozenset())
    output = render(script, verified)
    assert "未发现结构或引用诊断" in output
    assert "不证明" in output and "语义正确" in output
    assert "已验证" not in output


def test_must_unused_and_rendering_are_pure_and_repeatable(script, context):
    script.events[0].beat_ids = []
    script.events[0].omission_reason = "预算不足"
    before_script = script.model_dump_json()
    before_track = context.track.model_dump_json()
    output = render(script, context)
    assert "must_unused" in output and "预算不足" in output
    assert output == render(script, context)
    assert script.model_dump_json() == before_script
    assert context.track.model_dump_json() == before_track
