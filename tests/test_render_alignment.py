from itertools import pairwise

import pytest

from tenmin.models import (
    DialogueLine,
    DialogueTrack,
    HoldWindow,
    SubtitleCue,
    Timeline,
    TimelineSegment,
)
from tenmin.render.alignment import apply_alignment
from tenmin.render.timeline import source_intervals
from tenmin.script.alignment import CueRef, Part


def seg(a, b, source, beat='a'):
    return TimelineSegment(beat_id=beat, timeline_start=a, timeline_end=b,
                           source_start=source, source_end=source + (b - a))


def base(segments, times, fps=None):
    return Timeline(episode=1, segments=segments, frame_rate=fps,
                    total_seconds=segments[-1].timeline_end, narration_offsets=[0],
                    subtitles=[SubtitleCue(start=a, end=b, text='走吧') for a, b in times])


def run(t, mids, *, minimum=1, back=5, duration=100, refs=None, bindings=None, **ranges):
    track = DialogueTrack(episode=1, duration=duration, lines=[
        DialogueLine(idx=9, text='来', raw='来', start=m - .01, end=m + .01)
        for m in mids if m is not None], **ranges)
    if refs is None:
        refs = [CueRef(i, 0, i - 1, c.text) for i, c in enumerate(t.subtitles, 1)]
    if bindings is None:
        ids = iter(range(1, len(track.lines) + 1))
        bindings = {i: [Part(text='走吧', dialogue_id=0 if m is None else next(ids))]
                    for i, m in enumerate(mids, 1)}
    before = t.model_dump()
    new, warnings = apply_alignment(t, refs, bindings, track, source_duration=duration,
                                    min_clip_seconds=minimum, max_backtrack_seconds=back)
    assert t.model_dump() == before
    assert new.model_dump(exclude={'segments', 'alignment_frame_lock'}) == t.model_dump(exclude={'segments'})
    if new is not t and t.frame_rate is not None:
        assert new.model_dump()['alignment_frame_lock'] is True
    else:
        assert 'alignment_frame_lock' not in new.model_dump()
    if new is not t:
        assert all(x.timeline_end == y.timeline_start for x, y in pairwise(new.segments))
    assert new.segments[-1].timeline_end == t.segments[-1].timeline_end
    assert sum(s.duration for s in new.segments) == pytest.approx(t.total_seconds)
    return new, ''.join(warnings)


def test_cross_original_cut_and_preserve_unbound_edges():
    t = base([seg(0, 3, 0), seg(3, 8, 40)], [(0, 1), (1, 5), (5, 8)])
    new, msg = run(t, [None, 20, None])
    assert new.segments == [seg(0, 1, 0), seg(1, 5, 18), seg(5, 8, 42)]
    for count in ('候选 1', '采用 1', '无依据 2', '太短 0', '冲突 0', '禁区 0'):
        assert count in msg


@pytest.mark.parametrize('refs', [[CueRef(1, 0, 0, '错')],
                                  [CueRef(1, 0, 0, '错'), CueRef(2, 0, 1, '走吧')],
                                  [CueRef(1, 0, 1, '走吧'), CueRef(2, 0, 0, '走吧')],
                                  [CueRef(2, 0, 0, '走吧'), CueRef(1, 0, 1, '走吧')]])
def test_recheck_order_even_with_identical_text(refs):
    t = base([seg(0, 4, 0)], [(0, 2), (2, 4)])
    new, msg = run(t, [10, 20], refs=refs)
    assert new is t and '字幕' in msg


def test_beat_change_blocks_crossing_but_allows_flashback():
    t = base([seg(0, 3, 0), seg(3, 6, 40, 'b')], [(2, 4)])
    assert run(t, [10])[0] is t
    t = base(t.segments, [(0, 3), (3, 6)])
    assert run(t, [55, 10])[0].segments == [seg(0, 3, 53.5), seg(3, 6, 8.5, 'b')]


def test_hold_freezes_output_quote_and_extra_played_source_across_beats():
    t = base([seg(0, 3, 0), seg(3, 5, 30), seg(5, 8, 70, 'b')], [(0, 2), (2, 5), (5, 8)])
    t.hold_windows = [HoldWindow(episode=1, beat_id='a', hold_index=0, quote='来',
                                 start=3, end=5, source_start=30, source_end=31)]
    new, msg = run(t, [7, 20, 31.8])
    assert new.segments == [seg(0, 2, 6), seg(2, 3, 2), *t.segments[1:]]
    assert '采用 1' in msg
    assert run(t, [None, None, 30.5])[0] is t


@pytest.mark.parametrize('key', ['op_range', 'ed_range', 'preview_range', 'exclude_ranges'])
def test_shift_away_from_ban_or_reject_after_frame_rounding(key):
    t = base([seg(0, 3, 0)], [(0, 3)], 10)
    ban = (5, 10.02)
    ranges = {key: [ban] if key == 'exclude_ranges' else ban}
    assert run(t, [10.3], **ranges)[0].segments[0].source_start == 10.1
    new, msg = run(t, [10.06], **ranges)
    assert new is t and '禁区 1' in msg


def test_video_bounds_inward_only():
    t = base([seg(0, 3, 4)], [(0, 3)], 10)
    assert run(t, [.1])[0].segments == [seg(0, 3, 0)]
    assert run(t, [9.9], duration=10.09)[0].segments == [seg(0, 3, 7)]
    assert run(t, [10.05], duration=10.09)[0] is t


def test_shift_adjacent_overlaps_against_each_other_and_base():
    t = base([seg(0, 4, 0)], [(0, 2), (2, 4)])
    assert run(t, [10, 11.5])[0].segments == [seg(0, 2, 9), seg(2, 4, 11)]
    t = base([seg(0, 2, 0), seg(2, 4, 20)], [(0, 2), (2, 4)])
    assert run(t, [None, 2.5])[0].segments == [seg(0, 2, 0), seg(2, 4, 2)]
    t = base([seg(0, 2, 0), seg(2, 4, 10)], [(0, 2)])
    assert run(t, [9.5])[0].segments == [seg(0, 2, 8), seg(2, 4, 10)]


@pytest.mark.parametrize('times', [[(0, 2)], [(2, 4)]])
def test_backtrack_checks_both_base_neighbors_and_configuration(times):
    t = base([seg(0, 2, 40), seg(2, 4, 0)], times)
    assert run(t, [21])[0] is t
    assert run(t, [21], back=20)[0] is not t


def test_earlier_wins_then_recheck_newly_exposed_baseline():
    t = base([seg(0, 2, 0), seg(2, 4, 70), seg(4, 6, 90)], [(0, 2), (2, 4), (4, 6)])
    new, msg = run(t, [40, 10, 20])
    assert new.segments == [seg(0, 2, 39), *t.segments[1:]]
    assert '采用 1' in msg and '冲突 2' in msg
    t.segments[1] = seg(2, 4, 0)
    assert run(t, [40, 10, None])[0] is t


def test_short_run_needs_every_midpoint_in_its_own_subwindow():
    t = base([seg(0, 1.5, 0)], [(0, .5), (.5, 1), (1, 1.5)])
    new, msg = run(t, [10.25, 10.75, 11.25], minimum=1.2)
    assert new.segments == [seg(0, 1.5, 10)] and '采用 3' in msg
    assert run(t, [11.25, 10.75, 10.25], minimum=1.2)[0] is t


def test_short_residue_merges_if_continuous_otherwise_reject():
    t = base([seg(0, 2, 10), seg(2, 5, 50)], [(.5, 3)])
    new, msg = run(t, [11.75])
    assert new.segments == [seg(0, 3, 10), seg(3, 5, 51)]
    new, msg = run(t, [30])
    assert new is t and '太短 1' in msg


@pytest.mark.parametrize('fps', [24000 / 1001, None])
def test_shared_cumulative_boundaries_no_drift(fps):
    end = 241 / fps if fps else 10.03
    t = base([seg(0, end, 0)], [(0, end)], fps)
    t.subtitles[0].text = '甲乙乙丙丙丙丁'
    parts = [Part(text=c * i, dialogue_id=j) for j, (c, i) in
             enumerate(zip('甲乙丙丁', [1, 2, 3, 1], strict=True), 1)]
    new, _ = run(t, [10, 20, 30, 40], bindings={1: parts})
    assert len(new.segments) == 4
    for s, w, m in zip(new.segments, [1, 3, 6, 7], [10, 20, 30, 40], strict=True):
        want = end * w / 7
        assert s.timeline_end == pytest.approx(round(want * fps) / fps if fps else want)
        assert s.source_start <= m < s.source_end
        if fps:
            for x in (s.source_start, s.source_end):
                assert x * fps == pytest.approx(round(x * fps))
            assert s.duration * fps == pytest.approx(round((s.timeline_end-s.timeline_start)*fps))
    played = source_intervals(new.segments, 0, end)
    assert played[-1][1] == pytest.approx(new.segments[-1].source_end)


def test_can_shift_both_when_neither_can_move_alone():
    t = base([seg(0, 4, 0)], [(0, 2), (2, 4)], 25)
    new, msg = run(t, [10, 10.4])
    assert '采用 2' in msg
    a, b = new.segments
    assert a.source_start <= 10 < a.source_end <= b.source_start <= 10.4 < b.source_end


def test_cut_cannot_create_backtrack_between_base_remnant_and_next_clip():
    t = base([seg(0, 10, 10), seg(10, 12, 10)], [(0, 7)])
    assert run(t, [5])[0] is t
    # A jump already present in the base does not veto an unrelated replacement.
    t = base([seg(0, 2, 0), seg(2, 4, 50), seg(4, 6, 10)], [(0, 2)])
    assert run(t, [20])[0].segments == [seg(0, 2, 19), *t.segments[1:]]


def test_no_new_cut_when_target_window_already_plays_identical_source():
    t = base([seg(0, 6, 10)], [(2, 4)])
    new, msg = run(t, [13])
    assert new is t and '采用 0' in msg


def test_do_not_fill_a_gap_in_the_base_mapping():
    t = base([seg(0, 2, 0), seg(3, 5, 20)], [(0, 5)])
    t.total_seconds = 4
    assert run(t, [12])[0] is t


def test_only_new_cuts_are_limited():
    t = base([seg(0, .2, 50), seg(.2, 2, 0), seg(2, 4, 20)], [(2, 4)])
    new, msg = run(t, [30], exclude_ranges=[(49, 51)])
    assert new.segments == [*t.segments[:2], seg(2, 4, 29)]
    assert '采用 1' in msg


def test_off_grid_hold_must_not_be_shortened_by_rounding():
    t = base([seg(0, 2.03, 0), seg(2.03, 4.03, 10)], [(0, 2.03)], 25)
    t.hold_windows = [HoldWindow(episode=1, beat_id='a', hold_index=0, quote='来',
                                 start=2.03, end=4.03, source_start=10, source_end=11)]
    assert run(t, [6])[0] is t


def test_conflicting_merged_window_retries_earlier_binding_alone():
    t = base([seg(0, 2, 0), seg(2, 5, 11.6)], [(0, 2), (2, 2.5)])
    new, msg = run(t, [10.9, 12.25])
    assert new.segments == [seg(0, 2, 9.6), t.segments[1]]
    assert '采用 1' in msg and '冲突 1' in msg


@pytest.mark.parametrize('hold', [False, True])
def test_short_remnant_consolidates_with_continuous_base(hold):
    t = base([seg(0, 2, 0), seg(2, 5, 2)], [(2.5, 5)])
    if hold:
        t.hold_windows = [HoldWindow(episode=1, beat_id='a', hold_index=0, quote='来',
                                     start=1, end=2.25, source_start=1, source_end=2.25)]
    new, msg = run(t, [31.25])
    assert new.segments == [seg(0, 2.5, 0), seg(2.5, 5, 30)]
    assert '采用 1' in msg
    assert source_intervals(new.segments, 1, 2.25) == [(1, 2.25)]


@pytest.mark.parametrize(('source', 'beat'), [(3, 'a'), (2, 'b')])
def test_fixed_remnant_cannot_merge_across_jump_or_beat(source, beat):
    t = base([seg(0, 2, 0), seg(2, 5, source, beat)], [(2.5, 5)])
    assert run(t, [31.25])[0] is t


def test_consolidated_remnant_keeps_original_outgoing_backtrack():
    t = base([seg(0, 10, 10), seg(10, 12, 20), seg(12, 14, 12)], [(0, 9.5)])
    new, msg = run(t, [5], minimum=1, back=5)
    assert new.segments == [seg(0, 9.5, .25), seg(9.5, 12, 19.5), t.segments[-1]]
    assert '采用 1' in msg and '冲突 0' in msg
