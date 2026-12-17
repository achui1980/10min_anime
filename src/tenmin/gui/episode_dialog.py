"""Dialog for registering one episode's source files."""

from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import LineEdit, PrimaryPushButton, PushButton, SpinBox, TransparentPushButton

from tenmin.gui.fluent import initialize_fluent
from tenmin.gui.theme import enable_action_focus


class EpisodeDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        initialize_fluent()
        self.setWindowTitle("添加剧集")
        self.number_edit = SpinBox(self)
        self.number_edit.setRange(1, 999999)
        self.video_edit = LineEdit(self)
        self.srt_edit = LineEdit(self)
        self.number_edit.setAccessibleName("集数")
        self.video_edit.setAccessibleName("视频文件路径")
        self.srt_edit.setAccessibleName("字幕文件路径（可选）")
        fields = QFormLayout()
        fields.addRow("集数", self.number_edit)
        fields.addRow("视频", self._chooser(self.video_edit, "选择视频"))
        fields.addRow("字幕（可选）", self._chooser(self.srt_edit, "选择 SRT"))
        self.error_label = QLabel(self)
        self.error_label.setWordWrap(True)
        self.confirm_button = PrimaryPushButton("确认", self)
        self.cancel_button = TransparentPushButton("取消", self)
        enable_action_focus(self.confirm_button, self.cancel_button)
        self.confirm_button.setDefault(True)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.confirm_button)
        self.confirm_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(fields)
        layout.addWidget(self.error_label)
        layout.addLayout(buttons)
        self.episode_number = 1
        self.video_path = Path()
        self.srt_path: Path | None = None

    def _chooser(self, edit: LineEdit, title: str) -> QWidget:
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        button = PushButton("选择…", row)
        enable_action_focus(button)
        button.clicked.connect(lambda: self._choose_file(edit, title))
        layout.addWidget(edit)
        layout.addWidget(button)
        return row

    def _choose_file(self, edit: LineEdit, title: str) -> None:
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
