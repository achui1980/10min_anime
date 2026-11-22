"""Render authored event choices and shared diagnostics without changing the script."""

from __future__ import annotations

from tenmin.docgen.table import EMPTY, escape_cell
from tenmin.models import Script, ScriptEvent
from tenmin.script.events import EventContext, check_events, event_warnings
from tenmin.timecode import format_timestamp

_COLUMNS = (
    "事件", "优先级及理由", "原片理解区间与对白依据", "使用节点 / 省略原因", "待看片确认",
)


def _evidence_cell(event: ScriptEvent, context: EventContext, invalid_window: bool) -> str:
    start, end = event.understanding_start, event.understanding_end
    if invalid_window:
        span = f"{start!r} - {end!r} 秒 [invalid_window]"
    else:
        try:
            span = f"{format_timestamp(start)} - {format_timestamp(end)}"
        except OverflowError:
            # Finite seconds can overflow the formatter's milliseconds conversion.
            # Keep both original endpoints; presentation adds no legality policy.
            span = f"{start!r} - {end!r} 秒"
    parts = [escape_cell(span)]
    for pos in event.evidence_lines:
        if context.track is None:
            text = f"pos={pos}（对白轨未验证）"
        elif not 1 <= pos <= len(context.track.lines):
            text = f"pos={pos}（无效位置 [invalid_evidence]）"
        else:
            line = context.track.lines[pos - 1]
            # Exact source seconds also preserve invalid or nonfinite cue times.
            # No second legality policy or clamping is introduced by presentation.
            text = f"pos={pos} {line.start!r} - {line.end!r} 秒：{line.raw}"
        parts.append(escape_cell(text))
    if event.context_note:
        parts.append(escape_cell(f"上下文：{event.context_note}"))
    return "<br>".join(parts)


def render_event_section(script: Script, context: EventContext) -> str:
    """Show original references, editorial reasons and manual-review entry points."""
    diagnostics = check_events(script, context)
    invalid_ids = {item.event_id for item in diagnostics if item.code == "invalid_window"}
    ordered = sorted(script.events, key=lambda event: (
        event.id in invalid_ids,
        0 if event.id in invalid_ids else event.understanding_start,
        event.id,
    ))
    lines = [
        "## 本集事件选择", "",
        "优先级与价值类型是模型的编辑判断；理解区间不是成片截取指令。",
        "对白 pos 是对白轨的 1-based 列表位置，不是 clip anchor_lines 的 cue idx，"
        "也不是人物图谱 cg: ID；对白时间保留原始秒数。",
        "结构及引用检查不证明概述有充分对白支持、剧情完整或语义正确。", "",
        "| " + " | ".join(_COLUMNS) + " |",
        "|" + "---|" * len(_COLUMNS),
    ]
    for event in ordered:
        identity = "<br>".join(escape_cell(part) for part in (
            event.id, f"第 {event.episode} 集：{event.summary}",
            "价值类型：" + "、".join(event.reasons),
        ))
        priority = "<br>".join(escape_cell(part) for part in (
            event.priority, event.priority_reason,
        ))
        usage = []
        if event.beat_ids:
            usage.append(escape_cell("节点：" + "、".join(event.beat_ids)))
        if event.omission_reason:
            usage.append(escape_cell("省略原因：" + event.omission_reason))
        lines.append("| " + " | ".join((
            identity, priority, _evidence_cell(event, context, event.id in invalid_ids),
            "<br>".join(usage) or EMPTY,
            "<br>".join(escape_cell(text) for text in event.visual_pending) or EMPTY,
        )) + " |")
    lines.extend(["", "### 事件诊断", ""])
    if diagnostics:
        lines.extend("- " + escape_cell(warning) for warning in event_warnings(diagnostics))
    else:
        lines.append("- 未发现结构或引用诊断；仍需人工核查事件语义与选材。")
    return "\n".join(lines) + "\n"
