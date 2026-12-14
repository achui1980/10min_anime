"""Run directory import planning outside the Qt GUI thread."""

import asyncio
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from tenmin.gui.episode_service import EpisodeService


class ImportPreviewWorker(QThread):
    plan_ready = Signal(object)
    failed = Signal(object)

    def __init__(self, service: EpisodeService, directory: Path, parent=None) -> None:
        super().__init__(parent)
        self.service = service
        self.directory = directory

    def run(self) -> None:
        try:
            plan = asyncio.run(self.service.preview_import_directory(self.directory))
        except Exception as error:
            self.failed.emit(error)
        else:
            self.plan_ready.emit(plan)
