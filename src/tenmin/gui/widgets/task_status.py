"""Presentation of one observed run; no pipeline, resources or IO live here."""

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QVBoxLayout, QWidget
from qfluentwidgets import TransparentPushButton

from tenmin.gui.run_state import STAGE_LABELS, RunState
from tenmin.gui.theme import enable_action_focus
from tenmin.gui.widgets.ocr_preview import OcrPreviewWidget

STATUS_TEXT = {
    "pending": "尚未开始", "running": "进行中", "completed": "已完成",
    "reused": "已复用", "failed": "失败", "stopped": "已停止",
    "check_incomplete": "检查未成功",
}
_MARKERS = {
    "pending": "○", "running": "●", "completed": "✓", "reused": "↻",
    "failed": "!", "stopped": "■", "check_incomplete": "!",
}
_SUMMARIES = {
    "idle": "○ 等待开始", "running": "● 制作中", "stopping": "■ 正在停止",
    "success": "✓ 制作成功", "warnings": "! 已完成（有警告）",
    "check_incomplete": "! 检查未成功", "failed": "! 制作失败", "stopped": "■ 已停止",
}


class TaskStatusPanel(QWidget):
    log_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("taskStatusPanel")
        self.setProperty("surface", "card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._log_path: Path | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        title = QLabel("制作状态", self)
        title.setProperty("textRole", "heading")
        layout.addWidget(title)
        self.identity_label = self._label()
        self.summary_label = self._label()
        self.summary_label.setProperty("textRole", "heading")
        layout.addWidget(self.identity_label)
        layout.addWidget(self.summary_label)
        operation_title = QLabel("当前操作 · CURRENT OPERATION", self)
        operation_title.setProperty("textRole", "secondary")
        layout.addWidget(operation_title)
        self.operation_label = self._label()
        self.operation_label.setProperty("textRole", "heading")
        self.operation_label.setAccessibleName("当前操作")
        layout.addWidget(self.operation_label)
        self.preview_widget = OcrPreviewWidget(self)
        layout.addWidget(self.preview_widget)
        record_title = QLabel("实时执行记录 · 最近 200 条", self)
        record_title.setProperty("textRole", "secondary")
        layout.addWidget(record_title)
        self.live_text = QPlainTextEdit(self)
        self.live_text.setReadOnly(True)
        self.live_text.setAccessibleName("本次任务实时执行记录")
        self.live_text.setPlaceholderText("开始制作后在此记录执行事件。")
        self.live_text.setMinimumHeight(120)
        layout.addWidget(self.live_text)
        self.stages_button = TransparentPushButton("展开阶段列表", self)
        enable_action_focus(self.stages_button)
        self.stages_button.setCheckable(True)
        self.stages_button.toggled.connect(self._toggle_stages)
        layout.addWidget(self.stages_button)
        self.stage_labels: dict[str, QLabel] = {}
        self.stage_container = QWidget(self)
        self._stage_layout = QVBoxLayout(self.stage_container)
        self._stage_layout.setContentsMargins(0, 0, 0, 0)
        self._stage_layout.setSpacing(8)
        self.stage_container.hide()
        layout.addWidget(self.stage_container)
        self.detail_label = self._label()
        self.detail_label.setProperty("textRole", "secondary")
        self.cleanup_label = self._label()
        self.cleanup_label.setProperty("textRole", "secondary")
        self.log_button = TransparentPushButton("查看运行日志", self)
        enable_action_focus(self.log_button)
        self.log_button.setAccessibleName("查看本次任务的运行日志")
        layout.addWidget(self.detail_label)
        layout.addWidget(self.cleanup_label)
        layout.addWidget(self.log_button)
        self.log_button.clicked.connect(self._request_log)
        self.render(RunState())

    def _toggle_stages(self, expanded: bool) -> None:
        self.stage_container.setVisible(expanded)
        self.stages_button.setText("收起阶段列表" if expanded else "展开阶段列表")

    def _label(self) -> QLabel:
        label = QLabel(self)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    @staticmethod
    def _set_status(label: QLabel, status: str) -> None:
        if label.property("status") != status:
            label.setProperty("status", status)
            label.style().unpolish(label)
            label.style().polish(label)
            label.update()

    def render(self, state: RunState) -> None:
        context = state.context
        identity = f"{context.show} · 第 {context.episode:02d} 集" if context else "尚无任务"
        self.identity_label.setText(identity)
        self.identity_label.setToolTip(identity)
        self.identity_label.setAccessibleName(identity)
        self._log_path = context.project_file.parent / "gui.log" if context else None
        self.log_button.setEnabled(self._log_path is not None)
        self.log_button.setToolTip(
            str(self._log_path) if self._log_path else "开始任务后可查看日志",
        )
        summary = _SUMMARIES[state.phase]
        if state.message:
            summary += f"\n{state.message}"
        self.summary_label.setText(summary)
        self._set_status(self.summary_label, state.phase)
        self.operation_label.setText(state.current_operation)
        history = "\n".join(state.history)
        # Repaints/project navigation must not append events or disturb selection.
        if self.live_text.toPlainText() != history:
            self.live_text.setPlainText(history)
            self.live_text.moveCursor(QTextCursor.MoveOperation.End)
            scroll = self.live_text.verticalScrollBar()
            scroll.setValue(scroll.maximum())

        stages = tuple(stage for stage in STAGE_LABELS if stage in state.stages)
        if tuple(self.stage_labels) != stages:
            for label in self.stage_labels.values():
                self._stage_layout.removeWidget(label)
                label.setParent(None)
                label.deleteLater()
            self.stage_labels.clear()
            for stage in stages:
                label = self._label()
                self.stage_labels[stage] = label
                self._stage_layout.addWidget(label)
        for stage, label in self.stage_labels.items():
            status = state.stages[stage].status
            label.setText(f"{_MARKERS[status]} {STAGE_LABELS[stage]} · {STATUS_TEXT[status]}")
            self._set_status(label, status)

        detail = state.stages.get(state.detail_stage) if state.detail_stage in stages else None
        text = ""
        if detail is not None:
            if detail.total > 0:
                text = f"已完成 {detail.current}/{detail.total}"
                if detail.detail:
                    text += f" · {detail.detail}"
            else:
                text = detail.detail
        self.detail_label.setText(text)
        self.cleanup_label.setText("清理中 · 请等待资源释放" if state.cleanup_pending else "")
        self.cleanup_label.setVisible(state.cleanup_pending)

    def _request_log(self) -> None:
        if self._log_path is not None:
            self.log_requested.emit(self._log_path)
