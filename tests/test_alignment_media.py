"""Decode a real CLI-style render: ignoring bindings must change both frame and tone IDs."""

import shutil

import numpy as np
import pytest

from tenmin.config import RenderConfig
from tenmin.models import (
    DialogueLine, DialogueTrack, HoldWindow, SubtitleCue, Timeline, TimelineSegment,
    VoiceChunk, VoiceTrack,
)
from tenmin.render.alignment import apply_alignment
from tenmin.render.audio import mix_audio
from tenmin.render.subtitles import render_ass
from tenmin.render.video import render_video
from tenmin.script.alignment import CueRef, Part
from tests.test_render_hold_alignment_media import (
    assert_tone_endpoints, decode_audio, decoded_frame_numbers, ffmpeg, frame_pts, tone_amplitude,
)


@pytest.fixture(autouse=True)
def require_media():
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('generated media needs ffmpeg/ffprobe')
    if b' subtitles ' not in ffmpeg(['-filters']):
        pytest.skip('generated render needs libass')


def test_replaced_source_and_hold_stay_in_sync_through_short_cue_and_eof(tmp_path):
    # At 25 fps each frame has a unique gray level. Source seconds 5, 2 (hold)
    # and 7 have distinct tones; both target seconds are outside the base cut.
    source = tmp_path / 'source.mp4'
    ffmpeg(['-f', 'lavfi', '-i', "nullsrc=s=64x64:r=25:d=8,geq=lum='16+N':cb=128:cr=128",
            '-f', 'lavfi', '-i',
            "aevalsrc='0.12*sin(2*PI*440*t)*between(t,5,6)+"
            "0.12*sin(2*PI*660*t)*between(t,2,3)+"
            "0.12*sin(2*PI*1000*t)*between(t,7,8)':s=48000:d=8",
            '-c:v', 'libx264', '-crf', '0', '-pix_fmt', 'yuv420p', '-c:a', 'alac', source])
    ffmpeg(['-f', 'lavfi', '-i', 'sine=f=1200:r=48000:d=2', tmp_path / 'voice.wav'])
    voice = VoiceTrack(episode=1, chunks=[
        VoiceChunk(beat_id='a', index=i, text=text, path='voice.wav', duration=2,
                   hold_after=1 if i == 1 else 0)
        for i, text in enumerate(('出发。到了。', '走。再见。'), 1)])
    base = Timeline(
        episode=1, frame_rate=25, total_seconds=5, narration_offsets=[0, 3],
        segments=[TimelineSegment(beat_id='a', timeline_start=0, timeline_end=5,
                                  source_start=0, source_end=5)],
        hold_windows=[HoldWindow(episode=1, beat_id='a', hold_index=0, quote='等等',
                                 start=2, end=3, source_start=2, source_end=3)],
        subtitles=[SubtitleCue(start=a, end=b, text=text) for a, b, text in
                   [(0, 1, '出发。'), (1, 2, '到了。'), (3, 3.2, '走。'), (4, 5, '再见。')]])
    dialogue = DialogueTrack(episode=1, duration=8, exclude_ranges=[(6, 7)], lines=[
        DialogueLine(idx=i, start=m - .05, end=m + .05, text=text, raw=text)
        for i, (m, text) in enumerate([(.5, '走'), (5.9, '到了'), (7.9, '再见')], 1)])
    refs = [CueRef(i + 1, i // 2 + 1, i % 2 + 1, cue.text) for i, cue in enumerate(base.subtitles)]
    bindings = {ref.id: [Part(text=ref.text, dialogue_id=line)]
                for ref, line in zip(refs, [0, 2, 1, 3], strict=True)}
    timeline, summary = apply_alignment(base, refs, bindings, dialogue, source_duration=8,
                                        min_clip_seconds=1, max_backtrack_seconds=5)
    ass = tmp_path / 'subtitles.ass'
    ass.write_text(render_ass(timeline.subtitles, width=64, height=64, font_size=8))
    mixed = tmp_path / 'mixed.m4a'
    mix_audio(video=source, timeline=timeline, track=voice, voice_dir=tmp_path,
              out_path=mixed, duck_db=0, audio_codec='alac', cfg=RenderConfig(hold_gain_max_db=0))
    output = tmp_path / 'render.mp4'
    render_video(video=source, timeline=timeline, audio=mixed, ass=ass, out_path=output,
                 encoder='libx264', width=64, height=64, crf='0', preset='ultrafast',
                 tune='', frame_rate=25)

    # The exclusion and EOF push both windows left. The five-frame cue cannot
    # join its neighbors, so the original frames after the hold must survive.
    expected_frames = [*range(25), *range(125, 150), *range(50, 100), *range(175, 200)]
    frames = decoded_frame_numbers(output).tolist()
    assert frames == expected_frames
    assert '太短 1' in summary[0]
    pts = frame_pts(output)
    np.testing.assert_allclose(pts, np.arange(125) / 25, atol=1e-6)
    samples = decode_audio(output)
    assert len(samples) == 5 * 48000
    for start in (0, 3):
        assert tone_amplitude(samples, start + .06, start + 1.94, 1200) > .04
    assert tone_amplitude(samples, 2.06, 2.94, 1200) < .002
    for start, frequency in [(25, 440), (50, 660), (100, 1000)]:
        assert_tone_endpoints(samples, frequency, pts[start], pts[start + 24] + 1 / 25, 1 / 25)


def test_fractional_cuts_without_holds_survive_standalone_render(tmp_path):
    fps = 24000 / 1001
    source = tmp_path / 'source.mp4'
    # [24,49) ends at 2.043708...; a millisecond trim admits forbidden frame 49.
    # The last 25 frames reach EOF; 167/fps rounds upward at nine decimals.
    starts = (24, 72, 167)
    frequencies = (440, 660, 1000)
    tones = '+'.join(f'0.12*sin(2*PI*{f}*t)*between(t,{n/fps},{(n+25)/fps})'
                     for n, f in zip(starts, frequencies, strict=True))
    ffmpeg(['-f', 'lavfi', '-i', "nullsrc=s=64x64:r=24000/1001:d=8,geq=lum='16+N':cb=128:cr=128",
            '-f', 'lavfi', '-i', f"aevalsrc='{tones}':s=48000:d=8", '-video_track_timescale',
            '24000', '-c:v', 'libx264', '-crf', '0', '-pix_fmt', 'yuv420p', '-c:a', 'alac', source])
    total = 75 / fps
    base = Timeline(episode=1, frame_rate=fps, total_seconds=total, narration_offsets=[0],
                    segments=[TimelineSegment(beat_id='a', timeline_start=0, timeline_end=total,
                                              source_start=0, source_end=total)],
                    subtitles=[SubtitleCue(start=i*25/fps, end=(i+1)*25/fps, text='走。')
                               for i in range(3)])
    track = DialogueTrack(episode=1, duration=192/fps, exclude_ranges=[(49/fps, 60/fps)], lines=[
        DialogueLine(idx=i, start=(n+12)/fps, end=(n+13)/fps, text='走', raw='走')
        for i, n in enumerate(starts, 1)])
    refs = [CueRef(i, 1, i, '走。') for i in range(1, 4)]
    bindings = {r.id: [Part(text=r.text, dialogue_id=r.id)] for r in refs}
    aligned, summary = apply_alignment(base, refs, bindings, track, source_duration=track.duration,
                                       min_clip_seconds=1, max_backtrack_seconds=5)
    assert '采用 3' in summary[0]
    saved = tmp_path / 'timeline.json'
    saved.write_text(aligned.model_dump_json())
    timeline = Timeline.model_validate_json(saved.read_bytes())
    ass = tmp_path / 'subtitles.ass'
    ass.write_text(render_ass(timeline.subtitles, width=64, height=64, font_size=8))
    ffmpeg(['-f', 'lavfi', '-i', f'sine=f=1200:r=48000:d={total}', tmp_path / 'voice.wav'])
    voice = VoiceTrack(episode=1, chunks=[VoiceChunk(beat_id='a', index=1, text='走。走。走。',
                                                    path='voice.wav', duration=total)])
    mixed = tmp_path / 'mixed.m4a'
    mix_audio(video=source, timeline=timeline, track=voice, voice_dir=tmp_path,
              out_path=mixed, duck_db=0, audio_codec='alac')
    output = tmp_path / 'render.mp4'
    render_video(video=source, timeline=timeline, audio=mixed, ass=ass, out_path=output,
                 encoder='libx264', width=64, height=64, crf='0', preset='ultrafast', tune='')
    frames = decoded_frame_numbers(output).tolist()
    assert 49 not in frames
    assert frames == [n + offset for n in starts for offset in range(25)]
    pts = frame_pts(output)
    np.testing.assert_allclose(pts, np.arange(75) / fps, atol=1e-6)
    samples = decode_audio(output)
    assert len(samples) / 48000 == pytest.approx(total, abs=.001)
    for i, frequency in enumerate(frequencies):
        start, end = pts[i*25], pts[i*25 + 24] + 1/fps
        assert tone_amplitude(samples, start + .06, end - .06, frequency) > .04
        assert_tone_endpoints(samples, frequency, start, end, 1/fps)
