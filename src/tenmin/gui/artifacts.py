"""Discover existing episode deliverables without inferring run success."""

from dataclasses import dataclass
from pathlib import Path

from tenmin.config import ProjectConfig
from tenmin.pipeline import Paths


@dataclass(frozen=True)
class EpisodeArtifacts:
    mp4: Path | None
    subtitle: Path | None
    narration: Path | None
    script: Path | None
    report: Path | None


def find_artifacts(cfg: ProjectConfig, episode: int) -> EpisodeArtifacts:
    paths = Paths(cfg.root)

    def existing(path: Path) -> Path | None:
        return path if path.is_file() else None

    return EpisodeArtifacts(
        mp4=existing(paths.video(episode)),
        subtitle=existing(paths.subtitles(episode)) or existing(paths.zh_subtitles(episode)),
        narration=existing(paths.narration(episode)),
        script=existing(paths.table(episode)) or existing(paths.script(episode)),
        report=existing(paths.check_dir(episode) / "report.html"),
    )
