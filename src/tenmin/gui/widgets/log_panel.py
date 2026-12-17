"""Project-local append-only GUI event log."""

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QVBoxLayout, QWidget
from qfluentwidgets import TransparentPushButton

from tenmin.gui.theme import enable_action_focus


def _without_terminator(text: str) -> str:
    if text.endswith("\r\n"):
        return text[:-2]
    if text.endswith(("\n", "\r")):
        return text[:-1]
    return text


class LogPanel(QWidget):
    error_occurred = Signal(str)

    def __init__(
        self, log_path: Path, *, recent_lines: int = 100, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setProperty("surface", "card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        if recent_lines < 1:
            raise ValueError("recent_lines must be positive")
        self.log_path = Path(log_path)
        self.recent_lines = recent_lines
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        title = QLabel("运行日志", self)
        title.setProperty("textRole", "heading")
        layout.addWidget(title)
        self.recent_text = QPlainTextEdit(self)
        self.recent_text.setAccessibleName("最近运行日志")
        self.recent_text.setPlaceholderText("尚无日志，开始制作后在此记录运行事件。")
        self.recent_text.setReadOnly(True)
        self.recent_text.document().setMaximumBlockCount(recent_lines)
        self.full_text = QPlainTextEdit(self)
        self.full_text.setAccessibleName("完整运行日志")
        self.full_text.setReadOnly(True)
        self.full_text.hide()
        self.expand_button = TransparentPushButton("展开完整日志", self)
        enable_action_focus(self.expand_button)
        self.expand_button.setCheckable(True)
        self.expand_button.toggled.connect(self._toggle_full)
        layout.addWidget(self.recent_text)
        layout.addWidget(self.expand_button)
        layout.addWidget(self.full_text)
        try:
            with self.log_path.open("r", encoding="utf-8", newline="") as stream:
                text = stream.read()
        except FileNotFoundError:
            text = ""
        self._has_lines = bool(text)
        self._needs_separator = bool(text) and not text.endswith(("\n", "\r"))
        self.full_text.setPlainText(_without_terminator(text))
        self.recent_text.setPlainText(_without_terminator(text))

    def _toggle_full(self, expanded: bool) -> None:
        self.full_text.setVisible(expanded)
        self.expand_button.setText("收起完整日志" if expanded else "展开完整日志")

    def append(self, message: str) -> None:
        record = message if message.endswith(("\n", "\r")) else message + "\n"
        try:
            with self.log_path.open("a", encoding="utf-8", newline="") as stream:
                separator = "\n" if self._needs_separator else ""
                stream.write(separator + record)
        except (OSError, UnicodeError) as error:
            self.error_occurred.emit(f"日志 {self.log_path}：{error}")
            raise

        text = ("\n" if self._has_lines else "") + _without_terminator(record)
        for widget in (self.full_text, self.recent_text):
            widget.moveCursor(QTextCursor.MoveOperation.End)
            widget.insertPlainText(text)
        self._has_lines = True
        self._needs_separator = False

    def append_stage_started(self, stage: str) -> None:
        self.append(f"开始阶段：{stage}")

    def append_stage_skipped(self, stage: str) -> None:
        self.append(f"跳过阶段：{stage}")

    def append_stage_done(self, stage: str) -> None:
        self.append(f"完成阶段：{stage}")

    def append_substep(self, stage: str, current: int, total: int, label: str) -> None:
        self.append(f"{stage} {current}/{total}：{label}")
