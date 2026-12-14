from pathlib import Path

import pytest

from tenmin import importer
from tenmin.config import ProjectConfig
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
        service.register(episode=1, video=None, srt=tmp_path / "episode.srt")


def test_register_rejects_missing_video(tmp_path: Path):
    service = EpisodeService(_project_file(tmp_path))

    with pytest.raises(FileNotFoundError, match="视频"):
        service.register(episode=1, video=tmp_path / "missing.mkv")


@pytest.mark.asyncio
async def test_import_directory_previews_without_applying_until_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    project_file = _project_file(tmp_path)
    directory = tmp_path / "season"
    directory.mkdir()
    service = EpisodeService(project_file)
    plan = importer.ImportPlan(items=[object()])
    builds = []
    applications = []

    async def fake_build(cfg, video_dir, srt_dir=None, *, provider_factory):
        builds.append((cfg, video_dir, srt_dir, provider_factory))
        return plan

    def fake_apply(cfg, received_plan):
        applications.append((cfg, received_plan))
        return cfg

    monkeypatch.setattr("tenmin.gui.episode_service.importer.build_import_plan", fake_build)
    monkeypatch.setattr("tenmin.gui.episode_service.importer.apply_import_plan", fake_apply)

    preview = await service.import_directory(directory, yes=False)
    assert preview is plan
    assert applications == []
    service.apply_import_plan(preview)
    assert applications[0][1] is preview

    imported = await service.import_directory(directory, yes=True)

    assert imported is plan
    assert len(builds) == 2
    assert builds[0][1] == directory
    assert isinstance(builds[0][0], ProjectConfig)
    assert applications[1] == (builds[1][0], plan)
