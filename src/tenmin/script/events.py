"""Pure, shared event checks. Valid references do not establish semantic truth."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from tenmin.models import SPEECH_KINDS, DialogueTrack, Script
from tenmin.script.factual_models import ReviewRun


def changed_beat_ids(before: Script, after: Script) -> frozenset[str]:
    """Compare authored beat fields, including added/deleted IDs, without estimates."""
    derived = {"est_seconds": True, "clips": {"__all__": {"is_silent_highlight"}}}

    def authored(script: Script) -> dict[str, dict]:
        beats = {beat.id: beat.model_dump(exclude=derived) for beat in script.beats}
        if len(beats) != len(script.beats):
            raise ValueError("ambiguous repair beat identity")
        return beats

    left, right = authored(before), authored(after)
    return frozenset(id_ for id_ in left.keys() | right.keys() if left.get(id_) != right.get(id_))


def accepted_repair_beat_ids(run: ReviewRun) -> frozenset[str]:
    """Recover actual changes along the selected chain; unavailable history fails closed.

    Persisted callers must authenticate the companion drafts and report first.
    The latest candidate can be rejected even after earlier rounds were accepted.
    Equality at the end binds the complete selected Script, including its events.
    """
    if run.status == "review_failed":
        raise ValueError("unfinished factual review")
    best = run.before
    changed: set[str] = set()
    # Also reject ambiguous IDs when the selected history contains no modifications.
    changed_beat_ids(best, best)
    if run.rounds:
        if not run.repair_attempted or run.accepted_rounds != sum(r.accepted for r in run.rounds):
            raise ValueError("inconsistent repair history")
        for number, round_ in enumerate(run.rounds, 1):
            if round_.number != number:
                raise ValueError("unordered repair history")
            if round_.candidate is None or not round_.recheck_completed or round_.errors:
                raise ValueError("unconfirmed repair round")
            if not round_.accepted:
                if number != len(run.rounds):
                    raise ValueError("continued after rejected repair")
                continue
            changed.update(changed_beat_ids(best, round_.candidate))
            best = round_.candidate
        last = run.rounds[-1]
        if run.candidate != last.candidate or run.candidate_accepted != last.accepted:
            raise ValueError("latest repair candidate mismatch")
    elif run.repair_attempted:
        # Old single-candidate records cannot recover a rejected or missing attempt.
        if run.candidate is None or not run.candidate_accepted or not run.recheck_completed:
            raise ValueError("unrecoverable legacy repair")
        changed.update(changed_beat_ids(best, run.candidate))
        best = run.candidate
    elif run.candidate is not None or run.candidate_accepted or run.recheck_completed:
        raise ValueError("candidate without repair history")
    if best != run.final:
        raise ValueError("selected repair chain does not match final script")
    if run.status == "disabled" and run.repair_attempted:
        raise ValueError("disabled review contains repairs")
    return frozenset(changed)


@dataclass(frozen=True)
class EventContext:
    """Caller-verified inputs; None means unavailable, never verified unchanged.

    source_duration must come from the source, not the last subtitle. The caller
    owns the track; freezing this context does not freeze its mutable contents.
    """

    track: DialogueTrack | None
    source_duration: float | None
    repaired_beat_ids: frozenset[str] | None = None


@dataclass(frozen=True)
class EventDiagnostic:
    event_id: str | None
    code: str
    message: str


def check_events(script: Script, context: EventContext) -> list[EventDiagnostic]:
    """Retain every authored field and report independently checkable problems.

    Order: input events, then episode, window/duration, evidence, duplicate and
    unknown links, omission/priority, visual checks, repair checks. Repeated
    problems are emitted once per event/code/location, in first-seen order.
    No clip coverage or narrative completeness is inferred from event windows.
    """
    if not script.events:
        return [EventDiagnostic(None, "empty_events", "事件清单为空，请人工核查选材。")]

    diagnostics: list[EventDiagnostic] = []
    seen: set[tuple[str, str, str | int | None]] = set()
    beat_ids = {beat.id for beat in script.beats}
    track = context.track
    duration = context.source_duration
    duration_verified = duration is not None and isfinite(duration) and duration > 0

    for event in script.events:
        def add(
            code: str, message: str, location: str | int | None = None,
            *, event_id: str = event.id,
        ) -> None:
            key = (event_id, code, location)
            if key not in seen:
                seen.add(key)
                diagnostics.append(EventDiagnostic(event_id, code, message))

        if event.episode not in script.episodes or (
            track is not None and event.episode != track.episode
        ):
            add("episode_mismatch", f"事件集号 {event.episode} 与当前稿件或对白轨不匹配。")

        start, end = event.understanding_start, event.understanding_end
        valid_window = isfinite(start) and isfinite(end) and 0 <= start < end
        if not valid_window or (duration_verified and end > duration):
            add("invalid_window", f"理解区间 {start!r} - {end!r} 非法或超出已知源片时长。")
        if not duration_verified:
            add("duration_unverified", "源片时长未验证，无法确认理解区间的片长上界。")

        if not event.evidence_lines:
            add("empty_evidence", "事件没有对白位置依据，请人工核查。")
        if track is None:
            add("dialogue_unverified", "对白轨未验证，无法核查事件的对白位置及时间归属。")
        else:
            for pos in event.evidence_lines:
                if not 1 <= pos <= len(track.lines):
                    add("invalid_evidence", f"对白 pos={pos} 越界，不是有效对白位置。", pos)
                    continue
                line = track.lines[pos - 1]
                if line.kind not in SPEECH_KINDS or not (
                    isfinite(line.start) and isfinite(line.end) and 0 <= line.start < line.end
                ):
                    add("invalid_evidence", f"对白 pos={pos} 不是有合法起止的 speech 行。", pos)
                elif valid_window and not (start <= line.start and line.end <= end):
                    add("evidence_outside_window", f"对白 pos={pos} 未被理解区间完整覆盖。", pos)

        linked: set[str] = set()
        for beat_id in event.beat_ids:
            if beat_id in linked:
                add("duplicate_beat", f"重复关联节点 {beat_id}。", beat_id)
            linked.add(beat_id)
        for beat_id in event.beat_ids:
            if beat_id not in beat_ids:
                add("unknown_beat", f"关联节点 {beat_id} 不存在于当前稿件。", beat_id)

        omission = bool(event.omission_reason.strip())
        if not event.beat_ids and not omission:
            add("missing_omission", "未关联任何节点，却没有非空省略理由。")
        if event.beat_ids and omission:
            add("unexpected_omission", "已关联节点，却填写了省略理由。")
        if event.priority == "omit" and event.beat_ids:
            add("omit_linked", "建议省略（omit）的事件仍关联节点。")
        if event.priority == "must" and not event.beat_ids:
            add("must_unused", "剧情必需（must）事件未进入稿件，即使有省略理由也需人工核查。")

        for pending in event.visual_pending:
            add("visual_pending", f"待看片确认：{pending}", pending)
        if event.beat_ids and context.repaired_beat_ids is None:
            add("repair_unverified", "局部修复关联状态未验证，不能推断为未修改。")
        elif context.repaired_beat_ids is not None:
            for beat_id in event.beat_ids:
                if beat_id in context.repaired_beat_ids:
                    add(
                        "repair_recheck",
                        f"关联节点 {beat_id} 已实际局部修复，请复核是否仍承载此事件。",
                        beat_id,
                    )

    return diagnostics


def event_warnings(diagnostics: list[EventDiagnostic]) -> list[str]:
    """Human-facing projection; structured consumers use diagnostics directly."""
    return [
        f"事件 {item.event_id or '清单'} [{item.code}]：{item.message}"
        for item in diagnostics
    ]
