import json
import shutil
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest

from tenmin.config import RenderConfig
from tenmin.models import (
    AudioDirection,
    Beat,
    Clip,
    DialogueLine,
    DialogueTrack,
    Hold,
    Script,
    Timeline,
    TimelineSegment,
    VoiceChunk,
    VoiceTrack,
)
from tenmin.render.subtitles import check_cue_legibility
from tenmin.render.timeline import (
    align_to_frame,
    beat_audio_seconds,
    beat_clip_seconds,
    build_timeline,
    chunks_by_beat,
    detect_voice_pauses,
    hold_coverage,
    scale_ratio,
    sentence_cues,
    source_intervals,
)


def one_beat_script(clips: list[Clip], holds: list[Hold] | None = None) -> Script:
    return Script(
        show="剧名",
        episodes=[2],
        beats=[
            Beat(
                id="b1",
                label="Hook",
                role="hook",
                narration="第一句。第二句。",
                clips=clips,
                audio=AudioDirection(holds=holds or []),
            )
        ],
    )


def two_chunk_track() -> VoiceTrack:
    chunks = [
        VoiceChunk(
            beat_id="b1", index=1, text="第一句。", path="chunk_001.mp3",
            duration=8.0, hold_after=2.0,
        ),
        VoiceChunk(
            beat_id="b1", index=2, text="第二句。", path="chunk_002.mp3", duration=10.0
        ),
    ]
    return VoiceTrack(episode=2, chunks=chunks, total_seconds=20.0)


def quote_track(start=108.0, end=109.0):
    return DialogueTrack(episode=2, duration=1000, lines=[
        DialogueLine(idx=1, start=start, end=end, text="关键台词", raw="关键台词")])


def hold_script():
    return one_beat_script([Clip(episode=2, start=100, end=120)],
                           [Hold(at=1, duration=2, quote="关键台词")])


@pytest.mark.parametrize(("end", "seconds", "adjusted"), [
    (115, 2, False), (117, 3, True),
])
def test_hold_plan_covers_quote_preserving_spare_silence_without_mutating_inputs(
    end, seconds, adjusted,
):
    from tenmin.render.timeline import _plan_hold_alignments

    script, voice, dialogue = hold_script(), two_chunk_track(), quote_track(114, end)
    before = [item.model_dump() for item in (script, voice, dialogue)]
    plans, rejected, warnings = _plan_hold_alignments(
        script, voice, dialogue, 1000, frame_rate=None, cfg=RenderConfig(),
    )
    assert rejected == {}
    assert set(plans) == {0}
    plan = plans[0]
    assert (plan.chunk_index, plan.hold_index) == (0, 0)
    assert 100 <= plan.source_start <= 114 < end <= plan.source_end <= 120
    assert plan.source_end - plan.source_start == pytest.approx(seconds)
    assert bool(warnings) is adjusted
    if adjusted:
        assert "b1" in warnings[0] and "2.000" in warnings[0] and "3.000" in warnings[0]
    assert [item.model_dump() for item in (script, voice, dialogue)] == before
    assert _plan_hold_alignments(
        script, voice, dialogue, 1000, frame_rate=None, cfg=RenderConfig(),
    ) == (plans, rejected, warnings)


@pytest.mark.parametrize(("start", "end", "eof", "clip_start", "clip_end", "reason"), [
    (99, 101, 1000, 100, 120, "授权"),
    (119, 121, 1000, 100, 120, "授权"),
    (114, 117, 116, 100, 120, "视频"),
    (114, 115, 1000, -1, 120, "授权"),
    (114, 115, 1000, 120, 100, "授权"),
    (114, 115, 1000, float("nan"), 120, "授权"),
    (114, 115, 1000, 100, float("inf"), "授权"),
])
def test_hold_plan_rejects_unauthorized_or_invalid_source_ranges(
    start, end, eof, clip_start, clip_end, reason,
):
    from tenmin.render.timeline import _plan_hold_alignments

    script = hold_script()
    script.beats[0].clips[0].start = clip_start
    script.beats[0].clips[0].end = clip_end
    plans, rejected, warnings = _plan_hold_alignments(
        script, two_chunk_track(), quote_track(start, end), eof,
        frame_rate=None, cfg=RenderConfig(),
    )
    assert plans == {} and set(rejected) == {0}
    assert reason in rejected[0] and "b1" in rejected[0]
    assert warnings == []


@pytest.mark.parametrize("case", [
    "ambiguous", "cross_episode", "dialogue_episode", "merged", "hidden",
    "duration", "text", "orphan", "order",
])
def test_hold_plan_rejects_nonunique_or_inconsistent_original_identity(case):
    from tenmin.render.timeline import _plan_hold_alignments

    script, voice, dialogue = hold_script(), two_chunk_track(), quote_track(114, 115)
    if case == "ambiguous":
        dialogue.lines.append(DialogueLine(
            idx=2, start=108, end=109, text="关键台词", raw="关键台词",
        ))
    elif case == "cross_episode":
        script.beats[0].clips[0].episode = 3
    elif case == "dialogue_episode":
        dialogue.episode = 3
    elif case == "merged":
        script.beats[0].audio.holds = [
            Hold(at=1, duration=1, quote="关键台词"),
            Hold(at=1, duration=1, quote="关键台词"),
        ]
    elif case == "hidden":
        voice.chunks = [VoiceChunk(
            beat_id="b1", index=1, text="第一句。第二句。", path="merged.mp3",
            duration=18, hold_after=2,
        )]
    elif case == "duration":
        voice.chunks[0].hold_after = 3
    elif case == "text":
        voice.chunks[0].text = "不同的句子。"
    elif case == "orphan":
        voice.chunks[0].beat_id = "missing"
    elif case == "order":
        script.beats.append(Beat(
            id="b2", label="尾", role="outro", narration="第三句。",
            clips=[Clip(episode=2, start=200, end=210)],
        ))
        voice.chunks.insert(1, VoiceChunk(
            beat_id="b2", index=1, text="第三句。", path="third.mp3", duration=10,
        ))
    plans, rejected, warnings = _plan_hold_alignments(
        script, voice, dialogue, 1000, frame_rate=None, cfg=RenderConfig(),
    )
    assert plans == {} and set(rejected) == {0}
    assert rejected[0] and warnings == []


@pytest.mark.parametrize(("clip_start", "eof", "want_start", "want_end", "adjusted"), [
    (100, 1000, 118, 120, False),
    (118.5, 1000, 118.5, 120, True),
    (100, 119.5, 117.5, 119.5, False),
])
def test_hold_plan_near_end_keeps_full_quote_and_only_trims_spare_silence(
    clip_start, eof, want_start, want_end, adjusted,
):
    from tenmin.render.timeline import _plan_hold_alignments

    script = hold_script()
    script.beats[0].clips[0].start = clip_start
    plans, rejected, warnings = _plan_hold_alignments(
        script, two_chunk_track(), quote_track(119, 119.5), eof,
        frame_rate=None, cfg=RenderConfig(),
    )
    assert rejected == {}
    assert (plans[0].source_start, plans[0].source_end) == pytest.approx(
        (want_start, want_end),
    )
    assert bool(warnings) is adjusted


@pytest.mark.parametrize(("fps", "clip_start", "clip_end", "want"), [
    (10, 100, 120, (114, 116)),
    (10, 114.01, 120, None),  # outward quote start would escape authorization
    (10, 100, 117.09, None),  # outward quote end would escape authorization
    (10, 114, 117.1, (114, 117.1)),
    (None, 114.01, 117.09, (114.01, 117.09)),
])
def test_hold_plan_rounds_quote_outward_and_authorization_inward(
    fps, clip_start, clip_end, want,
):
    from tenmin.render.timeline import _plan_hold_alignments

    script = hold_script()
    script.beats[0].clips[0].start = clip_start
    script.beats[0].clips[0].end = clip_end
    end = 115.01 if clip_end == 120 else 117.09
    plans, rejected, _ = _plan_hold_alignments(
        script, two_chunk_track(), quote_track(114.01, end), 1000,
        frame_rate=fps, cfg=RenderConfig(),
    )
    if want is None:
        assert plans == {} and set(rejected) == {0}
    else:
        assert rejected == {}
        assert (plans[0].source_start, plans[0].source_end) == pytest.approx(want)


@pytest.mark.parametrize("fps", [None, 25])
@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -float("inf")])
def test_hold_plan_rejects_nonfinite_original_duration_without_mutating_inputs(fps, invalid):
    from tenmin.render.timeline import _plan_hold_alignments

    script, voice, dialogue = hold_script(), two_chunk_track(), quote_track(114, 115)
    voice.chunks[0].hold_after = invalid
    before = [item.model_dump_json() for item in (script, voice, dialogue)]
    plans, rejected, warnings = _plan_hold_alignments(
        script, voice, dialogue, 1000, frame_rate=fps, cfg=RenderConfig(),
    )
    assert plans == {} and set(rejected) == {0}
    assert "时长" in rejected[0] and "b1" in rejected[0]
    assert warnings == []
    assert [item.model_dump_json() for item in (script, voice, dialogue)] == before


@pytest.mark.parametrize("fps", [None, 25])
def test_hold_plan_invalid_duration_does_not_abort_another_valid_hold(fps):
    from tenmin.render.timeline import _plan_hold_alignments

    script, voice, dialogue = hold_script(), two_chunk_track(), quote_track(114, 115)
    script.beats[0].audio.holds.append(Hold(at=2, duration=2, quote="另一句台词"))
    voice.chunks[0].hold_after = float("nan")
    voice.chunks[1].hold_after = 2
    dialogue.lines.append(DialogueLine(
        idx=2, start=116, end=117, text="另一句台词", raw="另一句台词",
    ))
    plans, rejected, warnings = _plan_hold_alignments(
        script, voice, dialogue, 1000, frame_rate=fps, cfg=RenderConfig(),
    )
    assert set(plans) == {1} and set(rejected) == {0}
    assert (plans[1].chunk_index, plans[1].hold_index) == (1, 1)
    assert (plans[1].source_start, plans[1].source_end) == pytest.approx((116, 118))
    assert warnings == []


@pytest.mark.parametrize(("start", "end"), [(0.28, 0.32), (1.12, 1.16), (0.24, 0.28)])
def test_hold_plan_accepts_exact_25fps_quote_and_clip_boundaries(start, end):
    from tenmin.render.timeline import _plan_hold_alignments

    script = hold_script()
    script.beats[0].clips = [Clip(episode=2, start=start, end=end)]
    plans, rejected, warnings = _plan_hold_alignments(
        script, two_chunk_track(), quote_track(start, end), 1000,
        frame_rate=25, cfg=RenderConfig(),
    )
    assert rejected == {} and set(plans) == {0}
    assert (plans[0].source_start, plans[0].source_end) == pytest.approx((start, end))
    assert plans[0].source_end - plans[0].source_start == pytest.approx(0.04)
    assert len(warnings) == 1


@pytest.mark.parametrize(("start", "end"), [(0.280000000001, 0.32), (0.28, 0.319999999999)])
def test_hold_plan_roundoff_policy_does_not_admit_genuine_offgrid_authorization(start, end):
    from tenmin.render.timeline import _plan_hold_alignments

    script = hold_script()
    script.beats[0].clips = [Clip(episode=2, start=start, end=end)]
    plans, rejected, warnings = _plan_hold_alignments(
        script, two_chunk_track(), quote_track(0.28, 0.32), 1000,
        frame_rate=25, cfg=RenderConfig(),
    )
    assert plans == {} and set(rejected) == {0}
    assert warnings == []


def test_hold_plan_preserves_exact_seven_frame_desired_silence():
    from tenmin.render.timeline import _plan_hold_alignments

    script, voice = hold_script(), two_chunk_track()
    script.beats[0].audio.holds[0].duration = 0.28
    voice.chunks[0].hold_after = 0.28
    plans, rejected, warnings = _plan_hold_alignments(
        script, voice, quote_track(114, 114.04), 1000,
        frame_rate=25, cfg=RenderConfig(),
    )
    assert rejected == {}
    assert (plans[0].source_start, plans[0].source_end) == pytest.approx((114, 114.28))
    assert warnings == []


def test_hold_plan_does_not_join_adjacent_clips_to_authorize_quote():
    from tenmin.render.timeline import _plan_hold_alignments

    script = hold_script()
    script.beats[0].clips = [
        Clip(episode=2, start=100, end=115), Clip(episode=2, start=115, end=120),
    ]
    plans, rejected, _ = _plan_hold_alignments(
        script, two_chunk_track(), quote_track(114, 117), 1000,
        frame_rate=None, cfg=RenderConfig(),
    )
    assert plans == {} and set(rejected) == {0}


def test_quote_in_actual_silence_is_retained():
    track = two_chunk_track()
    before = track.model_dump_json()
    script = hold_script()
    script_before = script.model_dump_json()
    timeline, warnings = build_timeline(script, track, 1000, dialogue=quote_track())
    assert warnings == []
    assert [(w.beat_id, w.hold_index, w.episode, w.start, w.end) for w in
            timeline.hold_windows] == [("b1", 0, 2, 8, 10)]
    assert timeline.hold_windows[0].source_start == 108
    assert len(timeline.segments) == 1
    assert (timeline.segments[0].source_start, timeline.segments[0].source_end,
            timeline.segments[0].timeline_start, timeline.segments[0].timeline_end) == (
                100, 120, 0, 20,
            )
    assert track.model_dump_json() == before
    assert script.model_dump_json() == script_before


def test_quote_outside_actual_silence_aligns_without_moving_next_narration():
    track = two_chunk_track()
    before = track.model_dump_json()
    timeline, warnings = build_timeline(hold_script(), track, 1000,
                                        dialogue=quote_track(114, 115))
    assert [(w.start, w.end) for w in timeline.hold_windows] == [(8, 10)]
    assert source_intervals(timeline.segments, 8, 10) == pytest.approx([(114, 116)])
    assert timeline.narration_offsets == pytest.approx([0, 10])
    assert timeline.total_seconds == pytest.approx(20)
    assert timeline.subtitles[-1].end == pytest.approx(20)
    assert timeline.segments[-1].timeline_end == pytest.approx(20)
    assert warnings == []
    assert track.model_dump_json() == before


@pytest.mark.parametrize("fps", [None, 24000 / 1001, 25, 30])
def test_long_quote_extends_only_working_silence_and_synchronizes_subtitles(fps):
    script, track, dialogue = hold_script(), two_chunk_track(), quote_track(114, 117)
    before = [obj.model_dump_json() for obj in (script, track, dialogue)]
    timeline, warnings = build_timeline(script, track, 1000, dialogue=dialogue, frame_rate=fps)
    window = timeline.hold_windows[0]
    assert window.start == 8 and window.end >= 11
    assert hold_coverage(source_intervals(timeline.segments, window.start, window.end),
                         114, 117) == pytest.approx(1)
    assert timeline.narration_offsets == pytest.approx([0, window.end])
    assert timeline.subtitles[1].start == window.end
    assert timeline.subtitles[1].end == pytest.approx(window.end + 10)
    assert timeline.total_seconds == pytest.approx(window.end + 10)
    assert timeline.segments[-1].timeline_end == pytest.approx(timeline.total_seconds)
    assert sum("时长调整" in w for w in warnings) == 1
    assert not any("撤销" in w for w in warnings)
    assert [obj.model_dump_json() for obj in (script, track, dialogue)] == before


@pytest.mark.parametrize("fps", [None, 24000 / 1001, 25, 30])
@pytest.mark.parametrize("tail", [False, True])
def test_alignment_preserves_mapping_outside_window_across_base_cuts(fps, tail):
    from tenmin.render.timeline import _align_hold_segments, _build_once, _plan_hold_alignments

    script, original = hold_script(), two_chunk_track()
    script.beats[0].clips = [
        Clip(episode=2, start=100, end=109),
        Clip(episode=2, start=200, end=211),
        Clip(episode=2, start=300, end=300.00001),
    ]
    original.chunks[0].duration = 8.013
    original.chunks[1].duration = 10.017
    if tail:
        script.beats[0].audio.holds[0].at = 2
        original.chunks[0].hold_after = 0
        original.chunks[1].hold_after = 2
    plans, rejected, _ = _plan_hold_alignments(
        script, original, quote_track(204, 207), 1000, frame_rate=fps, cfg=RenderConfig(),
    )
    assert rejected == {}
    working = original.model_copy(deep=True)
    for i, plan in plans.items():
        working.chunks[i].hold_after = plan.source_end - plan.source_start
    episodes = []
    base, _ = _build_once(script, working, 1000, frame_rate=fps,
                          exact_beat_ids={"b1"}, segment_episodes=episodes)
    base_before = base.model_dump_json()
    aligned, aligned_episodes, rejected = _align_hold_segments(base, episodes, working, plans)
    assert rejected == {}
    i = 1 if tail else 0
    start = base.narration_offsets[i] + working.chunks[i].duration
    end = start + working.chunks[i].hold_after
    assert hold_coverage(source_intervals(aligned.segments, start, end), 204, 207) == 1
    assert len(aligned_episodes) == len(aligned.segments)
    assert set(aligned_episodes) == {2}
    # Compare each outside fragment to its baseline mapping, not just union coverage.
    for seg in aligned.segments:
        if seg.timeline_end <= start or seg.timeline_start >= end:
            assert source_intervals(base.segments, seg.timeline_start, seg.timeline_end) == (
                pytest.approx([(seg.source_start, seg.source_end)])
            )
    assert aligned.segments[0].timeline_start == 0
    assert all(a.timeline_end == b.timeline_start for a, b in pairwise(aligned.segments))
    assert all(s.timeline_end > s.timeline_start and s.source_end > s.source_start
               for s in aligned.segments)
    assert aligned.segments[-1].timeline_end == pytest.approx(aligned.total_seconds, abs=1e-10)
    assert base.model_dump_json() == base_before
    public, _ = build_timeline(script, original, 1000, dialogue=quote_track(204, 207),
                               frame_rate=fps)
    assert public.segments == aligned.segments
    assert len(public.hold_windows) == 1


@pytest.mark.parametrize("fps", [None, 25, 30, 24000 / 1001])
def test_alignment_at_eof_trims_spare_silence_without_truncating_quote(fps):
    script, track = hold_script(), two_chunk_track()
    script.beats[0].clips = [Clip(episode=2, start=100, end=110),
                             Clip(episode=2, start=118.5, end=120)]
    # Short actual narration allows a valid base picture wholly inside the video.
    track.chunks[0].duration = .013
    track.chunks[1].duration = .017
    timeline, warnings = build_timeline(script, track, 120, dialogue=quote_track(119, 119.5),
                                        frame_rate=fps)
    window = timeline.hold_windows[0]
    played = source_intervals(timeline.segments, window.start, window.end)
    assert hold_coverage(played, 119, 119.5) == 1
    assert played[-1][1] <= 120
    assert window.end - window.start < 2
    assert timeline.segments[-1].timeline_end == pytest.approx(timeline.total_seconds)
    assert sum("时长调整" in w for w in warnings) == 1


def test_exact_timing_is_local_to_aligned_beats_and_preserves_legacy_nohold():
    from tenmin.render.timeline import _build_once

    script, track = hold_script(), two_chunk_track()
    script.beats.append(Beat(id="b2", label="尾", role="outro", narration="第三句。",
                             clips=[Clip(episode=2, start=300, end=301)]))
    track.chunks.append(VoiceChunk(beat_id="b2", index=1, text="第三句。", path="3.mp3",
                                  duration=1.013))
    timeline, _ = build_timeline(script, track, 1000, dialogue=quote_track(114, 115),
                                 frame_rate=25)
    assert timeline.segments[-1].duration == pytest.approx(1.0)  # old frame rounding
    assert timeline.segments[-1].timeline_start == pytest.approx(20)
    track.chunks[0].hold_after = 0
    legacy, legacy_warnings = _build_once(script, track, 1000, frame_rate=25)
    public, warnings = build_timeline(script, track, 1000, dialogue=quote_track(), frame_rate=25)
    assert public == legacy and warnings == legacy_warnings


def test_many_fractional_clips_close_at_actual_mp3_span_without_rounding_drift():
    script, track = hold_script(), two_chunk_track()
    track.chunks[0].duration = 8.013
    track.chunks[1].duration = 10.017
    script.beats[0].clips = [Clip(episode=2, start=100, end=120)] + [
        Clip(episode=2, start=200 + i, end=200.013 + i) for i in range(50)
    ]
    timeline, warnings = build_timeline(script, track, 1000, frame_rate=25,
                                        dialogue=quote_track(114, 115))
    assert len(timeline.hold_windows) == 1
    assert timeline.total_seconds == pytest.approx(20.03, abs=1e-10)
    assert timeline.segments[-1].timeline_end == pytest.approx(20.03, abs=1e-10)
    assert all(s.duration > 0 and s.timeline_end > s.timeline_start for s in timeline.segments)
    assert all(a.timeline_end == b.timeline_start for a, b in pairwise(timeline.segments))
    assert warnings == []


@pytest.mark.parametrize("case", ["gap", "other_beat", "other_episode", "short_window"])
def test_segment_replacement_rejects_uncovered_or_misattributed_silence(case):
    from tenmin.render.timeline import _align_hold_segments, _HoldAlignment

    track = two_chunk_track()
    segments = [TimelineSegment(beat_id="b1", source_start=100, source_end=120,
                                timeline_start=0, timeline_end=20)]
    episodes = [2]
    if case == "gap":
        segments[0].timeline_end = 9
    elif case == "other_beat":
        segments[0].beat_id = "b2"
    elif case == "other_episode":
        episodes[0] = 3
    plan = _HoldAlignment(0, 0, 114, 115 if case == "short_window" else 116)
    base = Timeline(episode=2, segments=segments, narration_offsets=[0, 10], total_seconds=20)
    before = base.model_dump_json()
    result, sidecar, rejected = _align_hold_segments(base, episodes, track, {0: plan})
    assert set(rejected) == {0}
    assert result.segments == base.segments and sidecar == episodes
    assert base.model_dump_json() == before


def test_failed_replacement_rebuilds_other_hold_and_reports_only_retained_adjustment():
    script = one_beat_script([
        Clip(episode=3, start=100, end=110), Clip(episode=2, start=200, end=210),
    ], [Hold(at=1, duration=2, quote="关键台词"),
        Hold(at=2, duration=2, quote="另一句台词")])
    script.beats[0].narration = "第一句。第二句。第三句。"
    track = VoiceTrack(episode=2, chunks=[
        VoiceChunk(beat_id="b1", index=1, text="第一句。", path="1.mp3",
                   duration=6, hold_after=2),
        VoiceChunk(beat_id="b1", index=2, text="第二句。", path="2.mp3",
                   duration=4, hold_after=2),
        VoiceChunk(beat_id="b1", index=3, text="第三句。", path="3.mp3", duration=6),
    ])
    dialogue = quote_track(206, 209)
    dialogue.lines.append(DialogueLine(idx=2, start=204, end=207,
                                        text="另一句台词", raw="另一句台词"))
    before = track.model_dump_json()
    timeline, warnings = build_timeline(script, track, 1000, dialogue=dialogue)
    assert [(w.hold_index, w.start, w.end) for w in timeline.hold_windows] == [(1, 10, 13)]
    assert source_intervals(timeline.segments, 10, 13) == pytest.approx([(204, 207)])
    assert timeline.narration_offsets == [0, 6, 13]
    assert timeline.total_seconds == 19
    assert sum("撤销" in w for w in warnings) == 1
    adjustments = [w for w in warnings if "时长调整" in w]
    assert len(adjustments) == 1 and "另一句台词" in adjustments[0]
    assert track.model_dump_json() == before


def test_exact_base_cannot_fabricate_picture_beyond_eof():
    from tenmin.render.timeline import _build_once

    script, track = hold_script(), two_chunk_track()
    script.beats[0].clips = [Clip(episode=2, start=118, end=120)]
    with pytest.raises(ValueError, match="源片长"):
        _build_once(script, track, 120, exact_beat_ids={"b1"})


def test_aligned_hold_preserves_pause_evidence_and_actual_mp3_endpoints():
    text = "一二三四五六七八，九十一二三四五六。"
    script, track = hold_script(), two_chunk_track()
    script.beats[0].narration = "第一句。" + text
    track.chunks[0].duration = 8.013
    track.chunks[1].text = text
    track.chunks[1].duration = 8.017
    timeline, _ = build_timeline(
        script, track, 1000, dialogue=quote_track(114, 117), frame_rate=25,
        cfg=RenderConfig(subtitle_soft_max_chars=12),
        pause_evidence={id(track.chunks[1]): []},
    )
    assert timeline.narration_offsets == pytest.approx([0, 11.013])
    assert [c.text for c in timeline.subtitles] == ["第一句。", text]
    assert timeline.subtitles[-1].end == pytest.approx(19.03)
    assert timeline.segments[-1].timeline_end == pytest.approx(19.03)


def test_two_holds_merged_in_one_voice_chunk_revoke_entire_silence():
    script = one_beat_script([Clip(episode=2, start=100, end=120)], [
        Hold(at=1, duration=1, quote="关键台词"), Hold(at=1, duration=1, quote="关键台词")])
    timeline, warnings = build_timeline(script, two_chunk_track(), 1000, dialogue=quote_track())
    assert timeline.total_seconds == pytest.approx(18)
    assert timeline.hold_windows == []
    assert any("合并" in w and "撤销" in w for w in warnings)


@pytest.mark.parametrize(("start", "end", "keep"), [
    (108, 109, True), (107.76, 109.76, True),
    (107.74, 109.74, False), (109, 111, False),
])
def test_coverage_threshold_is_inclusive_without_counting_tolerance(start, end, keep):
    from tenmin.render.timeline import _assess_holds, _build_once

    script, track = hold_script(), two_chunk_track()
    episodes = []
    timeline, _ = _build_once(script, track, 1000, segment_episodes=episodes)
    windows, rejected = _assess_holds(script, track, track, quote_track(start, end),
                                      timeline, RenderConfig(), episodes)
    assert bool(windows) is keep
    assert bool(rejected) is not keep


def test_coverage_merges_overlapping_source_intervals_without_double_counting():
    assert hold_coverage([(0, 7)], 0, 10) == pytest.approx(.7)
    assert hold_coverage([(0, 6.99)], 0, 10) < .7
    assert hold_coverage([(0, 6), (2, 8)], 0, 10) == pytest.approx(.8)
    assert hold_coverage([], 1, 1) == 0


def test_source_intervals_use_played_segment_coordinates():
    segments = [TimelineSegment(beat_id="b1", source_start=100, source_end=120,
                                timeline_start=0, timeline_end=10)]
    assert source_intervals(segments, 3, 6) == pytest.approx([(106, 112)])


def test_retraction_rechecks_remaining_hold_after_ratio_change():
    first = Beat(id="a", label="a", role="hook", narration="第一句。第二句。",
                 clips=[Clip(episode=2, start=100, end=120)],
                 audio=AudioDirection(holds=[Hold(at=1, duration=2, quote="关键台词")]))
    second = Beat(id="b", label="b", role="outro", narration="第三句。第四句。",
                  clips=[Clip(episode=2, start=200, end=220)],
                  audio=AudioDirection(holds=[Hold(at=1, duration=2, quote="不存在的句子")]))
    script = Script(show="剧名", episodes=[2], beats=[first, second])
    track = VoiceTrack(episode=2, chunks=[
        VoiceChunk(beat_id="a", index=1, text="第一句。", path="1.mp3", duration=8, hold_after=2),
        VoiceChunk(beat_id="a", index=2, text="第二句。", path="2.mp3", duration=10),
        VoiceChunk(beat_id="b", index=1, text="第三句。", path="3.mp3", duration=8, hold_after=2),
        VoiceChunk(beat_id="b", index=2, text="第四句。", path="4.mp3", duration=10),
    ])
    before = track.model_dump_json()
    timeline, warnings = build_timeline(script, track, 1000, dialogue=quote_track())
    assert timeline.narration_offsets == pytest.approx([0, 10, 20, 28])
    assert timeline.total_seconds == pytest.approx(38)
    assert [w.beat_id for w in timeline.hold_windows] == ["a"]
    assert sum("撤销" in w for w in warnings) == 1
    assert track.model_dump_json() == before


def test_interleaved_beats_cannot_retain_hold_over_actual_audio_narration():
    script = Script(show="剧名", episodes=[2], beats=[
        Beat(id="a", label="a", role="hook", narration="第一句。第二句。",
             clips=[Clip(episode=2, start=100, end=118)],
             audio=AudioDirection(holds=[Hold(at=2, duration=2, quote="关键台词")])),
        Beat(id="b", label="b", role="outro", narration="第三句。",
             clips=[Clip(episode=2, start=200, end=210)]),
    ])
    track = VoiceTrack(episode=2, chunks=[
        VoiceChunk(beat_id="a", index=1, text="第一句。", path="a1.mp3", duration=8),
        VoiceChunk(beat_id="b", index=1, text="第三句。", path="b.mp3", duration=10),
        VoiceChunk(beat_id="a", index=2, text="第二句。", path="a2.mp3",
                   duration=8, hold_after=2),
    ])
    before = track.model_dump_json()
    timeline, warnings = build_timeline(script, track, 1000,
                                        dialogue=quote_track(116, 117))
    # audio.py zips offsets with track.chunks, so b plays at [8, 18]
    # while the beat-order mapping would have claimed a's hold at [16, 18].
    b_start = timeline.narration_offsets[1]
    assert b_start < 16 < b_start + track.chunks[1].duration
    assert timeline.hold_windows == []
    assert timeline.total_seconds == pytest.approx(26)
    assert any("撤销" in warning for warning in warnings)
    assert track.model_dump_json() == before


def test_cross_episode_clip_cannot_supply_current_video_audio():
    script = hold_script()
    script.beats[0].clips[0].episode = 3
    timeline, warnings = build_timeline(script, two_chunk_track(), 1000, dialogue=quote_track())
    assert timeline.hold_windows == []
    assert timeline.total_seconds == pytest.approx(18)
    assert any("同集" in w and "授权" in w for w in warnings)


def test_orphan_voice_silence_is_removed_without_quote_guess():
    timeline, warnings = build_timeline(
        one_beat_script([Clip(episode=2, start=100, end=120)]),
        two_chunk_track(), 1000, dialogue=quote_track())
    assert timeline.total_seconds == pytest.approx(18)
    assert any("身份" in w and "撤销" in w for w in warnings)


def test_unknown_beat_silence_is_retracted_without_key_error():
    track = two_chunk_track()
    track.chunks[0].beat_id = "missing"
    timeline, warnings = build_timeline(hold_script(), track, 1000, dialogue=quote_track())
    assert timeline.hold_windows == []
    assert any("找不到" in w and "撤销" in w for w in warnings)


def test_speech_overlapping_hold_window_retracts_silence():
    track = two_chunk_track()
    # Inject an overlapping offset to test the safety gate independently of the
    # normally serial timeline constructor.
    from tenmin.render.timeline import _assess_holds
    timeline = Timeline(episode=2, narration_offsets=[0, 8.5], segments=[
        TimelineSegment(beat_id="b1", source_start=100, source_end=121,
                        timeline_start=0, timeline_end=21)])
    windows, rejected = _assess_holds(hold_script(), track, track, quote_track(),
                                      timeline, RenderConfig(), [2])
    assert windows == []
    assert 0 in rejected


def test_valid_hold_window_survives_timeline_serialization():
    timeline, _ = build_timeline(hold_script(), two_chunk_track(), 1000,
                                 dialogue=quote_track())
    restored = Timeline.model_validate_json(timeline.model_dump_json())
    assert restored.hold_windows == timeline.hold_windows


def test_discontinuous_source_playback_retracts_even_with_coverage():
    from tenmin.render.timeline import _assess_holds, _build_once

    script = one_beat_script([Clip(episode=2, start=100, end=109),
                              Clip(episode=2, start=200, end=211)],
                             [Hold(at=1, duration=2, quote="关键台词")])
    track, episodes = two_chunk_track(), []
    timeline, _ = _build_once(script, track, 1000, segment_episodes=episodes)
    windows, rejected = _assess_holds(script, track, track, quote_track(200, 201),
                                      timeline, RenderConfig(), episodes)
    assert windows == []
    assert set(rejected) == {0}


def test_two_holds_in_one_beat_converge_after_scale_changes():
    script = one_beat_script([Clip(episode=2, start=100, end=120)], [
        Hold(at=1, duration=2, quote="不存在的句子"),
        Hold(at=2, duration=2, quote="关键台词")])
    script.beats[0].narration = "第一句。第二句。第三句。"
    track = VoiceTrack(episode=2, chunks=[
        VoiceChunk(beat_id="b1", index=1, text="第一句。", path="1.mp3", duration=4, hold_after=2),
        VoiceChunk(beat_id="b1", index=2, text="第二句。", path="2.mp3", duration=4, hold_after=2),
        VoiceChunk(beat_id="b1", index=3, text="第三句。", path="3.mp3", duration=8),
    ])
    before = track.model_dump_json()
    # Removing the first silence relocates the second to [8,10]; replacement
    # must use the rebuilt coordinates rather than the obsolete [10,12].
    timeline, warnings = build_timeline(script, track, 1000,
                                        dialogue=quote_track(111.7, 111.9))
    assert [(w.hold_index, w.start, w.end) for w in timeline.hold_windows] == [(1, 8, 10)]
    assert source_intervals(timeline.segments, 8, 10) == pytest.approx([(111.7, 113.7)])
    assert timeline.narration_offsets == pytest.approx([0, 4, 10])
    assert timeline.total_seconds == pytest.approx(18)
    assert sum("撤销" in w for w in warnings) == 1
    assert track.model_dump_json() == before


def test_dialogue_path_preserves_cached_pause_evidence_for_display_cues():
    text = "一二三四五六七八，九十一二三四五六。"
    chunk = VoiceChunk(beat_id="b1", index=1, text=text, path="c.mp3", duration=8)
    track = VoiceTrack(episode=2, chunks=[chunk])
    script = one_beat_script([Clip(episode=2, start=100, end=108)])
    timeline, warnings = build_timeline(script, track, 1000, dialogue=quote_track(),
                                        cfg=RenderConfig(subtitle_soft_max_chars=12),
                                        pause_evidence={id(chunk): []})
    assert warnings == []
    assert [cue.text for cue in timeline.subtitles] == [text]


def test_mismatched_chunk_hold_identity_retracts_without_mutating_voice():
    track = two_chunk_track()
    track.chunks[0].text = "不同的句子。"
    before = track.model_dump_json()
    timeline, warnings = build_timeline(hold_script(), track, 1000, dialogue=quote_track())
    assert timeline.hold_windows == []
    assert timeline.total_seconds == pytest.approx(18)
    assert any("句界不符" in w and "撤销" in w for w in warnings)
    assert track.model_dump_json() == before


def test_dialogue_must_match_voice_episode():
    dialogue = quote_track()
    dialogue.episode = 3
    with pytest.raises(ValueError, match="集号"):
        build_timeline(hold_script(), two_chunk_track(), 1000, dialogue=dialogue)


def test_intermediate_hold_boundary_hidden_inside_chunk_is_retracted():
    script = one_beat_script([Clip(episode=2, start=100, end=120)], [
        Hold(at=1, duration=2, quote="关键台词")])
    track = VoiceTrack(episode=2, chunks=[VoiceChunk(
        beat_id="b1", index=1, text="第一句。第二句。", path="merged.mp3",
        duration=18, hold_after=2)])
    timeline, warnings = build_timeline(script, track, 1000, dialogue=quote_track())
    assert timeline.hold_windows == []
    assert timeline.total_seconds == pytest.approx(18)
    assert any("中间留白边界" in w for w in warnings)


def test_beat_audio_seconds_includes_holds():
    assert beat_audio_seconds(two_chunk_track().chunks) == pytest.approx(20.0)


def test_beat_clip_seconds_sums_clip_durations():
    beat = one_beat_script(
        [Clip(episode=2, start=100.0, end=140.0), Clip(episode=2, start=200.0, end=220.0)]
    ).beats[0]
    assert beat_clip_seconds(beat) == pytest.approx(60.0)


def test_scale_ratio_shrinks_when_material_is_longer():
    assert scale_ratio(20.0, 40.0) == pytest.approx(0.5)


def test_scale_ratio_grows_when_narration_is_longer():
    assert scale_ratio(30.0, 10.0) == pytest.approx(3.0)


def test_scale_ratio_on_zero_clip_seconds_is_zero():
    assert scale_ratio(20.0, 0.0) == 0.0


def test_chunks_by_beat_groups_in_order():
    track = VoiceTrack(
        episode=2,
        chunks=[
            VoiceChunk(beat_id="b1", index=1, text="a", path="chunk_001.mp3", duration=1.0),
            VoiceChunk(beat_id="b2", index=1, text="b", path="chunk_002.mp3", duration=2.0),
            VoiceChunk(beat_id="b1", index=2, text="c", path="chunk_003.mp3", duration=3.0),
        ],
    )
    grouped = chunks_by_beat(track)
    assert [c.text for c in grouped["b1"]] == ["a", "c"]
    assert [c.text for c in grouped["b2"]] == ["b"]


def test_build_timeline_scales_single_clip():
    script = one_beat_script([Clip(episode=2, start=100.0, end=140.0)])
    timeline, warnings = build_timeline(script, two_chunk_track(), source_duration=1400.0)
    assert warnings == []
    assert len(timeline.segments) == 1
    seg = timeline.segments[0]
    assert seg.beat_id == "b1"
    assert seg.source_start == pytest.approx(100.0)
    assert seg.source_end == pytest.approx(120.0)
    assert seg.timeline_start == pytest.approx(0.0)
    assert seg.timeline_end == pytest.approx(20.0)
    assert timeline.total_seconds == pytest.approx(20.0)
    assert timeline.episode == 2


def test_build_timeline_places_subtitles_and_offsets():
    script = one_beat_script([Clip(episode=2, start=100.0, end=140.0)])
    timeline, _ = build_timeline(script, two_chunk_track(), source_duration=1400.0)
    assert [(c.start, c.end, c.text) for c in timeline.subtitles] == [
        (0.0, 8.0, "第一句。"),
        (10.0, 20.0, "第二句。"),
    ]
    # hold 期间没有字幕，画面干净、只有原声
    assert timeline.narration_offsets == pytest.approx([0.0, 10.0])


def test_build_timeline_splits_multi_sentence_chunk_into_per_sentence_cues():
    """一个 chunk 里如果有多句话，字幕要按句切开、按字数比例分配时间，
    不能整段话一次性挂在屏幕上几十秒。"""
    script = one_beat_script([Clip(episode=2, start=100.0, end=140.0)])
    chunks = [
        VoiceChunk(
            beat_id="b1", index=1,
            text="第一句。第二句更长一些。",
            path="chunk_001.mp3", duration=12.0,
        )
    ]
    track = VoiceTrack(episode=2, chunks=chunks, total_seconds=12.0)
    timeline, warnings = build_timeline(script, track, source_duration=1400.0)
    assert warnings == []
    cues = timeline.subtitles
    assert [c.text for c in cues] == ["第一句。", "第二句更长一些。"]
    # 4 字 vs 8 字，12 秒按比例切成 4 秒 / 8 秒
    assert cues[0].start == pytest.approx(0.0)
    assert cues[0].end == pytest.approx(4.0)
    assert cues[1].start == pytest.approx(4.0)
    assert cues[1].end == pytest.approx(12.0)
    # 音频游标只按整个 chunk 的时长推进一次，不受切句影响
    assert timeline.narration_offsets == pytest.approx([0.0])


@pytest.mark.parametrize(("text", "seconds", "split"), [
    ("一二三四五六七八，九十一二三四五六。", 8.0, True),
    ("这是一段没有任何停顿的很长很长很长的旁白", 8.0, False),
    ("一二三四五六七八九十一，啊", 8.0, False),
    ("一二三四五六七八，九十一二三四五六", 1.0, False),
])
def test_display_cues_split_without_loss_or_flash(text, seconds, split):
    cfg = RenderConfig(subtitle_soft_max_chars=12, subtitle_min_seconds=0.7)
    chunk = VoiceChunk(beat_id="b1", index=1, text=text, path="c.mp3", duration=seconds)
    cues = sentence_cues(chunk, 3, cfg=cfg)
    assert (len(cues) > 1) is split
    assert "".join(c.text for c in cues) == text
    assert cues[0].start == 3 and cues[-1].end == 3 + seconds
    assert all(a.end == b.start for a, b in pairwise(cues))
    if split:
        assert all(c.end - c.start >= 0.7 for c in cues)
        assert not any("过长" in w for w in check_cue_legibility(
            cues, max_chars=12, max_lines=0, min_seconds=0))
    else:
        assert any("过长" in w for w in check_cue_legibility(
            cues, max_chars=12, max_lines=0, min_seconds=0))


@pytest.mark.parametrize(("seconds", "expected_texts"), [
    (2.0, ["一二三四五六七八，   九十一"]),
    (3.2, ["一二三四五六七八，", "   九十一"]),
])
def test_display_split_uses_actual_cue_weights_for_minimum_duration(seconds, expected_texts):
    """空格占字符位置却不占 narration_chars，预检与最终时长必须同口径。"""
    text = "一二三四五六七八，   九十一"
    cfg = RenderConfig(subtitle_soft_max_chars=12, subtitle_min_seconds=0.7)
    chunk = VoiceChunk(beat_id="b1", index=1, text=text, path="c.mp3", duration=seconds)

    cues = sentence_cues(chunk, 3.0, cfg=cfg)

    assert [cue.text for cue in cues] == expected_texts
    assert "".join(cue.text for cue in cues) == text
    assert cues[0].start == 3.0 and cues[-1].end == 3.0 + seconds
    assert all(a.end == b.start for a, b in pairwise(cues))
    assert all(cue.end - cue.start >= cfg.subtitle_min_seconds for cue in cues)
    if len(cues) == 2:
        assert cues[-1].end - cues[-1].start == pytest.approx(seconds * 3 / 12)


def test_display_split_tries_earlier_stop_when_greedy_choice_strands_remainder():
    text = "甲" * 7 + "，" + "乙" * 3 + "，" + "丙" * 4 + "，" + "丁" * 11
    chunk = VoiceChunk(beat_id="b1", index=1, text=text, path="c.mp3", duration=14.0)
    cues = sentence_cues(chunk, 0.0, cfg=RenderConfig(subtitle_soft_max_chars=12))
    assert [cue.text for cue in cues] == [
        "甲" * 7 + "，", "乙" * 3 + "，" + "丙" * 4 + "，", "丁" * 11,
    ]
    assert "".join(cue.text for cue in cues) == text
    assert all(a.end == b.start for a, b in pairwise(cues))
    assert cues[-1].end == 14.0


def test_display_split_rejects_unverified_boundary_without_snapping():
    text = "一二三四五六七八，九十一二三四五六。"
    chunk = VoiceChunk(beat_id="b1", index=1, text=text, path="c.mp3", duration=8.0)
    cfg = RenderConfig(subtitle_soft_max_chars=12)
    assert [c.text for c in sentence_cues(chunk, 0.0, cfg=cfg, pauses=[])] == [text]
    # 预测切点是 4 秒；0.25s 以内才允许，时间仍是预测值而非停顿边界。
    accepted = sentence_cues(chunk, 0.0, cfg=cfg, pauses=[(4.20, 4.50)])
    assert len(accepted) == 2
    assert accepted[0].end == pytest.approx(4.0)
    assert [c.text for c in sentence_cues(chunk, 0.0, cfg=cfg, pauses=[(4.251, 4.50)])] == [text]


def test_build_timeline_passes_per_chunk_pause_evidence_to_display_only():
    cfg = RenderConfig(subtitle_soft_max_chars=12)
    text = "一二三四五六七八，九十一二三四五六。"
    chunk = VoiceChunk(beat_id="b1", index=1, text=text, path="c.mp3", duration=8.0)
    track = VoiceTrack(episode=2, chunks=[chunk], total_seconds=8.0)
    script = one_beat_script([Clip(episode=2, start=100, end=108)])
    timeline, _ = build_timeline(
        script, track, 1400.0, cfg=cfg, pause_evidence={id(chunk): []}
    )
    assert [cue.text for cue in timeline.subtitles] == [text]
    assert timeline.narration_offsets == [0.0]
    assert timeline.total_seconds == 8.0


def test_display_split_can_fall_back_to_earlier_audio_verified_cut():
    text = "甲" * 7 + "，" + "乙" * 3 + "，" + "丙" * 4 + "，" + "丁" * 11
    chunk = VoiceChunk(beat_id="b1", index=1, text=text, path="c.mp3", duration=28.0)
    cfg = RenderConfig(subtitle_soft_max_chars=12)
    # 最后可选断点 12s 无静音；较早的 8s + 后续 17s 可用。
    cues = sentence_cues(chunk, 0.0, cfg=cfg, pauses=[(7.9, 8.1), (16.9, 17.1)])
    assert [c.end for c in cues] == pytest.approx([8.0, 17.0, 28.0])


def test_cached_real_chunk_rejects_the_unverified_bathroom_cut():
    original = Path(__file__).resolve().parents[3] / "work/saijo/04_voice/E02"
    audio = original / "chunk_009.mp3"
    meta = original.parent / "E02.voice.json"
    if not audio.is_file() or not meta.is_file() or shutil.which("ffmpeg") is None:
        pytest.skip("原仓真实缓存配音不在当前环境")
    chunk = VoiceChunk(**next(
        item for item in json.loads(meta.read_text(encoding="utf-8"))["chunks"]
        if item["path"] == audio.name
    ))
    pauses = detect_voice_pauses(audio)
    cues = sentence_cues(chunk, 0, pauses=pauses)
    assert any(c.text.endswith("浴室，") for c in sentence_cues(chunk, 0)[:-1])
    assert all(not c.text.endswith("浴室，") for c in cues[:-1])
    assert "".join(c.text for c in cues) == chunk.text
    assert cues[-1].end == chunk.duration


def test_detect_voice_pauses_from_generated_wav(tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("需要 ffmpeg 生成并分析本地测试音频")
    wav = tmp_path / "voice.wav"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        "sine=frequency=440:duration=0.5", "-f", "lavfi", "-i",
        "anullsrc=r=44100:cl=mono:d=0.35", "-f", "lavfi", "-i",
        "sine=frequency=440:duration=0.5", "-filter_complex",
        "[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]", "-map", "[a]", str(wav),
    ], check=True, capture_output=True)
    pauses = detect_voice_pauses(wav)
    assert any(start == pytest.approx(0.5, abs=0.03) and end == pytest.approx(0.85, abs=0.03)
               for start, end in pauses)


def test_display_split_respects_existing_sentence_weights_and_exact_end():
    cfg = RenderConfig(subtitle_soft_max_chars=12)
    text = "好。" + "一二三四五六七八，九十一二三四五六。"
    chunk = VoiceChunk(beat_id="b1", index=1, text=text, path="c.mp3", duration=10.0)
    cues = sentence_cues(chunk, 2.0, cfg=cfg)
    assert [c.text for c in cues] == ["好。", "一二三四五六七八，", "九十一二三四五六。"]
    assert "".join(c.text for c in cues) == text
    assert cues[0].end == pytest.approx(3.0)
    assert all(a.end == b.start for a, b in pairwise(cues))
    assert cues[-1].end == 12.0


def test_build_timeline_uses_config_for_display_only_splits():
    cfg = RenderConfig(subtitle_soft_max_chars=12)
    text = "一二三四五六七八，九十一二三四五六。"
    chunk = VoiceChunk(beat_id="b1", index=1, text=text, path="c.mp3", duration=8.0)
    track = VoiceTrack(episode=2, chunks=[chunk], total_seconds=8.0)
    timeline, warnings = build_timeline(
        one_beat_script([Clip(episode=2, start=100, end=108)]),
        track, source_duration=1400.0, cfg=cfg,
    )
    assert warnings == []
    assert len(timeline.subtitles) == 2
    assert "".join(c.text for c in timeline.subtitles) == text
    assert timeline.narration_offsets == [0.0]
    assert timeline.total_seconds == 8.0


def test_build_timeline_scales_two_clips_proportionally():
    script = one_beat_script(
        [Clip(episode=2, start=100.0, end=140.0), Clip(episode=2, start=200.0, end=220.0)]
    )
    chunks = [
        VoiceChunk(beat_id="b1", index=1, text="第一句。", path="chunk_001.mp3", duration=30.0)
    ]
    track = VoiceTrack(episode=2, chunks=chunks, total_seconds=30.0)
    timeline, warnings = build_timeline(script, track, source_duration=1400.0)
    assert warnings == []
    first, second = timeline.segments
    # ratio = 30 / 60 = 0.5
    assert (first.source_start, first.source_end) == pytest.approx((100.0, 120.0))
    assert (first.timeline_start, first.timeline_end) == pytest.approx((0.0, 20.0))
    assert (second.source_start, second.source_end) == pytest.approx((200.0, 210.0))
    assert (second.timeline_start, second.timeline_end) == pytest.approx((20.0, 30.0))


def test_build_timeline_clamps_at_source_end_with_warning():
    script = one_beat_script([Clip(episode=2, start=100.0, end=110.0)])
    chunks = [
        VoiceChunk(beat_id="b1", index=1, text="第一句。", path="chunk_001.mp3", duration=30.0)
    ]
    track = VoiceTrack(episode=2, chunks=chunks, total_seconds=30.0)
    timeline, warnings = build_timeline(script, track, source_duration=120.0)
    # ratio = 3.0，本该切到 130，源片只有 120
    assert timeline.segments[0].source_end == pytest.approx(120.0)
    assert timeline.segments[0].timeline_end == pytest.approx(20.0)
    assert any("钳到片尾" in w for w in warnings)
    # 画面 20s 与音频 30s 相差超过 0.5s，应额外报一条
    assert any("相差超过" in w for w in warnings)


def test_build_timeline_warns_on_beat_without_chunks():
    script = one_beat_script([Clip(episode=2, start=100.0, end=140.0)])
    timeline, warnings = build_timeline(
        script, VoiceTrack(episode=2, chunks=[]), source_duration=1400.0
    )
    assert timeline.segments == []
    assert any("没有配音 chunk" in w for w in warnings)


def test_build_timeline_rejects_beat_without_clips():
    """有 chunk 却一个 clip 都没有 = 音频占了时间、画面没有输出 → 此后全片失同步。

    原来这里只报一条 warning 就继续：音频游标已经推进（字幕也照样产出），而画面
    游标没动，于是**后面每一段画面都相对旁白整体前移**。硬失败才是对的，理由见
    build_timeline 的 docstring。
    """
    script = one_beat_script([])
    with pytest.raises(ValueError) as exc:
        build_timeline(script, two_chunk_track(), source_duration=1400.0)
    assert "b1" in str(exc.value)
    assert "20.0" in str(exc.value)


def test_build_timeline_rejects_beat_whose_clips_all_fall_outside_the_source():
    """clip 被逐条丢弃到一个不剩，跟「压根没写 clip」是同一种失同步。"""
    script = one_beat_script([Clip(episode=2, start=200.0, end=240.0)])
    with pytest.raises(ValueError) as exc:
        build_timeline(script, two_chunk_track(), source_duration=150.0)
    assert "b1" in str(exc.value)


def test_build_timeline_keeps_going_when_the_beat_still_has_one_clip():
    """降级的边界：同一个 beat 里丢掉一条、留下一条时照旧只报 warning。"""
    script = one_beat_script(
        [Clip(episode=2, start=200.0, end=240.0), Clip(episode=2, start=10.0, end=50.0)]
    )
    timeline, warnings = build_timeline(script, two_chunk_track(), source_duration=150.0)
    assert len(timeline.segments) == 1
    assert any("超出源片长" in w for w in warnings)


def test_build_timeline_segments_are_contiguous_and_monotonic():
    script = Script(
        show="剧名",
        episodes=[2],
        beats=[
            Beat(
                id="b1",
                label="Hook",
                role="hook",
                narration="第一句。",
                clips=[Clip(episode=2, start=100.0, end=140.0)],
            ),
            Beat(
                id="b2",
                label="收尾",
                role="outro",
                narration="第二句。",
                clips=[Clip(episode=2, start=300.0, end=340.0)],
            ),
        ],
    )
    track = VoiceTrack(
        episode=2,
        chunks=[
            VoiceChunk(beat_id="b1", index=1, text="第一句。", path="chunk_001.mp3", duration=10.0),
            VoiceChunk(beat_id="b2", index=1, text="第二句。", path="chunk_002.mp3", duration=20.0),
        ],
        total_seconds=30.0,
    )
    timeline, warnings = build_timeline(script, track, source_duration=1400.0)
    assert warnings == []
    starts = [s.timeline_start for s in timeline.segments]
    assert starts == sorted(starts)
    for previous, current in zip(timeline.segments, timeline.segments[1:], strict=False):
        assert current.timeline_start == pytest.approx(previous.timeline_end)
    assert timeline.segments[-1].timeline_end == pytest.approx(timeline.total_seconds)


# --- 帧边界对齐 -----------------------------------------------------------


def test_align_to_frame_snaps_to_the_nearest_frame():
    fps = 24000 / 1001  # 23.976023976…
    assert align_to_frame(0.0, fps) == pytest.approx(0.0)
    # 一帧 = 0.0417 秒。0.05 秒最近的是第 1 帧（0.04171），不是第 0 帧。
    assert align_to_frame(0.05, fps) == pytest.approx(1 / fps)
    assert align_to_frame(0.02, fps) == pytest.approx(0.0)
    # 已经落在边界上的值必须原样返回（不能被浮点误差推走一帧）
    assert align_to_frame(2400 / fps, fps) == pytest.approx(2400 / fps)


def test_align_to_frame_is_a_noop_without_a_frame_rate():
    assert align_to_frame(1.234, None) == pytest.approx(1.234)


def test_build_timeline_aligns_segment_bounds_to_frame_boundaries():
    """记进 timeline.json 的数字必须就是 ffmpeg 会用的那个帧边界。

    不对齐时每段首尾各被 ffmpeg 按帧取整一次，段时长与声明值差最多一帧，
    23 段累起来就是成片时长与 total_seconds 对不上的那个零点几秒。
    """
    fps = 24000 / 1001
    script = one_beat_script([Clip(episode=2, start=100.0, end=140.0)])
    timeline, warnings = build_timeline(
        script, two_chunk_track(), source_duration=1400.0, frame_rate=fps
    )
    assert warnings == []
    seg = timeline.segments[0]
    for value in (seg.source_start, seg.source_end):
        # 每个边界都必须是整数个帧
        assert (value * fps) == pytest.approx(round(value * fps), abs=1e-6)
    assert seg.source_start == pytest.approx(align_to_frame(100.0, fps))
    # 段时长是整数个帧，所以画面坐标也跟着变成帧的整数倍
    assert (seg.duration * fps) == pytest.approx(round(seg.duration * fps), abs=1e-6)
    assert timeline.frame_rate == pytest.approx(fps)


def test_build_timeline_without_frame_rate_keeps_the_raw_bounds():
    """帧率未知时不猜：边界原样落盘（老行为）。"""
    script = one_beat_script([Clip(episode=2, start=100.0, end=140.0)])
    timeline, _ = build_timeline(script, two_chunk_track(), source_duration=1400.0)
    assert timeline.segments[0].source_start == pytest.approx(100.0)
    assert timeline.segments[0].source_end == pytest.approx(120.0)
    assert timeline.frame_rate is None


def test_build_timeline_drops_a_clip_with_a_negative_start():
    """`clip.start` 只被拦过上界。负数会原样变成 `trim=start=-3.000`。

    validate.py 拦得住 LLM 那条路（它按 DialogueTrack.duration 查 [0, 片长]），
    但 script.json 是文档里写明的人工编辑面，手改成负数就直接漏到这里。
    """
    script = one_beat_script(
        [Clip(episode=2, start=-3.0, end=20.0), Clip(episode=2, start=10.0, end=50.0)]
    )
    timeline, warnings = build_timeline(
        script, two_chunk_track(), source_duration=1400.0
    )
    assert [s.source_start for s in timeline.segments] == pytest.approx([10.0])
    assert any("-3.0" in w and "丢弃" in w for w in warnings)


def test_build_timeline_drops_a_clip_with_a_non_finite_start():
    """NaN 比谁都不大也不小，两道边界检查都拦不住它，最后会写出非法 JSON。"""
    script = one_beat_script(
        [
            Clip(episode=2, start=float("nan"), end=20.0),
            Clip(episode=2, start=10.0, end=50.0),
        ]
    )
    timeline, warnings = build_timeline(
        script, two_chunk_track(), source_duration=1400.0
    )
    assert [s.source_start for s in timeline.segments] == pytest.approx([10.0])
    assert any("nan" in w.lower() for w in warnings)


def test_build_timeline_drift_tolerance_comes_from_config():
    from tenmin.config import RenderConfig

    script = one_beat_script([Clip(episode=2, start=100.0, end=110.0)])
    chunks = [
        VoiceChunk(beat_id="b1", index=1, text="第一句。", path="chunk_001.mp3", duration=30.0)
    ]
    track = VoiceTrack(episode=2, chunks=chunks, total_seconds=30.0)
    # 画面被钳到片尾只剩 20 秒，音频 30 秒 → 默认 0.5 秒容忍度下必报
    _, warnings = build_timeline(script, track, source_duration=120.0)
    assert any("相差超过" in w for w in warnings)
    _, loose = build_timeline(
        script, track, source_duration=120.0, cfg=RenderConfig(drift_tolerance=20.0)
    )
    assert not any("相差超过" in w for w in loose)


# --- 相邻 cue 共享精确边界，不插间隙（刻意的决定，锁住它）-----------------
#
# 这不是一个 TDD 循环（没有改任何行为），是把 B3 的结论钉下来：实测 10 集已生成的
# .ass 共 362 条 Dialogue，`end == start` 0 条、`end < start` 0 条、相邻重叠 0 条，
# 298 对相邻 cue 在厘秒级恰好首尾相接。插 20–40ms 间隙会让这 298 处每一处都多一次
# 字幕闪断，换来的是一个测不到的问题。理由全文见 sentence_cues 的 docstring。


def test_sentence_cues_hand_off_at_exactly_the_same_instant():
    chunk = VoiceChunk(
        beat_id="b1", index=1, text="第一句。第二句。第三句。", path="c.mp3", duration=9.0
    )
    cues = sentence_cues(chunk, 100.0)
    assert len(cues) == 3
    for before, after in pairwise(cues):
        assert after.start == before.end
    assert cues[0].start == 100.0
    assert cues[-1].end == pytest.approx(109.0)


def test_sentence_cues_never_produce_a_zero_length_cue():
    """最短的一句（1 个字）在最短的 chunk 里也拿得到非零时长。

    结构上的下界：cue 时长 = 句字数 × (chunk 时长 / chunk 字数)，而 render/tts.py 的
    时长体检把 chunk 时长压在 ≈0.11 秒/字以上，所以厘秒精度下也不会舍成 0。
    """
    chunk = VoiceChunk(
        beat_id="b1", index=1, text="好。" + "一二三四五六七八九十" * 5, path="c.mp3", duration=11.6
    )
    cues = sentence_cues(chunk, 0.0)
    assert min(cue.end - cue.start for cue in cues) > 0.01
