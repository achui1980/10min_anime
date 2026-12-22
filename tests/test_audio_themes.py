from __future__ import annotations

import json
import subprocess
from pathlib import Path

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
