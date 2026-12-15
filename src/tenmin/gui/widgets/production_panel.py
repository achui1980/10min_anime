"""One-episode production inputs; registration and execution belong to the window."""

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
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


class ProductionPanel(QWidget):
    start_requested = Signal(int, object, bool)
    stop_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project_selected = False
        self._busy = False
        self._running = False
        self._generation = 0
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("单集一键制作", self))
        explanation = QLabel(
            "选择番剧、视频和集数，自动登记并制作成片；处理方式遵循项目配置。", self,
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        self.video_edit = QLineEdit(self)
        self.choose_button = QPushButton("选择视频…", self)
        chooser = QWidget(self)
        chooser_layout = QHBoxLayout(chooser)
        chooser_layout.setContentsMargins(0, 0, 0, 0)
        chooser_layout.addWidget(self.video_edit)
        chooser_layout.addWidget(self.choose_button)
        self.episode_spin = QSpinBox(self)
        self.episode_spin.setRange(1, 999999)
        fields = QFormLayout()
        fields.addRow("视频", chooser)
        fields.addRow("集数（请确认）", self.episode_spin)
        layout.addLayout(fields)
        self.force_checkbox = QCheckBox("强制重跑", self)
        layout.addWidget(self.force_checkbox)
        reuse = QLabel("默认复用已完成步骤；勾选强制重跑等同于 --force。", self)
        reuse.setWordWrap(True)
        layout.addWidget(reuse)
        controls = QHBoxLayout()
        self.start_button = QPushButton("开始制作", self)
        self.stop_button = QPushButton("停止", self)
        controls.addWidget(self.start_button)
        controls.addWidget(self.stop_button)
        layout.addLayout(controls)
        self.video_edit.textChanged.connect(self._update_controls)
        self.choose_button.clicked.connect(self._choose_video)
        self.start_button.clicked.connect(self._request_start)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        self._update_controls()

    def set_state(self, *, project_selected: bool, busy: bool, running: bool) -> None:
        self._project_selected = project_selected
        self._busy = busy
        self._running = running
        self._update_controls()

    def clear(self) -> None:
        # Also invalidates any modal chooser opened for the previous selection.
        self._generation += 1
        self.video_edit.clear()
        self.episode_spin.setValue(1)

    def _update_controls(self, *_args: object) -> None:
        editable = self._project_selected and not self._busy
        for widget in (self.video_edit, self.choose_button, self.episode_spin, self.force_checkbox):
            widget.setEnabled(editable)
        self.start_button.setEnabled(editable and bool(self.video_edit.text().strip()))
        self.stop_button.setEnabled(self._running)

    def _choose_video(self) -> None:
        if not self._project_selected or self._busy:
            return
        generation = self._generation
        filename, _ = QFileDialog.getOpenFileName(self, "选择视频")
        if (filename and generation == self._generation
                and self._project_selected and not self._busy):
            self.video_edit.setText(str(Path(filename).resolve()))

    def _request_start(self) -> None:
        video = self.video_edit.text().strip()
        if not self._project_selected or self._busy or not video:
            return
        self.start_requested.emit(
            self.episode_spin.value(), Path(video), self.force_checkbox.isChecked(),
        )
