"""Pipeline run controls; execution is owned by a future controller."""

from collections.abc import Iterable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox, ComboBox, PrimaryPushButton, TransparentPushButton

from tenmin.gui.run_state import STAGE_LABELS
from tenmin.gui.theme import enable_action_focus
from tenmin.pipeline import STAGES


class RunPanel(QWidget):
    start_requested = Signal(object, object, bool)
    stop_requested = Signal()

    def __init__(self, stages: Iterable[str] = STAGES, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("surface", "card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._running = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        explanation = QLabel(
            "高级分阶段运行 · 仅执行勾选步骤，日常制作请使用上方「开始制作」。", self,
        )
        explanation.setWordWrap(True)
        explanation.setProperty("textRole", "secondary")
        layout.addWidget(explanation)
        self.episode_combo = ComboBox(self)
        self.episode_combo.setAccessibleName("高级运行集数")
        layout.addWidget(QLabel("选择集数", self))
        layout.addWidget(self.episode_combo)
        self.stage_checkboxes = {}
        for stage in stages:
            checkbox = CheckBox(STAGE_LABELS.get(stage, stage), self)
            checkbox.setToolTip(f"阶段标识：{stage}")
            checkbox.setChecked(True)
            self.stage_checkboxes[stage] = checkbox
            layout.addWidget(checkbox)
        self.force_checkbox = CheckBox("强制重跑", self)
        layout.addWidget(self.force_checkbox)
        controls = QHBoxLayout()
        self.start_button = PrimaryPushButton("运行所选步骤", self)
        self.stop_button = TransparentPushButton("停止", self)
        enable_action_focus(
            self.start_button, self.stop_button, self.episode_combo, self.force_checkbox,
            *self.stage_checkboxes.values(),
        )
        controls.addWidget(self.start_button)
        controls.addWidget(self.stop_button)
        layout.addLayout(controls)
        self.start_button.clicked.connect(self._request_start)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        self.episode_combo.currentIndexChanged.connect(self._update_controls)
        self._update_controls()

    def set_episodes(self, episodes: Iterable[int]) -> None:
        self.episode_combo.clear()
        for episode in episodes:
            self.episode_combo.addItem(f"第 {episode:02d} 集", userData=episode)
        self._update_controls()

    def set_running(self, running: bool) -> None:
        self._running = running
        self._update_controls()

    def _update_controls(self, *_args: object) -> None:
        self.start_button.setEnabled(not self._running and self.episode_combo.count() > 0)
        self.stop_button.setEnabled(self._running)

    def _request_start(self) -> None:
        self.start_requested.emit(
            self.episode_combo.currentData(),
            [stage for stage, checkbox in self.stage_checkboxes.items() if checkbox.isChecked()],
            self.force_checkbox.isChecked(),
        )
