"""Dialog for registering one episode's source files."""

from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


class EpisodeDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加剧集")
        self.number_edit = QSpinBox(self)
        self.number_edit.setRange(1, 999999)
        self.video_edit = QLineEdit(self)
        self.srt_edit = QLineEdit(self)
        fields = QFormLayout()
        fields.addRow("集数", self.number_edit)
        fields.addRow("视频", self._chooser(self.video_edit, "选择视频"))
        fields.addRow("字幕（可选）", self._chooser(self.srt_edit, "选择 SRT"))
        self.error_label = QLabel(self)
        self.error_label.setWordWrap(True)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(fields)
        layout.addWidget(self.error_label)
        layout.addWidget(buttons)
        self.episode_number = 1
        self.video_path = Path()
        self.srt_path: Path | None = None

    def _chooser(self, edit: QLineEdit, title: str) -> QWidget:
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        button = QPushButton("选择…", row)
        button.clicked.connect(lambda: self._choose_file(edit, title))
        layout.addWidget(edit)
        layout.addWidget(button)
        return row

    def _choose_file(self, edit: QLineEdit, title: str) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, title)
        if filename:
            edit.setText(filename)

    def accept(self) -> None:
        video = self.video_edit.text().strip()
        if not video:
            self.error_label.setText("请选择视频文件")
            return
        self.episode_number = self.number_edit.value()
        self.video_path = Path(video)
        srt = self.srt_edit.text().strip()
        self.srt_path = Path(srt) if srt else None
        super().accept()
