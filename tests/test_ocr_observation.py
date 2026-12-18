"""Catch leaked task observers, premature pairing, and unbounded timestamp backlog."""

import asyncio
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest


def observation():
    from tenmin import ocr_observation
    return ocr_observation


def round_event():
    return observation().OcrRound("r1", Path("v.mkv"), "vision", 320, 180,
                                  140, 40, None, "ffmpeg")


def test_round_and_frame_are_observed_only_in_scope(tmp_path):
    obs = observation()
    events = []
    round = obs.OcrRound("r1", tmp_path / "v.mkv", "vision", 320, 180,
                         140, 40, 170.0, "ffmpeg")
    frame = obs.OcrFrame(round, 7, 1.37)
    obs.publish_ocr(frame)
    assert not obs.observation_enabled()
    with obs.observe_ocr(events.append):
        assert obs.observation_enabled()
        obs.publish_ocr(round)
        obs.publish_ocr(frame)
        obs.publish_ocr(obs.OcrRoundEnded(round, "finished"))
    obs.publish_ocr(frame)
    assert events == [round, frame, obs.OcrRoundEnded(round, "finished")]
    with pytest.raises(FrozenInstanceError):
        frame.pts = 2


def test_nested_scope_restores_observer_even_after_failure():
    obs = observation()
    outer, inner = [], []
    first = round_event()
    second = obs.OcrRoundEnded(first, "finished")
    with obs.observe_ocr(outer.append):
        with pytest.raises(ValueError), obs.observe_ocr(inner.append):
            obs.publish_ocr(first)
            raise ValueError
        obs.publish_ocr(second)
    assert outer == [second] and inner == [first]
    assert not obs.observation_enabled()


@pytest.mark.parametrize(
    "error", [ValueError("sink"), asyncio.CancelledError(), KeyboardInterrupt()],
)
def test_sink_errors_isolate_only_ordinary_exceptions(error):
    obs = observation()

    def sink(event):
        raise error

    with obs.observe_ocr(sink):
        if isinstance(error, Exception):
            obs.publish_ocr(round_event())
        else:
            with pytest.raises(type(error)):
                obs.publish_ocr(round_event())


def test_only_observation_data_is_published():
    obs = observation()
    events = []
    with obs.observe_ocr(events.append):
        obs.publish_ocr(object())
        obs.publish_ocr(b"image")
        obs.publish_ocr(round_event())
    assert events == [round_event()]


@pytest.mark.asyncio
async def test_independent_tasks_do_not_share_observers():
    obs = observation()
    first, second = [], []

    async def task(events, index):
        with obs.observe_ocr(events.append):
            await asyncio.sleep(0)
            obs.publish_ocr(obs.OcrFrame(round_event(), index, 1.37))

    await asyncio.gather(task(first, 1), task(second, 2))
    assert [e.index for e in first] == [1]
    assert [e.index for e in second] == [2]
    assert not obs.observation_enabled()


def association(sink):
    from tenmin.render.ffmpeg import _FrameTimeAssociation
    return _FrameTimeAssociation(sink)


@pytest.mark.parametrize("pts_first", [True, False])
def test_pairing_waits_for_processing_and_emits_once(pts_first):
    events = []
    pair = association(lambda n, t: events.append((n, t)))
    if pts_first:
        pair.timestamp(0, 1.37)
    else:
        pair.processed(0)
    assert events == []
    if pts_first:
        pair.processed(0)
    else:
        pair.timestamp(0, 1.37)
    pair.timestamp(0, 8)
    pair.processed(0)
    assert events == [(0, 1.37)]
    assert pair.pending_count == 0


def test_missing_and_overflow_drop_observation_not_processing():
    events = []
    pair = association(lambda n, t: events.append((n, t)))
    for n in range(1000):
        pair.processed(n)
        assert pair.pending_count <= 64
    pair.timestamp(0, 0)
    assert events == []
    pair.timestamp(999, 9.99)
    assert events == [(999, 9.99)]
    assert pair.notified_count == 1


def test_total_bound_across_both_arrival_streams():
    pair = association(lambda n, t: None)
    for n in range(64):
        pair.timestamp(n, n / 10)
    for n in range(64, 128):
        pair.processed(n)
        assert pair.pending_count <= 64


def test_pair_sink_runs_outside_lock_and_cancellation_propagates():
    pair = None

    def sink(n, t):
        assert pair.pending_count == 0  # reacquires guard, must not deadlock
        raise asyncio.CancelledError

    pair = association(sink)
    pair.timestamp(0, 1)
    with pytest.raises(asyncio.CancelledError):
        pair.processed(0)


def test_pair_ordinary_sink_failure_does_not_abort():
    def sink(n, t):
        raise RuntimeError("preview only")

    pair = association(sink)
    pair.processed(0)
    pair.timestamp(0, 1)
    assert pair.notified_count == 0


def test_showinfo_reader_ignores_other_filters_duplicates_and_invalid_pts():
    import io

    from tenmin.render.ffmpeg import _drain_frame_times
    events, drained = [], []
    pair = association(lambda n, t: events.append((n, t)))
    pair.processed(0)
    text = (
        "[Parsed_other_0 @ 0x1] n: 0 pts: 0 pts_time:7\n"
        "[Parsed_showinfo_4 @ 0x2] n: 0 pts: 137 pts_time:1.37 fmt:gray\n"
        "[Parsed_showinfo_4 @ 0x2] n: 0 pts: 137 pts_time:1.37 fmt:gray\n"
        "[Parsed_showinfo_5 @ 0x3] n: 1 pts: 9 pts_time:9 fmt:gray\n"
        "[Parsed_showinfo_4 @ 0x2] n: 1 pts: 0 pts_time:nan fmt:gray\n"
    )
    _drain_frame_times(io.StringIO(text), drained, pair)
    pair.processed(1)
    assert "".join(drained) == text
    assert events == [(0, 1.37)]


def test_reader_cancellation_preserves_exception_and_drains_after_interrupt_error():
    import io

    from tenmin.render.ffmpeg import _drain_frame_times

    error = asyncio.CancelledError("original sink cancellation")

    def sink(index, pts):
        raise error

    def interrupt():
        raise ProcessLookupError("decoder already exited")

    pair = association(sink)
    pair.processed(0)
    text = (
        "[Parsed_showinfo_4 @ 0x2] n: 0 pts: 137 pts_time:1.37 fmt:gray\n"
        "[Parsed_showinfo_4 @ 0x2] n: 1 pts: 200 pts_time:2 fmt:gray\n"
        "remaining decoder diagnostics\n"
    )
    drained = []
    _drain_frame_times(io.StringIO(text), drained, pair, interrupt)
    assert "".join(drained) == text
    with pytest.raises(asyncio.CancelledError) as caught:
        pair.check_error()
    assert caught.value is error
