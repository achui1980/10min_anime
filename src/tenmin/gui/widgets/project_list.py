"""Project selection and project action requests."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import TransparentPushButton

from tenmin.gui.project_store import ProjectRecord, ProjectStore
from tenmin.gui.theme import enable_action_focus


class ProjectList(QWidget):
    project_selected = Signal(object)
    create_requested = Signal()
    trash_requested = Signal(object)

    def __init__(self, store: ProjectStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("projectList")
        self.setProperty("surface", "sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.store = store
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        title = QLabel("番剧", self)
        title.setProperty("textRole", "heading")
        layout.addWidget(title)
        self.list_widget = QListWidget(self)
        self.list_widget.setAccessibleName("番剧项目列表")
        self.empty_label = QLabel("还没有番剧项目，请先新建项目。", self)
        self.empty_label.setWordWrap(True)
        self.empty_label.setProperty("textRole", "secondary")
        self.discovery_errors = QLabel(self)
        self.discovery_errors.setWordWrap(True)
        self.discovery_errors.setTextFormat(Qt.TextFormat.PlainText)
        self.discovery_errors.setProperty("textRole", "error")
        self.create_button = TransparentPushButton("新建项目", self)
        self.trash_button = TransparentPushButton("移至废纸篓", self)
        enable_action_focus(self.create_button, self.trash_button)
        self.trash_button.setProperty("actionRole", "danger")
        self.trash_button.setToolTip("将所选番剧项目移至废纸篓")
        self.trash_button.setEnabled(False)
        buttons = QHBoxLayout()
        buttons.addWidget(self.create_button)
        buttons.addWidget(self.trash_button)
        layout.addWidget(self.list_widget)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.discovery_errors)
        layout.addLayout(buttons)
        self.list_widget.currentItemChanged.connect(self._selection_changed)
        self.create_button.clicked.connect(self.create_requested.emit)
        self.trash_button.clicked.connect(self._request_trash)

    def refresh(self) -> None:
        current = self.list_widget.currentItem()
        previous = current.data(Qt.ItemDataRole.UserRole).project_file if current else None
        records = self.store.discover()
        self.list_widget.clear()
        for record in records:
            item = QListWidgetItem(f"{record.show}\n{record.slug}")
            item.setToolTip(f"{record.show}\n{record.slug}\n{record.project_file}")
            item.setData(Qt.ItemDataRole.UserRole, record)
            self.list_widget.addItem(item)
            if record.project_file == previous:
                self.list_widget.setCurrentItem(item)
        self.discovery_errors.setText("\n".join(self.store.discovery_errors))
        self.empty_label.setVisible(not records)

    def count(self) -> int:
        return self.list_widget.count()

    def item(self, row: int) -> QListWidgetItem | None:
        return self.list_widget.item(row)

    def _selection_changed(self, current: QListWidgetItem | None, _previous: object) -> None:
        self.trash_button.setEnabled(current is not None)
        if current is not None:
            self.project_selected.emit(current.data(Qt.ItemDataRole.UserRole))

    def _request_trash(self) -> None:
        item = self.list_widget.currentItem()
        if item is not None:
            record: ProjectRecord = item.data(Qt.ItemDataRole.UserRole)
            self.trash_requested.emit(record)
