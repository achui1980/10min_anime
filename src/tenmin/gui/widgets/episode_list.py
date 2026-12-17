"""Episode summary and artifact action requests."""

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import PushButton, TransparentPushButton

from tenmin.gui.theme import enable_action_focus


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
        self.setObjectName("episodeCard")
        self.setProperty("surface", "card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        self.title_label = QLabel(f"第 {episode:02d} 集", self)
        self.title_label.setProperty("textRole", "heading")
        self.source_label = QLabel(f"来源：{source_status}", self)
        self.source_label.setProperty("textRole", "secondary")
        self.state_label = QLabel(f"最近运行：{run_state}", self)
        self.error_label = QLabel(error_summary, self)
        self.error_label.setProperty("textRole", "error")
        identity = QVBoxLayout()
        identity.setSpacing(8)
        for label in (self.title_label, self.source_label, self.state_label, self.error_label):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            identity.addWidget(label)
        self.error_label.setVisible(bool(error_summary))
        header = QHBoxLayout()
        header.addLayout(identity, 1)
        layout.addLayout(header)
        buttons = QHBoxLayout()
        for name, title, path in (
            ("mp4", "打开成片", mp4),
            ("subtitle", "字幕", subtitle),
            ("narration", "旁白", narration),
            ("script", "解说稿", script),
            ("report", "报告", report),
        ):
            button = (PushButton if name == "mp4" else TransparentPushButton)(title, self)
            enable_action_focus(button)
            button.setAccessibleName(f"第 {episode:02d} 集 · {title}")
            button.setToolTip(str(path) if path is not None else f"尚无{title}文件")
            button.setEnabled(path is not None and Path(path).is_file())
            if path is not None:
                button.clicked.connect(
                    lambda _checked=False, p=Path(path): self.artifact_open_requested.emit(p)
                )
            setattr(self, f"{name}_button", button)
            if name == "mp4":
                button.setProperty("actionRole", "primary")
                header.addWidget(button)
            else:
                buttons.addWidget(button)
        layout.addLayout(buttons)
