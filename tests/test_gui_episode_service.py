from pathlib import Path

import pytest

from tenmin import importer
from tenmin.gui.episode_service import EpisodeService


def _project_file(tmp_path: Path) -> Path:
    project_file = tmp_path / "project.yaml"
    project_file.write_text("show: Example\nslug: example\n", encoding="utf-8")
    return project_file


def test_register_uses_pipeline_registration_behavior(tmp_path: Path):
    project_file = _project_file(tmp_path)
    service = EpisodeService(project_file)
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"video")
    source_srt = tmp_path / "episode.srt"
    source_srt.write_text("subtitle", encoding="utf-8")

    updated = service.register(episode=3, video=video, srt=source_srt)

    assert updated.episodes[0].number == 3
    assert updated.episodes[0].video == video.resolve()
    assert updated.episodes[0].srt == Path("srt/E03.srt")
    assert (tmp_path / "srt/E03.srt").read_text(encoding="utf-8") == "subtitle"


def test_register_rejects_srt_without_video_before_loading_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    service = EpisodeService(tmp_path / "missing-project.yaml")

    def unexpected_load(_path):
        pytest.fail("the project should not be loaded for an invalid SRT-only request")

    monkeypatch.setattr("tenmin.gui.episode_service.load_project", unexpected_load)

    with pytest.raises(ValueError, match="视频"):
        service.register(episode=1, srt=tmp_path / "episode.srt")


def test_register_allows_omitting_video_when_no_srt_is_given(tmp_path: Path):
    service = EpisodeService(_project_file(tmp_path))

    with pytest.raises(ValueError, match="必须提供视频"):
        service.register(episode=1)


def test_register_rejects_missing_video(tmp_path: Path):
    service = EpisodeService(_project_file(tmp_path))

    with pytest.raises(FileNotFoundError, match="视频"):
        service.register(episode=1, video=tmp_path / "missing.mkv")


@pytest.mark.asyncio
async def test_import_directory_uses_real_plan_and_requires_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    project_file = _project_file(tmp_path)
    directory = tmp_path / "season"
    directory.mkdir()
    service = EpisodeService(project_file)
    video = directory / "Example E01.mkv"
    video.write_bytes(b"video")
    source_srt = directory / "Example E01.srt"
    source_srt.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n",
        encoding="utf-8",
    )
    initial_yaml = project_file.read_text(encoding="utf-8")
    duration_probes = []

    def unexpected_call(*_args, **_kwargs):
        pytest.fail("preview must not construct a provider, probe media, or access the network")

    def no_duration(_cfg, _episode):
        duration_probes.append(True)
        return None

    monkeypatch.setattr("tenmin.gui.episode_service.build_provider", unexpected_call)
    monkeypatch.setattr(importer, "resolve_ambiguous", unexpected_call)
    monkeypatch.setattr(importer, "_source_duration", no_duration)
    monkeypatch.setattr("tenmin.pipeline.probe_duration", unexpected_call)
    monkeypatch.setattr(importer.av_match, "image_hash", unexpected_call)

    preview = await service.import_directory(directory)

    assert len(preview.items) == 1
    assert preview.items[0].number == 1
    assert preview.items[0].pair.video == video
    assert preview.items[0].pair.srt == source_srt
    assert duration_probes == [True]
    assert project_file.read_text(encoding="utf-8") == initial_yaml
    assert not (tmp_path / "srt/E01.srt").exists()

    # A new file after preview is intentionally excluded: confirmation applies this plan
    # rather than silently rebuilding a different one.
    (directory / "Example E02.mkv").write_bytes(b"video")
    (directory / "Example E02.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nおはよう\n",
        encoding="utf-8",
    )
    confirmed_plan = await service.import_directory(
        directory, confirmed=True, plan=preview
    )

    assert confirmed_plan is preview
    assert duration_probes == [True]
    assert [episode.number for episode in service.load().episodes] == [1]
    assert (tmp_path / "srt/E01.srt").read_text(encoding="utf-8") == source_srt.read_text(
        encoding="utf-8"
    )
    assert not (tmp_path / "srt/E02.srt").exists()


@pytest.mark.asyncio
async def test_import_directory_confirmation_requires_previewed_plan(tmp_path: Path):
    project_file = _project_file(tmp_path)
    service = EpisodeService(project_file)
    initial_yaml = project_file.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="预览的导入计划"):
        await service.import_directory(tmp_path, confirmed=True)

    assert project_file.read_text(encoding="utf-8") == initial_yaml


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_suffix", ["mkv", "srt"])
async def test_import_directory_preflights_all_sources_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing_suffix: str
):
    project_file = _project_file(tmp_path)
    directory = tmp_path / "season"
    directory.mkdir()
    service = EpisodeService(project_file)
    for number in (1, 2):
        (directory / f"Example E{number:02d}.mkv").write_bytes(b"video")
        (directory / f"Example E{number:02d}.srt").write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n", encoding="utf-8"
        )
    monkeypatch.setattr(importer, "_source_duration", lambda *_args: None)
    preview = await service.import_directory(directory)
    assert len(preview.items) == 2
    initial_yaml = project_file.read_text(encoding="utf-8")
    missing = directory / f"Example E02.{missing_suffix}"
    missing.unlink()

    with pytest.raises(FileNotFoundError) as error:
        await service.import_directory(directory, confirmed=True, plan=preview)

    assert str(missing) in str(error.value)
    assert project_file.read_text(encoding="utf-8") == initial_yaml
    assert not (tmp_path / "srt/E01.srt").exists()
    assert not (tmp_path / "srt/E02.srt").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_suffix", ["mkv", "srt"])
async def test_apply_import_plan_preflights_all_sources_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing_suffix: str
):
    project_file = _project_file(tmp_path)
    directory = tmp_path / "season"
    directory.mkdir()
    service = EpisodeService(project_file)
    for number in (1, 2):
        (directory / f"Example E{number:02d}.mkv").write_bytes(b"video")
        (directory / f"Example E{number:02d}.srt").write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n", encoding="utf-8"
        )
    monkeypatch.setattr(importer, "_source_duration", lambda *_args: None)
    preview = await service.preview_import_directory(directory)
    assert len(preview.items) == 2
    initial_yaml = project_file.read_text(encoding="utf-8")
    missing = directory / f"Example E02.{missing_suffix}"
    missing.unlink()

    with pytest.raises(FileNotFoundError) as error:
        service.apply_import_plan(preview)

    assert str(missing) in str(error.value)
    assert project_file.read_text(encoding="utf-8") == initial_yaml
    assert not (tmp_path / "srt/E01.srt").exists()
    assert not (tmp_path / "srt/E02.srt").exists()
