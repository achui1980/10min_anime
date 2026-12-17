"""Workbench routes backed by a single page-selection source: the stack."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import Pivot


class WorkbenchNavigation(QWidget):
    currentChanged = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pages: dict[str, QWidget] = {}
        self.pivot = Pivot(self)
        self.stack = QStackedWidget(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.pivot)
        layout.addWidget(self.stack)
        self.pivot.currentItemChanged.connect(self.set_current)
        self.stack.currentChanged.connect(self._sync_current)

    def add_page(self, key: str, title: str, page: QWidget) -> None:
        if not key.strip() or key in self._pages:
            raise ValueError(f"无效或重复的页面：{key}")
        self._pages[key] = page
        self.pivot.addItem(routeKey=key, text=title)
        self.stack.addWidget(page)

    def set_current(self, key: str) -> None:
        if key not in self._pages:
            raise ValueError(f"未知页面：{key}")
        self.stack.setCurrentWidget(self._pages[key])

    def current_key(self) -> str | None:
        page = self.stack.currentWidget()
        return next((key for key, value in self._pages.items() if value is page), None)

    def _sync_current(self, _index: int) -> None:
        key = self.current_key()
        if key is not None:
            self.pivot.setCurrentItem(key)
            self.currentChanged.emit(key)
