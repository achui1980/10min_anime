"""Real time-varying VFR pixels expose guessed PTS and recognition changes."""

import asyncio
import json
import shutil
import subprocess
import sys
from contextlib import contextmanager
from time import perf_counter

import numpy as np
import pytest

from tenmin.config import OcrConfig
from tenmin.ingest import ocr, rapid
from tenmin.ingest.asr import render_srt
from tenmin.media_cancel import MediaCancellation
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
            child.wait()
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
