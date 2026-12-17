"""One-episode production inputs; registration and execution belong to the window."""

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CheckBox,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SpinBox,
    TransparentPushButton,
)

from tenmin.gui.theme import enable_action_focus


class ProductionPanel(QWidget):
    start_requested = Signal(int, object, bool)
    stop_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("productionPanel")
        self.setProperty("surface", "card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._project_selected = False
        self._busy = False
        self._running = False
        self._generation = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        title = QLabel("单集一键制作", self)
        title.setProperty("textRole", "heading")
        layout.addWidget(title)
        explanation = QLabel(
            "选择番剧、视频和集数，自动登记并制作成片；处理方式遵循项目配置。", self,
        )
        explanation.setWordWrap(True)
        explanation.setProperty("textRole", "secondary")
        layout.addWidget(explanation)
        self.video_edit = LineEdit(self)
        self.video_edit.setPlaceholderText("选择或输入视频文件路径")
        self.video_edit.setAccessibleName("视频文件路径")
        self.video_edit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.choose_button = PushButton("选择视频…", self)
        self.choose_button.setAccessibleName("选择视频文件")
        self.choose_button.setToolTip("打开系统文件选择器，选择本集视频")
        chooser = QWidget(self)
        chooser_layout = QHBoxLayout(chooser)
        chooser_layout.setContentsMargins(0, 0, 0, 0)
        chooser_layout.addWidget(self.video_edit, 1)
        chooser_layout.addWidget(self.choose_button)
        self.episode_spin = SpinBox(self)
        self.episode_spin.setRange(1, 999999)
        self.episode_spin.setAccessibleName("确认制作集数")
        self.episode_spin.setToolTip("请确认视频对应的集号，登记与制作都使用此集号")
        fields = QFormLayout()
        fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        fields.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        fields.setSpacing(8)
        fields.addRow("视频", chooser)
        fields.addRow("集数（请确认）", self.episode_spin)
        layout.addLayout(fields)
        self.force_checkbox = CheckBox("强制重跑", self)
        self.force_checkbox.setChecked(False)
        self.force_checkbox.setAccessibleName("强制重跑所有制作步骤")
        self.force_checkbox.setToolTip("默认复用已完成步骤；勾选等同于 --force")
        layout.addWidget(self.force_checkbox)
        reuse = QLabel("默认复用已完成步骤；勾选强制重跑等同于 --force。", self)
        reuse.setWordWrap(True)
        reuse.setProperty("textRole", "secondary")
        layout.addWidget(reuse)
        controls = QHBoxLayout()
        self.start_button = PrimaryPushButton("开始制作", self)
        self.start_button.setProperty("actionRole", "primary")
        self.start_button.setAccessibleName("开始制作本集")
        self.start_button.setToolTip("登记所选视频并按项目配置开始完整制作")
        self.stop_button = TransparentPushButton("停止", self)
        enable_action_focus(
            self.choose_button, self.start_button, self.stop_button, self.force_checkbox,
        )
        self.stop_button.setAccessibleName("停止当前制作任务")
        self.stop_button.setToolTip("请求停止，待后台清理完成后可再次制作")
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
        self.video_edit.setToolTip(self.video_edit.text() or "可直接输入或编辑完整视频路径")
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
