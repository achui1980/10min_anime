"""Episode registration and directory-import adapter for the desktop GUI."""

from __future__ import annotations

from pathlib import Path

from tenmin import importer
from tenmin.config import ProjectConfig, Settings, load_project
from tenmin.importer import ImportPlan
from tenmin.pipeline import register_episode
from tenmin.script.llm import build_provider


class EpisodeService:
    """Keep GUI episode operations backed by the authoritative project YAML."""

    def __init__(self, project_file: Path) -> None:
        self.project_file = Path(project_file)

    def load(self) -> ProjectConfig:
        return load_project(self.project_file)

    def register(
        self,
        *,
        episode: int,
        video: Path | None = None,
        srt: Path | None = None,
    ) -> ProjectConfig:
        if video is None:
            if srt is not None:
                raise ValueError("登记 SRT 时必须同时提供视频")
            raise ValueError("必须提供视频")

        video = Path(video)
        if not video.is_file():
            raise FileNotFoundError(f"找不到要登记的视频文件：{video}")

        cfg = self.load()
        return register_episode(
            cfg,
            episode=episode,
            video=video,
            srt=Path(srt) if srt is not None else None,
        )

    async def preview_import_directory(self, directory: Path) -> ImportPlan:
        """Build the importer's read-only plan for GUI preview and confirmation."""
        cfg = self.load()
        return await importer.build_import_plan(
            cfg,
            Path(directory),
            provider_factory=lambda: build_provider(cfg.llm, Settings()),
        )

    def apply_import_plan(self, plan: ImportPlan) -> ProjectConfig:
        """Apply a previously previewed plan through the importer's shared write path."""
        return importer.apply_import_plan(self.load(), plan)

    async def import_directory(
        self,
        directory: Path,
        *,
        confirmed: bool = False,
        plan: ImportPlan | None = None,
    ) -> ImportPlan:
        """Preview by default; apply only the exact plan supplied after confirmation."""
        if confirmed:
            if plan is None:
                raise ValueError("确认导入时必须提供此前预览的导入计划")
            for item in plan.items:
                for source in (item.pair.video, item.pair.srt):
                    if source is not None and not source.is_file():
                        raise FileNotFoundError(f"找不到要导入的来源文件：{source}")
            self.apply_import_plan(plan)
            return plan
        if plan is not None:
            return plan
        return await self.preview_import_directory(directory)
