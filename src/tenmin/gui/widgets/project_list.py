"""Project selection and project action requests."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from tenmin.gui.project_store import ProjectRecord, ProjectStore


class ProjectList(QWidget):
    project_selected = Signal(object)
    selection_cleared = Signal()
    create_requested = Signal()
    trash_requested = Signal(object)

    def __init__(self, store: ProjectStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.store = store
        layout = QVBoxLayout(self)
        self.list_widget = QListWidget(self)
        self.discovery_errors = QLabel(self)
        self.discovery_errors.setWordWrap(True)
        self.create_button = QPushButton("新建项目", self)
        self.trash_button = QPushButton("移至废纸篓", self)
        self.trash_button.setEnabled(False)
        buttons = QHBoxLayout()
        buttons.addWidget(self.create_button)
        buttons.addWidget(self.trash_button)
        layout.addWidget(self.list_widget)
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
            item = QListWidgetItem(f"{record.slug} — {record.show}")
            item.setData(Qt.ItemDataRole.UserRole, record)
            self.list_widget.addItem(item)
            if record.project_file == previous:
                self.list_widget.setCurrentItem(item)
        self.discovery_errors.setText("\n".join(self.store.discovery_errors))

    def count(self) -> int:
        return self.list_widget.count()

    def item(self, row: int) -> QListWidgetItem | None:
        return self.list_widget.item(row)

    def _selection_changed(self, current: QListWidgetItem | None, _previous: object) -> None:
        self.trash_button.setEnabled(current is not None)
        if current is not None:
            self.project_selected.emit(current.data(Qt.ItemDataRole.UserRole))
        else:
            self.selection_cleared.emit()

    def _request_trash(self) -> None:
        item = self.list_widget.currentItem()
        if item is not None:
            record: ProjectRecord = item.data(Qt.ItemDataRole.UserRole)
            self.trash_requested.emit(record)
