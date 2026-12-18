"""Gated expensive decode, real latest-only service and consumer snapshots."""

import threading
import time
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path

import pytest

from tenmin.ocr_observation import OcrFrame, OcrPreviewWarning, OcrRound, OcrRoundEnded


@pytest.fixture
def round_fixture():
    return OcrRound("vision-1", Path("source.mkv"), "vision", 320, 180,
                    130, 50, 162, "ffmpeg")


class GatedDecoder:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.now = 10.0
        self.inputs = []
        self.times = []
        self.error = None
        self.context = None

    def clock(self):
        return self.now

    def decode(self, frame):
        from tenmin.gui.ocr_preview import PreviewImage
        self.inputs.append(frame)
        self.times.append(self.now)
        self.started.set()
        assert self.release.wait(3), "test decoder gate timed out"
        if self.error:
            raise self.error
        return PreviewImage(frame, 2, 1, bytearray(b"abcdef"))


@pytest.fixture
def service(request):
    from tenmin.gui.ocr_preview import OcrPreviewSession
    decoder = GatedDecoder()
    session = OcrPreviewSession(decoder=decoder.decode, clock=decoder.clock)

    def cleanup():
        decoder.release.set()
        session.close()

    request.addfinalizer(cleanup)  # before accept starts any thread
    return session, decoder


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate():
        assert time.monotonic() < deadline, "preview service did not settle"
        time.sleep(.005)


def test_no_round_no_thread_and_closed_session_never_starts(service, round_fixture):
    session, decoder = service
    assert session.poll().status == "waiting"
    assert session._thread is None
    session.close()
    session.accept(round_fixture)
    session.accept(OcrFrame(round_fixture, 0, 0))
    assert session._thread is None and not decoder.started.is_set()


def test_slow_decode_keeps_only_latest_pending_and_latest_image(service, round_fixture):
    session, decoder = service
    session.accept(round_fixture)
    session.accept(OcrFrame(round_fixture, 0, 1.37))
    assert decoder.started.wait(3)
    for i in range(1, 1001):
        session.accept(OcrFrame(round_fixture, i, i / 10))
    assert session._pending == OcrFrame(round_fixture, 1000, 100)
    decoder.release.set()
    wait_for(lambda: session.poll().image is not None)
    assert session.poll().image.frame.pts == 1.37
    decoder.now = 10.5
    session.accept(OcrFrame(round_fixture, 1000, 100))
    wait_for(lambda: session.poll().image.frame.pts == 100)
    assert [f.index for f in decoder.inputs] == [0, 1000]
    assert session._pending is None
    assert isinstance(session.poll().image.rgb, bytes)


@pytest.mark.parametrize("end", ["stop", "ended", "new_round"])
def test_late_inflight_image_is_rejected(service, round_fixture, end):
    session, decoder = service
    session.accept(round_fixture)
    session.accept(OcrFrame(round_fixture, 0, 1.37))
    assert decoder.started.wait(3)
    if end == "stop":
        session.request_stop()
    elif end == "ended":
        session.accept(OcrRoundEnded(round_fixture, "finished"))
    else:
        session.accept(replace(round_fixture, token="rapid-2", pass_name="rapid"))
    decoder.release.set()
    session.close()
    assert session.poll().image is None
    assert session.poll().status == {"stop": "stopping", "ended": "finished",
                                     "new_round": "finished"}[end]


def test_limits_decode_and_publication_across_round_rewind(service, round_fixture):
    session, decoder = service
    decoder.release.set()
    session.accept(round_fixture)
    session.accept(OcrFrame(round_fixture, 0, 99))
    wait_for(lambda: session.poll().image is not None)
    second = replace(round_fixture, token="rapid-2", pass_name="rapid")
    session.accept(OcrRoundEnded(round_fixture, "finished"))
    session.accept(second)
    decoder.now = 10.4999
    session.accept(OcrFrame(second, 0, .1))
    time.sleep(.03)
    assert session.poll().image.frame.pts == 99
    assert session._pending == OcrFrame(second, 0, .1)
    decoder.now = 10.5
    session.accept(OcrFrame(second, 0, .1))
    wait_for(lambda: session.poll().image.frame.pts == .1)
    assert decoder.times == [10, 10.5]
    # A decode started at 10.5 but finished at 11 cannot publish before 11.5.
    decoder.release.clear()
    decoder.started.clear()
    decoder.now = 11
    session.accept(OcrFrame(second, 1, .4))
    assert decoder.started.wait(3)
    decoder.now = 11.2
    decoder.release.set()
    wait_for(lambda: session.poll().image.frame.pts == .4)
    decoder.now = 11.5
    session.accept(OcrFrame(second, 2, .8))
    time.sleep(.03)
    assert len(decoder.inputs) == 3
    assert session.poll().image.frame.pts == .4
    decoder.now = 11.7
    session.accept(OcrFrame(second, 3, .9))
    wait_for(lambda: session.poll().image.frame.pts == .9)


def test_end_preserves_last_display_and_ignores_stale_events(service, round_fixture):
    session, decoder = service
    decoder.release.set()
    session.accept(round_fixture)
    session.accept(OcrFrame(round_fixture, 0, .4))
    wait_for(lambda: session.poll().image is not None)
    session.accept(OcrRoundEnded(round_fixture, "finished"))
    snapshot = session.poll()
    session.accept(OcrFrame(round_fixture, 1, .8))
    session.accept(OcrPreviewWarning(replace(round_fixture, token="old"), "old"))
    assert session.poll() == snapshot and snapshot.status == "finished"
    assert snapshot.image.frame.pts == .4


def test_decode_errors_warn_once_per_round_and_preserve_detail(service, round_fixture):
    session, decoder = service
    decoder.release.set()
    decoder.error = RuntimeError("decoder stderr original detail")
    session.accept(round_fixture)
    session.accept(OcrFrame(round_fixture, 0, .4))
    wait_for(lambda: session.poll().warning is not None)
    assert "decoder stderr original detail" in session.poll().warning
    decoder.now = 10.5
    session.accept(OcrFrame(round_fixture, 1, .8))
    wait_for(lambda: len(decoder.inputs) == 2)
    session.accept(OcrPreviewWarning(round_fixture, "another error"))
    assert "decoder stderr original detail" in session.poll().warning


def test_lazy_thread_copies_callers_context(round_fixture):
    from tenmin.gui.ocr_preview import OcrPreviewSession
    value = ContextVar("test-preview", default="missing")
    decoder = GatedDecoder()
    seen = []

    def decode(frame):
        seen.append(value.get())
        return decoder.decode(frame)

    session = OcrPreviewSession(decoder=decode)
    try:
        value.set("worker-scope")
        session.accept(round_fixture)
        session.accept(OcrFrame(round_fixture, 0, 0))
        assert decoder.started.wait(3)
        decoder.release.set()
        wait_for(lambda: session.poll().image is not None)
        assert seen == ["worker-scope"]
    finally:
        decoder.release.set()
        session.close()


def test_image_owns_pixels_and_rejects_invalid_format(round_fixture):
    from tenmin.gui.ocr_preview import PreviewImage
    raw = bytearray(b"abcdef")
    image = PreviewImage(OcrFrame(round_fixture, 0, .1), 2, 1, raw)
    raw[0] = 0
    assert image.rgb == b"abcdef"
    for width, height, rgb in [(0, 1, b""), (641, 1, b"x" * 1923),
                               (2, 1, b"abc")]:
        with pytest.raises(ValueError):
            PreviewImage(image.frame, width, height, rgb)


def test_background_cancellation_is_not_a_preview_warning(round_fixture):
    import asyncio

    from tenmin.gui.ocr_preview import OcrPreviewSession
    entered = threading.Event()

    def decode(frame):
        entered.set()
        raise asyncio.CancelledError("owned media cancelled")

    session = OcrPreviewSession(decoder=decode)
    try:
        session.accept(round_fixture)
        session.accept(OcrFrame(round_fixture, 0, .4))
        assert entered.wait(3)
        wait_for(lambda: not session._thread.is_alive())
        with pytest.raises(asyncio.CancelledError, match="owned media cancelled"):
            session.close()
        assert session.poll().warning is None and session.poll().image is None
    finally:
        with pytest.raises(asyncio.CancelledError):
            session.close()


@pytest.mark.parametrize("identity", ["round", "index"])
def test_invalid_returned_task_frame_identity_is_never_published(service, round_fixture, identity):
    from tenmin.gui.ocr_preview import PreviewImage
    session, decoder = service
    decoder.release.set()
    def decode(frame):
        invalid = (replace(frame, round=replace(frame.round, token="old-task"))
                   if identity == "round" else replace(frame, index=99))
        return PreviewImage(invalid, 2, 1, b"abcdef")

    session._decoder = decode
    session.accept(round_fixture)
    session.accept(OcrFrame(round_fixture, 0, .4))
    wait_for(lambda: session.poll().warning is not None)
    assert session.poll().image is None


def test_thread_start_failure_only_disables_preview(service, round_fixture, monkeypatch):
    session, _ = service
    original = threading.Thread.start

    def start(thread):
        if thread.name == "tenmin-ocr-preview":
            raise RuntimeError("preview thread unavailable")
        original(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    session.accept(round_fixture)
    assert "preview thread unavailable" in session.poll().warning
    session.close()  # never join an unstarted thread or fail otherwise successful OCR


def test_service_error_only_warns_and_cleanup_still_completes(service, round_fixture):
    session, decoder = service

    def broken_clock():
        raise RuntimeError("preview clock unavailable")

    session._clock = broken_clock
    session.accept(round_fixture)
    wait_for(lambda: not session._thread.is_alive())
    assert "preview clock unavailable" in session.poll().warning
    assert not decoder.started.is_set()
    session.close()


def test_progress_preview_accepts_seek_difference_and_keeps_both_actual_times(
    service, round_fixture,
):
    from tenmin.gui.ocr_preview import PreviewImage
    session, _ = service
    session._decoder = lambda f: PreviewImage(replace(f, pts=.9), 2, 1, b"abcdef")
    session.accept(round_fixture)
    session.accept(OcrFrame(round_fixture, 0, .4))
    wait_for(lambda: session.poll().image is not None)
    assert session.poll().image.frame.pts == .9
    assert session.poll().image.observed_pts == .4
    assert session.poll().warning is None
