"""Project discovery and creation for the desktop GUI."""

from __future__ import annotations

import re
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import yaml

from tenmin.atomic import write_text
from tenmin.cli import build_project_template
from tenmin.config import ProjectConfig, load_project

_SAFE_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")


def _move_to_trash(project_dir: Path) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("移至废纸篓仅支持 macOS，请在 macOS 上操作或手动移动项目目录")
    script = (
        "on run argv\n"
        "set target to POSIX file (item 1 of argv) as alias\n"
        'tell application "Finder" to delete target\n'
        "end run"
    )
    try:
        subprocess.run(
            ["osascript", "-e", script, str(project_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f"Finder 无法移动项目：{error.stderr or error}") from error


@dataclass(frozen=True)
class ProjectRecord:
    slug: str
    show: str
    project_file: Path


class ProjectStore:
    """Filesystem adapter; project.yaml remains the source of truth."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = Path(work_dir)
        self.discovery_errors: list[str] = []

    def discover(self) -> list[ProjectRecord]:
        """Return valid projects in slug order and retain visible errors for bad configs."""
        self.discovery_errors = []
        if not self.work_dir.is_dir():
            return []

        records: list[ProjectRecord] = []
        try:
            project_dirs = sorted(self.work_dir.iterdir())
        except OSError as error:
            self.discovery_errors.append(f"{self.work_dir}: {error}")
            return records

        for project_dir in project_dirs:
            if project_dir.is_symlink() or not project_dir.is_dir():
                continue
            project_file = project_dir / "project.yaml"
            if not project_file.exists() and not project_file.is_symlink():
                continue
            if not project_file.is_file():
                self.discovery_errors.append(
                    f"{project_file}: project.yaml exists but is not a regular file"
                )
                continue
            try:
                config = load_project(project_file)
            except (OSError, ValueError) as error:
                self.discovery_errors.append(f"{project_file}: {error}")
                continue
            records.append(
                ProjectRecord(
                    slug=config.slug,
                    show=config.show,
                    project_file=project_file,
                )
            )
        return sorted(records, key=lambda record: record.slug)

    def create(
        self,
        *,
        slug: str,
        show: str,
        source_language: str = "ja",
        target_language: str = "zh",
        provider: str = "minimax",
        model: str = "MiniMax-M3",
        voice: str = "zh-CN-YunxiNeural",
        rate: str = "+0%",
    ) -> ProjectRecord:
        """Create a project from the CLI template.

        Source and target language are accepted for GUI workflow compatibility, but this
        configuration version has no dedicated fields for them; they are informational only.
        """
        if not _SAFE_SLUG.fullmatch(slug):
            raise ValueError("项目 slug 只能以小写字母或数字开头，并包含小写字母、数字、- 或 _")

        project_dir = self.work_dir / slug
        project_file = project_dir / "project.yaml"
        payload = build_project_template(slug)
        payload["show"] = show
        payload["llm"]["provider"] = provider
        payload["llm"]["model"] = model
        payload["render"]["voice"] = voice
        payload["render"]["rate"] = rate
        config = ProjectConfig.model_validate(payload)
        serialized = yaml.safe_dump(
            config.model_dump(mode="json"),
            allow_unicode=True,
            sort_keys=False,
        )

        self.work_dir.mkdir(parents=True, exist_ok=True)
        project_dir.mkdir(exist_ok=False)
        try:
            (project_dir / "srt").mkdir()
            write_text(project_file, serialized, encoding="utf-8")
        except BaseException:
            with suppress(OSError):
                (project_dir / "srt").rmdir()
            with suppress(OSError):
                project_dir.rmdir()
            raise

        return ProjectRecord(slug=slug, show=show, project_file=project_file)

    def load(self, record: ProjectRecord) -> ProjectConfig:
        """Load a project's validated config, bound to its project directory."""
        return load_project(record.project_file)

    def move_to_trash(self, project_dir: Path, confirmed: bool = False) -> None:
        """Move a confirmed project inside the work directory to macOS Trash."""
        if confirmed is not True:
            raise PermissionError("移动项目到废纸篓前必须确认")
        requested = Path(project_dir)
        if requested.is_symlink():
            raise ValueError(f"不是工作目录内的有效项目目录：{project_dir}")
        root = self.work_dir.resolve()
        directory = requested.resolve()
        if (
            directory.parent != root
            or not directory.is_dir()
            or not (directory / "project.yaml").is_file()
        ):
            raise ValueError(f"不是工作目录内的有效项目目录：{project_dir}")
        _move_to_trash(directory)
