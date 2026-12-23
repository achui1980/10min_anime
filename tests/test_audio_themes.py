from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from tenmin.ingest import audio_themes
from tenmin.render import ffmpeg
from tenmin.render.ffmpeg import FFmpegBinaryError, FFmpegError


def test_search_windows_skips_short_and_splits_medium_and_full_durations():
    assert audio_themes.search_windows(179.9) is None
    assert audio_themes.search_windows(0.0) is None
    assert audio_themes.search_windows(float("nan")) is None

    at_min = audio_themes.search_windows(180.0)
    assert at_min is not None
    min_head, min_tail = at_min
    assert min_head == pytest.approx((0.0, 81.0))
    assert min_tail == pytest.approx((99.0, 180.0))

    mid = audio_themes.search_windows(600.0)
    assert mid is not None
    head, tail = mid
    assert head == pytest.approx((0.0, 270.0))
    assert tail == pytest.approx((330.0, 600.0))
    assert head[1] < tail[0]

    at_full = audio_themes.search_windows(840.0)
    assert at_full == ((0.0, 420.0), (420.0, 840.0))

    full = audio_themes.search_windows(1440.0)
    assert full == ((0.0, 420.0), (1020.0, 1440.0))


def test_probe_chapters_matches_op_and_ed_and_marks_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "E01.mkv"
    video.write_bytes(b"fake")
    payload = {
        "chapters": [
            {"start_time": "0.000", "end_time": "38.000", "tags": {"title": "Avant"}},
            {"start_time": "38.000", "end_time": "128.000", "tags": {"title": "ＯＰ"}},
            {"start_time": "128.000", "end_time": "1310.000", "tags": {"title": "Part A"}},
            {"start_time": "1310.000", "end_time": "1400.000", "tags": {"title": "Ending"}},
            {"start_time": "1400.000", "end_time": "1425.000", "tags": {"title": "次回予告"}},
        ]
    }
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: payload["chapters"],
    )
    res = audio_themes.probe_chapters(video, 1425.0)
    assert res.op_range == (38.0, 128.0)
    assert res.ed_range == (1310.0, 1400.0)
    assert res.catalog_complete is True


@pytest.mark.parametrize(
    ("op_title", "ed_title"),
    [
        ("Opening Credits", "Ending Credits"),
        ("片头曲", "片尾曲"),
        ("片頭曲", "片尾曲 2"),
        ("OP 1", "ED2"),
        ("[OP]", "[ED]"),
        ("OP A", "ED B"),
    ],
)
def test_probe_chapters_matches_credits_cjk_and_suffixed_titles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    op_title: str,
    ed_title: str,
):
    video = tmp_path / "variants.mkv"
    video.write_bytes(b"fake")
    chapters = [
        {"start_time": "20.0", "end_time": "110.0", "tags": {"title": op_title}},
        {"start_time": "110.0", "end_time": "1300.0", "tags": {"title": "本編"}},
        {"start_time": "1300.0", "end_time": "1390.0", "tags": {"title": ed_title}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: chapters,
    )
    res = audio_themes.probe_chapters(video, 1420.0)
    assert res.op_range == (20.0, 110.0)
    assert res.ed_range == (1300.0, 1390.0)
    assert res.catalog_complete is True


@pytest.mark.parametrize(
    "word_title",
    ["Shop", "Stop", "Red", "Bed", "Open", "Edit", "Open 1", "Edit 2"],
)
def test_probe_chapters_rejects_word_internal_substrings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    word_title: str,
):
    video = tmp_path / "words.mkv"
    video.write_bytes(b"fake")
    chapters = [
        {"start_time": "30.0", "end_time": "120.0", "tags": {"title": word_title}},
        {"start_time": "120.0", "end_time": "1300.0", "tags": {"title": "Part A"}},
        {"start_time": "1300.0", "end_time": "1390.0", "tags": {"title": word_title}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: chapters,
    )
    res = audio_themes.probe_chapters(video, 1420.0)
    assert res.op_range is None
    assert res.ed_range is None
    assert res.catalog_complete is False


def test_probe_chapters_picks_first_valid_op_and_last_valid_ed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "multi.mkv"
    video.write_bytes(b"fake")
    chapters = [
        # 无效过短 OP 不占掉首个名额
        {"start_time": "0.0", "end_time": "10.0", "tags": {"title": "OP 0"}},
        {"start_time": "20.0", "end_time": "110.0", "tags": {"title": "OP 1"}},
        {"start_time": "120.0", "end_time": "210.0", "tags": {"title": "OP 2"}},
        {"start_time": "210.0", "end_time": "1200.0", "tags": {"title": "Part A"}},
        {"start_time": "1200.0", "end_time": "1290.0", "tags": {"title": "ED 1"}},
        {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "ED 2"}},
        # 末尾过长无效 ED 不覆盖最后一个合法 ED
        {"start_time": "1200.0", "end_time": "1415.0", "tags": {"title": "ED 3"}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: chapters,
    )
    res = audio_themes.probe_chapters(video, 1420.0)
    assert res.op_range == (20.0, 110.0)
    assert res.ed_range == (1310.0, 1400.0)
    assert res.catalog_complete is True


def test_probe_chapters_single_side_requires_structured_body_chapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "E12.mkv"
    video.write_bytes(b"fake")

    # 季终集完整编目（有 OP + Part A + Part B，无常规 ED）→ catalog_complete=True
    structured = [
        {"start_time": "0.0", "end_time": "90.0", "tags": {"title": "Opening"}},
        {"start_time": "90.0", "end_time": "720.0", "tags": {"title": "Aパート"}},
        {"start_time": "720.0", "end_time": "1420.0", "tags": {"title": "Bパート"}},
    ]
    monkeypatch.setattr(
        ffmpeg, "probe_chapters_json", lambda path, *, ffprobe=ffmpeg.FFPROBE: structured
    )
    res_ok = audio_themes.probe_chapters(video, 1420.0)
    assert res_ok.op_range == (0.0, 90.0)
    assert res_ok.ed_range is None
    assert res_ok.catalog_complete is True

    # 粗糙切点（仅 OP + Chapter 2，无正片结构标题或不足 3 章）→ catalog_complete=False
    rough = [
        {"start_time": "0.0", "end_time": "90.0", "tags": {"title": "OP"}},
        {"start_time": "90.0", "end_time": "1420.0", "tags": {"title": "Chapter 02"}},
    ]
    monkeypatch.setattr(
        ffmpeg, "probe_chapters_json", lambda path, *, ffprobe=ffmpeg.FFPROBE: rough
    )
    res_rough = audio_themes.probe_chapters(video, 1420.0)
    assert res_rough.op_range == (0.0, 90.0)
    assert res_rough.ed_range is None
    assert res_rough.catalog_complete is False


def test_probe_chapters_rejects_out_of_bounds_or_misplaced_chapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "bad.mkv"
    video.write_bytes(b"fake")
    bad = [
        # 缺失 start_time 或 end_time（不能静默夹紧成 0.0）
        {"end_time": "90.0", "tags": {"title": "OP"}},
        {"start_time": "1310.0", "tags": {"title": "ED"}},
        # 太短（<30s）
        {"start_time": "0.0", "end_time": "15.0", "tags": {"title": "OP"}},
        # 太长（>150s）
        {"start_time": "20.0", "end_time": "200.0", "tags": {"title": "OP"}},
        # OP 出现在下半集（>600s）
        {"start_time": "800.0", "end_time": "890.0", "tags": {"title": "Opening"}},
        # ED 结束太早（<840s）
        {"start_time": "400.0", "end_time": "490.0", "tags": {"title": "ED"}},
    ]
    monkeypatch.setattr(
        ffmpeg, "probe_chapters_json", lambda path, *, ffprobe=ffmpeg.FFPROBE: bad
    )
    res = audio_themes.probe_chapters(video, 1440.0)
    assert res.op_range is None
    assert res.ed_range is None
    assert res.catalog_complete is False

    # 重叠的 OP 与 ED 区间（如短片源异常章节）同时作废
    overlapping = [
        {"start_time": "60.0", "end_time": "110.0", "tags": {"title": "OP"}},
        {"start_time": "90.0", "end_time": "140.0", "tags": {"title": "ED"}},
    ]
    monkeypatch.setattr(
        ffmpeg, "probe_chapters_json", lambda path, *, ffprobe=ffmpeg.FFPROBE: overlapping
    )
    res_overlap = audio_themes.probe_chapters(video, 200.0)
    assert res_overlap == audio_themes.ChapterResult(None, None, False)

    # 非正数时长直接返回空结果且不调用 ffprobe
    assert audio_themes.probe_chapters(video, 0.0) == audio_themes.ChapterResult(
        None, None, False
    )


def test_probe_chapters_extracts_preview_and_extends_to_eof(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    chapters = [
        {"start_time": "0.0", "end_time": "90.0", "tags": {"title": "OP"}},
        {"start_time": "90.0", "end_time": "1310.0", "tags": {"title": "Part A"}},
        {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "ED"}},
        {"start_time": "1400.4", "end_time": "1415.0", "tags": {"title": "次回予告"}},
        {"start_time": "1415.0", "end_time": "1425.0", "tags": {"title": "Sponsor"}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: chapters,
    )
    res = audio_themes.probe_chapters(tmp_path / "ep.mkv", 1425.0)
    assert res.op_range == (0.0, 90.0)
    assert res.ed_range == (1310.0, 1400.0)
    assert res.catalog_complete is True
    assert res.preview_range == (1400.4, 1425.0)


def test_probe_chapters_keeps_preview_end_when_post_preview_story_chapter_follows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    chapters = [
        {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "ED"}},
        {"start_time": "1400.0", "end_time": "1415.0", "tags": {"title": "Next Episode"}},
        {"start_time": "1415.0", "end_time": "1440.0", "tags": {"title": "Part C"}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: chapters,
    )
    res = audio_themes.probe_chapters(tmp_path / "ep.mkv", 1440.0)
    assert res.preview_range == (1400.0, 1415.0)

    # 章节边界存在 0.3s 抖动重叠（Part C 起点比 Preview 终点早 0.3s）时仍识别为后续正片章节
    jittered = [
        {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "ED"}},
        {"start_time": "1400.0", "end_time": "1415.0", "tags": {"title": "Preview"}},
        {"start_time": "1414.7", "end_time": "1440.0", "tags": {"title": "Part C"}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: jittered,
    )
    assert audio_themes.probe_chapters(tmp_path / "ep.mkv", 1440.0).preview_range == (
        1400.0,
        1415.0,
    )

    # 精确 5.0s 边界的正片章节保留原终点；不足 5.0s 的短尾章（如误标为 Part C 的 4.9s 底卡）仍延伸至 duration
    exact_5s = [
        {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "ED"}},
        {"start_time": "1400.0", "end_time": "1415.0", "tags": {"title": "Preview"}},
        {"start_time": "1415.0", "end_time": "1420.0", "tags": {"title": "Part C"}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: exact_5s,
    )
    assert audio_themes.probe_chapters(tmp_path / "ep.mkv", 1425.44).preview_range == (
        1400.0,
        1415.0,
    )

    short_trailing = [
        {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "ED"}},
        {"start_time": "1400.0", "end_time": "1415.0", "tags": {"title": "Preview"}},
        {"start_time": "1415.0", "end_time": "1419.9", "tags": {"title": "Part C"}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: short_trailing,
    )
    assert audio_themes.probe_chapters(tmp_path / "ep.mkv", 1425.44).preview_range == (
        1400.0,
        1425.4,
    )


@pytest.mark.parametrize(
    ("pv_start", "pv_end"),
    [
        ("1422.5", "1425.0"),  # 2.5s < CHAPTER_PREVIEW_MIN_SECONDS (3.0s)
        ("1320.0", "1415.0"),  # 95.0s > CHAPTER_PREVIEW_MAX_SECONDS (90.0s)
    ],
)
def test_probe_chapters_rejects_preview_outside_duration_bounds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pv_start: str, pv_end: str
):
    chapters = [
        {"start_time": "0.0", "end_time": "90.0", "tags": {"title": "OP"}},
        {"start_time": "90.0", "end_time": "1310.0", "tags": {"title": "Part A"}},
        {"start_time": pv_start, "end_time": pv_end, "tags": {"title": "次回予告"}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: chapters,
    )
    res = audio_themes.probe_chapters(tmp_path / "ep.mkv", 1425.0)
    assert res.preview_range is None


@pytest.mark.parametrize("bad_preview_title", ["Previewer", "Previewing", "Trailers", "犯罪予告"])
def test_probe_chapters_rejects_preview_word_interior_false_positives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_preview_title: str
):
    chapters = [
        {"start_time": "0.0", "end_time": "90.0", "tags": {"title": "OP"}},
        {"start_time": "90.0", "end_time": "1310.0", "tags": {"title": "Part A"}},
        {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "ED"}},
        {"start_time": "1400.0", "end_time": "1420.0", "tags": {"title": bad_preview_title}},
    ]
    monkeypatch.setattr(
        ffmpeg,
        "probe_chapters_json",
        lambda path, *, ffprobe=ffmpeg.FFPROBE: chapters,
    )
    res = audio_themes.probe_chapters(tmp_path / "ep.mkv", 1425.0)
    assert res.op_range == (0.0, 90.0)
    assert res.ed_range == (1310.0, 1400.0)
    assert res.preview_range is None


def test_probe_chapters_json_uses_devnull_without_nostdin_and_propagates_binary_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"fake")
    seen_args: list[str] = []

    def fake_capture(args, **kwargs):
        seen_args.extend(args)
        assert "-nostdin" not in args
        assert kwargs.get("stdin") == subprocess.DEVNULL
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=json.dumps({"chapters": [{"start_time": "0", "end_time": "90"}]}),
            stderr="",
        )

    monkeypatch.setattr(ffmpeg, "_require_binary", lambda name: None)
    monkeypatch.setattr(ffmpeg, "capture_run", fake_capture)
    chapters = ffmpeg.probe_chapters_json(video, ffprobe="custom-ffprobe")
    assert len(chapters) == 1
    assert seen_args[0] == "custom-ffprobe"

    monkeypatch.undo()
    with pytest.raises(FFmpegBinaryError):
        ffmpeg.probe_chapters_json(video, ffprobe="/nonexistent/ffprobe-binary-xyz")


def test_probe_chapters_json_handles_missing_file_timeout_nonzero_and_bad_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    missing = tmp_path / "missing.mkv"
    with pytest.raises(FileNotFoundError):
        ffmpeg.probe_chapters_json(missing)

    video = tmp_path / "v.mkv"
    video.write_bytes(b"fake")
    monkeypatch.setattr(ffmpeg, "_require_binary", lambda name: None)

    def raise_timeout(args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args, timeout=60.0, stderr=b"hung")

    monkeypatch.setattr(ffmpeg, "capture_run", raise_timeout)
    with pytest.raises(FFmpegError, match="超时"):
        ffmpeg.probe_chapters_json(video)

    monkeypatch.setattr(
        ffmpeg,
        "capture_run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args=args, returncode=1, stdout="", stderr="bad container"
        ),
    )
    with pytest.raises(FFmpegError, match="退出码 1"):
        ffmpeg.probe_chapters_json(video)

    monkeypatch.setattr(
        ffmpeg,
        "capture_run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args=args, returncode=0, stdout="{not-json", stderr=""
        ),
    )
    with pytest.raises(FFmpegError, match="JSON 解析失败"):
        ffmpeg.probe_chapters_json(video)


def _synthetic_theme_envelope(
    total_seconds: float,
    theme_start: float,
    theme_len: float,
    *,
    seed: int,
    theme_seed: int,
    theme_noise: float = 0.08,
) -> np.ndarray:
    """构造 10fps × 16 频带的合成对数能量包络：背景为集属随机起伏，同 theme_seed 共享独有旋律。"""
    frames = int(round(total_seconds * 10))
    rng_bg = np.random.default_rng(seed)
    env = rng_bg.uniform(0.3, 1.2, size=(frames, 16))

    t_frames = int(round(theme_len * 10))
    if t_frames <= 0:
        return env
    rng_theme = np.random.default_rng(theme_seed)
    freqs = rng_theme.uniform(0.25, 1.8, size=(6, 1, 1))
    phases = rng_theme.uniform(0.0, 2.0 * np.pi, size=(6, 1, 16))
    amps = rng_theme.uniform(0.25, 0.65, size=(6, 1, 16))
    t_idx = np.arange(t_frames)[None, :, None] / 10.0
    harmonics = np.sum(amps * np.sin(2.0 * np.pi * freqs * t_idx + phases), axis=0)
    riff = rng_theme.normal(0.0, 0.45, size=(t_frames, 16))
    melody = 2.2 + harmonics + riff + rng_bg.normal(0.0, theme_noise, size=(t_frames, 16))
    s_idx = int(round(theme_start * 10))
    e_idx = min(frames, s_idx + t_frames)
    env[s_idx:e_idx] = np.clip(melody[: e_idx - s_idx], 0.05, None)
    return env


def _make_fp(
    episode: int,
    duration: float,
    *,
    op: tuple[float, float] | None,
    ed: tuple[float, float] | None,
    bg_seed: int,
    op_seed: int = 1001,
    ed_seed: int = 2002,
    ed_noise: float = 0.08,
) -> audio_themes.EpisodeFingerprint:
    windows = audio_themes.search_windows(duration)
    assert windows is not None
    (h_start, h_end), (t_start, t_end) = windows
    head_env = _synthetic_theme_envelope(
        h_end - h_start,
        op[0] - h_start if op is not None else 0.0,
        (op[1] - op[0]) if op is not None else 0.0,
        seed=bg_seed * 10 + 1,
        theme_seed=op_seed,
    )
    tail_env = _synthetic_theme_envelope(
        t_end - t_start,
        ed[0] - t_start if ed is not None else 0.0,
        (ed[1] - ed[0]) if ed is not None else 0.0,
        seed=bg_seed * 10 + 2,
        theme_seed=ed_seed,
        theme_noise=ed_noise,
    )
    return audio_themes.EpisodeFingerprint(
        episode=episode,
        video_size=12345,
        video_mtime_ns=67890,
        duration=duration,
        head_start=h_start,
        head_env=head_env,
        tail_start=t_start,
        tail_env=tail_env,
    )


def test_fingerprint_cache_roundtrip_and_readonly_reuse_when_video_deleted(tmp_path: Path):
    video = tmp_path / "E01.mp4"
    video.write_bytes(b"video-bytes-01")
    stat = video.stat()
    fp = audio_themes.EpisodeFingerprint(
        episode=1,
        video_size=stat.st_size,
        video_mtime_ns=stat.st_mtime_ns,
        duration=1420.0,
        head_start=0.0,
        head_env=np.full((4200, 16), 1.25, dtype=np.float64),
        tail_start=1000.0,
        tail_env=np.full((4200, 16), 2.5, dtype=np.float64),
    )
    cache_path = audio_themes.save_fingerprint(tmp_path, fp)
    assert cache_path == tmp_path / "meta" / "audio-themes" / "E01.json"

    # 视频在盘且 size/mtime 一致 → 命中
    loaded = audio_themes.load_cached_fingerprint(cache_path, expected_episode=1, video=video)
    assert loaded is not None
    assert loaded.episode == 1
    assert np.allclose(loaded.head_env, fp.head_env, atol=1e-2)

    # 视频被修改（size 变化）→ 失效返回 None
    video.write_bytes(b"video-bytes-01-modified")
    assert audio_themes.load_cached_fingerprint(cache_path, expected_episode=1, video=video) is None

    # 源视频已从磁盘删除（video=None 或文件不存在）→ 作为只读历史指纹复用
    video.unlink()
    reused = audio_themes.load_cached_fingerprint(cache_path, expected_episode=1, video=video)
    assert reused is not None
    assert reused.duration == 1420.0

    # 缓存 JSON 损坏 → 静默返回 None，不炸异常
    cache_path.write_text("{corrupted-json", encoding="utf-8")
    assert audio_themes.load_cached_fingerprint(cache_path, expected_episode=1, video=None) is None

    # 集号不匹配、schema_version 不匹配、布尔值伪装整数、超界帧数 → 均安全返回 None
    audio_themes.save_fingerprint(tmp_path, fp)
    assert audio_themes.load_cached_fingerprint(cache_path, expected_episode=2, video=None) is None

    raw_doc = json.loads(cache_path.read_text(encoding="utf-8"))
    for bad_patch in (
        {"schema_version": 2},
        {"episode": True},
        {"head_frames": 999_999},
        {"duration": 120.0},
        {"duration": 10**400},
    ):
        tampered = {**raw_doc, **bad_patch}
        cache_path.write_text(json.dumps(tampered), encoding="utf-8")
        assert (
            audio_themes.load_cached_fingerprint(cache_path, expected_episode=1, video=None)
            is None
        )


def test_collect_fingerprints_persist_false_writes_nothing_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "E02.mp4"
    video.write_bytes(b"fake")
    fake_fp = _make_fp(2, 1440.0, op=(10.0, 100.0), ed=(1320.0, 1410.0), bg_seed=2)
    monkeypatch.setattr(
        audio_themes,
        "extract_fingerprint",
        lambda ep, path, dur, *, ffmpeg_path=ffmpeg.FFMPEG: fake_fp,
    )
    fps, newly = audio_themes.collect_fingerprints(
        tmp_path, [(2, video, 1440.0)], persist=False
    )
    assert 2 in fps
    assert len(newly) == 1
    assert not (tmp_path / "meta").exists()


def test_extract_and_collect_fingerprints_error_handling_and_orphan_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tenmin.ingest import av_match

    v_short = tmp_path / "short.mp4"
    v_short.write_bytes(b"short")
    assert audio_themes.extract_fingerprint(1, v_short, 120.0) is None

    # 盘上已有历史已删集 E09 的缓存（不在本次 sources 中）→ 自动并入可用指纹
    orphan_fp = _make_fp(9, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=9)
    audio_themes.save_fingerprint(tmp_path, orphan_fp)

    v_bad = tmp_path / "E03.mp4"
    v_bad.write_bytes(b"bad")
    monkeypatch.setattr(av_match, "read_pcm", lambda video, start, dur, *, ffmpeg_path: b"\x00" * 1600)
    warnings: list[str] = []
    fps, newly = audio_themes.collect_fingerprints(
        tmp_path, [(3, v_bad, 1440.0)], persist=True, warnings=warnings
    )
    assert 3 not in fps
    assert 9 in fps
    assert newly == []
    assert len(warnings) == 1 and "E03" in warnings[0]

    # FFmpegBinaryError 原样外抛，不被吞成普通警告
    def raise_missing_bin(video, start, dur, *, ffmpeg_path):
        raise FFmpegBinaryError("missing ffmpeg")

    monkeypatch.setattr(av_match, "read_pcm", raise_missing_bin)
    with pytest.raises(FFmpegBinaryError):
        audio_themes.collect_fingerprints(tmp_path, [(3, v_bad, 1440.0)])


def test_solve_episode_themes_aligns_shifted_oped_and_rejects_unrelated_episode():
    # E01: OP [5, 95], ED [1320, 1410]（后接 30s 下集预告）
    # E02: OP [78, 168]（长冷开场平移 73s）, ED [1305, 1395]（平移 15s）
    # E03: 完全无关异片（种子完全不同）
    fp1 = _make_fp(1, 1440.0, op=(5.0, 95.0), ed=(1320.0, 1410.0), bg_seed=11)
    fp2 = _make_fp(2, 1440.0, op=(78.0, 168.0), ed=(1305.0, 1395.0), bg_seed=22)
    fp3 = _make_fp(
        3,
        1440.0,
        op=(40.0, 130.0),
        ed=(1310.0, 1400.0),
        bg_seed=33,
        op_seed=9991,
        ed_seed=9992,
    )
    sol = audio_themes.solve_episode_themes({1: fp1, 2: fp2, 3: fp3})
    assert sol.op_locked is True
    assert sol.ed_locked is True

    op1, ed1 = sol.ranges[1]
    op2, ed2 = sol.ranges[2]
    op3, ed3 = sol.ranges[3]
    assert op1 is not None and abs(op1[0] - 5.0) <= 1.5 and abs(op1[1] - 95.0) <= 1.5
    assert ed1 is not None and abs(ed1[0] - 1320.0) <= 1.5 and abs(ed1[1] - 1410.0) <= 1.5
    assert op2 is not None and abs(op2[0] - 78.0) <= 1.5 and abs(op2[1] - 168.0) <= 1.5
    assert ed2 is not None and abs(ed2[0] - 1305.0) <= 1.5 and abs(ed2[1] - 1395.0) <= 1.5
    assert op3 is None and ed3 is None

    # 单集或空字典不足跨集配对 → 不锁定且返回空区间
    single_sol = audio_themes.solve_episode_themes({1: fp1})
    assert single_sol == audio_themes.ThemeSolution(
        op_locked=False, ed_locked=False, ranges={1: (None, None)}
    )
    assert audio_themes.solve_episode_themes({}) == audio_themes.ThemeSolution(
        op_locked=False, ed_locked=False, ranges={}
    )

    # 短泡面番（300s，首尾 45%/55% 切窗）同样可对齐 60s 主题曲
    short1 = _make_fp(1, 300.0, op=(10.0, 70.0), ed=(220.0, 280.0), bg_seed=71)
    short2 = _make_fp(2, 300.0, op=(25.0, 85.0), ed=(215.0, 275.0), bg_seed=72)
    short_sol = audio_themes.solve_episode_themes({1: short1, 2: short2})
    assert short_sol.op_locked is True and short_sol.ed_locked is True
    assert short_sol.ranges[1][0] is not None and abs(short_sol.ranges[1][0][0] - 10.0) <= 1.5
    assert short_sol.ranges[2][1] is not None and abs(short_sol.ranges[2][1][0] - 215.0) <= 1.5


def test_solve_episode_themes_rejects_shared_silence_and_constant_band_noise():
    """两集共享长段纯静音或恒定频带底噪（无时间调制）时相关度为 0，绝不产生假阳性。"""
    fp1 = _make_fp(1, 1440.0, op=None, ed=None, bg_seed=101)
    fp2 = _make_fp(2, 1440.0, op=None, ed=None, bg_seed=202)

    # 头部插入 90 秒纯静音 [30s, 120s]
    fp1.head_env[300:1200] = 0.0
    fp2.head_env[500:1400] = 0.0

    # 尾部插入 90 秒跨频带不同但随时间恒定的底噪（加微小浮点扰动 < 1e-3）
    band_profile = np.linspace(0.5, 3.5, 16)[None, :]
    rng1 = np.random.default_rng(301)
    rng2 = np.random.default_rng(302)
    fp1.tail_env[1000:1900] = band_profile + rng1.normal(0.0, 1e-4, size=(900, 16))
    fp2.tail_env[1200:2100] = band_profile + rng2.normal(0.0, 1e-4, size=(900, 16))

    sol = audio_themes.solve_episode_themes({1: fp1, 2: fp2})
    assert sol.op_locked is False
    assert sol.ed_locked is False
    assert sol.ranges == {1: (None, None), 2: (None, None)}


def test_solve_episode_themes_dominant_cluster_filters_shared_bgm_in_finale():
    # E01, E02, E03 共享 90s 真 ED [1310, 1400]；
    # E03 与季终集 E04 在尾部窗前段共享 60s 剧中插曲 BGM（E03 [1180, 1240], E04 [1060, 1120]），E04 无常规 ED。
    fp1 = _make_fp(1, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=1)
    fp2 = _make_fp(2, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=2)
    fp3 = _make_fp(3, 1440.0, op=(10.0, 100.0), ed=(1310.0, 1400.0), bg_seed=3)
    fp4 = _make_fp(4, 1440.0, op=(10.0, 100.0), ed=None, bg_seed=4)

    ost = _synthetic_theme_envelope(60.0, 0.0, 60.0, seed=77, theme_seed=5555)
    fp3.tail_env[int((1180.0 - fp3.tail_start) * 10) : int((1240.0 - fp3.tail_start) * 10)] = ost
    fp4.tail_env[int((1060.0 - fp4.tail_start) * 10) : int((1120.0 - fp4.tail_start) * 10)] = ost

    sol = audio_themes.solve_episode_themes({1: fp1, 2: fp2, 3: fp3, 4: fp4})
    assert sol.op_locked is True
    assert sol.ed_locked is True
    assert sol.ranges[3][1] is not None and abs(sol.ranges[3][1][0] - 1310.0) <= 1.5
    assert sol.ranges[4][0] is not None
    assert sol.ranges[4][1] is None


def test_solve_episode_themes_same_eof_weak_filter_preserves_sole_ed_and_drops_tail_card():
    # 场景 A：真 ED 贴近片尾同距结束且混有对白噪声（0.56 <= mean_sim < 0.75），不存在更强非同距配对 → 保留不误杀
    fp_a = _make_fp(1, 1440.0, op=(10.0, 100.0), ed=(1350.0, 1440.0), bg_seed=51, ed_seed=3001, ed_noise=0.65)
    fp_b = _make_fp(2, 1440.0, op=(10.0, 100.0), ed=(1350.0, 1440.0), bg_seed=52, ed_seed=3002, ed_noise=0.65)
    # 固定同一旋律加独立高噪声（0.65 标准差使粗窗均值相关落在 ~0.66 < 0.75）
    base_melody = _synthetic_theme_envelope(90.0, 0.0, 90.0, seed=1, theme_seed=7777, theme_noise=0.0)
    rng_a = np.random.default_rng(801)
    rng_b = np.random.default_rng(802)
    fp_a.tail_env[-900:] = np.clip(base_melody + rng_a.normal(0.0, 0.65, size=(900, 16)), 0.05, None)
    fp_b.tail_env[-900:] = np.clip(base_melody + rng_b.normal(0.0, 0.65, size=(900, 16)), 0.05, None)

    pair_sole = audio_themes._match_pair_side(fp_a, fp_b, is_tail=True)
    assert pair_sole is not None
    assert pair_sole.weak_same_eof is True
    assert audio_themes.MIN_MEAN_SIM <= pair_sole.score < audio_themes.TAIL_CARD_MIN_SIM

    sol_sole = audio_themes.solve_episode_themes({1: fp_a, 2: fp_b})
    assert sol_sole.ed_locked is True
    assert sol_sole.ranges[1][1] is not None and abs(sol_sole.ranges[1][1][0] - 1350.0) <= 2.0
    assert sol_sole.ranges[2][1] is not None and abs(sol_sole.ranges[2][1][0] - 1350.0) <= 2.0

    # 场景 B：E01/E02 共享非同距高置信真 ED（E01 [1240, 1330], E02 [1270, 1360]），
    # 同时 E02/E03/E04 末尾贴片尾共享 65s 弱相关预告底卡 [1375, 1440]（mean_sim < 0.75，共 3 对）→ 弱同距对被剔除，真 ED 胜出
    e1 = _make_fp(1, 1440.0, op=(10.0, 100.0), ed=(1240.0, 1330.0), bg_seed=61)
    e2 = _make_fp(2, 1440.0, op=(10.0, 100.0), ed=(1270.0, 1360.0), bg_seed=62)
    e3 = _make_fp(3, 1440.0, op=(10.0, 100.0), ed=None, bg_seed=63)
    e4 = _make_fp(4, 1440.0, op=(10.0, 100.0), ed=None, bg_seed=64)

    card_base = _synthetic_theme_envelope(65.0, 0.0, 65.0, seed=2, theme_seed=8888, theme_noise=0.0)
    for idx_seed, fp in enumerate((e2, e3, e4), start=901):
        rng_c = np.random.default_rng(idx_seed)
        fp.tail_env[-650:] = np.clip(card_base + rng_c.normal(0.0, 0.65, size=(650, 16)), 0.05, None)

    pair_card = audio_themes._match_pair_side(e3, e4, is_tail=True)
    assert pair_card is not None
    assert pair_card.weak_same_eof is True
    assert audio_themes.MIN_MEAN_SIM <= pair_card.score < audio_themes.TAIL_CARD_MIN_SIM

    sol_mixed = audio_themes.solve_episode_themes({1: e1, 2: e2, 3: e3, 4: e4})
    assert sol_mixed.ed_locked is True
    assert sol_mixed.ranges[1][1] is not None and abs(sol_mixed.ranges[1][1][0] - 1240.0) <= 1.5
    assert sol_mixed.ranges[2][1] is not None and abs(sol_mixed.ranges[2][1][0] - 1270.0) <= 1.5
    assert sol_mixed.ranges[3][1] is None
    assert sol_mixed.ranges[4][1] is None


def test_decide_auto_write_distinguishes_confirmed_single_side_from_unconfirmed():
    # 双侧均有效 → 成对取整返回
    assert audio_themes.decide_auto_write(
        duration=1440.0,
        op_range=(10.4, 100.8),
        ed_range=(1310.2, 1400.9),
        op_confirmed_single=False,
        ed_confirmed_single=False,
    ) == ((10.0, 100.0), (1310.0, 1400.0))

    # 仅 OP 有效，但已确认（如双侧主曲均锁定而季终集无常规 ED，或完整章节编目）→ 允许单写 OP
    assert audio_themes.decide_auto_write(
        duration=1440.0,
        op_range=(10.4, 100.8),
        ed_range=None,
        op_confirmed_single=True,
        ed_confirmed_single=False,
    ) == ((10.0, 100.0), None)

    # 仅 ED 有效，且终点微超 duration 时先夹紧到 duration 再向下取整 → 允许单写 ED
    assert audio_themes.decide_auto_write(
        duration=1440.4,
        op_range=None,
        ed_range=(1350.2, 1440.9),
        op_confirmed_single=False,
        ed_confirmed_single=True,
    ) == (None, (1350.0, 1440.0))

    # 仅 OP 有效，但未确认（全项目未锁定 ED 主曲）→ 两侧都不写
    assert (
        audio_themes.decide_auto_write(
            duration=1440.0,
            op_range=(10.4, 100.8),
            ed_range=None,
            op_confirmed_single=False,
            ed_confirmed_single=False,
        )
        is None
    )

    # 重叠或非法时长 → 拒绝写入
    assert (
        audio_themes.decide_auto_write(
            duration=1440.0,
            op_range=(100.0, 200.0),
            ed_range=(190.0, 280.0),
            op_confirmed_single=True,
            ed_confirmed_single=True,
        )
        is None
    )
    assert (
        audio_themes.decide_auto_write(
            duration=0.0,
            op_range=(10.0, 100.0),
            ed_range=(1310.0, 1400.0),
            op_confirmed_single=True,
            ed_confirmed_single=True,
        )
        is None
    )


def _synth_melody_pcm(seconds: float, *, seed: int, sample_rate: int = 8000) -> np.ndarray:
    """合成多频带时变音符序列（每 0.2s 切换双音和弦），供真实 ffmpeg 编解码回归使用。"""
    carriers = np.array(
        [150.0, 220.0, 320.0, 440.0, 620.0, 880.0, 1180.0, 1560.0, 2050.0, 2600.0, 3150.0, 3600.0]
    )
    note_samples = int(round(0.2 * sample_rate))
    total_samples = int(round(seconds * sample_rate))
    n_notes = (total_samples + note_samples - 1) // note_samples
    rng = np.random.default_rng(seed)

    t_note = np.arange(note_samples, dtype=np.float64) / sample_rate
    # 加平滑包络窗减少切换咔嗒声并制造稳定帧间能量起伏
    amp_env = 0.4 + 0.6 * np.sin(np.pi * np.arange(note_samples) / note_samples)
    chunks: list[np.ndarray] = []
    for _ in range(n_notes):
        f1, f2 = rng.choice(carriers, size=2, replace=False)
        gain1 = rng.uniform(5500.0, 9500.0)
        gain2 = rng.uniform(3500.0, 7000.0)
        wave = amp_env * (
            gain1 * np.sin(2.0 * np.pi * f1 * t_note)
            + gain2 * np.sin(2.0 * np.pi * f2 * t_note)
        )
        chunks.append(wave)
    full = np.concatenate(chunks)[:total_samples]
    return np.clip(full, -32000.0, 32000.0).astype("<i2")


def _mux_synthetic_episode(
    dest: Path,
    pcm_samples: np.ndarray,
    *,
    duration: float,
    ffmetadata_text: str | None = None,
) -> None:
    pcm_path = dest.with_suffix(".s16le")
    pcm_path.write_bytes(pcm_samples.tobytes())
    cmd = [
        ffmpeg.FFMPEG,
        "-nostdin",
        "-hide_banner",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black:s=64x36:r=1:d={duration}",
        "-f",
        "s16le",
        "-ar",
        "8000",
        "-ac",
        "1",
        "-i",
        str(pcm_path),
    ]
    if ffmetadata_text is not None:
        meta_path = dest.with_suffix(".ffmeta")
        meta_path.write_text(ffmetadata_text, encoding="utf-8")
        cmd.extend(["-f", "ffmetadata", "-i", str(meta_path), "-map_chapters", "2"])
    cmd.extend(
        [
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "16000",
            str(dest),
        ]
    )
    subprocess.run(cmd, check=True, capture_output=True, stdin=subprocess.DEVNULL)


@pytest.mark.render
def test_real_lavfi_chapters_and_audio_theme_alignment(tmp_path: Path):
    if shutil.which(ffmpeg.FFMPEG) is None or shutil.which(ffmpeg.FFPROBE) is None:
        pytest.skip("需要本地安装 ffmpeg 与 ffprobe")

    duration = 200.0
    rate = 8000
    op_song = _synth_melody_pcm(60.0, seed=5001, sample_rate=rate)
    ed_song = _synth_melody_pcm(60.0, seed=6002, sample_rate=rate)

    pcm1 = _synth_melody_pcm(duration, seed=101, sample_rate=rate)
    pcm1[6 * rate : 66 * rate] = op_song
    pcm1[120 * rate : 180 * rate] = ed_song

    pcm2 = _synth_melody_pcm(duration, seed=202, sample_rate=rate)
    pcm2[22 * rate : 82 * rate] = op_song
    pcm2[132 * rate : 192 * rate] = ed_song

    ffmeta_e01 = (
        ";FFMETADATA1\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=6000\ntitle=Avant\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=6000\nEND=66000\ntitle=Opening\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=66000\nEND=120000\ntitle=Part A\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=120000\nEND=180000\ntitle=Ending\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=180000\nEND=200000\ntitle=次回予告\n"
    )

    v1 = tmp_path / "E01.mkv"
    v2 = tmp_path / "E02.mkv"
    _mux_synthetic_episode(v1, pcm1, duration=duration, ffmetadata_text=ffmeta_e01)
    _mux_synthetic_episode(v2, pcm2, duration=duration)

    dur1 = ffmpeg.probe_duration(v1)
    dur2 = ffmpeg.probe_duration(v2)
    assert dur1 == pytest.approx(duration, abs=0.5)
    assert dur2 == pytest.approx(duration, abs=0.5)

    # 1. 验证真实容器内嵌章节直读（含 CJK 章节标题与无章节容器）
    chap1 = audio_themes.probe_chapters(v1, dur1)
    assert chap1.op_range == pytest.approx((6.0, 66.0), abs=0.1)
    assert chap1.ed_range == pytest.approx((120.0, 180.0), abs=0.1)
    assert chap1.catalog_complete is True

    chap2 = audio_themes.probe_chapters(v2, dur2)
    assert chap2 == audio_themes.ChapterResult(None, None, False)

    # 2. 验证真实音频特征解码、落盘缓存命中与跨集对角线对齐
    proj_root = tmp_path / "proj"
    proj_root.mkdir()
    warnings: list[str] = []
    fps, newly = audio_themes.collect_fingerprints(
        proj_root, [(1, v1, dur1), (2, v2, dur2)], persist=True, warnings=warnings
    )
    assert warnings == []
    assert len(newly) == 2
    assert (proj_root / "meta" / "audio-themes" / "E01.json").is_file()
    assert (proj_root / "meta" / "audio-themes" / "E02.json").is_file()

    # 二次收集直接命中磁盘缓存，不再重提
    fps_cached, newly_cached = audio_themes.collect_fingerprints(
        proj_root, [(1, v1, dur1), (2, v2, dur2)], persist=True
    )
    assert newly_cached == []
    assert set(fps_cached) == {1, 2}

    sol = audio_themes.solve_episode_themes(fps_cached)
    assert sol.op_locked is True
    assert sol.ed_locked is True
    op1, ed1 = sol.ranges[1]
    op2, ed2 = sol.ranges[2]
    assert op1 is not None and op1 == pytest.approx((6.0, 66.0), abs=1.5)
    assert ed1 is not None and ed1 == pytest.approx((120.0, 180.0), abs=1.5)
    assert op2 is not None and op2 == pytest.approx((22.0, 82.0), abs=1.5)
    assert ed2 is not None and ed2 == pytest.approx((132.0, 192.0), abs=1.5)


@pytest.mark.render
def test_probe_chapters_reads_preview_chapter_from_real_ffmetadata_container(tmp_path: Path):
    if shutil.which(ffmpeg.FFMPEG) is None or shutil.which(ffmpeg.FFPROBE) is None:
        pytest.skip("需要本地安装 ffmpeg 与 ffprobe")

    duration = 200.0
    pcm = _synth_melody_pcm(duration, seed=303, sample_rate=8000)
    ffmeta = (
        ";FFMETADATA1\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=40000\ntitle=OP\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=40000\nEND=125000\ntitle=Part A\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=125000\nEND=185000\ntitle=ED\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=185400\nEND=195000\ntitle=次回予告\n"
    )
    mkv = tmp_path / "preview_chapters.mkv"
    _mux_synthetic_episode(mkv, pcm, duration=duration, ffmetadata_text=ffmeta)

    probed_dur = ffmpeg.probe_duration(mkv)
    assert probed_dur == pytest.approx(duration, abs=0.5)

    chap = audio_themes.probe_chapters(mkv, probed_dur)
    assert chap.op_range == pytest.approx((0.0, 40.0), abs=0.1)
    assert chap.ed_range == pytest.approx((125.0, 185.0), abs=0.1)
    assert chap.catalog_complete is True
    assert chap.preview_range == (185.4, round(probed_dur, 1))
