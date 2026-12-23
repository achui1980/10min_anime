"""管线 ingest 前按截图自动识别 OP/ED 并写回 project.yaml。"""

from pathlib import Path

import pytest

from tenmin import importer
from tenmin.config import load_project
from tenmin.pipeline import auto_match_credits


def _project(tmp_path: Path, episode: str, credits: str = "") -> Path:
    (tmp_path / "e1.mp4").write_bytes(b"v")
    (tmp_path / "op.png").write_bytes(b"i")
    (tmp_path / "ed.png").write_bytes(b"i")
    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text(
        "show: 测试\n"
        "slug: t\n"
        "# 注释保留\n"
        "episodes:\n"
        f"  - number: 1\n    video: e1.mp4\n{episode}"
        "credits:\n"
        "  op_reference: op.png\n"
        "  ed_reference: ed.png\n"
        f"{credits}",
        encoding="utf-8",
    )
    return yaml_path


@pytest.fixture(autouse=True)
def _stub_media_probes(monkeypatch: pytest.MonkeyPatch):
    """本文件的 1 字节占位视频统一打桩媒体探测，不启动真实 ffprobe 子进程。"""
    from tenmin.ingest import audio_themes

    monkeypatch.setattr("tenmin.pipeline.probe_duration", lambda path, **_: 1440.0)
    monkeypatch.setattr(
        audio_themes,
        "probe_chapters",
        lambda video, duration, *, ffprobe_path: audio_themes.ChapterResult(
            None, None, False, preview_range=None
        ),
    )


@pytest.fixture
def matcher(monkeypatch):
    calls = []

    def fake_hashes(cfg, refs):
        return dict.fromkeys(refs, 1)

    def fake_match(cfg, candidates, refs):
        calls.append([number for number, _, _ in candidates])
        return {
            number: (
                importer.AvSide((63.5, 153.5), distance=5, estimated=True),
                importer.AvSide((1404.6, 1440.0), distance=3),
            )
            for number, _, _ in candidates
        }

    monkeypatch.setattr(importer, "reference_hashes", fake_hashes)
    monkeypatch.setattr(importer, "match_credits", fake_match)
    return calls


def test_writes_floored_ranges_and_reloads(tmp_path, matcher, capsys):
    yaml_path = _project(tmp_path, "")
    cfg, warnings = auto_match_credits(load_project(yaml_path), [1])
    assert warnings == []
    assert cfg.episodes[0].op_range == (63.0, 153.0)
    assert cfg.episodes[0].ed_range == (1404.0, 1440.0)
    text = yaml_path.read_text(encoding="utf-8")
    assert "# 注释保留" in text
    assert "OP 63–153 秒（估计）" in capsys.readouterr().out


def test_manual_range_is_not_matched(tmp_path, matcher):
    yaml_path = _project(tmp_path, "    op_range: [10, 100]\n")
    before = yaml_path.read_text(encoding="utf-8")
    auto_match_credits(load_project(yaml_path), [1])
    assert matcher == [[]] or matcher == []
    assert yaml_path.read_text(encoding="utf-8") == before


def test_project_default_skips_matching(tmp_path, matcher):
    yaml_path = _project(tmp_path, "", "  default_op_range: [0, 90]\n")
    auto_match_credits(load_project(yaml_path), [1])
    assert matcher == []


def test_one_side_failure_writes_nothing(tmp_path, monkeypatch):
    yaml_path = _project(tmp_path, "")
    before = yaml_path.read_text(encoding="utf-8")
    monkeypatch.setattr(importer, "reference_hashes", lambda cfg, refs: {"op": 1})
    monkeypatch.setattr(
        importer,
        "match_credits",
        lambda cfg, candidates, refs: {
            1: (importer.AvSide((0.5, 90.5)), importer.AvSide(None, reason="没找到"))
        },
    )
    cfg, warnings = auto_match_credits(load_project(yaml_path), [1])
    assert len(warnings) == 1 and "没找到" in warnings[0]
    assert cfg.episodes[0].op_range is None
    assert yaml_path.read_text(encoding="utf-8") == before


def test_broken_op_reference_warns_for_oped_and_still_writes_chapter_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    from tenmin.ingest import audio_themes

    (tmp_path / "e1.mkv").write_bytes(b"v")
    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text(
        "show: 损坏截图测试\nslug: badref\ncredits:\n  op_reference: missing_op.png\n"
        "episodes:\n  - number: 1\n    video: e1.mkv\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tenmin.pipeline.probe_duration", lambda path, **_: 1445.0)
    monkeypatch.setattr(
        audio_themes,
        "probe_chapters",
        lambda video, duration, *, ffprobe_path: audio_themes.ChapterResult(
            (10.0, 100.0), (1310.0, 1400.0), True, preview_range=(1436.0, 1445.0)
        ),
    )

    cfg, warnings = auto_match_credits(load_project(yaml_path), [1])
    assert len(warnings) == 1
    assert "OP/ED 参考截图读取失败" in warnings[0]
    assert not any("未命中" in w for w in warnings)
    assert cfg.episodes[0].op_range is None
    assert cfg.episodes[0].ed_range is None
    assert cfg.episodes[0].preview_range == (1436.0, 1445.0)
    assert load_project(yaml_path).episodes[0].preview_range == (1436.0, 1445.0)
    assert "E01：下集预告 1436–1445 秒（章节），已写入 project.yaml" in capsys.readouterr().out


def test_auto_match_credits_writes_preview_range_from_chapters_or_existing_srt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    from tenmin.ingest import audio_themes

    # 1. 容器含 次回予告 章节（即便已有手填 op_range/ed_range 仍独立检测并写回 preview_range）
    chap_dir = tmp_path / "chap_case"
    chap_dir.mkdir()
    (chap_dir / "e1.mkv").write_bytes(b"mkv")
    chap_yaml = chap_dir / "project.yaml"
    chap_yaml.write_text(
        "show: 章节测试\nslug: chap\n# 保留注释\nepisodes:\n"
        "  - number: 1\n    video: e1.mkv\n    op_range: [10, 100]\n    ed_range: [1310, 1400]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tenmin.pipeline.probe_duration", lambda path, **_: 1445.0)
    monkeypatch.setattr(
        audio_themes,
        "collect_fingerprints",
        lambda root, sources, **kwargs: ({}, False),
    )
    monkeypatch.setattr(
        audio_themes,
        "probe_chapters",
        lambda video, duration, *, ffprobe_path: audio_themes.ChapterResult(
            (10.0, 100.0), (1310.0, 1400.0), True, preview_range=(1436.0, 1445.0)
        ),
    )
    cfg_chap, warns_chap = auto_match_credits(load_project(chap_yaml), [1])
    assert warns_chap == []
    assert cfg_chap.episodes[0].preview_range == (1436.0, 1445.0)
    assert "# 保留注释" in chap_yaml.read_text(encoding="utf-8")
    out_chap = capsys.readouterr().out
    assert "E01：下集预告 1436–1445 秒（章节），已写入 project.yaml" in out_chap

    # 2. 无章节预告但存在可读 SRT（即便配了 default_op_range/default_ed_range 仍独立检测写回）
    srt_dir = tmp_path / "srt_case"
    (srt_dir / "srt").mkdir(parents=True)
    (srt_dir / "e1.mp4").write_bytes(b"mp4")
    (srt_dir / "srt" / "E01.srt").write_text(
        "1\n00:23:35,400 --> 00:23:48,200\n新手冒险家上路要多小心喔\n\n"
        "2\n00:23:56,040 --> 00:23:58,200\n下一集，冒险家出道\n",
        encoding="utf-8",
    )
    srt_yaml = srt_dir / "project.yaml"
    srt_yaml.write_text(
        "show: 字幕测试\nslug: srttest\ncredits:\n  default_op_range: [0, 90]\n"
        "  default_ed_range: [1320, 1410]\nepisodes:\n"
        "  - number: 1\n    srt: srt/E01.srt\n    video: e1.mp4\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        audio_themes,
        "probe_chapters",
        lambda video, duration, *, ffprobe_path: audio_themes.ChapterResult(
            None, None, False, preview_range=None
        ),
    )
    cfg_srt, warns_srt = auto_match_credits(load_project(srt_yaml), [1])
    assert warns_srt == []
    assert cfg_srt.episodes[0].preview_range == (1436.0, 1445.0)
    out_srt = capsys.readouterr().out
    assert "E01：下集预告 1436–1445 秒（字幕锚点），已写入 project.yaml" in out_srt

    # 3. 声明硬字幕时复用不旧于源片的 .ocr.srt 缓存检测预告；过期旧缓存则跳过
    ocr_dir = tmp_path / "ocr_case"
    (ocr_dir / "srt").mkdir(parents=True)
    vid = ocr_dir / "e1.mp4"
    vid.write_bytes(b"mp4")
    ocr_cache = ocr_dir / "srt" / "E01.ocr.srt"
    ocr_cache.write_text(
        "1\n00:23:56,040 --> 00:23:58,200\n下一集，冒险家出道\n",
        encoding="utf-8",
    )
    import os

    os.utime(vid, (2000.0, 2000.0))
    os.utime(ocr_cache, (1000.0, 1000.0))  # 比视频旧，不可用
    ocr_yaml = ocr_dir / "project.yaml"
    ocr_yaml.write_text(
        "show: 硬字幕测试\nslug: ocrtest\nocr:\n  enabled: true\nepisodes:\n"
        "  - number: 1\n    video: e1.mp4\n    op_range: [0, 90]\n    ed_range: [1310, 1400]\n",
        encoding="utf-8",
    )
    cfg_stale, _ = auto_match_credits(load_project(ocr_yaml), [1])
    assert cfg_stale.episodes[0].preview_range is None

    os.utime(ocr_cache, (3000.0, 3000.0))  # 新于视频，可用
    cfg_fresh, _ = auto_match_credits(load_project(ocr_yaml), [1])
    assert cfg_fresh.episodes[0].preview_range == (1436.0, 1445.0)
    assert "E01：下集预告 1436–1445 秒（字幕锚点），已写入 project.yaml" in capsys.readouterr().out

    # 4. 非硬字幕生肉复用不旧于源片的 .asr.srt 缓存（default_preview_range 未配置）
    asr_dir = tmp_path / "asr_case"
    (asr_dir / "srt").mkdir(parents=True)
    asr_vid = asr_dir / "e1.mp4"
    asr_vid.write_bytes(b"mp4")
    asr_cache = asr_dir / "srt" / "E01.asr.srt"
    asr_cache.write_text(
        "1\n00:23:56,040 --> 00:23:58,200\n次回予告\n",
        encoding="utf-8",
    )
    os.utime(asr_vid, (1000.0, 1000.0))
    os.utime(asr_cache, (2000.0, 2000.0))
    asr_yaml = asr_dir / "project.yaml"
    asr_yaml.write_text(
        "show: 转写测试\nslug: asrtest\n"
        "episodes:\n  - number: 1\n    video: e1.mp4\n"
        "    op_range: [0, 90]\n    ed_range: [1310, 1400]\n",
        encoding="utf-8",
    )
    cfg_asr, _ = auto_match_credits(load_project(asr_yaml), [1])
    assert cfg_asr.episodes[0].preview_range == (1436.0, 1445.0)
    assert "E01：下集预告 1436–1445 秒（字幕锚点），已写入 project.yaml" in capsys.readouterr().out


def test_auto_match_credits_never_overwrites_manual_or_default_preview_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tenmin.ingest import audio_themes
    from tenmin.pipeline import run_ingest

    monkeypatch.setattr("tenmin.pipeline.probe_duration", lambda path, **_: 1445.0)
    monkeypatch.setattr(
        audio_themes,
        "collect_fingerprints",
        lambda root, sources, **kwargs: ({}, False),
    )
    monkeypatch.setattr(
        audio_themes,
        "probe_chapters",
        lambda video, duration, *, ffprobe_path: audio_themes.ChapterResult(
            None, None, False, preview_range=(1430.0, 1445.0)
        ),
    )

    manual_dir = tmp_path / "manual"
    manual_dir.mkdir()
    (manual_dir / "e1.mkv").write_bytes(b"mkv")
    manual_yaml = manual_dir / "project.yaml"
    manual_yaml.write_text(
        "show: 手填测试\nslug: m\nepisodes:\n"
        "  - number: 1\n    video: e1.mkv\n    op_range: [0, 90]\n"
        "    ed_range: [1310, 1400]\n    preview_range: [1410.0, null]\n",
        encoding="utf-8",
    )
    before_manual = manual_yaml.read_text(encoding="utf-8")
    cfg_m, _ = auto_match_credits(load_project(manual_yaml), [1])
    assert cfg_m.episodes[0].preview_range == (1410.0, None)
    assert manual_yaml.read_text(encoding="utf-8") == before_manual

    default_dir = tmp_path / "default"
    default_dir.mkdir()
    (default_dir / "e1.mkv").write_bytes(b"mkv")
    default_yaml = default_dir / "project.yaml"
    default_yaml.write_text(
        "show: 默认测试\nslug: d\ncredits:\n  default_preview_range: [1415.0, null]\n"
        "episodes:\n  - number: 1\n    video: e1.mkv\n"
        "    op_range: [0, 90]\n    ed_range: [1310, 1400]\n",
        encoding="utf-8",
    )
    before_default = default_yaml.read_text(encoding="utf-8")
    cfg_d, _ = auto_match_credits(load_project(default_yaml), [1])
    assert cfg_d.episodes[0].preview_range is None
    assert default_yaml.read_text(encoding="utf-8") == before_default

    # 即便 default_preview_range 或逐集 preview_range 起点超出本集片长（如 [1500.0, null] > 1445.0s），
    # 前置预检也不得探测媒体或写回逐集 preview_range，ingest 也不得触发自动检测或写回
    oob_default_dir = tmp_path / "oob_default"
    (oob_default_dir / "srt").mkdir(parents=True)
    (oob_default_dir / "e1.mkv").write_bytes(b"mkv")
    (oob_default_dir / "srt" / "E01.srt").write_text(
        "1\n00:23:56,040 --> 00:23:58,200\n下一集，冒险家出道\n",
        encoding="utf-8",
    )
    oob_default_yaml = oob_default_dir / "project.yaml"
    oob_default_yaml.write_text(
        "show: 超界默认测试\nslug: oobd\ncredits:\n"
        "  default_op_range: [0, 90]\n  default_ed_range: [1310, 1400]\n"
        "  default_preview_range: [1500.0, null]\n"
        "episodes:\n  - number: 1\n    srt: srt/E01.srt\n    video: e1.mkv\n",
        encoding="utf-8",
    )
    before_oob_default = oob_default_yaml.read_text(encoding="utf-8")
    duration_calls: list[int] = []
    monkeypatch.setattr(
        "tenmin.pipeline._source_duration",
        lambda cfg, ep: (duration_calls.append(ep.number) or 1445.0),
    )
    detect_calls: list[int] = []
    monkeypatch.setattr(
        "tenmin.ingest.normalize.detect_preview_range",
        lambda cues, **kw: (detect_calls.append(kw["episode"]) or (1436.0, 1445.0)),
    )
    cfg_oob_d, _ = auto_match_credits(load_project(oob_default_yaml), [1])
    assert duration_calls == []
    assert detect_calls == []
    assert cfg_oob_d.episodes[0].preview_range is None
    assert oob_default_yaml.read_text(encoding="utf-8") == before_oob_default

    tracks_oob_d = run_ingest(cfg_oob_d)
    assert detect_calls == []
    assert tracks_oob_d[0].preview_range is None
    assert oob_default_yaml.read_text(encoding="utf-8") == before_oob_default

    oob_ep_dir = tmp_path / "oob_ep"
    (oob_ep_dir / "srt").mkdir(parents=True)
    (oob_ep_dir / "e1.mkv").write_bytes(b"mkv")
    (oob_ep_dir / "srt" / "E01.srt").write_text(
        "1\n00:23:56,040 --> 00:23:58,200\n下一集，冒险家出道\n",
        encoding="utf-8",
    )
    oob_ep_yaml = oob_ep_dir / "project.yaml"
    oob_ep_yaml.write_text(
        "show: 超界单集测试\nslug: oobep\ncredits:\n"
        "  default_op_range: [0, 90]\n  default_ed_range: [1310, 1400]\n"
        "episodes:\n  - number: 1\n    srt: srt/E01.srt\n    video: e1.mkv\n"
        "    preview_range: [1500.0, null]\n",
        encoding="utf-8",
    )
    before_oob_ep = oob_ep_yaml.read_text(encoding="utf-8")
    cfg_oob_ep, _ = auto_match_credits(load_project(oob_ep_yaml), [1])
    assert detect_calls == []
    assert cfg_oob_ep.episodes[0].preview_range == (1500.0, None)
    assert oob_ep_yaml.read_text(encoding="utf-8") == before_oob_ep
