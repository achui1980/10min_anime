"""Real time-varying VFR pixels expose guessed PTS and recognition changes."""

import asyncio
import json
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import copy_context
from itertools import pairwise
from time import perf_counter

import numpy as np
import pytest

from tenmin.config import OcrConfig
from tenmin.ingest import ocr, rapid
from tenmin.ingest.asr import render_srt
from tenmin.media_cancel import MediaCancellation, owned_popen
from tenmin.models import RawCue
from tenmin.render import ffmpeg


@pytest.fixture
def media(tmp_path, monkeypatch, request):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe unavailable")
    children = []
    original = subprocess.Popen

    def cleanup():
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=3)
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream is not None:
                    stream.close()

    request.addfinalizer(cleanup)  # install exact-owned teardown BEFORE startup

    def spawn(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", spawn)
    videos = []
    for offset in (0, 5):
        video = tmp_path / f"vfr-{offset}.mkv"
        ffmpeg.run([
            "-v", "error", "-f", "lavfi", "-i",
            "nullsrc=size=320x180:rate=10,geq=lum='16+N*20':cb=128:cr=128",
            "-frames:v", "8", "-vf",
            f"setpts='{offset * 10}+N+floor(N/2)*2'",
            "-fps_mode", "passthrough", "-c:v", "ffv1", str(video),
        ])
        videos.append(video)
    return videos


@contextmanager
def observer(events):
    from tenmin.ocr_observation import observe_ocr
    with observe_ocr(events.append):
        yield


@pytest.mark.parametrize("source", [0, 1])
def test_vision_observer_preserves_bytes_command_cues_and_srt(media, monkeypatch, source):
    from tenmin.ocr_observation import OcrFrame, OcrRound, OcrRoundEnded
    video = media[source]
    commands, inputs, events = [], [], []
    keywords = []
    original = ffmpeg.run_raw_frames

    def decode(args, **kwargs):
        commands.append(args.copy())
        keywords.append(kwargs.copy())
        return original(args, **kwargs)

    def recognize(raw, **kwargs):
        inputs.append(raw)
        return [ocr.TextBox("台词", .4, .4, .2, .2)]

    monkeypatch.setattr(ffmpeg, "run_raw_frames", decode)
    monkeypatch.setattr(ocr, "_recognize", recognize)
    cfg = OcrConfig(sample_fps=100, min_frames=1, crop_bottom=.9)
    start = perf_counter()
    before = ocr.recognize_cues(video, ocr=cfg)
    default_seconds = perf_counter() - start
    default_inputs = inputs.copy()
    inputs.clear()
    with observer(events):
        start = perf_counter()
        after = ocr.recognize_cues(video, ocr=cfg)
        observed_seconds = perf_counter() - start
    assert inputs == default_inputs
    assert commands[0] == commands[1]
    assert "on_frame_time" not in keywords[0]
    assert [c.model_dump(mode="json") for c in before] == [c.model_dump(mode="json") for c in after]
    assert render_srt(before).encode() == render_srt(after).encode()
    frames = sorted((e for e in events if isinstance(e, OcrFrame)), key=lambda e: e.index)
    assert [e.index for e in frames] == list(range(8))
    assert [e.pts for e in frames] == pytest.approx([0, .1, .4, .5, .8, .9, 1.2, 1.3])
    assert np.mean(np.frombuffer(inputs[0], dtype=np.uint8)) < 5
    assert np.mean(np.frombuffer(inputs[-1], dtype=np.uint8)) > 150
    assert isinstance(events[0], OcrRound)
    assert (events[0].crop_y, events[0].crop_height, events[0].filter_bottom) == (130, 50, 162)
    assert events[-1] == OcrRoundEnded(events[0], "finished")
    print(f"VFR start={5 * source}: "
          f"default={default_seconds:.4f}s observed={observed_seconds:.4f}s")


@pytest.mark.parametrize("source", [0, 1])
def test_rapid_actual_selected_frame_not_requested_midpoint(media, monkeypatch, source):
    from tenmin.ocr_observation import OcrFrame, OcrRoundEnded
    video = media[source]
    # Probe independently: container timestamps differ, media-relative frame times do not.
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames",
        "-show_entries", "frame=pts_time", "-of", "json", str(video),
    ], capture_output=True, check=True)
    times = [float(f["pts_time"]) for f in json.loads(probe.stdout)["frames"]]
    assert times == pytest.approx([5 * source + t for t in [0, .1, .4, .5, .8, .9, 1.2, 1.3]])
    images, events, commands, keywords = [], [], [], []
    original_decode = ffmpeg.run_raw_frames

    def decode(args, **kwargs):
        commands.append(args.copy())
        keywords.append(kwargs.copy())
        return original_decode(args, **kwargs)

    monkeypatch.setattr(ffmpeg, "run_raw_frames", decode)

    def engine(image, *, use_cls):
        images.append(image.copy())
        return type("Empty", (), {"boxes": None, "txts": None})()

    monkeypatch.setattr(rapid, "_build_engine", lambda: engine)
    cues = [RawCue(idx=9, src_idx=7, start=.1, end=.4, text="原文", clamped=True)]
    before = rapid.refine_cues(video, cues, ocr=OcrConfig(),
                               ffmpeg_path="ffmpeg", ffprobe_path="ffprobe")
    with observer(events):
        after = rapid.refine_cues(video, cues, ocr=OcrConfig(),
                                  ffmpeg_path="ffmpeg", ffprobe_path="ffprobe")
    assert before == after == cues  # empty text fallback, metadata untouched
    assert len(images) == 2 and np.array_equal(images[0], images[1])
    assert len(commands) == 2  # no additional midpoint decode
    assert "on_frame_time" not in keywords[0]
    default_command = commands[0].copy()
    assert default_command[2] == "error" and commands[1][2] == "info"
    default_command[2] = "info"
    assert default_command == commands[1]  # only observed verbosity differs
    # .25 lies between .1 and .4; actual decoded pixel level is frame N=2.
    assert 40 < images[1].mean() < 55
    frames = [e for e in events if isinstance(e, OcrFrame)]
    assert len(frames) == 1 and frames[0].pts == pytest.approx(.4)
    assert frames[0].round.pass_name == "rapid"
    assert events[-1] == OcrRoundEnded(frames[0].round, "finished")


def test_live_callback_cancellation_reaps_real_media(media):
    def stop(n, pts):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        ffmpeg.run_raw_frames([
            "-v", "info", "-i", str(media[0]), "-vf", "format=gray,showinfo",
            "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-",
        ], frame_size=320 * 180, on_frame=lambda raw: None, on_frame_time=stop)


def test_scope_stop_preserves_cancelled_round_status(media, monkeypatch):
    from tenmin.ocr_observation import OcrRoundEnded
    scope = MediaCancellation()
    events = []

    def recognize(*args, **kwargs):
        scope.request_stop()
        return []

    monkeypatch.setattr(ocr, "_recognize", recognize)
    with scope.activate(), observer(events), pytest.raises(asyncio.CancelledError):
        ocr.recognize_cues(media[0], ocr=OcrConfig())
    assert events[-1].status == "stopped" and isinstance(events[-1], OcrRoundEnded)


def test_processing_never_waits_for_late_stderr(media, monkeypatch, tmp_path):
    """A real child withholds PTS until on_frame has completed, exposing any wait."""
    marker = tmp_path / "processed"
    script = """
import pathlib, sys, time
marker = pathlib.Path(sys.argv[1])
sys.stdout.buffer.write(b'x')
sys.stdout.buffer.flush()
deadline = time.monotonic() + 2
while not marker.exists():
    if time.monotonic() > deadline:
        sys.exit(7)
    time.sleep(.001)
sys.stderr.write('[Parsed_showinfo_0 @ 0x1] n: 0 pts: 137 pts_time:1.37\\n')
sys.stderr.flush()
"""
    original = ffmpeg.owned_popen

    @contextmanager
    def child(argv, **kwargs):
        with original([sys.executable, "-u", "-c", script, str(marker)], **kwargs) as process:
            yield process

    monkeypatch.setattr(ffmpeg, "owned_popen", child)
    events = []
    stderr = ffmpeg.run_raw_frames([], frame_size=1,
                                   on_frame=lambda raw: marker.write_bytes(raw),
                                   on_frame_time=lambda n, t: events.append((n, t)))
    assert marker.read_bytes() == b"x" and events == [(0, 1.37)]
    assert "pts_time:1.37" in stderr


def test_missing_live_associations_warn_once_without_guessing(media, monkeypatch):
    from tenmin.ocr_observation import OcrFrame, OcrPreviewWarning, OcrRoundEnded
    original = ffmpeg.run_raw_frames

    def decode(args, **kwargs):
        kwargs.pop("on_frame_time", None)
        return original(args, **kwargs)

    monkeypatch.setattr(ffmpeg, "run_raw_frames", decode)
    monkeypatch.setattr(ocr, "_recognize", lambda *a, **kw: [ocr.TextBox("台词", .4, .4, .2, .2)])
    events = []
    with observer(events):
        cues = ocr.recognize_cues(media[0], ocr=OcrConfig(sample_fps=100, min_frames=1))
    assert cues and not any(isinstance(e, OcrFrame) for e in events)
    assert sum(isinstance(e, OcrPreviewWarning) for e in events) == 1
    assert isinstance(events[-1], OcrRoundEnded) and events[-1].status == "finished"


def test_ordinary_sink_failure_preserves_recognition_and_cli_output(media, monkeypatch, capsys):
    from tenmin.ocr_observation import observe_ocr
    monkeypatch.setattr(ocr, "_recognize", lambda *a, **kw: [ocr.TextBox("台词", .4, .4, .2, .2)])
    cfg = OcrConfig(sample_fps=100, min_frames=1)
    before = ocr.recognize_cues(media[0], ocr=cfg)
    default_output = capsys.readouterr().out

    def broken_sink(event):
        raise RuntimeError("preview only")

    with observe_ocr(broken_sink):
        after = ocr.recognize_cues(media[0], ocr=cfg)
    assert before == after
    assert capsys.readouterr().out == default_output


def test_observed_vision_keeps_final_strict_timestamp_check(media, monkeypatch):
    from tenmin.ocr_observation import OcrRoundEnded
    original = ffmpeg.run_raw_frames

    def decode(args, **kwargs):
        return original(args, **kwargs).replace("pts_time:", "missing_time:")

    monkeypatch.setattr(ffmpeg, "run_raw_frames", decode)
    monkeypatch.setattr(ocr, "_recognize", lambda *a, **kw: [ocr.TextBox("台词", .4, .4, .2, .2)])
    events = []
    with observer(events), pytest.raises(ocr.OCRError, match="帧与时间对不上"):
        ocr.recognize_cues(media[0], ocr=OcrConfig(sample_fps=100, min_frames=1))
    assert isinstance(events[-1], OcrRoundEnded) and events[-1].status == "failed"


def test_rapid_late_to_early_frames_and_missing_pts_keep_text_only_fallback(media, monkeypatch):
    from tenmin.ocr_observation import OcrFrame, OcrPreviewWarning
    original = ffmpeg.run_raw_frames

    def decode(args, **kwargs):
        if "0.250" in args:
            kwargs.pop("on_frame_time", None)
        return original(args, **kwargs)

    monkeypatch.setattr(ffmpeg, "run_raw_frames", decode)
    empty = type("Empty", (), {"boxes": None, "txts": None})()
    monkeypatch.setattr(rapid, "_build_engine", lambda: lambda *a, **kw: empty)
    cues = [RawCue(idx=1, start=.8, end=.9, text="后段"),
            RawCue(idx=2, start=.1, end=.4, text="前段")]
    events = []
    with observer(events):
        result = rapid.refine_cues(media[0], cues, ocr=OcrConfig(),
                                   ffmpeg_path="ffmpeg", ffprobe_path="ffprobe")
    assert result == cues
    assert [e.pts for e in events if isinstance(e, OcrFrame)] == pytest.approx([.9])
    assert sum(isinstance(e, OcrPreviewWarning) for e in events) == 1


@pytest.fixture
def late_pts_child(tmp_path, monkeypatch, request):
    """Own all test children/threads before startup, even when the owner gets stuck."""
    children, threads, decoders = [], [], []
    original_popen, original_thread = subprocess.Popen, threading.Thread
    ready, release = tmp_path / "owner-blocking", tmp_path / "release-child"
    blocked = threading.Event()
    original_owned = ffmpeg.owned_popen

    def cleanup():
        # This is emergency teardown, never the mechanism that earns test GREEN.
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=3)
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=3)
                assert not thread.is_alive(), "exact-owned test thread did not exit"
        for child in children:
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream is not None:
                    stream.close()

    request.addfinalizer(cleanup)  # before ANY child or worker/supervisor startup

    def popen(*args, **kwargs):
        process = original_popen(*args, **kwargs)
        children.append(process)
        return process

    def thread(*args, **kwargs):
        worker = original_thread(*args, **kwargs)
        threads.append(worker)
        return worker

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(threading, "Thread", thread)

    script = """
import os, pathlib, sys, time
phase, ready, release = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
sys.stdout.buffer.write(b'x')
sys.stdout.buffer.flush()
if phase == 'wait':
    os.close(1)
deadline = time.monotonic() + 15
while not ready.exists():
    if time.monotonic() > deadline:
        sys.exit(7)
    time.sleep(.001)
sys.stderr.write('[Parsed_showinfo_0 @ 0x1] n: 0 pts: 137 pts_time:1.37\\n')
sys.stderr.flush()
while not release.exists():
    if time.monotonic() > deadline:
        sys.exit(8)
    time.sleep(.001)
"""

    def install(phase):
        @contextmanager
        def decoder(argv, **kwargs):
            with original_owned([
                sys.executable, "-u", "-c", script, phase, str(ready), str(release),
            ], **kwargs) as process:
                decoders.append(process)
                if phase == "read":
                    original_read = process.stdout.read
                    reads = 0

                    def read(size):
                        nonlocal reads
                        reads += 1
                        if reads == 2:
                            blocked.set()
                            ready.touch()
                        return original_read(size)

                    monkeypatch.setattr(process.stdout, "read", read)
                else:
                    original_wait = process.wait

                    def wait(*args, **kwargs):
                        blocked.set()
                        ready.touch()
                        return original_wait(*args, **kwargs)

                    monkeypatch.setattr(process, "wait", wait)
                yield process

        monkeypatch.setattr(ffmpeg, "owned_popen", decoder)

    return install, blocked, release, decoders, threads


@pytest.mark.parametrize("phase", ["read", "wait"])
@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("cancel", [True, False], ids=["cancel", "ordinary-error"])
def test_late_pts_sink_error_wakes_only_current_child(
    late_pts_child, phase, scoped, cancel,
):
    install, blocked, release, decoders, threads = late_pts_child
    install(phase)
    scope = MediaCancellation()
    seen, returned = threading.Event(), threading.Event()
    error = asyncio.CancelledError("late PTS") if cancel else RuntimeError("preview only")
    outcomes, frames = [], []

    def sink(index, pts):
        assert (index, pts) == (0, 1.37)
        assert blocked.is_set()  # PTS cannot precede the owner's next read/wait
        seen.set()
        raise error

    def run():
        try:
            outcomes.append(ffmpeg.run_raw_frames(
                [], frame_size=1, on_frame=frames.append, on_frame_time=sink,
                ffmpeg=sys.executable,
            ))
        except BaseException as caught:
            outcomes.append(caught)
        finally:
            returned.set()

    @contextmanager
    def active_scope():
        if scoped:
            with scope.activate():
                yield
        else:
            yield

    # The bystander is a real child in the SAME media scope, not merely an
    # unrelated process outside it. Context managers/finalizer own its cleanup.
    @contextmanager
    def unrelated_child():
        with owned_popen(
            [sys.executable, "-c", "import time; time.sleep(15)"],
            stdin=subprocess.DEVNULL,
        ) as bystander:
            try:
                yield bystander
            finally:
                bystander.kill()
                bystander.wait(timeout=3)

    with active_scope(), unrelated_child() as bystander:
        context = copy_context()
        owner = threading.Thread(target=context.run, args=(run,), name="late-pts-owner")
        owner.start()
        assert seen.wait(3), "late PTS sink was not reached"
        if not cancel:
            assert not returned.wait(.1), "ordinary sink error interrupted decoder"
            assert decoders[0].poll() is None
            release.touch()  # ordinary errors require normal child completion
        assert returned.wait(1), "owner stayed blocked after reader-side cancellation"
        owner.join(timeout=1)
        assert not owner.is_alive(), "owner needed emergency fixture cleanup"
        assert frames == [b"x"]
        assert decoders[0].poll() is not None
        assert decoders[0].stdout.closed and decoders[0].stderr.closed
        assert not any(t.is_alive() for t in threads if t.name != "tenmin-media-stop")
        assert bystander.poll() is None, "reader error cancelled an unrelated owned child"
        assert not scope.cancelled.is_set(), "reader error requested whole-task Stop"
        if cancel:
            assert outcomes == [error] and outcomes[0] is error
        else:
            assert len(outcomes) == 1 and "pts_time:1.37" in outcomes[0]


@pytest.mark.parametrize("source", [0, 1])
def test_full_preview_matches_changing_vfr_source_pixels_and_actual_time(media, source):
    from tenmin.gui.ocr_preview import OcrPreviewSession
    from tenmin.ocr_observation import OcrFrame, OcrRound
    video = media[source]
    # Independent all-frame RGB decode; no select, seek, preview helper or guessed PTS.
    baseline = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(video),
        "-vf", "format=rgb24", "-fps_mode", "passthrough", "-frames:v", "8",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ], capture_output=True, check=True, timeout=3).stdout
    assert len(baseline) == 8 * 320 * 180 * 3
    round = OcrRound("preview", video, "vision", 320, 180, 130, 50, 162, "ffmpeg")
    session = OcrPreviewSession()
    try:
        # Includes a rewind; container offset 5 must NOT be reported as source time.
        for index, pts in [(6, 1.2), (2, .4), (5, .9), (0, 0)]:
            image = session._decode(OcrFrame(round, index, pts))
            assert image.frame.pts == pts
            assert (image.width, image.height) == (320, 180)
            assert len(image.rgb) == 320 * 180 * 3
            start = index * 320 * 180 * 3
            assert image.rgb == baseline[start:start + 320 * 180 * 3]
        image = session._decode(OcrFrame(round, 1, .25))  # normal seek lands at .4
        assert image.observed_pts == .25
        assert image.frame.pts == pytest.approx(.4)
        assert image.rgb == baseline[2 * 320 * 180 * 3:3 * 320 * 180 * 3]
    finally:
        session.close()


def test_preview_scales_full_frame_to_bounded_rgb(media):
    from tenmin.gui.ocr_preview import OcrPreviewSession
    from tenmin.ocr_observation import OcrFrame, OcrRound
    video = media[0].parent / "wide.mkv"
    ffmpeg.run(["-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=2",
                "-frames:v", "2", "-c:v", "ffv1", str(video)])
    round = OcrRound("wide", video, "vision", 1280, 720, 500, 220, None, "ffmpeg")
    session = OcrPreviewSession()
    try:
        image = session._decode(OcrFrame(round, 0, 0))
        assert (image.width, image.height, len(image.rgb)) == (640, 360, 691200)
        # Full frame is colored and spatially changing, not the 220px subtitle band.
        rgb = np.frombuffer(image.rgb, dtype=np.uint8).reshape(360, 640, 3)
        assert not np.array_equal(rgb[0], rgb[-1])
        assert np.any(rgb[:, :, 0] != rgb[:, :, 1])
    finally:
        session.close()


def test_synthetic_ocr_with_real_preview_preserves_result_and_records_cost(media, monkeypatch):
    from tenmin.gui.ocr_preview import OcrPreviewSession
    from tenmin.ocr_observation import observe_ocr
    children = []
    original = subprocess.Popen

    def spawn(argv, **kwargs):
        child = original(argv, **kwargs)  # media fixture already owns failure cleanup
        if "-copyts" in argv:
            children.append((time.monotonic(), child))
        return child

    def recognize(raw, **kwargs):
        time.sleep(.08)  # synthetic native work; never loads Vision or an OCR model
        return [ocr.TextBox("台词", .4, .4, .2, .2)]

    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(ocr, "_recognize", recognize)
    cfg = OcrConfig(sample_fps=100, min_frames=1)
    start = perf_counter()
    before = ocr.recognize_cues(media[1], ocr=cfg)
    baseline_seconds = perf_counter() - start
    assert children == []
    session = OcrPreviewSession()
    try:
        start = perf_counter()
        with observe_ocr(session.accept):
            after = ocr.recognize_cues(media[1], ocr=cfg)
        session.close()
        preview_seconds = perf_counter() - start
        assert before == after
        snapshot = session.poll()
        assert snapshot.image is not None and snapshot.status == "finished"
        assert snapshot.image.frame.pts in (0, .1, .4, .5, .8, .9, 1.2, 1.3)
        assert snapshot.warning is None
        # A round may end with a newer decode in flight; close must reap it too.
        assert all(child.poll() is not None and child.stdout.closed and child.stderr.closed
                   for _, child in children)
        assert any(child.poll() == 0 for _, child in children)
        assert all(b[0] - a[0] >= .49 for a, b in pairwise(children))
        print(f"Synthetic native-work fixture: baseline={baseline_seconds:.4f}s "
              f"with-preview={preview_seconds:.4f}s preview-children={len(children)} "
              f"last-PTS={snapshot.image.frame.pts} RGB={len(snapshot.image.rgb)}")
    finally:
        session.close()
