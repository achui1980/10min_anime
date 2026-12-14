"""Project-local append-only GUI event log."""

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QPlainTextEdit, QPushButton, QVBoxLayout, QWidget


class LogPanel(QWidget):
    error_occurred = Signal(str)

    def __init__(
        self, log_path: Path, *, recent_lines: int = 100, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        if recent_lines < 1:
            raise ValueError("recent_lines must be positive")
        self.log_path = Path(log_path)
        self.recent_lines = recent_lines
        layout = QVBoxLayout(self)
        self.recent_text = QPlainTextEdit(self)
        self.recent_text.setReadOnly(True)
        self.recent_text.document().setMaximumBlockCount(recent_lines)
        self.full_text = QPlainTextEdit(self)
        self.full_text.setReadOnly(True)
        self.full_text.hide()
        self.expand_button = QPushButton("展开完整日志", self)
        self.expand_button.setCheckable(True)
        self.expand_button.toggled.connect(self._toggle_full)
        layout.addWidget(self.recent_text)
        layout.addWidget(self.expand_button)
        layout.addWidget(self.full_text)
        try:
            text = self.log_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        lines = text.splitlines()
        self._has_lines = bool(lines)
        self._needs_separator = bool(text) and not text.endswith("\n")
        self.full_text.setPlainText("\n".join(lines))
        self.recent_text.setPlainText("\n".join(lines[-self.recent_lines :]))

    def _toggle_full(self, expanded: bool) -> None:
        self.full_text.setVisible(expanded)
        self.expand_button.setText("收起完整日志" if expanded else "展开完整日志")

    def append(self, message: str) -> None:
        try:
            with self.log_path.open("a", encoding="utf-8") as stream:
                separator = "\n" if self._needs_separator else ""
                stream.write(separator + message + "\n")
        except (OSError, UnicodeError) as error:
            self.error_occurred.emit(f"日志 {self.log_path}：{error}")
            raise

        text = ("\n" if self._has_lines else "") + "\n".join((message + "\n").splitlines())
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
