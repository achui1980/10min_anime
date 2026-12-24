from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tenmin.cli import app
from tenmin.config import (
    CreditsConfig,
    EpisodeConfig,
    ProjectConfig,
    ProjectConfigError,
    SignalsConfig,
    ValidateConfig,
    load_project,
)
from tenmin.config_slices import slice_payload
from tenmin.ingest.normalize import build_track
from tenmin.models import (
    AudioDirection,
    Beat,
    Clip,
    DialogueLine,
    DialogueTrack,
    Hold,
    Script,
)
from tenmin.script.single import build_credits_block
from tenmin.script.validate import check_script, repair_script
from tenmin.signals.density import _bucket_runs, find_density_shifts
from tenmin.signals.gaps import find_silent_gaps


def test_config_accepts_project_and_episode_exclude_ranges(tmp_path: Path) -> None:
    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text(
        "show: 测试番\n"
        "slug: demo\n"
        "credits:\n"
        "  exclude_ranges:\n"
        "    - [0, 5]\n"
        "    - [1420, null]\n"
        "episodes:\n"
        "  - number: 1\n"
        "    video: e01.mp4\n"
        "  - number: 2\n"
        "    video: e02.mp4\n"
        "    exclude_ranges: []\n"
        "  - number: 3\n"
        "    video: e03.mp4\n"
        "    exclude_ranges:\n"
        "      - [0, 8.5]\n",
        encoding="utf-8",
    )
    cfg = load_project(yaml_path)
    assert cfg.credits.exclude_ranges == [(0.0, 5.0), (1420.0, None)]
    assert cfg.episodes[0].exclude_ranges is None
    assert cfg.episodes[1].exclude_ranges == []
    assert cfg.episodes[2].exclude_ranges == [(0.0, 8.5)]


@pytest.mark.parametrize(
    "bad_yaml",
    [
        "credits:\n  exclude_ranges:\n    - [-1, 5]\n",
        "credits:\n  exclude_ranges:\n    - [5, 5]\n",
        "credits:\n  exclude_ranges:\n    - [8, 3]\n",
        "credits:\n  exclude_ranges:\n    - [true, 5]\n",
        "episodes:\n  - number: 1\n    video: a.mp4\n    exclude_ranges:\n      - [5, 2]\n",
        "episodes:\n  - number: 1\n    video: a.mp4\n    exclude_ranges:\n      - [false, 5]\n",
    ],
)
def test_config_rejects_invalid_exclude_ranges(tmp_path: Path, bad_yaml: str) -> None:
    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text(
        f"show: 测试番\nslug: demo\n{bad_yaml}",
        encoding="utf-8",
    )
    with pytest.raises(ProjectConfigError) as exc_info:
        load_project(yaml_path)
    assert "不是已知字段" not in str(exc_info.value)


def test_exclude_ranges_only_enter_ingest_slice_when_configured(tmp_path: Path) -> None:
    base_cfg = ProjectConfig(
        show="测试",
        slug="demo",
        episodes=[EpisodeConfig(number=1, video=Path("e01.mp4"))],
    ).bind_root(tmp_path)
    ingest_default = json.loads(slice_payload(base_cfg, "ingest", base_cfg.episodes[0]))
    timeline_default = slice_payload(base_cfg, "timeline", base_cfg.episodes[0])
    audio_default = slice_payload(base_cfg, "audio", base_cfg.episodes[0])
    render_default = slice_payload(base_cfg, "render", base_cfg.episodes[0])
    assert "exclude_ranges" not in ingest_default["credits"]
    assert "exclude_ranges" not in ingest_default["episode"]

    proj_cfg = base_cfg.model_copy(
        update={"credits": CreditsConfig(exclude_ranges=[(0.0, 5.0)])}
    )
    ingest_proj = json.loads(slice_payload(proj_cfg, "ingest", proj_cfg.episodes[0]))
    assert ingest_proj["credits"]["exclude_ranges"] == [[0.0, 5.0]]
    assert slice_payload(proj_cfg, "timeline", proj_cfg.episodes[0]) == timeline_default
    assert slice_payload(proj_cfg, "audio", proj_cfg.episodes[0]) == audio_default
    assert slice_payload(proj_cfg, "render", proj_cfg.episodes[0]) == render_default

    ep_clear_cfg = proj_cfg.model_copy(
        update={
            "episodes": [
                EpisodeConfig(number=1, video=Path("e01.mp4"), exclude_ranges=[])
            ]
        }
    )
    ingest_ep_clear = json.loads(
        slice_payload(ep_clear_cfg, "ingest", ep_clear_cfg.episodes[0])
    )
    assert ingest_ep_clear["episode"]["exclude_ranges"] == []
    assert slice_payload(ep_clear_cfg, "render", ep_clear_cfg.episodes[0]) == render_default


def test_build_track_resolves_merges_overrides_and_tags_excluded_cues(
    tmp_path: Path,
) -> None:
    srt_path = tmp_path / "E01.srt"
    srt_path.write_text(
        "1\n00:00:00,500 --> 00:00:04,200\n这里是东京电视台播报\n\n"
        "2\n00:00:04,600 --> 00:00:06,800\n（本节目由各大赞助商支持）\n\n"
        "3\n00:00:10,000 --> 00:00:13,000\n早上好，今天也要加油！\n\n"
        "4\n00:23:41,000 --> 00:23:44,500\n感谢收看本期节目\n",
        encoding="utf-8",
    )
    credits_cfg = CreditsConfig(
        auto_detect=False,
        exclude_ranges=[(4.0, 7.0), (0.0, 5.0), (1420.0, None), (1500.0, 1510.0)],
    )
    track = build_track(
        srt_path,
        episode=1,
        duration=1425.0,
        credits=credits_cfg,
    )
    assert track.exclude_ranges == [(0.0, 7.0), (1420.0, 1425.0)]
    assert [ln.kind for ln in track.lines] == [
        "credits",
        "credits",
        "dialogue",
        "credits",
    ]

    # Episode explicit [] clears project-level exclude_ranges.
    cleared = build_track(
        srt_path,
        episode=1,
        duration=1425.0,
        credits=credits_cfg,
        exclude_ranges=[],
    )
    assert cleared.exclude_ranges == []
    assert cleared.lines[0].kind == "dialogue"
    assert cleared.lines[2].kind == "dialogue"
    assert cleared.lines[3].kind == "dialogue"


def test_signals_carve_out_exclude_ranges() -> None:
    lines = [
        DialogueLine(idx=1, start=1.0, end=2.0, raw="开场音", text="开场音", kind="dialogue"),
        DialogueLine(idx=2, start=16.0, end=18.0, raw="第一句台词", text="第一句台词", kind="dialogue"),
        DialogueLine(
            idx=2,
            start=40.0,
            end=42.0,
            raw="超级密集台词一二三四五六七八九十甲乙丙丁戊己庚辛壬癸",
            text="超级密集台词一二三四五六七八九十甲乙丙丁戊己庚辛壬癸",
            kind="dialogue",
        ),
        DialogueLine(idx=3, start=70.0, end=72.0, raw="一", text="一", kind="dialogue"),
        DialogueLine(idx=4, start=100.0, end=102.0, raw="二", text="二", kind="dialogue"),
    ]
    track = DialogueTrack(
        episode=1,
        duration=120.0,
        lines=lines,
        exclude_ranges=[(0.0, 5.0), (35.0, 45.0)],
    )
    sig_cfg = SignalsConfig()
    gaps = find_silent_gaps(track, cfg=sig_cfg)
    assert all(g.start >= 5.0 for g in gaps)
    assert any(abs(g.start - 5.0) < 1e-6 and abs(g.end - 16.0) < 1e-6 for g in gaps)
    assert all(g.end <= 35.0 or g.start >= 45.0 for g in gaps)

    runs = _bucket_runs(track, 30.0)
    assert runs == [[2, 3]]
    shifts = find_density_shifts(track, cfg=sig_cfg)
    assert all(w.end <= 35.0 or w.start >= 45.0 for w in shifts)


def test_build_credits_block_lists_exclude_ranges() -> None:
    track = DialogueTrack(
        episode=1,
        duration=1425.0,
        lines=[],
        op_range=(38.0, 128.0),
        exclude_ranges=[(0.0, 5.0), (1420.0, 1425.0)],
    )
    block = build_credits_block(track)
    assert "- 剔除区间：0.0s – 5.0s（禁止选用）" in block
    assert "- 剔除区间：1420.0s – 1425.0s（禁止选用）" in block


def test_validate_and_repair_script_zero_tolerance_for_exclude_ranges() -> None:
    track = DialogueTrack(
        episode=1,
        duration=200.0,
        lines=[
            DialogueLine(idx=1, start=6.0, end=9.0, raw="正片第一句", text="正片第一句", kind="dialogue"),
            DialogueLine(idx=2, start=95.0, end=97.0, raw="中段插播前", text="中段插播前", kind="dialogue"),
            DialogueLine(idx=3, start=99.0, end=100.8, raw="紧邻插播的尾句", text="紧邻插播的尾句", kind="dialogue"),
        ],
        exclude_ranges=[(0.0, 5.0), (100.0, 105.0), (190.0, 200.0)],
    )
    script = Script(
        show="测试",
        episodes=[1],
        beats=[
            Beat(
                id="b1",
                label="第一幕",
                role="hook",
                narration="片头跨界镜头应被裁掉前五秒，保留五到十二秒，并把尾部重叠镜头裁到一百九十秒。",
                clips=[
                    Clip(episode=1, start=0.0, end=12.0),
                    Clip(episode=1, start=0.0, end=6.0),
                    Clip(episode=1, start=1.0, end=4.0),
                    Clip(episode=1, start=98.0, end=108.0),
                    Clip(episode=1, start=182.0, end=193.0),
                ],
            ),
            Beat(
                id="b2",
                label="第二幕",
                role="act",
                narration="留白延长不得伸进剔除区间。",
                clips=[Clip(episode=1, start=94.0, end=98.5)],
                audio=AudioDirection(
                    holds=[Hold(at=1.0, duration=2.0, quote="紧邻插播的尾句")]
                ),
            ),
        ],
    )
    cfg = ValidateConfig(min_beats=2, min_clip_seconds=1.5)

    # Pure check reports overlap even when overlap ratio (5/12 = 41.7%) < 50%, without mutating.
    check_warnings = check_script(script, {1: track}, {}, cfg=cfg)
    assert script.beats[0].clips[0].start == 0.0
    assert any("0.0-12.0" in w and "剔除区间" in w for w in check_warnings)

    repaired, repair_warnings = repair_script(script, {1: track}, {}, cfg=cfg)
    kept = repaired.beats[0].clips
    assert [(c.start, c.end) for c in kept] == [(5.0, 12.0), (182.0, 190.0)]
    assert any("裁" in w and "5.0" in w for w in repair_warnings)
    assert any("0.0-6.0" in w for w in repair_warnings)
    assert any("1.0-4.0" in w for w in repair_warnings)
    assert any("98.0-108.0" in w for w in repair_warnings)

    # Beat 2 clip stays <= 100.0 and is never stretched into [100.0, 105.0].
    beat2_clips = repaired.beats[1].clips
    assert all(c.end <= 100.0 for c in beat2_clips)


def test_cli_init_and_inspect_show_exclude_ranges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    monkeypatch.chdir(tmp_path)

    res_init = runner.invoke(app, ["init", "demo"])
    assert res_init.exit_code == 0
    yaml_path = tmp_path / "work" / "demo" / "project.yaml"
    init_text = yaml_path.read_text(encoding="utf-8")
    assert "exclude_ranges" in init_text

    srt_path = tmp_path / "e01.srt"
    srt_path.write_text(
        "1\n00:00:01,000 --> 00:00:04,000\n提供：东京电视台\n\n"
        "2\n00:00:08,000 --> 00:00:11,000\n正式正片开始\n",
        encoding="utf-8",
    )
    vid_path = tmp_path / "e01.mp4"
    vid_path.write_bytes(b"0000")

    yaml_path.write_text(
        "show: 测试番\n"
        "slug: demo\n"
        "credits:\n"
        "  auto_detect: false\n"
        "  exclude_ranges:\n"
        "    - [0, 5]\n"
        "episodes:\n"
        f"  - number: 1\n    srt: {srt_path}\n    video: {vid_path}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tenmin.pipeline._source_duration", lambda *a, **kw: 300.0)
    cfg = load_project(yaml_path)
    from tenmin.pipeline import run_ingest, run_signals

    run_ingest(cfg)
    run_signals(cfg)
    res_inspect = runner.invoke(app, ["inspect", "demo", "--episode", "1"])
    assert res_inspect.exit_code == 0
    assert "剔除区间" in res_inspect.stdout
    assert "0.0" in res_inspect.stdout and "5.0" in res_inspect.stdout
    assert "项目默认" in res_inspect.stdout
