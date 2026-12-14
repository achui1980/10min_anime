"""Episode summary and artifact action requests."""

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class EpisodeCard(QWidget):
    artifact_open_requested = Signal(object)

    def __init__(
        self,
        episode: int,
        *,
        source_status: str = "未知",
        run_state: str = "尚无运行记录",
        error_summary: str = "",
        mp4: Path | None = None,
        subtitle: Path | None = None,
        narration: Path | None = None,
        script: Path | None = None,
        report: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        self.title_label = QLabel(f"第 {episode:02d} 集", self)
        self.source_label = QLabel(f"来源：{source_status}", self)
        self.state_label = QLabel(f"最近运行：{run_state}", self)
        self.error_label = QLabel(error_summary, self)
        self.error_label.setWordWrap(True)
        for label in (self.title_label, self.source_label, self.state_label, self.error_label):
            layout.addWidget(label)
        buttons = QHBoxLayout()
        for name, title, path in (
            ("mp4", "MP4", mp4),
            ("subtitle", "字幕", subtitle),
            ("narration", "旁白", narration),
            ("script", "解说稿", script),
            ("report", "报告", report),
        ):
            button = QPushButton(title, self)
            button.setEnabled(path is not None and Path(path).is_file())
            if path is not None:
                button.clicked.connect(
                    lambda _checked=False, p=Path(path): self.artifact_open_requested.emit(p)
                )
            setattr(self, f"{name}_button", button)
            buttons.addWidget(button)
        layout.addLayout(buttons)
