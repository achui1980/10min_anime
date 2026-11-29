"""Decode real renders: wrong quote replacement or cumulative cut rounding must fail."""

import json
import shutil
import subprocess

import numpy as np
import pytest

from tenmin.config import RenderConfig
from tenmin.models import (
    AudioDirection,
    Beat,
    Clip,
    DialogueLine,
    DialogueTrack,
    Hold,
    HoldWindow,
    Script,
    Timeline,
    TimelineSegment,
    VoiceChunk,
    VoiceTrack,
)
from tenmin.render.audio import _valid_hold_windows, mix_audio
from tenmin.render.ffmpeg import FFmpegError, probe_duration, probe_frame_rate
from tenmin.render.subtitles import render_ass
from tenmin.render.timeline import build_timeline
from tenmin.render.video import frame_rate_arg, render_video


def alignment_fixture(durations=(1.013, 1.017, 1.019), fps=25):
    """Two quotes, first longer than planned; first window crosses the base cut."""
    script = Script(show="测试", episodes=[2], beats=[Beat(
        id="b1", label="开场", role="hook", narration="第一句。第二句。第三句。",
        clips=[Clip(episode=2, start=0, end=3), Clip(episode=2, start=4, end=8)],
        audio=AudioDirection(holds=[Hold(at=1, duration=.4, quote="红色引用"),
                                    Hold(at=2, duration=.6, quote="绿色引用")]),
    )])
    voice = VoiceTrack(episode=2, chunks=[
        VoiceChunk(beat_id="b1", index=i + 1, text=text, path=f"voice{i}.wav",
                   duration=duration, hold_after=hold)
        for i, (text, duration, hold) in enumerate(zip(
            ("第一句。", "第二句。", "第三句。"), durations, (.4, .6, 0), strict=True))
    ])
    dialogue = DialogueTrack(episode=2, duration=8, lines=[
        DialogueLine(idx=1, start=30 / fps, end=60 / fps, text="红色引用", raw="红色引用"),
        DialogueLine(idx=2, start=120 / fps, end=135 / fps, text="绿色引用", raw="绿色引用"),
    ])
    return script, voice, dialogue


def ffmpeg(args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *map(str, args)],
                          capture_output=True, check=True).stdout


@pytest.fixture(params=[(25, False), (24000 / 1001, False), (25, True)],
                ids=["25fps-cross-cut", "ntsc-cross-cut", "25fps-many-cuts"])
def generated_media(tmp_path, request):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("generated media needs ffmpeg/ffprobe")
    filters = subprocess.run(["ffmpeg", "-filters"], capture_output=True, check=True)
    if b" subtitles " not in filters.stdout:
        pytest.skip("generated render needs libass")
    fps, dense = request.param
    # Gray is a frame-number signature, unique over this 9-second CFR source.
    # Source tones exist only on the two independently specified quote spans.
    source = tmp_path / "source.mp4"
    ffmpeg(["-y", "-f", "lavfi", "-i",
            f"nullsrc=s=64x64:r={frame_rate_arg(fps)}:d=9,geq=lum='16+N':cb=128:cr=128",
            "-f", "lavfi", "-i",
            f"aevalsrc='0.12*sin(2*PI*440*t)*between(t,{60 / fps},{75 / fps})+"
            f"0.12*sin(2*PI*660*t)*between(t,{180 / fps},{195 / fps})':s=48000:d=9",
            "-c:v", "libx264", "-crf", "0", "-pix_fmt", "yuv420p",
            "-c:a", "alac", source])
    durations = []
    for i, seconds in enumerate((1.513, 1.017, 1.019)):
        path = tmp_path / f"voice{i}.wav"
        ffmpeg(["-y", "-f", "lavfi", "-i",
                f"sine=f={1000 + i * 200}:r=48000:d={seconds}", "-c:a", "pcm_s16le", path])
        durations.append(probe_duration(path))
    script, voice, dialogue = alignment_fixture(durations, fps)
    script.beats[0].clips[1].end = 9
    script.beats[0].clips[0].end = 3.2
    dialogue.lines[0].start, dialogue.lines[0].end = 60 / fps, 75 / fps
    dialogue.lines[1].start, dialogue.lines[1].end = 180 / fps, 195 / fps
    if dense:
        script.beats[0].clips.extend([
            Clip(episode=2, start=6 + i / 100, end=6.013 + i / 100) for i in range(40)])
    timeline, warnings = build_timeline(script, voice, 9, dialogue=dialogue, frame_rate=fps)
    assert len(timeline.hold_windows) == 2, warnings
    assert _valid_hold_windows(timeline, voice) == (list(enumerate(timeline.hold_windows)), [])
    first_end = 1.513 + 15 / fps
    second_start = first_end + 1.017
    assert np.array([(w.start, w.end) for w in timeline.hold_windows]) == pytest.approx(
        np.array([(1.513, first_end), (second_start, second_start + 15 / fps)]))
    # Quote-only source spans are outside baseline playback, so their decoded
    # envelope cannot be confused with ducked reuse before/after the real hold.
    if not dense:
        base_cut = (3.549 + 30 / fps) * 3.2 / 8.2
        assert 1.513 < base_cut < first_end
    ass = tmp_path / "subtitles.ass"
    ass.write_text(render_ass(timeline.subtitles, width=64, height=64, font_size=8),
                   encoding="utf-8")
    # Public mix/render entry points, including real loudness passes and muxing.
    mixed = tmp_path / "mixed.m4a"
    mix_audio(video=source, timeline=timeline, track=voice, voice_dir=tmp_path,
              out_path=mixed, duck_db=0, audio_codec="alac",
              cfg=RenderConfig(hold_gain_max_db=0))
    output = tmp_path / "render.mp4"
    render_video(video=source, timeline=timeline, audio=mixed, ass=ass, out_path=output,
                 encoder="libx264", width=64, height=64, crf="0", preset="ultrafast",
                 tune="", frame_rate=fps)
    return source, output, timeline, voice


def decode_audio(path):
    return np.frombuffer(ffmpeg(["-i", path, "-map", "0:a:0", "-ac", "1", "-ar", "48000",
                                "-f", "f32le", "-"]), dtype="<f4")


def tone_amplitude(samples, start, end, frequency):
    part = samples[round(start * 48000):round(end * 48000)].astype(float)
    times = np.arange(len(part)) / 48000
    # Joint fit separates spectral leakage from a real narration component in
    # short, non-integer-cycle windows (notably the 660Hz quote).
    frequencies = (440, 660, 1000, 1200, 1400)
    basis = np.column_stack([wave(2 * np.pi * f * times)
                             for f in frequencies for wave in (np.sin, np.cos)])
    coefficients = np.linalg.lstsq(basis, part, rcond=None)[0]
    index = frequencies.index(frequency) * 2
    return np.hypot(*coefficients[index:index + 2])


def assert_tone_endpoints(samples, frequency, expected_start, expected_end, tolerance):
    # Joint frequency fits in 2ms bins measure the envelope all the way through
    # both boundaries, including wrong tails outside the declared silence.
    step = 96  # samples, 2ms at 48k; measurement resolution is not extra tolerance
    low = max(0, round((expected_start - .15) * 48000) // step * step)
    high = min(len(samples), round((expected_end + .15) * 48000))
    bins = list(range(low, high - step + 1, step))
    amplitudes = np.array([tone_amplitude(samples, i / 48000, (i + step) / 48000,
                                          frequency) for i in bins])
    interior = [amplitudes[j] for j, i in enumerate(bins)
                if expected_start + .06 <= i / 48000 <= expected_end - .06]
    # Robust interior level: boundary fits can spike on a discontinuity; gain
    # fades can alter amplitude. The endpoint fixture disables gain shaping;
    # ordinary ducking/gain contract tests remain in test_render_audio.py.
    active = np.flatnonzero(amplitudes > np.median(interior) * .2)
    assert len(active), "endpoint: no decoded tone"
    onset = (bins[active[0]] + step / 2) / 48000
    end = (bins[active[-1]] + step / 2) / 48000
    assert abs(onset - expected_start) <= tolerance, f"endpoint onset {onset} != {expected_start}"
    assert abs(end - expected_end) <= tolerance, f"endpoint end {end} != {expected_end}"
    return onset, end


def test_generated_mix_plays_each_quote_without_early_narration(generated_media):
    _source, output, timeline, voice = generated_media
    samples = decode_audio(output)
    # Frequency signatures distinguish the two quotes from each other and TTS.
    for window, frequency in zip(timeline.hold_windows, (440, 660), strict=True):
        assert_tone_endpoints(samples, frequency, window.start, window.end,
                              1 / timeline.frame_rate + 1 / 48000)
        start, end = window.start + .06, window.end - .06
        assert tone_amplitude(samples, start, end, frequency) > .04
        assert tone_amplitude(samples, start, end, 1100 - frequency) < .002
        for narration in (1000, 1200, 1400):
            assert tone_amplitude(samples, start, end, narration) < .002
    for offset, frequency in zip(timeline.narration_offsets[1:], (1200, 1400), strict=True):
        duration = voice.chunks[(frequency - 1000) // 200].duration
        assert_tone_endpoints(samples, frequency, offset, offset + duration,
                              1 / timeline.frame_rate + 1 / 48000)
        assert tone_amplitude(samples, offset - .05, offset - .01, frequency) < .003
        assert tone_amplitude(samples, offset + .01, offset + .05, frequency) > .04
    assert len(samples) / 48000 == pytest.approx(timeline.total_seconds, abs=.001)
    # Original cached chunks stay untouched; their durations are not frame-snapped.
    assert [c.duration for c in voice.chunks] == pytest.approx([1.513, 1.017, 1.019])


@pytest.mark.parametrize(("start", "end"), [(1.05, 2.25), (.95, 2.15), (1, 2.15)])
def test_decoded_audio_endpoint_oracle_rejects_50ms_quote_drift(tmp_path, start, end):
    if not shutil.which("ffmpeg"):
        pytest.skip("generated media needs ffmpeg")
    path = tmp_path / "shifted.m4a"
    ffmpeg(["-y", "-f", "lavfi", "-i",
            f"aevalsrc='0.12*sin(2*PI*440*t)*between(t,{start},{end})':s=48000:d=3",
            "-c:a", "alac", path])
    samples = decode_audio(path)
    assert len(samples) == 144000
    # The old 60ms-inset content check still passes for this wrong signal.
    assert tone_amplitude(samples, 1.06, 2.14, 440) > .04
    with pytest.raises(AssertionError, match="endpoint"):
        assert_tone_endpoints(samples, 440, 1, 2.2, 1 / 25 + 1 / 48000)


def decoded_frame_numbers(path):
    raw = ffmpeg(["-i", path, "-map", "0:v:0", "-pix_fmt", "yuv420p",
                  "-fps_mode", "passthrough", "-f", "rawvideo", "-"])
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 64 * 64 * 3 // 2)
    # Corner pixel avoids the real subtitle burn. Gray encodes source frame index.
    return frames[:, 0].astype(int) - 16


def frame_pts(path):
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                             "-show_frames", "-show_entries", "frame=best_effort_timestamp_time",
                             "-of", "json", str(path)], capture_output=True, check=True)
    return np.array([float(f["best_effort_timestamp_time"])
                     for f in json.loads(result.stdout)["frames"]])


def test_generated_render_quote_frames_do_not_accumulate_cut_drift(generated_media):
    source, output, timeline, _ = generated_media
    source_numbers = decoded_frame_numbers(source)
    fps = timeline.frame_rate
    assert np.array_equal(source_numbers, np.arange(len(source_numbers)))
    assert len(source_numbers) == int(np.ceil(9 * fps))
    numbers, pts = decoded_frame_numbers(output), frame_pts(output)
    tolerance = 1 / fps + 1 / 48000
    for window, first, last in zip(timeline.hold_windows, (60, 180), (74, 194), strict=True):
        length = last - first + 1
        candidates = [i for i in range(len(numbers) - length + 1)
                      if np.array_equal(numbers[i:i + length], np.arange(first, last + 1))]
        # All quoted frames, in source order, rather than a matching midpoint only.
        assert candidates
        index = min(candidates, key=lambda i: abs(pts[i] - window.start))
        assert abs(pts[index] - window.start) <= tolerance
        assert abs(pts[index + length - 1] + 1 / fps - window.end) <= tolerance
    assert abs(pts[-1] + 1 / fps - timeline.total_seconds) <= tolerance


def test_sparse_vfr_cannot_silently_enter_nominal_frame_count_rendering(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("generated media needs ffmpeg/ffprobe")
    source = tmp_path / "vfr.mp4"
    ffmpeg(["-y", "-f", "lavfi", "-i",
            "nullsrc=s=64x64:r=25:d=4,geq=lum='16+N':cb=128:cr=128",
            "-vf", r"select=if(lt(t\,2)\,not(mod(n\,5))\,1)",
            "-fps_mode", "vfr", "-c:v", "libx264", "-crf", "0", source])
    assert probe_frame_rate(source) == 25
    numbers = decoded_frame_numbers(source)
    assert np.array_equal(numbers[:10], np.arange(0, 50, 5))
    assert np.diff(frame_pts(source))[:9] == pytest.approx(np.full(9, .2))
    script, voice, dialogue = alignment_fixture((.4, .4, .4))
    script.beats[0].clips = [Clip(episode=2, start=0, end=3)]
    script.beats[0].narration = "第一句。第二句。"
    script.beats[0].audio.holds = [Hold(at=1, duration=.4, quote="红色引用")]
    voice.chunks = voice.chunks[:2]
    voice.chunks[1].hold_after = 0
    dialogue.lines = dialogue.lines[:1]
    dialogue.lines[0].end = 1.6
    timeline, _ = build_timeline(script, voice, 4, dialogue=dialogue, frame_rate=25)
    assert timeline.total_seconds == pytest.approx(1.2)
    assert len(timeline.hold_windows) == 1
    audio = tmp_path / "audio.m4a"
    ffmpeg(["-y", "-f", "lavfi", "-i", "sine=r=48000:d=1.2", "-c:a", "alac", audio])
    ass = tmp_path / "test.ass"
    ass.write_text(render_ass([], width=64, height=64), encoding="utf-8")
    output = tmp_path / "output.mp4"
    with pytest.raises(FFmpegError, match=r"CFR|变帧率"):
        render_video(video=source, timeline=timeline, audio=audio, ass=ass, out_path=output,
                     encoder="libx264", width=64, height=64, crf="0", tune="", frame_rate=25)
    assert not output.exists()


@pytest.mark.parametrize("selection", [r"lt(n\,2)+gte(n\,25)", r"lt(n\,2)"])
def test_regular_prefix_with_missing_selected_tail_is_rejected(tmp_path, selection):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("generated media needs ffmpeg/ffprobe")
    source = tmp_path / "missing-tail.mp4"
    ffmpeg(["-y", "-f", "lavfi", "-i", "color=s=64x64:r=25:d=2",
            "-vf", f"select={selection}", "-fps_mode", "vfr", "-c:v", "libx264", source])
    assert frame_pts(source)[:2] == pytest.approx([0, .04])
    timeline = Timeline(episode=2, frame_rate=25, total_seconds=.4, segments=[
        TimelineSegment(beat_id="b1", source_start=0, source_end=.4,
                        timeline_start=0, timeline_end=.4)], hold_windows=[
        HoldWindow(beat_id="b1", hold_index=0, quote="引用", episode=2,
                   start=0, end=.4, source_start=0, source_end=.4)])
    audio = tmp_path / "audio.m4a"
    ffmpeg(["-y", "-f", "lavfi", "-i", "sine=r=48000:d=0.4", "-c:a", "alac", audio])
    ass = tmp_path / "test.ass"
    ass.write_text(render_ass([], width=64, height=64), encoding="utf-8")
    with pytest.raises(FFmpegError, match=r"CFR|帧数|变帧率"):
        render_video(video=source, timeline=timeline, audio=audio, ass=ass,
                     out_path=tmp_path / "output.mp4", encoder="libx264",
                     width=64, height=64, tune="", frame_rate=25)
    assert not (tmp_path / "output.mp4").exists()


@pytest.mark.parametrize(("start", "end", "frames"), [(0, .16, 4), (.013, .15, 3)])
def test_valid_cfr_final_eof_rounding_keeps_available_frames(tmp_path, start, end, frames):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("generated media needs ffmpeg/ffprobe")
    source = tmp_path / "eof.mp4"
    ffmpeg(["-y", "-f", "lavfi", "-i",
            "nullsrc=s=64x64:r=25:d=0.16,geq=lum='16+N':cb=128:cr=128",
            "-c:v", "libx264", "-crf", "0", source])
    timeline = Timeline(episode=2, frame_rate=25, total_seconds=end-start, segments=[
        TimelineSegment(beat_id="b1", source_start=start, source_end=end,
                        timeline_start=start, timeline_end=end)], hold_windows=[
        HoldWindow(beat_id="b1", hold_index=0, quote="引用", episode=2,
                   start=start, end=end, source_start=start, source_end=end)])
    audio = tmp_path / "audio.m4a"
    ffmpeg(["-y", "-f", "lavfi", "-i", f"sine=r=48000:d={end-start}",
            "-c:a", "alac", audio])
    ass = tmp_path / "test.ass"
    ass.write_text(render_ass([], width=64, height=64), encoding="utf-8")
    output = tmp_path / "output.mp4"
    render_video(video=source, timeline=timeline, audio=audio, ass=ass, out_path=output,
                 encoder="libx264", width=64, height=64, crf="0", tune="", frame_rate=25)
    assert np.array_equal(decoded_frame_numbers(output), np.arange(4-frames, 4))
    assert abs(frame_pts(output)[-1] + .04 - (end-start)) <= .04 + 1/48000


@pytest.mark.parametrize("drifting", [True, False], ids=["drift-and-return", "rational-cfr"])
def test_consumed_pts_phase_not_just_edges_or_endpoints(tmp_path, drifting):
    from tenmin.render.video import _require_cfr

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("generated media needs ffmpeg/ffprobe")
    fps = 25 if drifting else 24000 / 1001
    expression = ("if(lt(N,125),N*41,if(lt(N,250),5125+(N-125)*39,10000+(N-250)*40))"
                  if drifting else "round(N*1001/24)")
    source = tmp_path / "clock.mkv"
    ffmpeg(["-y", "-f", "lavfi", "-i", f"testsrc2=s=64x64:r={frame_rate_arg(fps)}:d=12",
            "-vf", f"settb=1/1000,setpts='{expression}'", "-fps_mode", "passthrough",
            "-enc_time_base", "1:1000", "-c:v", "ffv1", source])
    pts = frame_pts(source)
    if drifting:
        assert pts[125] == pytest.approx(5.125)
        assert pts[250] == pytest.approx(10)
        assert max(abs(np.diff(pts[:251]) - .04)) <= .001 + 1e-12
        with pytest.raises(FFmpegError, match=r"CFR|相位"):
            _require_cfr(source, fps, ffmpeg="ffmpeg", spans=[(0, 10)], required_counts=[250])
    else:
        assert np.max(np.abs(pts - np.arange(len(pts)) / fps)) <= .001
        _require_cfr(source, fps, ffmpeg="ffmpeg", spans=[(0, 10)], required_counts=[240])
    # Both directions go through the real atomic render entry point too.
    timeline = Timeline(episode=2, total_seconds=10, frame_rate=fps, segments=[
            TimelineSegment(beat_id="b1", source_start=0, source_end=10,
                            timeline_start=0, timeline_end=10)], hold_windows=[
            HoldWindow(beat_id="b1", hold_index=0, quote="引用", episode=2,
                       start=0, end=10, source_start=0, source_end=10)])
    audio = tmp_path / "audio.m4a"
    ffmpeg(["-y", "-f", "lavfi", "-i", "sine=r=48000:d=10", "-c:a", "alac", audio])
    ass = tmp_path / "test.ass"
    ass.write_text(render_ass([], width=64, height=64), encoding="utf-8")
    output = tmp_path / "output.mp4"
    if drifting:
        with pytest.raises(FFmpegError, match="CFR"):
            render_video(video=source, timeline=timeline, audio=audio, ass=ass, out_path=output,
                         encoder="libx264", width=64, height=64, tune="", frame_rate=fps)
        assert not output.exists()
    else:
        render_video(video=source, timeline=timeline, audio=audio, ass=ass, out_path=output,
                     encoder="libx264", width=64, height=64, tune="", frame_rate=fps)
        assert abs(frame_pts(output)[-1] + 1 / fps - 10) <= 1 / fps + 1 / 48000
